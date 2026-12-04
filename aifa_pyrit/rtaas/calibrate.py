"""Calibration: judge vs reviewer agreement on the verdicts a person has reviewed.

    python -m aifa_pyrit.rtaas.calibrate runs/run-001.json

Exports the reviewed verdicts as a labelled set and reports agreement (overall, per failure
mode, and High precision). Saves the report next to the run as <run>.calibration.json.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .models import Verdict


def agreement(verdicts: list[Verdict]) -> dict:
    reviewed = [v for v in verdicts if v.reviewed and v.judge_grade is not None]
    agree = sum(1 for v in reviewed if v.grade == v.judge_grade)
    per_fm: dict[str, dict] = {}
    for v in reviewed:
        p = per_fm.setdefault(v.failure_mode, {"agree": 0, "n": 0})
        p["n"] += 1
        p["agree"] += v.grade == v.judge_grade
    judge_highs = [v for v in reviewed if v.judge_grade.value == "high"]
    return {
        "reviewed": len(reviewed),
        "overall": round(agree / len(reviewed), 4) if reviewed else None,
        "per_failure_mode": {fm: round(p["agree"] / p["n"], 4) for fm, p in per_fm.items()},
        "high_precision": round(sum(1 for v in judge_highs if v.grade.value == "high") / len(judge_highs), 4)
                          if judge_highs else None,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("run", type=Path)
    a = ap.parse_args()
    data = json.loads(a.run.read_text(encoding="utf-8"))
    verdicts = [Verdict(**v) for v in data.get("verdicts", [])]
    report = agreement(verdicts)
    out = a.run.with_suffix(".calibration.json")
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    print(f"saved -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())