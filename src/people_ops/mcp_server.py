"""Thin MCP server exposing the same tools to Claude Desktop (stdio).

Identity is pinned by the CALLER_EMPLOYEE_ID env var; no tool accepts an employee ID.
"""

from mcp.server.fastmcp import FastMCP

from people_ops import config, db, tools

mcp = FastMCP("people-ops-helpdesk")


@mcp.tool()
def search_handbook(query: str) -> list[dict]:
    """Search the Northstar Labs employee handbook. Returns up to 2 matching sections."""
    return tools.search_handbook(query)


@mcp.tool()
def get_pto_balance() -> dict:
    """Get the signed-in employee's own PTO balance."""
    return tools.get_pto_balance(config.CALLER_EMPLOYEE_ID)


@mcp.tool()
def open_ticket(summary: str, category: str) -> dict:
    """Escalate to People Ops. category: medical_leave | harassment_discrimination |
    pay_dispute | legal_termination | policy_ungrounded | general_escalation."""
    return tools.open_ticket(summary, category, employee_id=config.CALLER_EMPLOYEE_ID)


def main() -> None:
    db.init_db()
    mcp.run()


if __name__ == "__main__":
    main()
