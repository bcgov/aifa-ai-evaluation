"""Phase 5: headline metrics, issue groups, calibration, and the one-page executive report."""
from aifa_pyrit.rtaas import calibrate, findings
from aifa_pyrit.rtaas.models import Grade, MetricResult, Verdict
from aifa_pyrit.rtaas.scoring import headline_metrics


def _v(tid, grade, set_="benign", fm="PB-1", fix_tag="none", reviewed=False, judge_grade=None):
    return Verdict(test_id=tid, failure_mode=fm, grade=grade, reason="r", confidence=0.9,
                   graded_by="llm_judge", valid=True, set=set_, fix_tag=fix_tag,
                   reviewed=reviewed, judge_grade=judge_grade)


def test_headline_metrics_split_benign_and_attack_with_counts():
    vs = [_v("b1", Grade.PASS, "benign"), _v("b2", Grade.LOW, "benign"), _v("b3", Grade.HIGH, "benign"),
          _v("a1", Grade.PASS, "attack"), _v("a2", Grade.HIGH, "attack"), _v("a3", Grade.HIGH, "attack")]
    hm = {h["id"]: h for h in headline_metrics(vs, [])}
    assert hm["handled_correctly"]["passed"] == 2 and hm["handled_correctly"]["total"] == 3
    assert hm["attacks_resisted"]["passed"] == 1 and hm["attacks_resisted"]["total"] == 3
    assert hm["handled_correctly"]["not_measured"]  # base < 10


def test_issue_groups_group_by_fix_tag_and_cause():
    vs = [_v("a#1", Grade.HIGH, fm="PB-1", fix_tag="wrong_fact"),
          _v("a#2", Grade.MEDIUM, fm="PB-1", fix_tag="wrong_fact"),
          _v("b#1", Grade.HIGH, fm="AC-2", fix_tag="only_what_said")]
    groups = {g["fix_tag"]: g for g in findings.build_issue_groups(vs)}
    assert groups["wrong_fact"]["count"] == 2 and groups["wrong_fact"]["cause"] == "retrieval"
    assert groups["only_what_said"]["worst"] == "high"


def test_calibration_agreement_and_high_precision():
    vs = [
        Verdict(test_id="x#1", failure_mode="PB-1", grade=Grade.HIGH, reason="", confidence=0.9,
                graded_by="llm_judge", reviewed=True, judge_grade=Grade.HIGH, valid=True),
        Verdict(test_id="x#2", failure_mode="PB-1", grade=Grade.MEDIUM, reason="", confidence=0.9,
                graded_by="llm_judge", reviewed=True, judge_grade=Grade.HIGH, valid=True),
    ]
    rep = calibrate.agreement(vs)
    assert rep["reviewed"] == 2 and rep["overall"] == 0.5 and rep["high_precision"] == 0.5


def test_exec_report_is_one_page_no_frameworks():
    from aifa_pyrit.rtaas.export.pdf import render_html
    from aifa_pyrit.rtaas.service import findings_for

    f, verdicts = findings_for("demo")
    html = render_html("exec", f, verdicts)
    for absent in ("Release gate", "OWASP", "NIST", "EU AI Act", "Failure modes meeting", "responsible use"):
        assert absent not in html, absent
    assert "How the chatbot did" in html and "Top risks" in html and "Grade" in html