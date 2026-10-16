# -*- coding: utf-8 -*-
"""
Officer MCP Server for Sewa Setu Old Age Pension Scheme.
Runs over Streamable HTTP at /officer/mcp.
"""

import os
import json
from typing import Optional, Dict, Any, List
from mcp.server.fastmcp import FastMCP
from starlette.middleware import Middleware
from starlette.applications import Starlette
from starlette.routing import Mount

import db
import services
from mcp_auth import MCPAuthMiddleware, get_current_actor

def get_canonical_resource():
    return os.environ.get("OFFICER_MCP_RESOURCE") or (
        os.environ.get("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/") + "/officer/mcp"
    )

# Initialize FastMCP officer server
officer_mcp = FastMCP(
    name="SewaSetu-Officer-Assistant",
    instructions="Official Sewa Setu Block Officer Review Assistant. Filter queues, review case details, inspect audit history, and record approval/rejection decisions.",
    streamable_http_path="/"
)


def _get_caller_officer():
    auth = get_current_actor()
    if not auth or auth.get("role") != "officer":
        raise PermissionError("Officer authentication required.")
    actor = auth.get("username") or auth.get("sub", "officer:admin")
    return actor


@officer_mcp.tool(
    name="list_applications",
    description="Retrieve a paginated list of pension applications with optional filtering by status (PENDING, APPROVED, REJECTED, DEEMED_APPROVED, or ALL), block, or applicant mobile."
)
def list_applications(
    status: Optional[str] = "PENDING",
    block: Optional[str] = None,
    mobile: Optional[str] = None,
    page: int = 1,
    limit: int = 20
) -> Dict[str, Any]:
    """Filter and page applications in queue."""
    _get_caller_officer()
    conn = db.get_db()
    cur = conn.cursor()
    try:
        res = services.officer_list_applications(
            cur, status=status, block=block, mobile=mobile, page=page, limit=limit
        )
        return res
    finally:
        cur.close(); conn.close()


@officer_mcp.tool(
    name="get_application",
    description="Inspect full application details including age, personal info, bank details, uploaded document path, and current status by ID or application number."
)
def get_application(
    app_id: Optional[int] = None,
    application_no: Optional[str] = None
) -> Dict[str, Any]:
    """Fetch complete application record."""
    _get_caller_officer()
    if not app_id and not application_no:
        return {"status": "error", "message": "Either app_id or application_no is required."}

    conn = db.get_db()
    cur = conn.cursor()
    try:
        app_data = services.officer_get_application(cur, app_id=app_id, application_no=application_no)
        if not app_data:
            return {"status": "error", "message": "Application not found."}
        return {"status": "success", "application": app_data}
    finally:
        cur.close(); conn.close()


@officer_mcp.tool(
    name="get_application_audit",
    description="Inspect chronological audit history for an application, showing all actions (SUBMIT, WITHDRAW, APPROVED, REJECTED, DEEMED_APPROVED) with timestamps and recorded actors."
)
def get_application_audit(app_id: int) -> Dict[str, Any]:
    """Fetch audit history for an application."""
    _get_caller_officer()
    conn = db.get_db()
    cur = conn.cursor()
    try:
        audits = services.officer_get_audit(cur, app_id)
        return {
            "application_id": app_id,
            "total_audit_records": len(audits),
            "audit_trail": audits
        }
    finally:
        cur.close(); conn.close()


@officer_mcp.tool(
    name="decide_application",
    description="Record an official departmental decision (APPROVED or REJECTED) on a PENDING application, with an optional officer note. Atomically logs audit trail with officer identity."
)
def decide_application(
    app_id: int,
    decision: str,
    note: Optional[str] = "",
    idempotency_key: Optional[str] = None
) -> Dict[str, Any]:
    """Approve or reject a pending case."""
    officer_actor = _get_caller_officer()
    conn = db.get_db()
    cur = conn.cursor()
    try:
        # Check idempotency
        if idempotency_key:
            p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
            cur.execute(
                f"SELECT response_json FROM idempotency_keys WHERE idempotency_key = {p} AND actor = {p}",
                (idempotency_key, officer_actor)
            )
            cached = cur.fetchone()
            if cached:
                return json.loads(cached[0])

        success, msg, res = services.officer_decide_application(
            cur, app_id=app_id, decision=decision, officer_actor=officer_actor, note=note or ""
        )

        if not success:
            conn.rollback()
            return {"status": "error", "message": msg}

        response = {
            "status": "success",
            "message": msg,
            "decision": res["status"],
            "application_id": res["id"],
            "application_no": res["application_no"]
        }

        if idempotency_key:
            p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
            cur.execute(
                f"INSERT INTO idempotency_keys (idempotency_key, actor, action, response_json, created_at) VALUES ({p},{p},'DECIDE',{p},{p})",
                (idempotency_key, officer_actor, json.dumps(response), services.now_ist())
            )

        conn.commit()
        return response
    finally:
        cur.close(); conn.close()


@officer_mcp.tool(
    name="get_dashboard_summary",
    description="Retrieve executive dashboard summary: counts of applications by status, overdue count exceeding the 15-day SLA, and breakdown of pending work by block."
)
def get_dashboard_summary() -> Dict[str, Any]:
    """Get high-level queue metrics."""
    _get_caller_officer()
    conn = db.get_db()
    cur = conn.cursor()
    try:
        summary = services.officer_get_dashboard_summary(cur)
        return summary
    finally:
        cur.close(); conn.close()


# Build Starlette application wrapped with Bearer auth middleware
def create_officer_app():
    raw_starlette = officer_mcp.streamable_http_app()
    app = Starlette(
        routes=[Mount("/", app=raw_starlette)],
        middleware=[
            Middleware(
                MCPAuthMiddleware,
                expected_audience=get_canonical_resource(),
                required_role="officer"
            )
        ],
        lifespan=raw_starlette.router.lifespan_context
    )
    return app
