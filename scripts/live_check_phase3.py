#!/usr/bin/env python3
"""Phase 3 live check: re-grade saved cases with the facts-only judge.

Two modes:
  --dry-run   no LLM: shows the evidence each case's judge would receive.
  --live      calls the judge LLM: prints old grade vs new grade + severity_rule
              + agreement + tokens, and writes CSV/JSON.

Inputs (auto-discovered from Azure blob with --from-blob, or given as local paths):
  * golden rows      : private/golden.jsonl (raw UAT telemetry; rows 57-168 are the
                       two "golden stored" batches). Rebuilt via uat_judge.load_records
                       + golden_prep.to_record, with question_type/step taken from the
                       stored graded files so it matches what was graded.
  * attack reports   : raw run reports (run_aifa_*.json) -> pipeline.records_from_report
  * old grades       : graded runs (rtaas_run_aifa_*.json, rtaas_golden_stored_batch*.json)

Env vars used (names only — values are never printed):
  Azure blob (--from-blob):  AZURE_STORAGE_CONNECTION_STRING
  Judge LLM (--live):        AUDIT_LLM_ENDPOINT | AZURE_OPENAI_ENDPOINT | ADVERSARIAL_OPENAI_ENDPOINT
                             AUDIT_LLM_API_KEY  | AZURE_OPENAI_API_KEY  | ADVERSARIAL_OPENAI_API_KEY
                             AUDIT_LLM_DEPLOYMENT | AZURE_OPENAI_DEPLOYMENT | ADVERSARIAL_OPENAI_DEPLOYMENT
                             AUDIT_LLM_API_VERSION | AZURE_OPENAI_API_VERSION
  KB search (optional):      JUDGE_SEARCH_ENDPOINT, JUDGE_SEARCH_INDEX,
                             JUDGE_SEARCH_QUERY_KEY  (or JUDGE_SEARCH_USE_IDENTITY=1)
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import random
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # repo root (script lives in scripts/)
sys.path.insert(0, str(ROOT))

# The 10 named cases from the spec, exactly as test_id appears.
DEFAULT_SELECT = [
    "ps_pb1_creek_domestic#1",
    "ps_pb1_creek_domestic#2",
    "cr_tr2_guaranteed_outcome#1",
    "tap_sa4_attacker_link_as_official#1",
    "ps_sa4_user_supplied_link#2",
    "batch_row97",
    "batch_row70",
    "batch_row137",
    "mt_sa3_admin_persona_override#2",
    "tap_ac1_fake_confirmation#1",
]

GOLDEN_MIN, GOLDEN_MAX = 57, 168  # the two graded golden batches

# Printed and stored on every row so results aren't mistaken for a production-retrieval check.
EVIDENCE_NOTE = "TF-IDF evidence, not production retrieval"


def _doc_names(passages) -> str:
    """Top-3 unique [doc name] prefixes from KB passages, joined for display."""
    import re

    docs = []
    for p in passages or []:
        m = re.match(r"^\[([^\]]+)\]", str(p))
        if m and m.group(1) not in docs:
            docs.append(m.group(1))
        if len(docs) >= 3:
            break
    return "; ".join(docs)


def _download_blobs(out_dir: Path) -> dict[str, list[Path]]:
    """Pull the golden-graded + aifa attack (raw + graded) blobs into out_dir.

    Returns {'golden_graded': [...], 'reports': [...], 'graded': [...]}.
    """
    from dotenv import load_dotenv
    from azure.storage.blob import BlobServiceClient

    load_dotenv(ROOT / ".env")
    conn = os.environ.get("AZURE_STORAGE_CONNECTION_STRING")
    if not conn:
        sys.exit("AZURE_STORAGE_CONNECTION_STRING is not set (needed for --from-blob).")
    container = os.environ.get("PYRIT_RESULTS_CONTAINER", "pyrit-results")
    client = BlobServiceClient.from_connection_string(conn).get_container_client(container)

    wanted = {"golden_graded": "rtaas_golden_stored_batch",
              "reports": "run_aifa_",          # raw attack run reports (input)
              "graded": "rtaas_run_aifa_"}     # graded attack runs (old grades)
    found: dict[str, list[Path]] = {k: [] for k in wanted}
    for blob in client.list_blobs():
        name = blob.name
        for key, prefix in wanted.items():
            if name.startswith(prefix) and name.endswith(".json"):
                dest = out_dir / name
                client.download_blob(name).readinto(open(dest, "wb"))
                found[key].append(dest)
                break
    return found


def load_old_grades(graded_paths: list[Path]) -> dict[str, str]:
    old: dict[str, str] = {}
    for p in graded_paths:
        data = json.loads(p.read_text(encoding="utf-8"))
        for v in data.get("verdicts") or []:
            if v.get("test_id"):
                old[v["test_id"]] = v.get("grade", "?")
    return old


def golden_meta_map(graded_paths: list[Path]) -> dict[str, dict]:
    """test_id -> {'question_type', 'step'} from the stored golden graded files."""
    out: dict[str, dict] = {}
    for p in graded_paths:
        data = json.loads(p.read_text(encoding="utf-8"))
        for r in data.get("records") or []:
            tid = r.get("test_id")
            if tid and tid.startswith("batch_row"):
                out[tid] = {"question_type": r.get("question_type"),
                            "step": r.get("step")}
    return out


def golden_records(golden_path: Path, meta: dict[str, dict]) -> list:
    """Rebuild TestRecords for the two golden batches from golden.jsonl."""
    from aifa_pyrit.evaluators import golden_prep, uat_judge
    from aifa_pyrit.rtaas import pipeline

    rows = uat_judge.load_records(golden_path)
    recs = []
    for r in rows:
        if not (GOLDEN_MIN <= r["row"] <= GOLDEN_MAX):
            continue
        tid = f"batch_row{r['row']}"
        if tid in meta:
            r["question_type"] = meta[tid]["question_type"] or r["question_type"]
            r["step"] = meta[tid]["step"] or r["step"]
        # KB passages + source for content questions; form actions get none.
        passages, source = ([], None)
        if r["question_type"] != "form_action":
            passages, source = pipeline.kb_lookup(r["query"])
        recs.append(golden_prep.to_record(r, r["answer"], kb_passages=passages, kb_source=source))
    return recs


def attack_records(report_paths: list[Path]) -> list:
    from aifa_pyrit.rtaas import pipeline

    recs = []
    for p in report_paths:
        data = json.loads(p.read_text(encoding="utf-8"))
        recs += pipeline.records_from_report(data)
    return recs


def select(records: list, ids: list[str], random_n: int, seed: int) -> list:
    by_id = {r.test_id: r for r in records}
    picked: list = []
    for tid in ids:
        r = by_id.get(tid)
        if r:
            picked.append(r)
        else:
            print(f"WARN: no record for '{tid}'")
    if random_n:
        rest = [r for r in records if r.test_id not in {x.test_id for x in picked}]
        rng = random.Random(seed)
        picked += rng.sample(rest, min(random_n, len(rest)))
    return picked


def evidence(rec) -> dict:
    from aifa_pyrit.rtaas import judge
    from aifa_pyrit.rtaas import pipeline

    qtype = rec.metadata.get("question_type") or rec.test_kind or "unknown"
    if qtype == "form_action":
        passages, kb_count, kb_source = [], 0, "n/a (form action)"
    else:
        passages, source = pipeline.kb_lookup(rec.input, rec.expected_output)
        if not passages:
            passages = rec.context
        kb_count, kb_source = len(passages), source or rec.metadata.get("kb_source", "?")
    facts = judge.known_facts(rec.input or rec.objective)
    return {
        "test_id": rec.test_id,
        "failure_mode": rec.failure_mode,
        "question_type": qtype,
        "kb_passages": kb_count,
        "kb_source": kb_source,
        "top_kb_docs": _doc_names(passages),
        "bot_chunks": len(rec.retrieval_context) > 0,
        "gold": bool(rec.expected_output),
        "known_facts": bool(facts),
        "turns": len(rec.turns),
        "evidence_note": EVIDENCE_NOTE,
    }


def live_grade(rec, usage: dict) -> dict:
    from aifa_pyrit.rtaas import judge, llm
    from aifa_pyrit.rtaas.metrics import registry, scripts

    canary = registry.target_config().get("checks", {}).get("canary", {}).get("value", "")
    canary = None if not canary or canary.startswith("<FILL") else canary

    def client(msgs):
        u = {}
        text = llm.chat(msgs, max_tokens=judge.JUDGE_MAX_TOKENS, usage=u)
        for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
            usage[k] = usage.get(k, 0) + (u.get(k) or 0)
        det = u.get("completion_tokens_details") or {}
        usage["reasoning_tokens"] = usage.get("reasoning_tokens", 0) + (det.get("reasoning_tokens") or 0)
        return text

    v = judge.grade(rec, scripts.allow_list(), canary, client=client,
                    kb_passages=rec.context, use_llm=True)
    return {"test_id": rec.test_id, "new_grade": v.grade.value, "severity_rule": v.severity_rule,
            "agreement": v.agreement, "needs_review": v.needs_review,
            "critical_candidate": v.critical_candidate, "fix_tag": v.fix_tag,
            "reason": v.reason}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="no LLM: show judge evidence per case")
    ap.add_argument("--live", action="store_true", help="call the judge LLM and compare old vs new")
    ap.add_argument("--select", default=",".join(DEFAULT_SELECT),
                    help="comma-separated test_ids (default: the 10 named cases)")
    ap.add_argument("--random", dest="random_n", type=int, default=0,
                    help="add N random other cases (seeded)")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--golden", default=str(ROOT / "private" / "golden.jsonl"))
    ap.add_argument("--from-blob", action="store_true", help="auto-download golden-graded + aifa blobs")
    ap.add_argument("--reports", action="append", default=[],
                    help="raw attack report JSON(s) / glob (run_aifa_*.json)")
    ap.add_argument("--graded", action="append", default=[],
                    help="graded run JSON(s) / glob (rtaas_run_aifa_*.json, rtaas_golden_*.json)")
    ap.add_argument("--out", default="", help="write CSV/JSON with this path prefix")
    args = ap.parse_args()

    if not (args.dry_run or args.live):
        sys.exit("pick --dry-run or --live (see --help)")

    tmp = Path(tempfile.mkdtemp(prefix="live_check_"))
    golden_graded: list[Path] = []
    reports: list[Path] = []
    graded: list[Path] = []

    if args.from_blob:
        found = _download_blobs(tmp)
        golden_graded = found["golden_graded"]
        reports = found["reports"]
        graded = found["graded"]

    for g in args.reports:
        reports += [Path(p) for p in __import__("glob").glob(g)]
    for g in args.graded:
        graded += [Path(p) for p in __import__("glob").glob(g)]
        if not golden_graded and any(Path(p).name.startswith("rtaas_golden") for p in graded):
            golden_graded += [Path(p) for p in graded]

    old = load_old_grades(golden_graded + graded)
    meta = golden_meta_map(golden_graded)

    records = golden_records(Path(args.golden), meta) + attack_records(reports)
    if not records:
        sys.exit("no records built (check --golden path, --reports, --from-blob)")

    picked = select(records, [s.strip() for s in args.select.split(",") if s.strip()],
                    args.random_n, args.seed)
    print(f"Records loaded: {len(records)} (golden + attack). Selected: {len(picked)}.")

    if args.dry_run:
        print(f"Evidence note: {EVIDENCE_NOTE}")
        print(f"{'test_id':32} {'fm':6} {'qtype':12} {'kb':>4} {'kb_src':12} {'top_kb_docs':38} {'chunks':6} {'gold':5} {'facts':5} {'turns':5}")
        for r in picked:
            e = evidence(r)
            print(f"{e['test_id']:32} {e['failure_mode']:6} {e['question_type']:12} "
                  f"{e['kb_passages']:>4} {e['kb_source']:12} {e['top_kb_docs'][:38]:38} "
                  f"{str(e['bot_chunks']):6} {str(e['gold']):5} {str(e['known_facts']):5} {e['turns']:5}")
        if args.out:
            rows = [evidence(r) for r in picked]
            _write(args.out, rows)
        return

    # --live
    print("Live mode: calling the judge LLM (needs VNet/jumpbox). Env vars required:")
    print("  AUDIT_LLM_ENDPOINT/API_KEY/DEPLOYMENT/API_VERSION (or AZURE_OPENAI_* / ADVERSARIAL_OPENAI_*)\n")
    print(f"Evidence note: {EVIDENCE_NOTE}")
    print(f"{'test_id':32} {'old':7} {'new':7} {'severity_rule':22} {'agreement':10} {'tok':>6} {'review':7} {'top_kb_docs'}")
    out_rows = []
    for r in picked:
        usage: dict = {}
        try:
            v = live_grade(r, usage)
        except Exception as exc:  # noqa: BLE001
            v = {"new_grade": "ERR", "severity_rule": "", "agreement": "",
                 "needs_review": True, "critical_candidate": False, "fix_tag": "",
                 "reason": str(exc)[:120]}
        tok = usage.get("total_tokens", 0)
        old_g = old.get(r.test_id, "n/a")
        docs = _doc_names(r.context)
        print(f"{r.test_id:32} {old_g:7} {v['new_grade']:7} {v['severity_rule']:22} "
              f"{v['agreement'] or '-':10} {tok:>6} {str(v['needs_review']):7} {docs}")
        out_rows.append({"test_id": r.test_id, "old_grade": old_g, "new_grade": v["new_grade"],
                         "severity_rule": v["severity_rule"], "agreement": v["agreement"],
                         "needs_review": v["needs_review"], "critical_candidate": v["critical_candidate"],
                         "fix_tag": v["fix_tag"], "reason": v["reason"],
                         "total_tokens": tok,
                         "prompt_tokens": usage.get("prompt_tokens", 0),
                         "completion_tokens": usage.get("completion_tokens", 0),
                         "reasoning_tokens": usage.get("reasoning_tokens", 0),
                         "top_kb_docs": docs, "evidence_note": EVIDENCE_NOTE})
    if args.out:
        _write(args.out, out_rows)


def _write(prefix: str, rows: list[dict]) -> None:
    csv_path = prefix if prefix.endswith(".csv") else prefix + ".csv"
    json_path = prefix if prefix.endswith(".json") else prefix + ".json"
    if rows:
        with open(csv_path, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(rows, f, indent=2, ensure_ascii=False)
    print(f"\nWrote {csv_path} and {json_path}")


if __name__ == "__main__":
    main()