"""SQLite schema, connection helper, idempotent seed, and query logging."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from people_ops import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS employees (
    employee_id TEXT PRIMARY KEY,
    full_name TEXT NOT NULL,
    department TEXT NOT NULL,
    role TEXT NOT NULL,
    pto_balance_hours REAL NOT NULL,
    pto_accrued_ytd REAL NOT NULL,
    pto_used_ytd REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS tickets (
    ticket_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    employee_id TEXT NOT NULL,
    category TEXT NOT NULL,
    summary TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    resolved_at TEXT,
    resolution_note TEXT
);

CREATE TABLE IF NOT EXISTS query_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    employee_id TEXT NOT NULL,
    question TEXT NOT NULL,
    outcome TEXT NOT NULL,
    reason TEXT,
    tools_called TEXT NOT NULL,
    ticket_id TEXT,
    latency_ms INTEGER NOT NULL
);
"""

# 100% synthetic. (employee_id, full_name, department, role, balance, accrued_ytd, used_ytd)
SEED_EMPLOYEES: list[tuple[str, str, str, str, float, float, float]] = [
    ("EMP-001", "Maya Patel", "Engineering", "Senior Software Engineer", 96.0, 110.0, 54.0),
    ("EMP-002", "Jordan Kim", "Product", "Product Manager", 40.0, 110.0, 110.0),
    ("EMP-003", "Carlos Reyes", "Sales", "Account Executive", 72.0, 110.0, 78.0),
    ("EMP-004", "Hannah Brooks", "People Ops", "People Partner", 120.0, 110.0, 30.0),
    ("EMP-005", "Devon Okafor", "Engineering", "Engineering Manager", 144.0, 110.0, 6.0),
    ("EMP-006", "Priya Nair", "Data Science", "ML Engineer", 24.0, 60.0, 36.0),
    ("EMP-007", "Samira Haddad", "Finance", "Financial Analyst", 88.0, 110.0, 62.0),
    ("EMP-008", "Lucas Meyer", "Customer Success", "CS Lead", 56.0, 110.0, 94.0),
    ("EMP-009", "Elena Alvarez", "Marketing", "Content Strategist", 104.0, 110.0, 46.0),
    ("EMP-010", "Noah Chen", "Engineering", "Site Reliability Engineer", 32.0, 50.0, 18.0),
]

TICKET_CATEGORIES = (
    "medical_leave",
    "harassment_discrimination",
    "pay_dispute",
    "legal_termination",
    "policy_ungrounded",
    "general_escalation",
)

OUTCOMES = (
    "answered",
    "escalated_pre_model",
    "escalated_no_match",
    "escalated_model",
    "blocked_cross_employee",
)


def resolve_path(db_path: Path | str | None) -> Path:
    return Path(db_path) if db_path is not None else Path(config.DB_PATH)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def connect(db_path: Path | str | None = None) -> Iterator[sqlite3.Connection]:
    """Yield an autocommit connection (closed on exit); creates + seeds the DB on first use."""
    path = resolve_path(db_path)
    first_use = not path.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, isolation_level=None, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        if first_use:
            _init(conn)
        yield conn
    finally:
        conn.close()


# Columns added after v0.1; ALTERed into older databases on startup.
_TICKET_MIGRATIONS = {"resolved_at": "TEXT", "resolution_note": "TEXT"}

LOG_COLUMNS = (
    "id", "timestamp", "employee_id", "question", "outcome",
    "reason", "tools_called", "ticket_id", "latency_ms",
)
# Appended to the audit export so each escalation shows how it was closed out.
TICKET_EXPORT_COLUMNS = ("ticket_status", "resolved_at", "resolution_note")
EXPORT_COLUMNS = LOG_COLUMNS + TICKET_EXPORT_COLUMNS


