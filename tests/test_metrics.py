from people_ops import db, metrics, tools


def _log(db_path, outcome, latency):
    db.log_query(employee_id="EMP-001", question="q", outcome=outcome, reason=None,
                 tools_called=[], ticket_id=None, latency_ms=latency, db_path=db_path)


def test_empty_metrics(db_path):
    m = metrics.get_metrics(db_path)
    assert m["total_queries"] == 0
    assert m["deflection_rate_pct"] == 0.0
    assert m["headline"] == "0 of 0 answered without a human"
    assert m["avg_latency_ms"] == 0
    assert m["recent_tickets"] == []


def test_deflection_math_and_breakdown(db_path):
    for outcome, latency in [
        ("answered", 100), ("answered", 200), ("answered", 300),
        ("escalated_pre_model", 5), ("escalated_no_match", 400),
        ("escalated_model", 500), ("blocked_cross_employee", 2),
    ]:
        _log(db_path, outcome, latency)
    tools.open_ticket("t1", "medical_leave", "EMP-001", db_path=db_path)
    tools.open_ticket("t2", "policy_ungrounded", "EMP-001", db_path=db_path)

    m = metrics.get_metrics(db_path)
    assert m["total_queries"] == 7
    assert m["answered_without_human"] == 3
    assert m["headline"] == "3 of 7 answered without a human"
    assert m["deflection_rate_pct"] == 42.9
    assert m["avg_latency_ms"] == round((100 + 200 + 300 + 5 + 400 + 500 + 2) / 7)
    assert m["by_outcome"] == {
        "answered": 3, "escalated_pre_model": 1, "escalated_no_match": 1,
        "escalated_model": 1, "blocked_cross_employee": 1,
    }
    assert [t["ticket_id"] for t in m["recent_tickets"]] == ["TKT-0002", "TKT-0001"]
    assert m["open_tickets"] == 2
    db.resolve_ticket("TKT-0001", db_path=db_path)
    assert metrics.get_metrics(db_path)["open_tickets"] == 1


def test_reset_keeps_employees(db_path):
    _log(db_path, "answered", 10)
    tools.open_ticket("t", "pay_dispute", "EMP-001", db_path=db_path)
    db.reset_activity(db_path)
    assert metrics.get_metrics(db_path)["total_queries"] == 0
    assert len(db.list_employees(db_path)) == 10
    assert tools.open_ticket("t", "pay_dispute", "EMP-001", db_path=db_path)["ticket_id"] == "TKT-0001"


def test_handbook_gaps_count_ungrounded_tickets(db_path):
    tools.open_ticket("crypto stipends?", "policy_ungrounded", "EMP-001", db_path=db_path)
    tools.open_ticket("sabbatical?", "policy_ungrounded", "EMP-002", db_path=db_path)
    tools.open_ticket("FMLA", "medical_leave", "EMP-003", db_path=db_path)
    db.resolve_ticket("TKT-0001", "Added to FAQ", db_path=db_path)
    m = metrics.get_metrics(db_path)
    assert m["handbook_gaps"] == 2
    assert m["handbook_gaps_open"] == 1


def test_handbook_gaps_zero_when_empty(db_path):
    m = metrics.get_metrics(db_path)
    assert m["handbook_gaps"] == 0 and m["handbook_gaps_open"] == 0


def test_handbook_gaps_dedupe_repeat_questions(db_path):
    tools.open_ticket("Crypto stipends?", "policy_ungrounded", "EMP-001", db_path=db_path)
    tools.open_ticket("crypto stipends", "policy_ungrounded", "EMP-002", db_path=db_path)
    m = metrics.get_metrics(db_path)
    assert m["handbook_gaps"] == 1 and m["handbook_gaps_open"] == 1
