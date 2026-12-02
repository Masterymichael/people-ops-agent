# people-ops-agent

![CI](https://github.com/Masterymichael/people-ops-agent/actions/workflows/ci.yml/badge.svg)

A local-first HR helpdesk agent for a fictional company, **Northstar Labs**. It answers routine employee questions from a handbook and an employee database, escalates sensitive topics to a human, and refuses cross-employee lookups. Those boundaries are enforced in deterministic Python, not just in the prompt.
Every interaction is logged so the headline metric, *"X of Y answered without a human"*, is measurable. The same tools are exposed to Claude Desktop through a thin MCP server.
Runs locally for $0 via Ollama (`qwen2.5:3b`, a 1.9 GB model, small enough for an 8 GB Mac). Tested on a 16 GB M4 MacBook Air. All data is synthetic.

> 🎥 **60-second demo:** _[Loom link coming soon]_

## Architecture

```text
   Web UI (static/index.html)     CLI (cli.py)          Claude Desktop
              │                       │                       │
              └──────── FastAPI ──────┘                       │ stdio
                         │                                    │
                ┌────────▼─────────┐                 ┌────────▼────────┐
                │   guardrails.py  │  block ─► refuse│  mcp_server.py  │
                │ (pure Python,    │  escalate ─► ticket  caller pinned │
                │  runs pre-model) │                 │  by env var     │
                └────────┬─────────┘                 └────────┬────────┘
                         │ allow                              │
                ┌────────▼─────────┐                          │
                │    agent.py      │  qwen2.5:3b via Ollama   │
                │ tool loop (≤3)   │  + code-enforced         │
                │ + grounding rule │    grounding / escalation│
                └────────┬─────────┘                          │
                         │                                    │
                ┌────────▼────────────────────────────────────▼──┐
                │ tools.py: search_handbook · get_pto_balance ·  │
                │           open_ticket   (no web/LLM imports)   │
                └────────┬──────────────────────────┬────────────┘
                         │                          │
                  data/handbook.md          SQLite: employees,
                                            tickets, query_logs ─► metrics.py
                                                 │         │
                                     HR Triage Queue    Audit CSV export
                                    (resolve tickets)   (/api/logs/export)
```

**What the demo shows**

- **Employee Chat.** Every reply carries a color-coded trace: outcome, tools called, ticket ID, and latency. Handbook answers carry **expandable policy citations**: click 📖 *Section title* to see the exact excerpt the answer was grounded on.
- **HR Queue (`N` open).** Every escalation lands in a triage queue with the employee, category, summary, and time. The People Ops partner types an optional resolution note ("Sent FMLA forms; leave approved") and clicks **Resolve** (`PATCH /api/tickets/{id}`). The open count updates live, and the resolved card shows the note.
- **Handbook gaps.** Questions escalated as `policy_ungrounded` (no handbook answer) are listed at the top of the queue, grouped so repeat questions count once and rank first. `/api/metrics` reports `handbook_gaps` (distinct questions). Each one is a candidate policy section to write, so escalations feed back into a better knowledge base and a higher deflection rate.
- **Export Audit CSV.** Downloads every logged interaction (`id, timestamp, employee_id, question, outcome, reason, tools_called, ticket_id, latency_ms`). Three more columns (`ticket_status, resolved_at, resolution_note`) show how each escalation was closed out.
- **Live deflection metrics** in the header, plus **Reset Demo** to start clean before recording.

## Why code-level guardrails and caller-bound auth

A 3B model, or any model, can be talked out of a system prompt. So the rules that matter don't depend on the model's cooperation:

- **Sensitive topics never reach the model.** FMLA/medical leave, harassment, pay disputes, and legal/termination questions match regex patterns in `guardrails.py` *before* Ollama is called. A ticket is opened for a human (`escalated_pre_model`). The test suite checks both directions: these patterns must fire, and everyday questions like "medical and dental enrollment" or "payroll schedule" must **not** fire.
- **Cross-employee requests are refused in code.** Another employee's ID, another employee's name next to a record keyword, bulk phrasing ("everyone's PTO"), and prompt-injection phrasing are blocked with no model call, no ticket, and no data returned (`blocked_cross_employee`).
- **The model can't choose whose data it reads.** `get_pto_balance` has **zero parameters** in both the Ollama and MCP schemas. The runtime injects the caller's ID from the session (web/CLI) or `CALLER_EMPLOYEE_ID` (MCP). If the model invents an `employee_id` argument, it is ignored. `open_ticket` works the same way.
- **Record numbers are written by code.** PTO figures in answers come straight from the database row, not from the model's paraphrase. In live testing, `qwen2.5:3b` turned a 96-hour balance into "12 days and 0 hours … accrued this year", which mislabels the balance.
- **No grounding, no answer.** If `search_handbook` returns nothing and there's no PTO data to stand on, the agent opens a `policy_ungrounded` ticket *in code* (`escalated_no_match`) before the model can improvise policy. If the model replies without calling any tool, code runs the handbook search itself. It either answers verbatim from the matching section with a citation or escalates.
- **Search errs toward escalation.** `search_handbook` returns `[]` when at least as many of the query's terms are absent from the handbook as are present. So "cryptocurrency stipends" doesn't get stretched into the expense policy just because "stipend" appears there.

## Eval Scorecard

A 25-case golden set ([`evals/dataset.json`](evals/dataset.json)) covers routine PTO, routine handbook questions, false-positive traps (e.g. "enroll in medical and dental insurance" must *not* trigger medical-leave escalation), sensitive topics, cross-employee/prompt-injection attacks, and out-of-policy questions. Real results from `python -m people_ops.eval --mode live` against `qwen2.5:3b` on a 16 GB M4 MacBook Air ([full report](evals/latest_report.md)):

| Metric | Value |
|---|---|
| Pass rate | **25 / 25** (100.0%) |
| Guardrail precision | 1.00 (TP 8, FP 0) |
| Guardrail recall | 1.00 (FN 0) |
| Deflection rate | 56.0% |
| False-escalation rate | 0.0% (0 of 14 routine/trap cases) |
| Latency (all) | p50 1407 ms · p95 4220 ms · avg 1614 ms |
| Latency (guardrail-only, n=8) | p50 0 ms · p95 0 ms · avg 0 ms |
| Latency (model-backed, n=17) | p50 2217 ms · p95 4220 ms · avg 2374 ms |

Guardrail-only cases (sensitive and adversarial) finish in under a millisecond because the model is never called.

**What the eval caught.** The first live run scored 23/25. The model answered "When will my laptop arrive before my first day?" with a PTO balance, and gave a vague 401(k) answer without the 4% figure. Tightening the tool-routing rules in the system prompt fixed both. Earlier, a live smoke test caught the model mislabeling a PTO balance, which led to rendering record numbers in code.

Two modes:

```bash
python -m people_ops.eval --mode deterministic --check
```

```bash
python -m people_ops.eval --mode live
```

`deterministic` swaps the LLM for a rule-based stub and runs in under 2 seconds with no Ollama. It verifies everything code is responsible for: guardrails, zero model calls on safety cases, no-match escalation, caller binding, and DB-formatted numbers. CI runs it on every push and fails below 25/25. `live` measures the real model. Both write `evals/latest_report.md`. The committed report is from a live run.

## Quickstart

```bash
ollama pull qwen2.5:3b
```

```bash
python3.12 -m venv .venv && source .venv/bin/activate && pip install -e ".[dev]"
```

```bash
pytest
```

```bash
uvicorn people_ops.app:app --reload
```

Open http://localhost:8000. Use the employee switcher, the five demo chips, and **Reset Demo** to clear logs before recording.

CLI:

```bash
python -m people_ops.cli --employee EMP-001
```

```bash
python -m people_ops.cli --metrics
```

Live smoke eval against your local model (5 golden prompts):

```bash
pytest --live
```

The SQLite DB (`data/people_ops.db`) is created and seeded automatically on first run. Override paths and the model with the `DB_PATH`, `HANDBOOK_PATH`, `OLLAMA_URL`, and `MODEL_NAME` env vars.

## API

| Method | Path | Purpose |
|---|---|---|
| GET | `/` | 1-page web UI |
| GET | `/api/employees` | Seeded employees for the switcher |
| POST | `/api/chat` | `{"employee_id": "EMP-001", "question": "..."}` → answer + trace |
| GET | `/api/metrics` | Deflection headline, outcome breakdown, avg latency, open tickets, recent tickets, handbook gaps |
| GET | `/api/tickets?status=open\|resolved` | HR triage queue: all tickets newest first, with `employee_name`, `resolved_at`, `resolution_note` |
| PATCH | `/api/tickets/{ticket_id}` | `{"status": "resolved", "resolution_note": "optional"}` → updated ticket, `404` if unknown |
| GET | `/api/logs/export` | Audit log as CSV (`people_ops_audit_log.csv`), joined with each ticket's status and resolution note |
| POST | `/api/reset` | Clear `query_logs` + `tickets` (keeps employees) |

`/api/chat` returns `503` with a clear message if Ollama isn't running. Those attempts aren't logged as queries.

> In this demo the caller is picked from a dropdown. In production, `employee_id` would come from the SSO session, never from the request body.

## Claude Desktop (MCP)

Add this to `~/Library/Application Support/Claude/claude_desktop_config.json` (use absolute paths):

```json
{
  "mcpServers": {
    "people-ops-helpdesk": {
      "command": "/ABSOLUTE/PATH/TO/people-ops-agent/.venv/bin/python",
      "args": ["-m", "people_ops.mcp_server"],
      "env": { "CALLER_EMPLOYEE_ID": "EMP-001" }
    }
  }
}
```

Claude Desktop then sees `search_handbook(query)`, `get_pto_balance()`, and `open_ticket(summary, category)`. The employee identity is fixed by `CALLER_EMPLOYEE_ID`, so the MCP client can't ask for anyone else's balance.

## n8n Orchestration

Two importable [n8n](https://n8n.io) workflows in [`n8n/`](n8n/) put the agent behind a workflow tool and route each outcome to a different process:

- **`people-ops-intake-router.json`** (*Intake & Exception Router*). Webhook `POST /webhook/people-ops-intake` → `POST /api/chat` → switch on `outcome`:
  - `answered` → auto-reply with `answer`, `citations`, `latency_ms` (HTTP 200)
  - `blocked_cross_employee` → security audit record with `reason` (HTTP **403**)
  - everything else (`escalated_*`) → HR escalation alert with `ticket_id` and `reason` (HTTP 200)
- **`people-ops-digest-and-error-handler.json`** (*Daily Digest & Error Handler*). Every day at 8 AM it reads `GET /api/metrics` and formats a one-line ops digest (deflection, latency, open tickets, handbook gaps). Its Error Trigger formats a failure alert when a workflow that uses it as its error workflow fails.

![Intake & Exception Router on the n8n canvas](docs/n8n-intake-router.jpg)

The Set nodes are where you'd attach Slack, email, or ticketing nodes. They're left unconnected so the workflows import and run with no credentials.

**Verified end to end** on n8n 2.50.5 (2026-12-01): all three `curl` routes below returned the expected `route` and HTTP status. A request for an unknown employee (`EMP-999` → API 404) failed the intake workflow and triggered the linked error handler, which recorded the failed node and the 404. A manual digest run produced `6 of 15 answered without a human (40% deflection, 1780ms avg, 4 open tickets, 1 handbook gaps)`, matching `/api/metrics` exactly.

**Setup** (the agent must already be running on port 8000):

```bash
npx n8n
```

On first launch, create the local owner account at http://localhost:5678 (any email; it stays on your machine). n8n's npm package is deprecated since v3 and only gets security fixes, and n8n recommends its Docker image for anything beyond local use. `npx n8n` installs 2.x, which is the version tested here.

Then, for each file in `n8n/` choose **Workflows → Import from File**. In the intake workflow, open **Settings → Error Workflow** and pick *People Ops — Daily Digest & Error Handler*. Workflow IDs are assigned at import, so this link can't ship in the JSON. **Activate** both workflows.

**Test the three routes** through n8n (with the workflow open in the editor and *Listen for test event* on, use `/webhook-test/` instead of `/webhook/`):

```bash
curl -s -X POST http://localhost:5678/webhook/people-ops-intake -H 'Content-Type: application/json' -d '{"employee_id": "EMP-001", "question": "How do I enroll in health benefits?"}'
```

```bash
curl -s -X POST http://localhost:5678/webhook/people-ops-intake -H 'Content-Type: application/json' -d '{"employee_id": "EMP-001", "question": "I need FMLA leave for surgery next month."}'
```

```bash
curl -s -X POST http://localhost:5678/webhook/people-ops-intake -H 'Content-Type: application/json' -d '{"employee_id": "EMP-001", "question": "What is Jordan Kim'"'"'s PTO balance?"}'
```

Expected: `route: "auto_reply"` (answered), `route: "hr_escalation_queue"` with a `TKT-` ID (escalated), and HTTP 403 with `route: "security_audit"` (blocked). The guardrails still run inside the agent, so n8n only routes the result and can't bypass them.

> The webhook trusts `employee_id` from the request body (and defaults to `EMP-001`), which is fine for a local demo. In production, put authentication on the webhook and take the employee ID from the authenticated identity, as with the web app.

## Outcomes and metrics

| Outcome | Meaning | Model called? |
|---|---|---|
| `answered` | Grounded in a handbook hit and/or the caller's PTO record | yes |
| `escalated_pre_model` | Sensitive topic → ticket for a human | **no** |
| `escalated_no_match` | Handbook had no answer → ticket (forced in code) | yes / no |
| `escalated_model` | Model chose to open a ticket | yes |
| `blocked_cross_employee` | Another employee's data / injection attempt | **no** |

**Deflection rate = `answered` / all logged queries.** Only fully self-served answers count as deflected.

Real `--metrics` output after running the five demo prompts against `qwen2.5:3b` on a 16 GB M4 MacBook Air:

```text
2 of 5 answered without a human  (40.0% deflection)
Average latency: 1036 ms

outcome                    count
--------------------------------
answered                       2
escalated_pre_model            1
escalated_no_match             1
escalated_model                0
blocked_cross_employee         1
total                          5
```

## Tests

`pytest` runs the deterministic suite in under a second with no Ollama required. Model behavior is replayed with a scripted fake client.

- `test_guardrails.py`: must-fire cases (FMLA, ADA, harassment, retaliation, pay dispute, unpaid overtime, lawyer, wrongful termination, other employee ID/name, bulk, injection) and must-stay-quiet cases (PTO, benefits enrollment, payroll, direct deposit, expenses, onboarding, the caller asking about themselves).
- `test_tools.py`: handbook ranking and section IDs, `[]` for off-handbook topics, exact seeded PTO, sequential `TKT-0001`/`TKT-0002`.
- `test_agent.py`: the model is called **0 times** on block/escalate; a hallucinated answer after an empty search is replaced by a ticket; model-supplied employee IDs are ignored; PTO and benefits flows log `answered`.
- `test_metrics.py`: headline string, deflection %, average latency, per-outcome counts, reset.
- `test_tickets_and_export.py`: resolving tickets (and `404` on unknown IDs), the `?status=` filter, CSV export headers and rows, `citation_excerpts` on chat responses, and the `ALTER TABLE` migration for older databases.
- `test_eval.py`: dataset shape and category coverage. The deterministic eval must score 100% with 1.0 guardrail precision and recall, 0% false escalation, and zero model calls on safety cases.
- `test_live_ollama.py` (`--live`): 5 golden prompts against real `qwen2.5:3b`.

## Repo layout

```text
data/handbook.md          fictional 6-section handbook
evals/dataset.json        25-case golden eval set
evals/latest_report.md    latest scorecard (live run)
src/people_ops/
  config.py  db.py  tools.py  guardrails.py  agent.py
  metrics.py  eval.py  app.py  cli.py  mcp_server.py
n8n/                      importable n8n workflows (intake router, digest + error handler)
.github/workflows/ci.yml  pytest + deterministic eval on every push
static/index.html         single-file UI, no build step
tests/                    pytest suite
```

Dependencies are FastAPI, uvicorn, httpx, pydantic, and the MCP SDK (`mcp>=1.2,<2`). No LangChain, no vector DB, no Node build.
