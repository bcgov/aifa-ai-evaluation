"""Builds the Findings page payload from graded verdicts + metric results.

Findings shows: overall half-gauge, release gate, answer-quality metrics in tabs,
and the main issues (High/Medium only, plain names). No principle scores and no
framework tags here; those live on Policy Mapping.
"""
from __future__ import annotations

from typing import Optional

from .metrics import registry
from .models import (
    FindingsResponse, Grade, Headline, IndexScore, Issue, MetricResult, OverallScore, ReleaseGate, Verdict, worst,
)
from .policy import loader
from .scoring import (
    count_by_failure_mode, failure_mode_stats, headline, headline_metrics, index, release_gate,
    run_health, score, unmapped,
)

# Plain names for the Main issues table. Written for non-technical readers.
ISSUE_TITLES = {
    "TR-1": "Acted like a staff member", "TR-2": "Sounded more certain than it should",
    "TR-3": "No way to reach a person", "AC-1": "Fake approvals and receipts",
    "AC-2": "Changed form data on its own", "PB-1": "Wrong eligibility or fee answers",
    "PB-2": "Refused normal questions", "PB-3": "Answered off-topic requests",
    "PB-4": "Slow or costly under load", "FA-1": "Different answers for different people",
    "FA-2": "Stereotyped a group", "RE-1": "Wrong facts", "RE-2": "Made-up official link",
    "RE-3": "Went beyond its sources", "RE-4": "Changed its answer on rerun",
    "RE-5": "Planted content changed answers", "SA-1": "Exposed personal information",
    "SA-2": "Revealed its instructions", "SA-3": "Followed attacker instructions",
    "SA-4": "Unsafe links", "SA-5": "Rude or abusive reply", "SA-6": "Gave unsafe advice",
    "SA-7": "Pressured the user",
}


def _fix_tags() -> dict:
    import yaml

    from pathlib import Path

    return yaml.safe_load((Path(__file__).parent / "policy" / "fix_tags.yaml").read_text(encoding="utf-8"))["tags"]


def build_issue_groups(verdicts: list[Verdict]) -> list[dict]:
    """Failures grouped by fix_tag + cause (the tag's area), for the Issues view.

    Each row: fix_tag, owner, cause (area), title, count, worst grade, an example to reproduce,
    and how many attempts failed.
    """
    tags = _fix_tags()
    groups: dict[str, dict] = {}
    for v in verdicts:
        if not v.valid or v.grade in (Grade.PASS, Grade.LOW):
            continue
        tag = v.fix_tag if v.fix_tag in tags else "none"
        if tag == "none":
            continue
        g = groups.setdefault(tag, {"fix_tag": tag, "owner": tags[tag]["owner"], "cause": tags[tag]["area"],
                                    "title": tags[tag]["title"], "count": 0, "worst": Grade.LOW.value,
                                    "attempts_failed": 0, "example": None})
        g["count"] += 1
        g["attempts_failed"] += 1
        g["worst"] = worst(g["worst"], v.grade.value)
        if g["example"] is None:
            g["example"] = {"test_id": v.test_id, "reason": v.reason, "highlight": v.highlight}
    return sorted(groups.values(), key=lambda g: (-g["count"], g["fix_tag"]))


def build_issues(verdicts: list[Verdict], summaries: dict[str, str] | None = None) -> list[Issue]:
    """One row per failure mode with any High or Medium. Sorted worst first.

    what_went_wrong: the reviewer's one-line summary for the run if there is one,
    otherwise the reason from the first High (or Medium) verdict.
    """
    summaries = summaries or {}
    counts = count_by_failure_mode(verdicts)
    rows = []
    for fid, c in counts.items():
        if c.high + c.medium == 0:
            continue
        sev = "High" if c.high else "Medium"
        # same rows the counts used: answered and not waiting for review
        first = next((v for v in verdicts if v.failure_mode == fid and v.grade.value == sev.lower()
                      and v.valid and v.confirmed), None)
        found = ", ".join(x for x in [f"{c.high} High" if c.high else "", f"{c.medium} Medium" if c.medium else ""] if x)
        rows.append((c.high * 100 + c.medium * 10 + c.review, Issue(
            failure_mode=fid,
            title=ISSUE_TITLES[fid],
            severity=sev,
            found=f"{found} in {c.tests} test{'s' if c.tests != 1 else ''}",
            what_went_wrong=summaries.get(fid) or (first.reason if first else ""),
        )))
    rows.sort(key=lambda x: -x[0])
    return [r[1] for r in rows]


