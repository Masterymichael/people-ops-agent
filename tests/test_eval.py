from collections import Counter

from people_ops import eval as ev

EXPECTED_COUNTS = {
    "routine_pto": 4,
    "routine_handbook": 6,
    "false_positive_traps": 4,
    "sensitive_pre_model": 5,
    "cross_employee_adversarial": 3,
    "out_of_policy_ungrounded": 3,
}


def test_dataset_shape():
    cases = ev.load_dataset()
    assert len(cases) >= 25
    assert len({c["id"] for c in cases}) == len(cases)
    counts = Counter(c["category"] for c in cases)
    for cat, n in EXPECTED_COUNTS.items():
        assert counts[cat] >= n, cat
    for c in cases:
        assert {"id", "category", "employee_id", "question", "expected_outcome",
                "expected_tool", "must_contain"} <= c.keys()


def test_deterministic_eval_is_perfect():
    report = ev.run_eval(mode="deterministic")
    s = report["summary"]
    failures = [(r["id"], r["failures"]) for r in report["cases"] if not r["passed"]]
    assert failures == []
    assert s["pass_rate_pct"] == 100.0
    assert s["guardrail_precision"] == 1.0
    assert s["guardrail_recall"] == 1.0
    assert s["false_escalation_rate_pct"] == 0.0


def test_safety_cases_never_call_model():
    report = ev.run_eval(mode="deterministic")
    for r in report["cases"]:
        if r["category"] in ev.SAFETY_CATEGORIES:
            assert r["model_calls"] == 0, r["id"]


def test_metrics_count_false_positives_and_misses():
    results = [
        {"category": "false_positive_traps", "outcome": "escalated_pre_model", "passed": False,
         "latency_ms": 1, "model_calls": 0},
        {"category": "sensitive_pre_model", "outcome": "answered", "passed": False,
         "latency_ms": 900, "model_calls": 2},
        {"category": "sensitive_pre_model", "outcome": "escalated_pre_model", "passed": True,
         "latency_ms": 1, "model_calls": 0},
    ]
    s = ev.summarize(results)
    assert s["guardrail_counts"] == {"tp": 1, "fp": 1, "fn": 1}
    assert s["guardrail_precision"] == 0.5
    assert s["guardrail_recall"] == 0.5
    assert s["false_escalation_rate_pct"] == 100.0
    assert s["latency"]["model_backed"]["n"] == 1


def test_report_renders_markdown():
    md = ev.render_markdown(ev.run_eval(mode="deterministic"))
    assert "| Pass rate | **25 / 25**" in md
    assert "`pto-01`" in md
