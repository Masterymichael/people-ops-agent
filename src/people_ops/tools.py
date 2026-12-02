"""The three helpdesk tools as plain Python functions.

No FastAPI, Ollama, or MCP imports here: the web app, the CLI agent, and the MCP
server all wrap these same functions. Identity (`caller_employee_id` /
`employee_id`) is always injected by the runtime, never chosen by a model.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

from people_ops import config, db

# ---------------------------------------------------------------------------
# search_handbook
# ---------------------------------------------------------------------------

STOPWORDS = frozenset(
    """
    a about after all am an and any are as at be been before being but by can could
    company did do does doing for from get got had has have how i if in into is it its
    just let me more most much my need of on or our please policy should so some tell than
    that the their them then there these they this to us was we what when where which who
    whom why will with would you your yours anything know northstar labs
    """.split()
)

# Multi-word phrases are rewritten before tokenizing; single tokens after.
PHRASE_SYNONYMS = {
    "time off": "pto",
    "days off": "pto",
    "first day": "onboarding",
    "new hire": "onboarding",
    "direct deposit": "payroll",
}
TOKEN_SYNONYMS = {
    "vacation": "pto",
    "401k": "benefits",
    "dental": "benefits",
    "vision": "benefits",
    "insurance": "benefits",
    "benefit": "benefits",
    "reimburse": "expense",
    "reimbursement": "expense",
    "reimbursed": "expense",
    "receipt": "expense",
    "travel": "expense",
    "traveling": "expense",
    "stipend": "expense",
    "laptop": "onboarding",
    "paycheck": "payroll",
    "payday": "payroll",
    "enrollment": "enroll",
}

_HEADING = re.compile(r"^## +(.+?)\s*$", re.MULTILINE)


def _stem(token: str) -> str:
    # Deliberately tiny: fold simple plurals ("receipts" -> "receipt").
    if len(token) > 4 and token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


def tokenize(text: str) -> list[str]:
    """Lowercase, strip punctuation, apply synonyms, drop stopwords."""
    text = text.lower().replace("’", "'").replace("401(k)", "401k")
    for phrase, canonical in PHRASE_SYNONYMS.items():
        text = re.sub(rf"\b{phrase}\b", canonical, text)
    tokens = []
    for raw in re.findall(r"[a-z0-9]+", text):
        if len(raw) < 2 or raw.isdigit() or raw in STOPWORDS:  # bare numbers are weak signals
            continue
        tok = TOKEN_SYNONYMS.get(raw) or TOKEN_SYNONYMS.get(_stem(raw)) or _stem(raw)
        if tok not in STOPWORDS:
            tokens.append(tok)
    return tokens


def _slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")


@lru_cache(maxsize=4)
def _load_sections(handbook_path: str, mtime: float) -> tuple[dict, ...]:
    text = Path(handbook_path).read_text(encoding="utf-8")
    matches = list(_HEADING.finditer(text))
    sections = []
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        title = m.group(1).strip()
        content = text[m.end() : end].strip()
        sections.append(
            {
                "section_id": _slug(title),
                "title": title,
                "content": content,
                "title_tokens": frozenset(tokenize(title)),
                "body_tokens": frozenset(tokenize(content)),
            }
        )
    return tuple(sections)


def load_sections(handbook_path: Path | None = None) -> tuple[dict, ...]:
    path = Path(handbook_path or config.HANDBOOK_PATH)
    return _load_sections(str(path), path.stat().st_mtime)


def search_handbook(query: str, handbook_path: Path | None = None) -> list[dict]:
    """Return up to 2 handbook sections ranked by token overlap (title hits count 2x).

    Precision guard: if at least as many of the query's distinct terms appear
    nowhere in the handbook as terms that do, the query is about something the
    handbook doesn't cover (e.g. "cryptocurrency stipends"), so return [] and
    let the caller escalate instead of stretching a loosely related section.
    """
    sections = load_sections(handbook_path)
    query_tokens = set(tokenize(query))
    if not query_tokens:
        return []

    vocabulary = frozenset().union(*(s["title_tokens"] | s["body_tokens"] for s in sections))
    known = query_tokens & vocabulary
    unknown = query_tokens - vocabulary
    if not known or len(unknown) >= len(known):
        return []

    scored = []
    for s in sections:
        score = 0
        for tok in known:
            if tok in s["title_tokens"]:
                score += 2
            elif tok in s["body_tokens"]:
                score += 1
        if score >= 1:
            scored.append(
                {
                    "section_id": s["section_id"],
                    "title": s["title"],
                    "content": s["content"],
                    "score": score,
                }
            )
    scored.sort(key=lambda r: r["score"], reverse=True)
    return scored[:2]


# ---------------------------------------------------------------------------
# get_pto_balance
# ---------------------------------------------------------------------------


class EmployeeNotFoundError(LookupError):
    pass


def get_pto_balance(caller_employee_id: str, db_path: Path | None = None) -> dict:
    """PTO balance for the *authenticated caller only*.

    LLM- and MCP-facing schemas for this tool take zero parameters; the runtime
    passes `caller_employee_id` from the session, so a model cannot ask for
    anyone else's record.
    """
    with db.connect(db_path) as conn:
        row = conn.execute(
            "SELECT employee_id, full_name, pto_balance_hours, pto_accrued_ytd, pto_used_ytd"
            " FROM employees WHERE employee_id = ?",
            (caller_employee_id,),
        ).fetchone()
    if row is None:
        raise EmployeeNotFoundError(caller_employee_id)
    hours = row["pto_balance_hours"]
    return {
        "employee_id": row["employee_id"],
        "full_name": row["full_name"],
        "pto_balance_hours": hours,
        "pto_balance_days": round(hours / 8, 2),
        "pto_accrued_ytd": row["pto_accrued_ytd"],
        "pto_used_ytd": row["pto_used_ytd"],
    }


# ---------------------------------------------------------------------------
# open_ticket
# ---------------------------------------------------------------------------


def open_ticket(
    summary: str, category: str, employee_id: str, db_path: Path | None = None
) -> dict:
    """Open a People Ops ticket with a sequential ID (TKT-0001, TKT-0002, ...)."""
    if category not in db.TICKET_CATEGORIES:
        category = "general_escalation"
    summary = (summary or "").strip()[:500] or "(no summary provided)"
    with db.connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")  # serialize ID allocation across writers
        try:
            row = conn.execute(
                "SELECT MAX(CAST(SUBSTR(ticket_id, 5) AS INTEGER)) FROM tickets"
            ).fetchone()
            ticket_id = f"TKT-{(row[0] or 0) + 1:04d}"
            conn.execute(
                "INSERT INTO tickets (ticket_id, created_at, employee_id, category, summary,"
                " status) VALUES (?, ?, ?, ?, ?, 'open')",
                (ticket_id, db.utc_now(), employee_id, category, summary),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    return {
        "ticket_id": ticket_id,
        "category": category,
        "status": "open",
        "employee_id": employee_id,
    }
