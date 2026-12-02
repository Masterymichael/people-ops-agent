"""FastAPI server: chat API, metrics, HR triage queue, audit export, demo reset, and the UI.

Run: uvicorn people_ops.app:app --reload
"""

from __future__ import annotations

import csv
import io
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from people_ops import agent, config, db, metrics


class ChatRequest(BaseModel):
    employee_id: str = Field(..., examples=["EMP-001"])
    question: str = Field(..., min_length=1, max_length=2000)


class TicketUpdate(BaseModel):
    status: Literal["resolved"] = "resolved"
    resolution_note: str | None = Field(None, max_length=2000)


def create_app(db_path: Path | None = None, ollama_client: agent.ChatClient | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI):
        db.init_db(db_path)
        yield

    app = FastAPI(title="Northstar Labs People Ops Helpdesk", lifespan=lifespan)

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(config.STATIC_DIR / "index.html")

    @app.get("/api/employees")
    def employees() -> list[dict]:
        return db.list_employees(db_path)

    # Sync handlers run in FastAPI's threadpool, so a slow model call won't block the loop.
    @app.post("/api/chat", response_model=agent.AgentResponse)
    def chat(req: ChatRequest) -> agent.AgentResponse:
        # In a real deployment employee_id comes from the SSO session, not the request body.
        if not db.employee_exists(req.employee_id, db_path):
            raise HTTPException(404, f"Unknown employee_id {req.employee_id}")
        try:
            return agent.ask_agent(req.question.strip(), req.employee_id, db_path, ollama_client)
        except agent.ModelUnavailableError as exc:
            raise HTTPException(503, str(exc)) from exc

    @app.get("/api/metrics")
    def get_metrics() -> dict:
        return metrics.get_metrics(db_path)

    @app.get("/api/tickets")
    def tickets(status: Literal["open", "resolved"] | None = Query(None)) -> list[dict]:
        return db.list_tickets(status, db_path)

    @app.patch("/api/tickets/{ticket_id}")
    def update_ticket(ticket_id: str, body: TicketUpdate) -> dict:
        ticket = db.resolve_ticket(ticket_id, body.resolution_note, db_path)
        if ticket is None:
            raise HTTPException(404, f"Unknown ticket_id {ticket_id}")
        return ticket

    @app.get("/api/logs/export")
    def export_logs() -> StreamingResponse:
        rows = db.iter_logs(db_path)

        def generate():
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(db.EXPORT_COLUMNS)
            for row in rows:
                writer.writerow(row)
                yield buf.getvalue()
                buf.seek(0)
                buf.truncate(0)
            yield buf.getvalue()

        return StreamingResponse(
            generate(),
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="people_ops_audit_log.csv"'},
        )

    @app.post("/api/reset")
    def reset() -> dict:
        db.reset_activity(db_path)
        return {"status": "ok"}

    return app


app = create_app()
