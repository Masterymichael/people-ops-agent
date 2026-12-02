"""Terminal chat and metrics report.

    python -m people_ops.cli --employee EMP-001
    python -m people_ops.cli --metrics
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from people_ops import agent, db, metrics


def print_metrics(db_path: Path | None) -> None:
    m = metrics.get_metrics(db_path)
    print(f"\n{m['headline']}  ({m['deflection_rate_pct']}% deflection)")
    print(f"Average latency: {m['avg_latency_ms']} ms")
    print(f"Handbook gaps:   {m['handbook_gaps']} ungrounded questions ({m['handbook_gaps_open']} open)\n")
    print(f"{'outcome':<26}{'count':>6}")
    print("-" * 32)
    for outcome, n in m["by_outcome"].items():
        print(f"{outcome:<26}{n:>6}")
    print(f"{'total':<26}{m['total_queries']:>6}\n")


def chat_loop(employee_id: str, db_path: Path | None) -> None:
    emp = next((e for e in db.list_employees(db_path) if e["employee_id"] == employee_id), None)
    if emp is None:
        sys.exit(f"Unknown employee {employee_id}. Try EMP-001 .. EMP-010.")
    print(f"Northstar Labs People Ops helpdesk — signed in as {emp['full_name']} ({employee_id})")
    print("Type a question, or 'quit' to exit.\n")
    while True:
        try:
            question = input("you> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not question:
            continue
        if question.lower() in {"quit", "exit", ":q"}:
            break
        try:
            r = agent.ask_agent(question, employee_id, db_path)
        except agent.ModelUnavailableError as exc:
            print(f"[error] {exc}\n")
            continue
        print(f"bot> {r.answer}")
        extras = [r.outcome, ",".join(r.tools_called) or "-", f"{r.latency_ms}ms"]
        if r.ticket_id:
            extras.append(r.ticket_id)
        if r.citations:
            extras.append("cites: " + "; ".join(r.citations))
        print(f"     [{' | '.join(extras)}]\n")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Northstar Labs People Ops helpdesk")
    parser.add_argument("--employee", default="EMP-001", help="caller employee ID")
    parser.add_argument("--metrics", action="store_true", help="print the deflection report")
    parser.add_argument("--db", type=Path, default=None, help="override SQLite path")
    args = parser.parse_args(argv)
    db.init_db(args.db)
    if args.metrics:
        print_metrics(args.db)
    else:
        chat_loop(args.employee.upper(), args.db)


if __name__ == "__main__":
    main()
