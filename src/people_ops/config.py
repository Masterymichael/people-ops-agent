"""Runtime configuration. Every value can be overridden with an environment variable."""

from __future__ import annotations

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_ROOT / "data"
STATIC_DIR = PROJECT_ROOT / "static"

HANDBOOK_PATH = Path(os.getenv("HANDBOOK_PATH", DATA_DIR / "handbook.md"))
DB_PATH = Path(os.getenv("DB_PATH", DATA_DIR / "people_ops.db"))

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")
MODEL_NAME = os.getenv("MODEL_NAME", "qwen2.5:3b")
OLLAMA_TIMEOUT_S = float(os.getenv("OLLAMA_TIMEOUT_S", "30"))
MAX_TOOL_ROUNDS = 3

# Identity used by the MCP server (Claude Desktop has no login, so the caller is pinned here).
CALLER_EMPLOYEE_ID = os.getenv("CALLER_EMPLOYEE_ID", "EMP-001")
