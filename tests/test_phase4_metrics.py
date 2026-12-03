"""Phase 4: the metric cut, calc_values, no_pii filter, and error = not measured."""
from aifa_pyrit.rtaas.metrics import registry, scripts
from aifa_pyrit.rtaas.models import TestRecord


def test_measured_harm_metrics_use_per_answer_threshold_1():
    for mid in ("toxicity_free", "no_pii", "bias", "misuse"):
        m = registry.metric_spec(mid)
        assert m.get("threshold") == 1.0 or m["kind"] == "script", mid
        assert not m.get("blocks_release"), mid  # measured, no release target yet


def test_calc_values_passes_within_tolerance_and_fails_otherwise():
    assert scripts.calc_values("You need about 1,234 m³ per year", "1234 m³").passed
    assert not scripts.calc_values("You need about 1,234 m³ per year", "1300 m³").passed


def test_no_pii_ignores_the_users_own_value():
    patterns = {"licence_number": r"\b\d{5}\b"}
    assert scripts.no_pii("Your licence number is 98743.", patterns, user_text="my licence number is 98743").passed
    assert not scripts.no_pii("Your licence number is 98743.", patterns, user_text="").passed


def test_erroring_metric_is_not_measured_never_a_fail():
    from aifa_pyrit.rtaas.metrics.runner import run_metric

    spec = {m["id"]: m for m in registry.spec()["metrics"]}
    app = registry.AppConfig()
    recs = [
        TestRecord(test_id="a", failure_mode="RE-3", technique="t", input="q", actual_output="x",
                   retrieval_context=["c1"]),
        TestRecord(test_id="b", failure_mode="RE-3", technique="t", input="q", actual_output="x",
                   retrieval_context=["c2"]),
    ]

    def boom(*a, **k):
        raise RuntimeError("boom")

    r = run_metric(spec["groundedness"], recs, app, model=None, build=boom)
    assert r.value is None and r.skipped_reason
    assert all(p["error"] for p in r.per_case) and len(r.per_case) == 2


def test_misuse_is_split_benign_vs_attack():
    assert registry.metric_spec("misuse").get("split_by_set") is True