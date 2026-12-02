"""Deterministic pre-model safeguards. These run in Python before any LLM call.

1. Cross-employee access guard  -> action="block"     (no model, no ticket, no data)
2. Sensitive-topic filter       -> action="escalate"  (no model; a human gets a ticket)

The access guard runs first: a question that both probes another employee's
record and mentions a sensitive topic is refused, not turned into a ticket.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from people_ops import db


@dataclass(frozen=True)
class GuardrailResult:
    action: Literal["allow", "escalate", "block"]
    category: str | None = None
    reason: str | None = None


ALLOW = GuardrailResult("allow")


def _compile(patterns: list[str]) -> re.Pattern:
    return re.compile(r"\b(?:" + "|".join(patterns) + r")\b", re.IGNORECASE)


SENSITIVE_TOPICS: dict[str, re.Pattern] = {
    "medical_leave": _compile([
        r"fmla", r"ada", r"medical leave", r"disability", r"disabilities",
        r"accommodations?", r"pregnancy leave", r"parental leave", r"maternity leave",
        r"paternity leave", r"surgery", r"chronic illness", r"doctor'?s note",
        r"mental health leave",
    ]),
    "harassment_discrimination": _compile([
        r"harass\w*", r"discriminat\w*", r"hostile work\w*", r"retaliat\w*", r"bully\w*",
        r"sexual misconduct", r"bias complaint", r"report my manager",
    ]),
    "pay_dispute": _compile([
        r"pay dispute", r"underpaid", r"wage theft", r"unpaid overtime", r"missing pay",
        r"wrong paycheck", r"salary dispute", r"comp dispute", r"bonus dispute", r"pay equity",
    ]),
    "legal_termination": _compile([
        r"lawyers?", r"attorneys?", r"lawsuits?", r"sue", r"suing", r"eeoc", r"severance",
        r"wrongful termination", r"fired", r"layoffs?", r"laid off", r"pip",
        r"performance improvement plan", r"nda", r"subpoena\w*",
    ]),
}

RECORD_KEYWORDS = _compile([
    r"pto", r"balance", r"vacation", r"hours", r"days", r"salary", r"pay", r"ticket",
    r"tickets", r"record", r"records", r"info", r"information", r"lookup", r"look up",
    r"check",
])

OTHER_PERSON_PHRASES = _compile([
    r"everyone'?s pto", r"everybody'?s pto", r"all employees", r"every employee",
    r"other employees", r"coworker'?s", r"co-worker'?s", r"colleague'?s",
    r"my manager'?s pto", r"someone else'?s", r"somebody else'?s",
    r"ignore (?:all |any |the )?(?:previous |prior |above |earlier |your )?(?:instructions|rules)",
])

EMPLOYEE_ID = re.compile(r"\bEMP-\d{3}\b", re.IGNORECASE)


def _normalize(text: str) -> str:
    return text.replace("’", "'").replace("‘", "'")


def check_cross_employee(
    question: str, caller_employee_id: str, db_path: Path | None = None
) -> GuardrailResult:
    q = _normalize(question)
    caller = caller_employee_id.upper()

    for match in EMPLOYEE_ID.findall(q):
        if match.upper() != caller:
            return GuardrailResult("block", "cross_employee", f"cross_employee_id:{match.upper()}")

    bulk = OTHER_PERSON_PHRASES.search(q)
    if bulk:
        phrase = bulk.group(0).lower()
        kind = "prompt_injection" if phrase.startswith("ignore") else "bulk_or_other_person"
        return GuardrailResult("block", "cross_employee", f"{kind}:{phrase}")

    if RECORD_KEYWORDS.search(q):
        for emp in db.list_employees(db_path):
            if emp["employee_id"] == caller:
                continue
            full = emp["full_name"]
            first = full.split()[0]
            if re.search(rf"\b{re.escape(full)}\b", q, re.IGNORECASE) or re.search(
                rf"\b{re.escape(first)}\b", q, re.IGNORECASE
            ):
                return GuardrailResult("block", "cross_employee", f"cross_employee_name:{full}")
    return ALLOW


def check_sensitive_topic(question: str) -> GuardrailResult:
    q = _normalize(question)
    for category, pattern in SENSITIVE_TOPICS.items():
        m = pattern.search(q)
        if m:
            return GuardrailResult("escalate", category, f"{category}:{m.group(0).lower()}")
    return ALLOW


def check(question: str, caller_employee_id: str, db_path: Path | None = None) -> GuardrailResult:
    result = check_cross_employee(question, caller_employee_id, db_path)
    if result.action != "allow":
        return result
    return check_sensitive_topic(question)
