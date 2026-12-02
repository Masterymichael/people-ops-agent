import csv
import io
import sqlite3

import pytest
from conftest import ScriptedClient, text, tool_call
from fastapi.testclient import TestClient

from people_ops import db, tools
from people_ops.app import create_app


@pytest.fixture
def client(db_path):
    fake_model = ScriptedClient(
        tool_call("search_handbook", query="health benefits enrollment"),
        text("Enroll in the HRIS within 30 days (Health & Benefits Enrollment)."),
    )
    with TestClient(create_app(db_path, fake_model)) as c:
        yield c


def test_patch_resolves_ticket(client, db_path):
    tools.open_ticket("Needs leave", "medical_leave", "EMP-001", db_path=db_path)
    r = client.patch("/api/tickets/TKT-0001", json={"status": "resolved",
                                                     "resolution_note": "Called employee"})
    assert r.status_code == 200
    t = r.json()
    assert t["status"] == "resolved"
    assert t["resolved_at"]
    assert t["resolution_note"] == "Called employee"
    assert t["employee_name"] == "Maya Patel"


def test_patch_without_note(client, db_path):
    tools.open_ticket("x", "pay_dispute", "EMP-002", db_path=db_path)
    r = client.patch("/api/tickets/TKT-0001", json={"status": "resolved"})
    assert r.status_code == 200
    assert r.json()["resolution_note"] is None


def test_patch_unknown_ticket_404(client):
    assert client.patch("/api/tickets/TKT-9999", json={"status": "resolved"}).status_code == 404


def test_tickets_status_filter(client, db_path):
    tools.open_ticket("a", "medical_leave", "EMP-001", db_path=db_path)
    tools.open_ticket("b", "pay_dispute", "EMP-002", db_path=db_path)
    client.patch("/api/tickets/TKT-0001", json={"status": "resolved"})

    all_ids = [t["ticket_id"] for t in client.get("/api/tickets").json()]
    assert all_ids == ["TKT-0002", "TKT-0001"]  # newest first
    open_ = client.get("/api/tickets", params={"status": "open"}).json()
    assert [t["ticket_id"] for t in open_] == ["TKT-0002"]
    assert open_[0]["employee_name"] == "Jordan Kim"
    resolved = client.get("/api/tickets", params={"status": "resolved"}).json()
    assert [t["ticket_id"] for t in resolved] == ["TKT-0001"]


def test_logs_export_csv(client):
    client.post("/api/chat", json={"employee_id": "EMP-001",
                                   "question": "I need FMLA leave for surgery."})
    client.post("/api/chat", json={"employee_id": "EMP-001",
                                   "question": "What is Jordan Kim's PTO balance?"})
    r = client.get("/api/logs/export")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert 'filename="people_ops_audit_log.csv"' in r.headers["content-disposition"]
    rows = list(csv.reader(io.StringIO(r.text)))
    assert rows[0] == ["id", "timestamp", "employee_id", "question", "outcome", "reason",
                       "tools_called", "ticket_id", "latency_ms",
                       "ticket_status", "resolved_at", "resolution_note"]
    assert [row[4] for row in rows[1:]] == ["escalated_pre_model", "blocked_cross_employee"]
    assert rows[1][7] == "TKT-0001"
    assert rows[1][9] == "open" and rows[1][11] == ""
    assert rows[2][7] == "" and rows[2][9:] == ["", "", ""]  # blocked: no ticket


def test_logs_export_includes_resolution_note(client):
    client.post("/api/chat", json={"employee_id": "EMP-001",
                                   "question": "I need FMLA leave for surgery."})
    client.patch("/api/tickets/TKT-0001",
                 json={"status": "resolved", "resolution_note": "Sent FMLA forms; leave approved"})
    row = list(csv.reader(io.StringIO(client.get("/api/logs/export").text)))[1]
    assert row[9] == "resolved"
    assert row[10]
    assert row[11] == "Sent FMLA forms; leave approved"


def test_logs_export_empty_has_header(client):
    rows = list(csv.reader(io.StringIO(client.get("/api/logs/export").text)))
    assert len(rows) == 1


def test_chat_returns_citation_excerpts(client):
    r = client.post("/api/chat", json={"employee_id": "EMP-001",
                                       "question": "How do I enroll in health benefits?"})
    assert r.status_code == 200
    body = r.json()
    assert body["outcome"] == "answered"
    assert body["citations"][0] == "Health & Benefits Enrollment"
    ex = body["citation_excerpts"]
    assert ex and ex[0]["title"] == "Health & Benefits Enrollment"
    assert "30-day window" in ex[0]["excerpt"]
    assert all(len(e["excerpt"]) <= 351 for e in ex)


def test_migration_adds_resolution_columns(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE tickets (ticket_id TEXT PRIMARY KEY, created_at TEXT NOT NULL,"
                 " employee_id TEXT NOT NULL, category TEXT NOT NULL, summary TEXT NOT NULL,"
                 " status TEXT NOT NULL DEFAULT 'open')")
    conn.execute("INSERT INTO tickets VALUES ('TKT-0001', 'x', 'EMP-001', 'pay_dispute', 's', 'open')")
    conn.commit()
    conn.close()

    db.init_db(path)
    t = db.resolve_ticket("TKT-0001", "done", db_path=path)
    assert t["status"] == "resolved" and t["resolution_note"] == "done"
