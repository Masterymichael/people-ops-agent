"""Deflection rate and latency stats from query_logs."""

from __future__ import annotations

from pathlib import Path

from people_ops import db


def get_metrics(db_path: Path | None = None) -> dict:
    with db.connect(db_path) as conn:
        total, avg_latency = conn.execute(
            "SELECT COUNT(*), AVG(latency_ms) FROM query_logs"
        ).fetchone()
        rows = conn.execute(
            "SELECT outcome, COUNT(*) AS n FROM query_logs GROUP BY outcome"
        ).fetchall()
        tickets = conn.execute(
            "SELECT * FROM tickets ORDER BY ticket_id DESC LIMIT 10"
        ).fetchall()
        open_tickets = conn.execute(
            "SELECT COUNT(*) FROM tickets WHERE status = 'open'"
        ).fetchone()[0]
        # Ungrounded escalations = questions the handbook should answer but doesn't.
        # Repeats of the same question count once (normalized case/trailing punctuation).
        gaps_total, gaps_open = conn.execute(
            "SELECT COUNT(DISTINCT q), COUNT(DISTINCT CASE WHEN status = 'open' THEN q END)"
            " FROM (SELECT LOWER(TRIM(summary, ' ?.!')) AS q, status FROM tickets"
            "       WHERE category = 'policy_ungrounded')"
        ).fetchone()

    by_outcome = {o: 0 for o in db.OUTCOMES}
    for r in rows:
        by_outcome[r["outcome"]] = r["n"]
    answered = by_outcome["answered"]
    return {
        "total_queries": total,
        "answered_without_human": answered,
        "deflection_rate_pct": round(100 * answered / total, 1) if total else 0.0,
        "headline": f"{answered} of {total} answered without a human",
        "avg_latency_ms": int(round(avg_latency)) if avg_latency is not None else 0,
        "by_outcome": by_outcome,
        "recent_tickets": [dict(t) for t in tickets],
        "open_tickets": open_tickets,
        "handbook_gaps": gaps_total,
        "handbook_gaps_open": gaps_open,
    }