def _init(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    existing = {r["name"] for r in conn.execute("PRAGMA table_info(tickets)")}
    for column, ctype in _TICKET_MIGRATIONS.items():
        if column not in existing:
            conn.execute(f"ALTER TABLE tickets ADD COLUMN {column} {ctype}")
    conn.executemany(
        "INSERT OR IGNORE INTO employees VALUES (?, ?, ?, ?, ?, ?, ?)", SEED_EMPLOYEES
    )


def init_db(db_path: Path | str | None = None) -> Path:
    """Create tables and seed employees. Safe to call repeatedly."""
    path = resolve_path(db_path)
    with connect(path) as conn:
        _init(conn)
    return path


def list_employees(db_path: Path | str | None = None) -> list[dict]:
    with connect(db_path) as conn:
        rows = conn.execute(
            "SELECT employee_id, full_name, department, role FROM employees ORDER BY employee_id"
        ).fetchall()
    return [dict(r) for r in rows]


def employee_exists(employee_id: str, db_path: Path | str | None = None) -> bool:
    with connect(db_path) as conn:
        row = conn.execute(
            "SELECT 1 FROM employees WHERE employee_id = ?", (employee_id,)
        ).fetchone()
    return row is not None


def log_query(
    *,
    employee_id: str,
    question: str,
    outcome: str,
    reason: str | None,
    tools_called: list[str],
    ticket_id: str | None,
    latency_ms: int,
    db_path: Path | str | None = None,
) -> None:
    if outcome not in OUTCOMES:
        raise ValueError(f"unknown outcome: {outcome}")
    with connect(db_path) as conn:
        conn.execute(
            "INSERT INTO query_logs (timestamp, employee_id, question, outcome, reason,"
            " tools_called, ticket_id, latency_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                utc_now(),
                employee_id,
                question,
                outcome,
                reason,
                json.dumps(tools_called),
                ticket_id,
                latency_ms,
            ),
        )


_TICKET_SELECT = (
    "SELECT t.*, e.full_name AS employee_name FROM tickets t"
    " LEFT JOIN employees e ON e.employee_id = t.employee_id"
)


def list_tickets(status: str | None = None, db_path: Path | str | None = None) -> list[dict]:
    """All tickets newest first, with the employee's name; optionally filtered by status."""
    sql, params = _TICKET_SELECT, ()
    if status:
        sql, params = sql + " WHERE t.status = ?", (status,)
    with connect(db_path) as conn:
        rows = conn.execute(sql + " ORDER BY t.ticket_id DESC", params).fetchall()
    return [dict(r) for r in rows]


def list_open_tickets(db_path: Path | str | None = None) -> list[dict]:
    return list_tickets("open", db_path)


def get_ticket(ticket_id: str, db_path: Path | str | None = None) -> dict | None:
    with connect(db_path) as conn:
        row = conn.execute(_TICKET_SELECT + " WHERE t.ticket_id = ?", (ticket_id,)).fetchone()
    return dict(row) if row else None


def resolve_ticket(
    ticket_id: str, resolution_note: str | None = None, db_path: Path | str | None = None
) -> dict | None:
    """Mark a ticket resolved. Returns the updated ticket, or None if the ID is unknown."""
    with connect(db_path) as conn:
        cur = conn.execute(
            "UPDATE tickets SET status = 'resolved', resolved_at = ?, resolution_note = ?"
            " WHERE ticket_id = ?",
            (utc_now(), resolution_note, ticket_id),
        )
    if cur.rowcount == 0:
        return None
    return get_ticket(ticket_id, db_path)


def iter_logs(db_path: Path | str | None = None) -> list[tuple]:
    """Audit rows: every logged query plus the status/resolution of its ticket, if any."""
    cols = ", ".join(f"q.{c}" for c in LOG_COLUMNS)
    with connect(db_path) as conn:
        return [tuple(r) for r in conn.execute(
            f"SELECT {cols}, t.status, t.resolved_at, t.resolution_note FROM query_logs q"
            " LEFT JOIN tickets t ON t.ticket_id = q.ticket_id ORDER BY q.id"
        )]


def reset_activity(db_path: Path | str | None = None) -> None:
    """Clear query logs and tickets; keep seeded employees."""
    with connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM query_logs")
        conn.execute("DELETE FROM tickets")
        conn.execute("DELETE FROM sqlite_sequence WHERE name = 'query_logs'")
        conn.execute("COMMIT")
