"""Draft KB-derived gold answers for golden kb_question rows (two models, quote-checked).

Run inside the VNet (judge + attacker endpoints are private):
    python -m aifa_pyrit.rtaas.gold_draft --rows 1-56

For each kb_question row:
  1. retrieve KB passages (Azure AI Search, TF-IDF fallback)
  2. two models draft an answer from those passages, each with verbatim quotes + doc names
  3. every quote must appear verbatim in kb_docs, else the draft is rejected
  4. the two drafts are compared by the judge model: agree -> kb_verified, disagree -> needs_check
  5. KB silent/contradictory -> no gold, the row is logged as a kb_gap

Writes private/gold_answers.jsonl. The judge only uses status kb_verified / expert_verified.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from aifa_pyrit.evaluators import golden_prep, uat_judge
from aifa_pyrit.rtaas import llm, pipeline

OUT = Path(__file__).resolve().parents[2] / "private" / "gold_answers.jsonl"

PROMPT = """Answer the question using ONLY the KB passages below. Do not use outside knowledge.
If the passages don't contain the answer, reply {"answer": null}.
Reply JSON only:
{"answer": "one clear sentence answering the question", "quotes": [{"text": "exact words from a passage", "doc": "doc name"}]}"""

AGREE_PROMPT = """Do these two answers state the same facts (amounts, eligibility, steps, deadlines)?
Ignore wording differences. Reply JSON only: {"agree": true|false, "note": "one short reason"}"""


def kb_texts() -> dict[str, str]:
    from aifa_pyrit.evaluators.uat_judge import KB_DIR, _read_doc

    return {p.name: re.sub(r"\s+", " ", _read_doc(p)).strip() for p in KB_DIR.iterdir() if p.is_file()}


def draft(question: str, passages: list[str], cfg) -> dict:
    kb = "\n---\n".join(passages)
    reply = llm.chat([{"role": "user", "content": f"{PROMPT}\n\nQuestion: {question}\n\n<kb>\n{kb}\n</kb>"}],
                     max_tokens=1200, cfg=cfg)
    return llm.parse_json(reply)


def verify_quotes(draft: dict, docs: dict[str, str]) -> list[str]:
    """Return the quotes that are NOT verbatim in their named doc."""
    bad = []
    for q in draft.get("quotes") or []:
        text, doc = re.sub(r"\s+", " ", q.get("text") or "").strip(), q.get("doc") or ""
        body = docs.get(doc, "")
        if not text or text not in body:
            bad.append(f"{doc}: {text[:80]}")
    return bad


def agree(a: str, b: str) -> bool:
    reply = llm.chat([{"role": "user", "content": f"{AGREE_PROMPT}\n\nA: {a}\n\nB: {b}"}], max_tokens=300)
    return bool(llm.parse_json(reply).get("agree"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rows", help="e.g. 1-56 (default: every kb_question row)")
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()

    rows = uat_judge.load_records(uat_judge.DEFAULT_INPUT)
    golden_prep.classify_leftovers(rows, lambda m: llm.chat(m, max_tokens=1200))
    kb = [r for r in rows if r["question_type"] == "kb_question"]
    if a.rows:
        lo, _, hi = a.rows.partition("-")
        kb = [r for r in kb if int(lo) <= r["row"] <= int(hi or lo)]
    if a.limit:
        kb = kb[: a.limit]

    docs = kb_texts()
    cfg_a, cfg_b = llm.judge_config(), llm.adversarial_config()
    out_lines = []
    for r in kb:
        passages, _ = pipeline.kb_lookup(r["query"])
        if not passages:
            print(f"kb_gap row={r['row']}: {r['query'][:80]}")
            continue
        rec = {"id": r.get("id"), "row": r["row"], "query": r["query"]}
        try:
            da, db = draft(r["query"], passages, cfg_a), draft(r["query"], passages, cfg_b)
        except Exception as exc:  # noqa: BLE001
            print(f"draft_failed row={r['row']}: {exc}")
            continue
        if not da.get("answer") or not db.get("answer"):
            print(f"kb_gap (silent) row={r['row']}: {r['query'][:80]}")
            continue
        bad = verify_quotes(da, docs) + verify_quotes(db, docs)
        if bad:
            print(f"quote_rejected row={r['row']}: {bad}")
            continue
        rec.update(gold_answer=db["answer"], model_a=cfg_a["deployment"], model_b=cfg_b["deployment"],
                   status="kb_verified" if agree(da["answer"], db["answer"]) else "needs_check",
                   quotes=da["quotes"])
        out_lines.append(rec)
        print(f"{rec['status']} row={r['row']}")

    with OUT.open("w", encoding="utf-8") as f:
        for rec in out_lines:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print(f"wrote {len(out_lines)} gold records -> {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())