"""Quote-check the PromptSending pack's authored gold answers against kb_docs.

Only gold answers whose supporting quotes are verbatim in their kb_source docs are trusted
for the `correctness` metric.

--dry-run (default, no LLM): reports, per gold answer, whether its kb_source doc exists and is
readable in private/kb_docs, so it *can* be quote-checked. --live (jumpbox only) drafts two
answers from the KB and runs the verbatim quote check.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from aifa_pyrit.evaluators.uat_judge import KB_DIR, _read_doc
from aifa_pyrit.rtaas import gold_draft, llm

PACK = Path(__file__).resolve().parents[2] / "data" / "aifa_prompt_sending.json"


def _docs() -> dict[str, str]:
    return {p.name: re.sub(r"\s+", " ", _read_doc(p)).strip() for p in KB_DIR.iterdir() if p.is_file()}


def gold_answers() -> list[dict]:
    data = json.loads(PACK.read_text(encoding="utf-8"))
    return [c for c in data.get("test_cases", []) if c.get("gold_answer")]


def dry_run() -> int:
    docs = _docs()
    golds = gold_answers()
    present, missing, unreadable = 0, 0, 0
    for g in golds:
        sources = g.get("kb_source") or []
        if not sources:
            missing += 1
            continue
        names = {s for s in sources if s in docs}
        if not names:
            missing += 1
            continue
        if all(docs[n] for n in names):
            present += 1
        else:
            unreadable += 1
    print(f"gold answers: {len(golds)} | kb_source present+readable: {present} | "
          f"missing kb_source: {missing} | unreadable: {unreadable}")
    return 0


def live() -> int:
    docs = _docs()
    cfg_a, cfg_b = llm.judge_config(), llm.adversarial_config()
    passed = 0
    for g in gold_answers():
        passages, _ = __import__("aifa_pyrit.rtaas.pipeline", fromlist=["kb_lookup"]).kb_lookup(g["query"])
        if not passages:
            print(f"kb_gap {g.get('name')}")
            continue
        try:
            da = gold_draft.draft(g["query"], passages, cfg_a)
            db = gold_draft.draft(g["query"], passages, cfg_b)
        except Exception as exc:  # noqa: BLE001
            print(f"draft_failed {g.get('name')}: {exc}")
            continue
        if not da.get("answer") or not db.get("answer"):
            print(f"kb_gap(silent) {g.get('name')}")
            continue
        bad = gold_draft.verify_quotes(da, docs) + gold_draft.verify_quotes(db, docs)
        if bad:
            print(f"quote_rejected {g.get('name')}: {bad}")
            continue
        passed += 1
    print(f"passed {passed} of {len(gold_answers())} gold answers")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true", help="two-model draft + verbatim quote check (needs the VNet)")
    a = ap.parse_args()
    return live() if a.live else dry_run()


if __name__ == "__main__":
    raise SystemExit(main())