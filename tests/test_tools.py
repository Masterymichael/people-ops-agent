import sqlite3

import pytest

from people_ops import tools


@pytest.mark.parametrize(
    "query, expected_title",
    [
        ("How much vacation time off do I get?", "PTO & Holidays"),
        ("How do I enroll in health benefits?", "Health & Benefits Enrollment"),
        ("dental and vision", "Health & Benefits Enrollment"),
        ("401(k) match", "Health & Benefits Enrollment"),
        ("When does my laptop arrive?", "Onboarding & First Week"),
        ("What's the meal cap for travel?", "Expense Reimbursement"),
        ("Do I need receipts to get reimbursed?", "Expense Reimbursement"),
        ("What are core hours?", "Remote Work & Equipment"),
        ("When is payday?", "Payroll Schedule & Direct Deposit"),
        ("update direct deposit", "Payroll Schedule & Direct Deposit"),
    ],
)
def test_search_handbook_ranks_expected_section_first(query, expected_title):
    hits = tools.search_handbook(query)
    assert hits, query
    assert len(hits) <= 2
    assert hits[0]["title"] == expected_title
    assert hits[0]["score"] >= 1
    assert set(hits[0]) == {"section_id", "title", "content", "score"}


def test_search_handbook_section_ids():
    assert tools.search_handbook("pto carryover")[0]["section_id"] == "pto-holidays"


@pytest.mark.parametrize(
    "query",
    [
        "zzqx blorf",
        "",
        "What is our company policy on cryptocurrency stipends?",
        "Do we get a free pet llama?",
    ],
)
def test_search_handbook_returns_empty_for_unknown_topics(query):
    assert tools.search_handbook(query) == []


def test_get_pto_balance_returns_seeded_hours(db_path):
    r = tools.get_pto_balance("EMP-001", db_path=db_path)
    assert r == {
        "employee_id": "EMP-001",
        "full_name": "Maya Patel",
        "pto_balance_hours": 96.0,
        "pto_balance_days": 12.0,
        "pto_accrued_ytd": 110.0,
        "pto_used_ytd": 54.0,
    }
    assert tools.get_pto_balance("EMP-006", db_path=db_path)["pto_balance_hours"] == 24.0


def test_get_pto_balance_unknown_employee(db_path):
    with pytest.raises(tools.EmployeeNotFoundError):
        tools.get_pto_balance("EMP-999", db_path=db_path)


def test_open_ticket_sequential_ids(db_path):
    t1 = tools.open_ticket("First", "medical_leave", "EMP-001", db_path=db_path)
    t2 = tools.open_ticket("Second", "pay_dispute", "EMP-002", db_path=db_path)
    assert t1 == {"ticket_id": "TKT-0001", "category": "medical_leave", "status": "open",
                  "employee_id": "EMP-001"}
    assert t2["ticket_id"] == "TKT-0002"

    conn = sqlite3.connect(db_path)
    rows = conn.execute("SELECT ticket_id, employee_id, category, status FROM tickets"
                        " ORDER BY ticket_id").fetchall()
    conn.close()
    assert rows == [("TKT-0001", "EMP-001", "medical_leave", "open"),
                    ("TKT-0002", "EMP-002", "pay_dispute", "open")]


def test_open_ticket_unknown_category_falls_back(db_path):
    t = tools.open_ticket("Something odd", "made_up", "EMP-001", db_path=db_path)
    assert t["category"] == "general_escalation"
