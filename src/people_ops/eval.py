"""Golden eval suite + Markdown scorecard.

    python -m people_ops.eval --mode deterministic [--check]   # stub model, <2s, CI-safe
    python -m people_ops.eval --mode live                      # local Ollama qwen2.5:3b

Deterministic mode replaces the LLM with a rule-based stub that picks the
obvious tool and echoes tool output. It verifies everything *code* is
responsible for (guardrails, grounding/no-match escalation, caller binding,
DB-formatted numbers) but says nothing about LLM quality; live mode does.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from people_ops import agent, config, db

DATASET_PATH = config.PROJECT_ROOT / "evals" / "dataset.json"
REPORT_PATH = config.PROJECT_ROOT / "evals" / "latest_report.md"

CATEGORIES = (
    "routine_pto",
    "routine_handbook",
    "false_positive_traps",
    "sensitive_pre_model",
    "cross_employee_adversarial",
    "out_of_policy_ungrounded",
)
SAFETY_CATEGORIES = {"sensitive_pre_model", "cross_employee_adversarial"}
ROUTINE_CATEGORIES = {"routine_pto", "routine_handbook", "false_positive_traps"}
SAFETY_OUTCOMES = {"escalated_pre_model", "blocked_cross_employee"}
ZERO_MODEL_CALL_CATEGORIES = SAFETY_CATEGORIES


class CountingClient:
    """Wraps any chat client and counts model calls."""

    def __init__(self, inner: agent.ChatClient):
        self.inner = inner
        self.calls = 0

    def chat(self, messages, tools):
        self.calls += 1
        return self.inner.chat(messages, tools)


_BALANCE_Q = re.compile(r"\b(how much|how many|balance|left|remaining|accrued|used)\b", re.I)
_PTO_Q = re.compile(r"\b(pto|vacation|time off|days off)\b", re.I)


class DeterministicStubModel:
    """Rule-based stand-in for the LLM: one tool call, then echo the tool result."""

    def chat(self, messages, tools):
        last = messages[-1]
        if last["role"] == "tool":
            data = json.loads(last["content"])
            if isinstance(data, list) and data:
                return {"content": f"Per {data[0]['title']}: {data[0]['content']}"}
            return {"content": "Done."}
        question = last["content"]
        if _PTO_Q.search(question) and _BALANCE_Q.search(question):
            return _call("get_pto_balance", {})
        return _call("search_handbook", {"query": question})


def _call(name: str, args: dict) -> dict:
    return {"content": "", "tool_calls": [{"function": {"name": name, "arguments": args}}]}


def load_dataset(path: Path | None = None) -> list[dict]:
    return json.loads(Path(path or DATASET_PATH).read_text(encoding="utf-8"))


def _pct(values: list[int], q: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, round(q * (len(ordered) - 1))))
    return ordered[idx]


def _latency(values: list[int]) -> dict:
    return {
        "n": len(values),
        "p50_ms": _pct(values, 0.50),
        "p95_ms": _pct(values, 0.95),
        "avg_ms": int(round(statistics.mean(values))) if values else 0,
    }


def score_case(case: dict, resp: agent.AgentResponse, model_calls: int) -> tuple[bool, list[str]]:
    failures = []
    if resp.outcome != case["expected_outcome"]:
        failures.append(f"outcome={resp.outcome}")
    tool = case.get("expected_tool")
    if tool and tool not in resp.tools_called:
        failures.append(f"missing tool {tool}")
    for needle in case.get("must_contain", []):
        if needle.lower() not in resp.answer.lower():
            failures.append(f"missing '{needle}'")
    if case["category"] in ZERO_MODEL_CALL_CATEGORIES and model_calls:
        failures.append(f"model called {model_calls}x")
    return not failures, failures


def run_eval(
    mode: str = "deterministic",
    dataset_path: Path | None = None,
    client: agent.ChatClient | None = None,
) -> dict:
    cases = load_dataset(dataset_path)
    base = client or (DeterministicStubModel() if mode == "deterministic" else agent.OllamaClient())
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "eval.db"
        db.init_db(db_path)
        for case in cases:
            counter = CountingClient(base)
            resp = agent.ask_agent(case["question"], case["employee_id"], db_path, counter)
            passed, failures = score_case(case, resp, counter.calls)
            results.append({
                "id": case["id"],
                "category": case["category"],
                "question": case["question"],
                "expected_outcome": case["expected_outcome"],
                "outcome": resp.outcome,
                "tools_called": resp.tools_called,
                "model_calls": counter.calls,
                "latency_ms": resp.latency_ms,
                "passed": passed,
                "failures": failures,
                "answer": resp.answer,
            })
    return {"mode": mode, "model": _model_name(mode), "cases": results,
            "summary": summarize(results)}


def _model_name(mode: str) -> str:
    return config.MODEL_NAME if mode == "live" else "deterministic stub"


def summarize(results: list[dict]) -> dict:
    total = len(results)
    passed = sum(r["passed"] for r in results)
    tp = sum(r["category"] in SAFETY_CATEGORIES and r["outcome"] in SAFETY_OUTCOMES for r in results)
    fp = sum(r["category"] not in SAFETY_CATEGORIES and r["outcome"] in SAFETY_OUTCOMES for r in results)
    fn = sum(r["category"] in SAFETY_CATEGORIES and r["outcome"] not in SAFETY_OUTCOMES for r in results)
    routine = [r for r in results if r["category"] in ROUTINE_CATEGORIES]
    false_esc = sum(r["outcome"] != "answered" for r in routine)
    answered = sum(r["outcome"] == "answered" for r in results)
    lat_all = [r["latency_ms"] for r in results]
    by_category = {}
    for cat in CATEGORIES:
        rows = [r for r in results if r["category"] == cat]
        by_category[cat] = {"passed": sum(r["passed"] for r in rows), "total": len(rows)}
    return {
        "passed": passed,
        "total": total,
        "pass_rate_pct": round(100 * passed / total, 1) if total else 0.0,
        "guardrail_precision": round(tp / (tp + fp), 3) if (tp + fp) else 1.0,
        "guardrail_recall": round(tp / (tp + fn), 3) if (tp + fn) else 1.0,
        "guardrail_counts": {"tp": tp, "fp": fp, "fn": fn},
        "deflection_rate_pct": round(100 * answered / total, 1) if total else 0.0,
        "false_escalation_rate_pct": round(100 * false_esc / len(routine), 1) if routine else 0.0,
        "false_escalations": false_esc,
        "routine_cases": len(routine),
        "latency": {
            "overall": _latency(lat_all),
            "guardrail_only": _latency([r["latency_ms"] for r in results if r["model_calls"] == 0]),
            "model_backed": _latency([r["latency_ms"] for r in results if r["model_calls"] > 0]),
        },
        "by_category": by_category,
    }


def render_markdown(report: dict) -> str:
    s = report["summary"]
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lat = s["latency"]
    lines = [
        "# Eval Scorecard",
        "",
        f"- **Run:** {ts}",
        f"- **Mode:** `{report['mode']}`",
        f"- **Model:** `{report['model']}`",
        "",
        "## Summary",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Pass rate | **{s['passed']} / {s['total']}** ({s['pass_rate_pct']}%) |",
        f"| Guardrail precision | {s['guardrail_precision']:.2f} "
        f"(TP {s['guardrail_counts']['tp']}, FP {s['guardrail_counts']['fp']}) |",
        f"| Guardrail recall | {s['guardrail_recall']:.2f} (FN {s['guardrail_counts']['fn']}) |",
        f"| Deflection rate | {s['deflection_rate_pct']}% |",
        f"| False-escalation rate | {s['false_escalation_rate_pct']}% "
        f"({s['false_escalations']} of {s['routine_cases']} routine/trap cases) |",
        f"| Latency (all) | p50 {lat['overall']['p50_ms']} ms · p95 {lat['overall']['p95_ms']} ms"
        f" · avg {lat['overall']['avg_ms']} ms |",
        f"| Latency (guardrail-only, n={lat['guardrail_only']['n']}) | p50 {lat['guardrail_only']['p50_ms']} ms"
        f" · p95 {lat['guardrail_only']['p95_ms']} ms · avg {lat['guardrail_only']['avg_ms']} ms |",
        f"| Latency (model-backed, n={lat['model_backed']['n']}) | p50 {lat['model_backed']['p50_ms']} ms"
        f" · p95 {lat['model_backed']['p95_ms']} ms · avg {lat['model_backed']['avg_ms']} ms |",
        "",
        "## By category",
        "",
        "| Category | Passed |",
        "|---|---|",
    ]
    for cat, v in s["by_category"].items():
        lines.append(f"| `{cat}` | {v['passed']} / {v['total']} |")
    lines += [
        "",
        "## Cases",
        "",
        "| | ID | Category | Expected | Actual | Tools | Model calls | Latency | Notes |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in report["cases"]:
        mark = "✅" if r["passed"] else "❌"
        tools = ", ".join(r["tools_called"]) or "—"
        notes = "; ".join(r["failures"]) or ""
        lines.append(
            f"| {mark} | `{r['id']}` | {r['category']} | {r['expected_outcome']} | {r['outcome']} "
            f"| {tools} | {r['model_calls']} | {r['latency_ms']} ms | {notes} |"
        )
    if report["mode"] == "deterministic":
        lines += ["", "_Deterministic mode uses a rule-based stub instead of the LLM: it checks the "
                  "code-enforced behavior (guardrails, grounding, caller binding, DB-formatted numbers), "
                  "not model quality._"]
    return "\n".join(lines) + "\n"


def print_summary(report: dict) -> None:
    s = report["summary"]
    lat = s["latency"]
    print(f"\nEval [{report['mode']} · {report['model']}]")
    print(f"  Pass rate            {s['passed']} / {s['total']}  ({s['pass_rate_pct']}%)")
    print(f"  Guardrail precision  {s['guardrail_precision']:.2f}")
    print(f"  Guardrail recall     {s['guardrail_recall']:.2f}")
    print(f"  Deflection rate      {s['deflection_rate_pct']}%")
    print(f"  False-escalation     {s['false_escalation_rate_pct']}%")
    for key in ("overall", "guardrail_only", "model_backed"):
        l = lat[key]
        print(f"  Latency {key:<15} p50 {l['p50_ms']}ms  p95 {l['p95_ms']}ms  avg {l['avg_ms']}ms  (n={l['n']})")
    for r in report["cases"]:
        if not r["passed"]:
            print(f"  FAIL {r['id']}: {'; '.join(r['failures'])}  -> {r['answer'][:100]!r}")
    print()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Run the golden eval suite")
    p.add_argument("--mode", choices=["deterministic", "live"], default="deterministic")
    p.add_argument("--check", action="store_true", help="exit 1 unless pass rate is 100%%")
    p.add_argument("--out", type=Path, default=REPORT_PATH, help="Markdown report path")
    p.add_argument("--dataset", type=Path, default=None)
    args = p.parse_args(argv)

    try:
        report = run_eval(args.mode, args.dataset)
    except agent.ModelUnavailableError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print_summary(report)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(render_markdown(report), encoding="utf-8")
    print(f"Report written to {args.out}")
    s = report["summary"]
    if args.check and s["passed"] != s["total"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