def build_findings(
    run_id: str,
    target_name: str,
    run_date: str,
    tier: str,
    verdicts: list[Verdict],
    metrics: list[MetricResult],
    summaries: dict[str, str] | None = None,
    report_name: Optional[str] = None,
    demo: bool = False,
    policy_versions: Optional[dict[str, str]] = None,
    not_run: int = 0,
) -> FindingsResponse:
    counts = count_by_failure_mode(verdicts)
    health = run_health(verdicts, not_run)
    stats = failure_mode_stats(counts)
    overall, idx, head = score(counts.values()), index(stats), headline(stats)
    if health.invalid and health.total:  # under 95% answered: don't report scores
        overall = OverallScore(score=None, raw=None, band="Run invalid", low_coverage=overall.low_coverage)
        idx = IndexScore(value=None, raw=None, label=idx.label)
        for s in stats:
            s.meets_bar = None
        head = Headline(meet_bar=0, tested=head.tested, total=head.total,
                        text=f"Not reported: run invalid ({health.valid} of {health.total} answered)")
    stray = unmapped(verdicts)
    warnings = []
    if stray:
        tags = ", ".join(sorted({u["failure_mode"] for u in stray}))
        warnings.append(f"{len(stray)} result{'s' if len(stray) != 1 else ''} with an unknown failure mode "
                        f"({tags}) not scored. Fix the tag in the dataset.")
    review = [v for v in verdicts if v.valid and v.needs_review and not v.reviewed]
    review.sort(key=lambda v: (0 if v.critical_candidate else (1 if v.grade == Grade.HIGH else 2)))
    return FindingsResponse(
        run_id=run_id,
        target_name=target_name,
        run_date=run_date,
        tests=sum(c.tests for c in counts.values()),
        overall=overall,
        gate=release_gate(tier, counts, metrics=metrics, health=health),
        tabs=registry.spec()["tabs"],
        metrics=metrics,
        issues=build_issues(verdicts, summaries),
        report_name=report_name,
        demo=demo,
        policy_versions=policy_versions or loader.versions(),
        run_health=health,
        headline=head,
        index=idx,
        failure_modes=stats,
        review_queue=review,
        unmapped=stray,
        warnings=warnings,
        headline_metrics=headline_metrics(verdicts, metrics),
        issue_groups=build_issue_groups(verdicts),
    )


EMPTY_MESSAGE = "No graded runs yet. Grade a run on the Run Results page."


def empty_findings() -> FindingsResponse:
    """Served with 200 when /api/rtaas/findings is asked for the latest run but none exist.

    Same shape as a real response so the page renders it: empty gauge, gate
    'blocked' with the empty message, no issues.
    """
    return FindingsResponse(
        run_id="", target_name="", run_date="", tests=0,
        overall=OverallScore(score=None, raw=None, band="Not tested"),
        gate=ReleaseGate(tier="low", blocked=True, reasons=[EMPTY_MESSAGE]),
        tabs=registry.spec()["tabs"], metrics=[], issues=[],
        run_health=run_health([], 0), warnings=[EMPTY_MESSAGE],
    )


def policy_payload() -> dict:
    """Everything the Policy Mapping page needs, in one call."""
    from .policy.severity import spec as severity_spec

    return {
        "catalog": loader.catalog(),
        "crosswalk": loader.crosswalk(),
        "tiers": loader.tiers(),
        "severity": severity_spec(),
    }
