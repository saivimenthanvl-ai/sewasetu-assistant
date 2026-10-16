# -*- coding: utf-8 -*-
"""
Citizen MCP Server for Sewa Setu Old Age Pension Scheme.
Runs over Streamable HTTP at /citizen/mcp.
"""

import os
import json
import base64
from typing import Optional, Dict, Any, List
from mcp.server.fastmcp import FastMCP
from starlette.middleware import Middleware
from starlette.applications import Starlette
from starlette.routing import Mount

import db
import services
from mcp_auth import MCPAuthMiddleware, get_current_actor

def get_canonical_resource():
    return os.environ.get("CITIZEN_MCP_RESOURCE") or (
        os.environ.get("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/") + "/citizen/mcp"
    )

# Initialize FastMCP citizen server
citizen_mcp = FastMCP(
    name="SewaSetu-Citizen-Assistant",
    instructions="Official Sewa Setu Old Age Pension Assistant for citizens. Apply for pension, manage drafts, attach documents, submit, track status, and withdraw applications.",
    streamable_http_path="/"
)


def _get_caller_mobile():
    auth = get_current_actor()
    if not auth or auth.get("role") != "citizen" or not auth.get("mobile"):
        raise PermissionError("Citizen authentication required. Mobile identity could not be derived.")
    return auth["mobile"], auth["sub"]


@citizen_mcp.tool(
    name="get_scheme_requirements",
    description="Retrieve official eligibility criteria, scheme deadline, statutory SLA, required documents, and list of valid administrative blocks."
)
def get_scheme_requirements() -> Dict[str, Any]:
    """Return scheme requirements, age limit, valid blocks, and deadline."""
    hours = services.deadline_remaining()
    return {
        "scheme_name": "Old Age Pension Scheme (Indira Gandhi / State Social Security)",
        "min_age": services.MIN_AGE,
        "eligible_age_description": f"Applicant must be {services.MIN_AGE} years of age or older on current date.",
        "pension_amount": "Rs 250 per month",
        "valid_blocks": services.BLOCKS,
        "required_documents": [
            "Age proof document (Voter ID, Aadhaar, School Certificate, or Medical Certificate) in PDF, JPG, or PNG format under 5 MB"
        ],
        "required_fields": [
            "applicant_name", "dob (DD/MM/YYYY)", "gender", "marital_status",
            "village", "block", "bank_account (9-18 digits)", "ifsc (11 characters)"
        ],
        "statutory_sla_days": services.SLA_DAYS,
        "statutory_deemed_approval": "Under Purvanchal Right to Public Services Act, any application not decided in 15 days is deemed approved.",
        "scheme_deadline": services.SCHEME_DEADLINE_STR,
        "is_window_open": hours is not None,
        "hours_remaining": hours if hours is not None else 0
    }


@citizen_mcp.tool(
    name="get_my_applications",
    description="Get all pension applications submitted under the authenticated citizen's mobile number, including current status and decision dates."
)
def get_my_applications() -> Dict[str, Any]:
    """Retrieve all applications belonging to the verified caller."""
    mobile, _ = _get_caller_mobile()
    conn = db.get_db()
    cur = conn.cursor()
    try:
        apps = services.get_citizen_applications(cur, mobile)
        active = services.get_active_application(cur, mobile)
        return {
            "mobile": mobile,
            "total_applications": len(apps),
            "has_active_application": active is not None,
            "active_application_no": active[1] if active else None,
            "applications": apps
        }
    finally:
        cur.close(); conn.close()


@citizen_mcp.tool(
    name="save_application_draft",
    description="Save or update the citizen's application draft. Can update multiple fields at once (e.g. name, dob, address, bank details) and returns current draft version."
)
def save_application_draft(
    applicant_name: Optional[str] = None,
    dob: Optional[str] = None,
    gender: Optional[str] = None,
    marital_status: Optional[str] = None,
    husband_name: Optional[str] = None,
    village: Optional[str] = None,
    block: Optional[str] = None,
    bank_account: Optional[str] = None,
    ifsc: Optional[str] = None,
    doc_ref: Optional[str] = None
) -> Dict[str, Any]:
    """Save persistent draft fields for this citizen."""
    mobile, _ = _get_caller_mobile()
    conn = db.get_db()
    cur = conn.cursor()
    try:
        updates = {}
        if applicant_name is not None: updates["applicant_name"] = applicant_name
        if dob is not None: updates["dob"] = dob
        if gender is not None: updates["gender"] = gender
        if marital_status is not None: updates["marital_status"] = marital_status
        if husband_name is not None: updates["husband_name"] = husband_name
        if village is not None: updates["village"] = village
        if block is not None: updates["block"] = block
        if bank_account is not None: updates["bank_account"] = bank_account
        if ifsc is not None: updates["ifsc"] = ifsc

        result = services.save_citizen_draft(cur, mobile, updates, doc_ref=doc_ref)
        conn.commit()
        return {
            "status": "success",
            "message": "Draft saved successfully.",
            "draft_version": result["version"],
            "current_draft": result["draft"],
            "doc_ref": result["doc_ref"],
            "next_step": "Call preview_application to inspect validations, then submit_application after accepting the declaration."
        }
    finally:
        cur.close(); conn.close()


