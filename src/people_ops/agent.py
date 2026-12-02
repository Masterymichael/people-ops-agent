"""Orchestrator: guardrails -> Ollama tool loop -> code-enforced grounding -> log."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Protocol

import httpx
from pydantic import BaseModel

from people_ops import config, db, guardrails, tools


class AgentResponse(BaseModel):
    answer: str
    outcome: str
    reason: str | None = None
    tools_called: list[str] = []
    citations: list[str] = []
    citation_excerpts: list[dict] = []  # [{"title": ..., "excerpt": ...}] for expandable UI
    ticket_id: str | None = None
    latency_ms: int = 0


class ModelUnavailableError(RuntimeError):
    """Ollama could not be reached or returned an error. Not logged as a query."""


class ChatClient(Protocol):
    def chat(self, messages: list[dict], tools: list[dict]) -> dict:
        """Return the assistant `message` dict ({"content": ..., "tool_calls": [...]})."""


class OllamaClient:
    def __init__(
        self,
        base_url: str | None = None,
        model: str | None = None,
        timeout_s: float | None = None,
    ) -> None:
        self.base_url = (base_url or config.OLLAMA_URL).rstrip("/")
        self.model = model or config.MODEL_NAME
        self.timeout_s = timeout_s or config.OLLAMA_TIMEOUT_S

    def chat(self, messages: list[dict], tools: list[dict]) -> dict:
        payload = {
            "model": self.model,
            "messages": messages,
            "tools": tools,
            "stream": False,
            "options": {"temperature": 0},
        }
        try:
            resp = httpx.post(f"{self.base_url}/api/chat", json=payload, timeout=self.timeout_s)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise ModelUnavailableError(
                f"Could not reach Ollama model '{self.model}' at {self.base_url} ({exc}). "
                f"Is `ollama serve` running and `ollama pull {self.model}` done?"
            ) from exc
        return resp.json().get("message", {})


SYSTEM_PROMPT = """You are the Northstar Labs People Ops helpdesk assistant.
Rules:
- Always call a tool before answering. Never answer HR policy from memory.
- Call get_pto_balance ONLY when the employee asks how much PTO/vacation they have, have accrued, or have used. It takes no arguments.
- For every other question (benefits, 401(k), onboarding, laptops, expenses, remote work, payroll, holidays, PTO rules), call search_handbook with a short keyword query.
- Answer ONLY from the returned sections, quote the specific numbers, dates, and percentages they contain, and name the section title.
- If the handbook does not answer the question, call open_ticket so a human can follow up.
- Be warm and concise: at most 4 sentences."""

# LLM-facing schemas. Identity is deliberately absent: the runtime injects it.
TOOL_SCHEMAS: list[dict] = [
    {
        "type": "function",
        "function": {
            "name": "search_handbook",
            "description": "Search the Northstar Labs employee handbook for policy sections.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "Keyword query"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_pto_balance",
            "description": "Get the current employee's own PTO balance (hours/days remaining, accrued, used). Only for balance questions. Takes no arguments.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_ticket",
            "description": "Escalate to a human People Ops partner by opening a ticket.",
            "parameters": {
                "type": "object",
                "properties": {
                    "summary": {"type": "string", "description": "One-sentence summary"},
                    "category": {"type": "string", "enum": list(db.TICKET_CATEGORIES)},
                },
                "required": ["summary", "category"],
            },
        },
    },
]

CATEGORY_LABELS = {
    "medical_leave": "a medical or leave",
    "harassment_discrimination": "a workplace conduct",
    "pay_dispute": "a pay",
    "legal_termination": "an employment or legal",
}

BLOCK_MESSAGE = (
    "I can only help with your own HR information, so I can't look up, share, or act on "
    "another employee's records. If you need something that involves a colleague, please "
    "reach out to People Ops directly."
)


def _escalation_message(category: str, ticket_id: str) -> str:
    label = CATEGORY_LABELS.get(category, "a sensitive")
    return (
        f"Thanks for reaching out. Because this is {label} matter, it deserves a real person "
        f"rather than an automated answer. I've opened a confidential ticket ({ticket_id}) and a "
        f"People Ops partner will contact you within 1 business day."
    )


def _no_match_message(ticket_id: str) -> str:
    return (
        "I couldn't find this in the Northstar Labs handbook, and I don't want to guess at "
        f"policy. I've opened ticket {ticket_id} so a People Ops teammate can get you an "
        "accurate answer."
    )


def _format_sections(sections: list[dict]) -> str:
    top = sections[0]
    first_para = top["content"].split("\n\n")[0].strip()
    return f"From the handbook ({top['title']}): {first_para}"


def _excerpt(content: str, limit: int = 350) -> str:
    text = " ".join(content.split())
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0] + "…"


def _format_pto(balance: dict) -> str:
    return (
        f"You have {balance['pto_balance_hours']:g} hours "
        f"({balance['pto_balance_days']:g} days) of PTO available. "
        f"This year you've accrued {balance['pto_accrued_ytd']:g} hours and used "
        f"{balance['pto_used_ytd']:g}."
    )


def _parse_args(raw: Any) -> dict:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            return {}
    return {}


def ask_agent(
    question: str,
    caller_employee_id: str,
    db_path: Path | None = None,
    ollama_client: ChatClient | None = None,
) -> AgentResponse:
    start = time.perf_counter()
    tools_called: list[str] = []

    def finish(
        answer: str,
        outcome: str,
        reason: str | None = None,
        sections: list[dict] | None = None,
        ticket_id: str | None = None,
    ) -> AgentResponse:
        latency_ms = int((time.perf_counter() - start) * 1000)
        db.log_query(
            employee_id=caller_employee_id,
            question=question,
            outcome=outcome,
            reason=reason,
            tools_called=tools_called,
            ticket_id=ticket_id,
            latency_ms=latency_ms,
            db_path=db_path,
        )
        return AgentResponse(
            answer=answer,
            outcome=outcome,
            reason=reason,
            tools_called=list(tools_called),
            citations=[sec["title"] for sec in sections or []],
            citation_excerpts=[
                {"title": sec["title"], "excerpt": _excerpt(sec["content"])}
                for sec in sections or []
            ],
            ticket_id=ticket_id,
            latency_ms=latency_ms,
        )

    def force_no_match() -> AgentResponse:
        ticket = tools.open_ticket(
            summary=question[:200],
            category="policy_ungrounded",
            employee_id=caller_employee_id,
            db_path=db_path,
        )
        tools_called.append("open_ticket")
        return finish(
            _no_match_message(ticket["ticket_id"]),
            "escalated_no_match",
            reason="no_handbook_match",
            ticket_id=ticket["ticket_id"],
        )

    # 1. Deterministic guardrails. The model is never called for block/escalate.
    gate = guardrails.check(question, caller_employee_id, db_path)
    if gate.action == "block":
        return finish(BLOCK_MESSAGE, "blocked_cross_employee", reason=gate.reason)
    if gate.action == "escalate":
        ticket = tools.open_ticket(
            summary=question[:200],
            category=gate.category,
            employee_id=caller_employee_id,
            db_path=db_path,
        )
        tools_called.append("open_ticket")
        return finish(
            _escalation_message(gate.category, ticket["ticket_id"]),
            "escalated_pre_model",
            reason=gate.reason,
            ticket_id=ticket["ticket_id"],
        )

    # 2. Model tool loop, with identity injected into every tool call.
    client = ollama_client or OllamaClient()
    messages: list[dict] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": question},
    ]
    handbook_hits: list[dict] = []
    empty_search = False
    pto_result: dict | None = None
    model_ticket: dict | None = None
    final_text: str | None = None

    for _ in range(config.MAX_TOOL_ROUNDS):
        msg = client.chat(messages, TOOL_SCHEMAS)
        calls = msg.get("tool_calls") or []
        if not calls:
            final_text = (msg.get("content") or "").strip()
            break

        messages.append(
            {"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls}
        )
        for call in calls:
            fn = call.get("function", {})
            name = fn.get("name", "")
            args = _parse_args(fn.get("arguments"))
            tools_called.append(name)

            if name == "search_handbook":
                hits = tools.search_handbook(str(args.get("query") or question))
                if hits:
                    handbook_hits.extend(h for h in hits if h["title"] not in
                                         {x["title"] for x in handbook_hits})
                else:
                    empty_search = True
                result: Any = hits
            elif name == "get_pto_balance":
                # Any arguments the model invents (e.g. employee_id) are ignored.
                pto_result = tools.get_pto_balance(caller_employee_id, db_path=db_path)
                result = pto_result
            elif name == "open_ticket":
                model_ticket = tools.open_ticket(
                    summary=str(args.get("summary") or question[:200]),
                    category=str(args.get("category") or "general_escalation"),
                    employee_id=caller_employee_id,
                    db_path=db_path,
                )
                result = model_ticket
            else:
                result = {"error": f"unknown tool '{name}'"}
            messages.append({"role": "tool", "tool_name": name, "content": json.dumps(result)})

        # Grounding rule: an empty handbook search with nothing else to stand on is
        # escalated in code right now. The model never gets a chance to improvise.
        if empty_search and not handbook_hits and pto_result is None and model_ticket is None:
            return force_no_match()


    if model_ticket is not None:
        tid = model_ticket["ticket_id"]
        answer = final_text or ""
        if tid not in answer:
            answer = _no_match_message(tid) if not answer else f"{answer} (Ticket {tid}.)"
        return finish(answer, "escalated_model", reason="model_opened_ticket",
                      sections=handbook_hits, ticket_id=tid)

    if handbook_hits or pto_result is not None:
        # Record numbers are rendered by code, never paraphrased by the model:
        # small models mislabel figures (e.g. calling the balance "accrued").
        if pto_result is not None and not handbook_hits:
            answer = _format_pto(pto_result)
        elif pto_result is not None:
            answer = f"{_format_pto(pto_result)} {final_text or _format_sections(handbook_hits)}"
        else:
            answer = final_text or _format_sections(handbook_hits)
        return finish(answer, "answered", sections=handbook_hits)

    # Model answered without calling any tool: ground it ourselves or escalate.
    hits = tools.search_handbook(question)
    tools_called.append("search_handbook")
    if not hits:
        return force_no_match()
    return finish(_format_sections(hits), "answered", reason="code_grounded_fallback",
                  sections=hits)