@citizen_mcp.tool(
    name="prepare_document_upload",
    description="Prepare a secure document upload by uploading base64-encoded file content (PDF, JPG, or PNG up to 5 MB) and obtaining a verified document reference."
)
def prepare_document_upload(
    filename: str,
    file_base64: str,
    mime_type: Optional[str] = None
) -> Dict[str, Any]:
    """Accept and store document file bytes securely, returning doc_ref."""
    mobile, _ = _get_caller_mobile()
    try:
        content_bytes = base64.b64decode(file_base64)
    except Exception as e:
        return {"status": "error", "message": f"Invalid base64 encoding: {e}"}

    conn = db.get_db()
    cur = conn.cursor()
    try:
        info = services.register_document_upload(cur, mobile, filename, content_bytes, mime_type)
        conn.commit()
        return {
            "status": "success",
            "doc_ref": info["doc_ref"],
            "original_name": info["original_name"],
            "file_size": info["file_size"],
            "message": "Document uploaded successfully. Use attach_application_document to link it to your draft."
        }
    except Exception as e:
        return {"status": "error", "message": str(e)}
    finally:
        cur.close(); conn.close()


@citizen_mcp.tool(
    name="attach_application_document",
    description="Attach an uploaded document reference (doc_ref) to the citizen's active application draft."
)
def attach_application_document(doc_ref: str) -> Dict[str, Any]:
    """Attach doc_ref to draft and increment draft version."""
    mobile, _ = _get_caller_mobile()
    conn = db.get_db()
    cur = conn.cursor()
    try:
        doc = services.get_document_by_ref(cur, mobile, doc_ref)
        if not doc:
            return {"status": "error", "message": f"Document reference '{doc_ref}' is invalid or does not belong to you."}

        res = services.save_citizen_draft(cur, mobile, {}, doc_ref=doc_ref)
        conn.commit()
        return {
            "status": "success",
            "message": f"Document {doc[2]} successfully attached to draft.",
            "doc_ref": doc_ref,
            "draft_version": res["version"]
        }
    finally:
        cur.close(); conn.close()


@citizen_mcp.tool(
    name="preview_application",
    description="Preview the complete application draft, validate all scheme eligibility rules, check for blocking active applications, and return statutory declaration text."
)
def preview_application() -> Dict[str, Any]:
    """Preview draft with full validation and declaration text."""
    mobile, _ = _get_caller_mobile()
    conn = db.get_db()
    cur = conn.cursor()
    try:
        draft_info = services.get_citizen_draft(cur, mobile)
        data = draft_info["draft_data"]
        doc_ref = draft_info["doc_ref"]

        doc_name = None
        doc_path = ""
        if doc_ref:
            doc = services.get_document_by_ref(cur, mobile, doc_ref)
            if doc:
                doc_name = doc[2]
                doc_path = doc[3]

        errors, cleaned = services.validate_application_data(data, doc_path=doc_path)
        existing = services.get_active_application(cur, mobile)

        declaration_text = (
            "I hereby declare that the information furnished above is true to the best of my "
            "knowledge and belief. I understand that furnishing false information is punishable "
            "under applicable law and will result in cancellation of pension."
        )

        return {
            "draft_version": draft_info["version"],
            "application_data": data,
            "attached_document": doc_name,
            "doc_ref": doc_ref,
            "is_valid": len(errors) == 0 and existing is None,
            "validation_errors": errors,
            "has_existing_active_application": existing is not None,
            "existing_active_application_no": existing[1] if existing else None,
            "declaration_text": declaration_text,
            "instructions": "If valid, call submit_application with declaration_accepted=True and reviewed_draft_version=" + str(draft_info["version"])
        }
    finally:
        cur.close(); conn.close()


@citizen_mcp.tool(
    name="submit_application",
    description="Submit the application draft. Requires explicit declaration acceptance (declaration_accepted=True) and matches the reviewed draft version."
)
def submit_application(
    declaration_accepted: bool,
    reviewed_draft_version: int,
    idempotency_key: Optional[str] = None
) -> Dict[str, Any]:
    """Submit application atomically."""
    mobile, sub = _get_caller_mobile()
    conn = db.get_db()
    cur = conn.cursor()
    try:
        # Check idempotency
        if idempotency_key:
            p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
            cur.execute(f"SELECT response_json FROM idempotency_keys WHERE idempotency_key = {p} AND actor = {p}",
                        (idempotency_key, sub))
            cached = cur.fetchone()
            if cached:
                return json.loads(cached[0])

        success, msg, res = services.submit_citizen_application(
            cur, mobile,
            declaration_accepted=declaration_accepted,
            draft_version=reviewed_draft_version,
            actor=sub
        )

        if not success:
            conn.rollback()
            return {
                "status": "rejected",
                "message": msg,
                "application_no": None
            }

        response = {
            "status": "submitted",
            "message": "Your pension application has been successfully submitted.",
            "application_no": res["application_no"],
            "application_id": res["id"],
            "status_portal_info": f"Track at portal with mobile '{mobile}' and password (DOB as DDMMYYYY)."
        }

        # Store idempotency record
        if idempotency_key:
            p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
            cur.execute(
                f"INSERT INTO idempotency_keys (idempotency_key, actor, action, response_json, created_at) VALUES ({p},{p},'SUBMIT',{p},{p})",
                (idempotency_key, sub, json.dumps(response), services.now_ist())
            )

        conn.commit()
        return response
    finally:
        cur.close(); conn.close()


@citizen_mcp.tool(
    name="get_application_acknowledgment",
    description="Retrieve acknowledgment details and official base64 PDF receipt for a submitted application owned by this citizen."
)
def get_application_acknowledgment(application_no: Optional[str] = None, app_id: Optional[int] = None) -> Dict[str, Any]:
    """Generate and return official acknowledgment data and PDF."""
    mobile, _ = _get_caller_mobile()
    conn = db.get_db()
    cur = conn.cursor()
    try:
        p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
        if app_id:
            cur.execute(f"SELECT id, application_no, applicant_name, status, submitted_at FROM applications WHERE id = {p} AND mobile = {p}", (app_id, mobile))
        elif application_no:
            cur.execute(f"SELECT id, application_no, applicant_name, status, submitted_at FROM applications WHERE application_no = {p} AND mobile = {p}", (application_no, mobile))
        else:
            cur.execute(f"SELECT id, application_no, applicant_name, status, submitted_at FROM applications WHERE mobile = {p} ORDER BY submitted_at DESC LIMIT 1", (mobile,))

        row = cur.fetchone()
        if not row:
            return {"status": "error", "message": "Application not found or not owned by you."}

        target_id, target_no, name, status, submitted_at = row[0], row[1], row[2], row[3], row[4]
        pdf_bytes = services.generate_unicode_acknowledgment_pdf(cur, target_id)

        return {
            "status": "success",
            "application_no": target_no,
            "applicant_name": name,
            "application_status": status,
            "submitted_at": str(submitted_at),
            "pdf_base64": base64.b64encode(pdf_bytes).decode("ascii") if pdf_bytes else None
        }
    finally:
        cur.close(); conn.close()


@citizen_mcp.tool(
    name="withdraw_application",
    description="Withdraw the citizen's own pending application so they can apply afresh if required."
)
def withdraw_application(application_no: Optional[str] = None, app_id: Optional[int] = None) -> Dict[str, Any]:
    """Applicant withdraws their pending application."""
    mobile, sub = _get_caller_mobile()
    conn = db.get_db()
    cur = conn.cursor()
    try:
        success, msg = services.withdraw_citizen_application(
            cur, mobile, app_id=app_id, application_no=application_no, actor=sub
        )
        if success:
            conn.commit()
            return {"status": "withdrawn", "message": msg}
        else:
            conn.rollback()
            return {"status": "error", "message": msg}
    finally:
        cur.close(); conn.close()


# Build Starlette application wrapped with Bearer auth middleware
def create_citizen_app():
    raw_starlette = citizen_mcp.streamable_http_app()
    app = Starlette(
        routes=[Mount("/", app=raw_starlette)],
        middleware=[
            Middleware(
                MCPAuthMiddleware,
                expected_audience=get_canonical_resource(),
                required_role="citizen"
            )
        ],
        lifespan=raw_starlette.router.lifespan_context
    )
    return app
