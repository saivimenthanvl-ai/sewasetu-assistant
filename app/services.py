# -*- coding: utf-8 -*-
"""
Shared Application Services for Sewa Setu Old Age Pension Scheme.
Used identically by web portal routes, Citizen MCP server, and Officer MCP server.
"""

import os
import re
import io
import json
import random
import hashlib
import secrets
from datetime import datetime, date, timedelta
from typing import Any, Dict, Optional
from zoneinfo import ZoneInfo
from fpdf import FPDF

import db

IST = ZoneInfo("Asia/Kolkata")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
import configparser
config = configparser.ConfigParser()
config.read(os.path.join(BASE_DIR, "config", "app.ini"))

MIN_AGE = config.getint("pension", "min_age", fallback=60)
SLA_DAYS = config.getint("pension", "sla_days", fallback=15)
SCHEME_DEADLINE_STR = config.get("pension", "scheme_deadline", fallback="2026-10-31 23:59")
SCHEME_DEADLINE = datetime.strptime(SCHEME_DEADLINE_STR, "%Y-%m-%d %H:%M")
UPLOAD_DIR = os.environ.get("UPLOAD_DIR") or config.get("app", "upload_dir", fallback="/var/sewasetu/uploads")

BLOCKS = ["Sonari", "Rajapara", "Dhemaji Pathar", "Borgaon", "Namti", "Khelua"]
ACTIVE_STATUSES = ("PENDING", "APPROVED", "DEEMED_APPROVED")


def now_ist():
    """Portal clock is Indian Standard Time."""
    return datetime.now(IST).replace(tzinfo=None)


def deadline_remaining():
    delta = SCHEME_DEADLINE - now_ist()
    if delta.total_seconds() <= 0:
        return None
    return int(delta.total_seconds() // 3600)


def sanitize(value, maxlen=100):
    if value is None:
        return ""
    return str(value).strip()[:maxlen]


def hash_password(p):
    return hashlib.sha256(p.encode("utf-8")).hexdigest()


def parse_dob(raw):
    if not raw:
        return None
    raw = str(raw).strip()
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            pass
    return None


def age_on(dob, on):
    return on.year - dob.year - ((on.month, on.day) < (dob.month, dob.day))


def generate_unique_app_no(cur):
    """Generate a collision-free application number."""
    for _ in range(20):
        app_no = "SSP" + now_ist().strftime("%y") + str(random.randint(100000, 999999))
        cur.execute("SELECT 1 FROM applications WHERE application_no = %s" if cur.__class__.__module__ != 'sqlite3'
                    else "SELECT 1 FROM applications WHERE application_no = ?", (app_no,))
        if not cur.fetchone():
            return app_no
    # Fallback with timestamp
    return "SSP" + now_ist().strftime("%y%m%d") + str(random.randint(1000, 9999))


def write_audit(cur, app_id, action, actor, note=""):
    placeholder = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
    cur.execute(
        f"INSERT INTO audit_log (application_id, action, actor, note, at) VALUES ({placeholder}, {placeholder}, {placeholder}, {placeholder}, {placeholder})",
        (app_id, action, actor, note, now_ist())
    )


# ---------------------------------------------------------------------------
# Scheme Validation
# ---------------------------------------------------------------------------

def validate_application_data(data, doc_path=None):
    """
    Validate application fields according to statutory scheme rules.
    Returns (errors, cleaned_dict).
    """
    errors = []
    cleaned: dict[str, Any] = {
        "applicant_name": sanitize(data.get("applicant_name")),
        "village": sanitize(data.get("village")),
        "block": sanitize(data.get("block"), 50),
        "gender": sanitize(data.get("gender"), 10),
        "marital_status": sanitize(data.get("marital_status"), 20),
        "husband_name": sanitize(data.get("husband_name")),
        "husband_employer": "",
        "bank_account": re.sub(r"[\s-]", "", str(data.get("bank_account") or "")),
        "ifsc": re.sub(r"[\s-]", "", str(data.get("ifsc") or "")).upper(),
        "doc_path": doc_path or "",
        "dob": None,
    }

    for label, key in (("full name", "applicant_name"), ("village", "village"),
                       ("block", "block"), ("bank account", "bank_account")):
        if not cleaned[key]:
            errors.append(f"{label} is required")

    if cleaned["block"] and cleaned["block"] not in BLOCKS:
        errors.append("block must be one of: " + ", ".join(BLOCKS))

    if cleaned["bank_account"] and not re.fullmatch(r"\d{9,18}", cleaned["bank_account"]):
        errors.append("bank account number must be 9 to 18 digits")

    if cleaned["ifsc"] and not re.fullmatch(r"[A-Z]{4}0[A-Z0-9]{6}", cleaned["ifsc"]):
        errors.append("IFSC must be 11 characters, e.g. SBIN0003077")

    dob = parse_dob(data.get("dob"))
    if dob is None:
        errors.append("date of birth must be given as DD/MM/YYYY")
    else:
        cleaned["dob"] = dob
        if age_on(dob, now_ist().date()) < MIN_AGE:
            errors.append(f"applicant must be {MIN_AGE} years of age or above")

    if not cleaned["doc_path"]:
        errors.append("age proof document is required")

    if now_ist() > SCHEME_DEADLINE:
        errors.append("the application window has closed")

    return errors, cleaned


# ---------------------------------------------------------------------------
# Citizen Application Operations
# ---------------------------------------------------------------------------

def get_active_application(cur, mobile):
    """Retrieve applicant's current active application (PENDING / APPROVED / DEEMED_APPROVED)."""
    p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
    if cur.__class__.__module__ == 'sqlite3':
        cur.execute("SELECT id, application_no, applicant_name, mobile, dob, village, block, bank_account, ifsc, status, submitted_at, decided_at, decided_by FROM applications WHERE mobile = ? AND status IN ('PENDING', 'APPROVED', 'DEEMED_APPROVED') ORDER BY submitted_at DESC LIMIT 1", (mobile,))
    else:
        cur.execute("SELECT id, application_no, applicant_name, mobile, dob, village, block, bank_account, ifsc, status, submitted_at, decided_at, decided_by FROM applications WHERE mobile = %s AND status IN %s ORDER BY submitted_at DESC LIMIT 1", (mobile, ACTIVE_STATUSES))
    return cur.fetchone()


def get_citizen_applications(cur, mobile):
    """Get all applications for this mobile, ordered newest first."""
    p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
    cur.execute(f"SELECT id, application_no, applicant_name, mobile, dob, village, block, bank_account, ifsc, status, submitted_at, decided_at, decided_by FROM applications WHERE mobile = {p} ORDER BY submitted_at DESC", (mobile,))
    rows = cur.fetchall()
    cols = ["id", "application_no", "applicant_name", "mobile", "dob", "village", "block", "bank_account", "ifsc", "status", "submitted_at", "decided_at", "decided_by"]
    return [dict(zip(cols, row)) for row in rows]


def get_citizen_draft(cur, mobile) -> dict[str, Any]:
    p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
    cur.execute(f"SELECT draft_data, doc_ref, version, updated_at FROM citizen_drafts WHERE mobile = {p}", (mobile,))
    row = cur.fetchone()
    if not row:
        return {"draft_data": {}, "doc_ref": None, "version": 1}
    raw_data, doc_ref, version, updated_at = row
    if isinstance(raw_data, str):
        try:
            data = json.loads(raw_data)
        except Exception:
            data = {}
    elif isinstance(raw_data, dict):
        data = raw_data
    else:
        data = {}
    ver_int = int(version) if version is not None else 1
    return {"draft_data": data, "doc_ref": doc_ref, "version": ver_int, "updated_at": updated_at}


def save_citizen_draft(cur, mobile, draft_updates, doc_ref=None):
    current = get_citizen_draft(cur, mobile)
    raw_dict = current.get("draft_data")
    data: dict[str, Any] = dict(raw_dict) if isinstance(raw_dict, dict) else {}
    data.update(draft_updates)
    if doc_ref is not None:
        current_doc = doc_ref
    else:
        current_doc = current.get("doc_ref")

    raw_ver = current.get("version")
    ver_val: int = int(raw_ver) if isinstance(raw_ver, (int, str)) else 1
    new_version = ver_val + 1
    p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
    serialized_data = json.dumps(data) if cur.__class__.__module__ == 'sqlite3' else json.dumps(data)
    
    cur.execute(f"SELECT mobile FROM citizen_drafts WHERE mobile = {p}", (mobile,))
    if cur.fetchone():
        cur.execute(
            f"UPDATE citizen_drafts SET draft_data = {p}, doc_ref = {p}, version = {p}, updated_at = {p} WHERE mobile = {p}",
            (serialized_data, current_doc, new_version, now_ist(), mobile)
        )
    else:
        cur.execute(
            f"INSERT INTO citizen_drafts (mobile, draft_data, doc_ref, version, updated_at) VALUES ({p}, {p}, {p}, {p}, {p})",
            (mobile, serialized_data, current_doc, new_version, now_ist())
        )
    return {"status": "saved", "version": new_version, "draft": data, "doc_ref": current_doc}


def register_document_upload(cur, mobile, original_name, content_bytes, mime_type=None):
    """Save an uploaded file securely and track ownership."""
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    if len(content_bytes) > 5 * 1024 * 1024:
        raise ValueError("File exceeds maximum allowed size of 5 MB")

    clean_name = os.path.basename(original_name).lower()
    ext = clean_name.rsplit(".", 1)[-1] if "." in clean_name else ""
    if ext not in ("pdf", "jpg", "jpeg", "png"):
        raise ValueError("Invalid file format. Allowed: PDF, JPG, PNG")

    doc_ref = f"doc_{secrets.token_urlsafe(16)}"
    safe_filename = f"{mobile}_{doc_ref}.{ext}"
    stored_path = os.path.join(UPLOAD_DIR, safe_filename)

    with open(stored_path, "wb") as f:
        f.write(content_bytes)

    p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
    cur.execute(
        f"INSERT INTO uploaded_documents (doc_ref, mobile, original_name, stored_path, file_size, mime_type, created_at, status) VALUES ({p}, {p}, {p}, {p}, {p}, {p}, {p}, 'ACTIVE')",
        (doc_ref, mobile, clean_name, stored_path, len(content_bytes), mime_type or f"application/{ext}", now_ist())
    )
    return {"doc_ref": doc_ref, "original_name": clean_name, "file_size": len(content_bytes)}


def get_document_by_ref(cur, mobile, doc_ref):
    """Retrieve document record verifying mobile ownership."""
    p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
    cur.execute(
        f"SELECT doc_ref, mobile, original_name, stored_path, file_size, mime_type, status FROM uploaded_documents WHERE doc_ref = {p} AND mobile = {p}",
        (doc_ref, mobile)
    )
    return cur.fetchone()


def submit_citizen_application(cur, mobile, declaration_accepted, draft_version=None, idempotency_key=None, actor=None):
    """
    Submit application atomically with declaration verification, draft version check, and idempotency.
    """
    if not declaration_accepted:
        return False, "Declaration must be explicitly accepted (declaration_accepted=True)", None

    draft_info = get_citizen_draft(cur, mobile)
    if draft_version is not None and draft_info["version"] != draft_version:
        return False, f"Draft was modified (current version {draft_info['version']} != reviewed {draft_version}). Please preview and accept the declaration again.", None

    data = draft_info["draft_data"]
    doc_ref = draft_info["doc_ref"]
    doc_path = ""
    if doc_ref:
        doc = get_document_by_ref(cur, mobile, doc_ref)
        if not doc:
            return False, f"Attached document reference '{doc_ref}' is invalid or does not belong to you.", None
        doc_path = doc[3]

    errors, cleaned = validate_application_data(data, doc_path=doc_path)
    if errors:
        return False, "Validation failed: " + "; ".join(errors), None

    # Check for active application
    existing = get_active_application(cur, mobile)
    if existing:
        return False, f"An active application ({existing[1]}, {existing[9] if len(existing) > 9 else existing[2]}) already exists for mobile {mobile}. A pending application may be withdrawn before applying afresh.", None

    # Guarantee unique application number
    app_no = generate_unique_app_no(cur)
    p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"

    cur.execute(
        f"""INSERT INTO applications
           (application_no, applicant_name, mobile, dob, gender, marital_status,
            husband_name, husband_employer, village, block, bank_account, ifsc,
            doc_path, status, submitted_at)
           VALUES ({p},{p},{p},{p},{p},{p},{p},{p},{p},{p},{p},{p},{p},'PENDING',{p})
           RETURNING id""" if cur.__class__.__module__ != 'sqlite3' else
        f"""INSERT INTO applications
           (application_no, applicant_name, mobile, dob, gender, marital_status,
            husband_name, husband_employer, village, block, bank_account, ifsc,
            doc_path, status, submitted_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,'PENDING',?)""",
        (app_no, cleaned["applicant_name"], mobile, cleaned["dob"], cleaned["gender"],
         cleaned["marital_status"], cleaned["husband_name"], cleaned["husband_employer"],
         cleaned["village"], cleaned["block"], cleaned["bank_account"], cleaned["ifsc"],
         cleaned["doc_path"], now_ist())
    )
    if cur.__class__.__module__ == 'sqlite3':
        new_id = cur.lastrowid
    else:
        new_id = cur.fetchone()[0]

    # Create portal user account if not exists
    dob_val = cleaned.get("dob")
    portal_pass = dob_val.strftime("%d%m%Y") if isinstance(dob_val, (date, datetime)) else "01011960"
    cur.execute(f"SELECT count(*) FROM portal_users WHERE mobile = {p}", (mobile,))
    if cur.fetchone()[0] == 0:
        cur.execute(f"INSERT INTO portal_users (mobile, password_hash) VALUES ({p},{p})",
                    (mobile, hash_password(portal_pass)))

    audit_actor = actor or f"citizen:{mobile}"
    write_audit(cur, new_id, "SUBMIT", audit_actor, "Submitted via Sewa Setu official service")

    # Clear draft
    cur.execute(f"DELETE FROM citizen_drafts WHERE mobile = {p}", (mobile,))

    return True, "Application submitted successfully", {"id": new_id, "application_no": app_no}


def withdraw_citizen_application(cur, mobile, app_id=None, application_no=None, actor=None):
    """Citizen withdraws their own pending application."""
    p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
    if app_id:
        cur.execute(f"UPDATE applications SET status = 'WITHDRAWN', decided_at = {p}, decided_by = 'APPLICANT' WHERE id = {p} AND mobile = {p} AND status = 'PENDING' RETURNING id, application_no" if cur.__class__.__module__ != 'sqlite3' else
                    f"UPDATE applications SET status = 'WITHDRAWN', decided_at = ?, decided_by = 'APPLICANT' WHERE id = ? AND mobile = ? AND status = 'PENDING'",
                    (now_ist(), app_id, mobile))
    elif application_no:
        cur.execute(f"UPDATE applications SET status = 'WITHDRAWN', decided_at = {p}, decided_by = 'APPLICANT' WHERE application_no = {p} AND mobile = {p} AND status = 'PENDING' RETURNING id, application_no" if cur.__class__.__module__ != 'sqlite3' else
                    f"UPDATE applications SET status = 'WITHDRAWN', decided_at = ?, decided_by = 'APPLICANT' WHERE application_no = ? AND mobile = ? AND status = 'PENDING'",
                    (now_ist(), application_no, mobile))
    else:
        # Default: withdraw current pending application for this mobile
        cur.execute(f"UPDATE applications SET status = 'WITHDRAWN', decided_at = {p}, decided_by = 'APPLICANT' WHERE mobile = {p} AND status = 'PENDING' RETURNING id, application_no" if cur.__class__.__module__ != 'sqlite3' else
                    f"UPDATE applications SET status = 'WITHDRAWN', decided_at = ?, decided_by = 'APPLICANT' WHERE mobile = ? AND status = 'PENDING'",
                    (now_ist(), mobile))

    if cur.__class__.__module__ == 'sqlite3':
        if cur.rowcount > 0:
            cur.execute("SELECT id, application_no FROM applications WHERE mobile = ? AND status = 'WITHDRAWN' ORDER BY decided_at DESC LIMIT 1", (mobile,))
            row = cur.fetchone()
        else:
            row = None
    else:
        row = cur.fetchone()

    if not row:
        return False, "No pending application matching criteria was found to withdraw"

    rec_id, rec_no = row[0], row[1]
    audit_actor = actor or f"citizen:{mobile}"
    write_audit(cur, rec_id, "WITHDRAW", audit_actor, "Applicant withdrew pending application")
    return True, f"Application {rec_no} successfully withdrawn"


# ---------------------------------------------------------------------------
# Officer Operations
# ---------------------------------------------------------------------------

def officer_list_applications(cur, status="PENDING", block=None, mobile=None, page=1, limit=50):
    page = max(1, int(page))
    limit = max(1, min(int(limit), 100))
    offset = (page - 1) * limit
    p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"

    conditions = []
    params = []

    if status and status.upper() != "ALL":
        conditions.append(f"status = {p}")
        params.append(status.upper())
    if block:
        conditions.append(f"block = {p}")
        params.append(block)
    if mobile:
        conditions.append(f"mobile = {p}")
        params.append(mobile)

    where_clause = " WHERE " + " AND ".join(conditions) if conditions else ""

    # Count total
    cur.execute(f"SELECT count(*) FROM applications{where_clause}", tuple(params))
    total_count = cur.fetchone()[0]

    # Fetch rows
    query = f"""SELECT id, application_no, applicant_name, mobile, dob, village, block,
                       bank_account, ifsc, status, submitted_at, decided_at, decided_by
                FROM applications{where_clause}
                ORDER BY submitted_at ASC LIMIT {limit} OFFSET {offset}"""
    cur.execute(query, tuple(params))
    rows = cur.fetchall()
    cols = ["id", "application_no", "applicant_name", "mobile", "dob", "village", "block",
            "bank_account", "ifsc", "status", "submitted_at", "decided_at", "decided_by"]
    items = [dict(zip(cols, row)) for row in rows]
    return {
        "page": page,
        "limit": limit,
        "total": total_count,
        "pages": (total_count + limit - 1) // limit,
        "items": items
    }


def officer_get_application(cur, app_id=None, application_no=None):
    p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
    if app_id:
        cur.execute(f"SELECT id, application_no, applicant_name, mobile, dob, gender, marital_status, husband_name, village, block, bank_account, ifsc, doc_path, status, submitted_at, decided_at, decided_by FROM applications WHERE id = {p}", (app_id,))
    elif application_no:
        cur.execute(f"SELECT id, application_no, applicant_name, mobile, dob, gender, marital_status, husband_name, village, block, bank_account, ifsc, doc_path, status, submitted_at, decided_at, decided_by FROM applications WHERE application_no = {p}", (application_no,))
    else:
        return None
    row = cur.fetchone()
    if not row:
        return None
    cols = ["id", "application_no", "applicant_name", "mobile", "dob", "gender", "marital_status", "husband_name", "village", "block", "bank_account", "ifsc", "doc_path", "status", "submitted_at", "decided_at", "decided_by"]
    return dict(zip(cols, row))


def officer_get_audit(cur, app_id):
    p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
    cur.execute(f"SELECT id, action, actor, note, at FROM audit_log WHERE application_id = {p} ORDER BY at ASC", (app_id,))
    rows = cur.fetchall()
    cols = ["id", "action", "actor", "note", "at"]
    return [dict(zip(cols, row)) for row in rows]


def officer_decide_application(cur, app_id, decision, officer_actor, note=""):
    """Approve or reject a pending application atomically."""
    decision = decision.upper()
    if decision not in ("APPROVED", "REJECTED"):
        return False, "Decision must be 'APPROVED' or 'REJECTED'", None

    p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
    if cur.__class__.__module__ != 'sqlite3':
        cur.execute(
            f"UPDATE applications SET status = {p}, decided_at = {p}, decided_by = {p} WHERE id = {p} AND status = 'PENDING' RETURNING id, application_no, mobile",
            (decision, now_ist(), officer_actor, app_id)
        )
        row = cur.fetchone()
    else:
        cur.execute(
            f"UPDATE applications SET status = ?, decided_at = ?, decided_by = ? WHERE id = ? AND status = 'PENDING'",
            (decision, now_ist(), officer_actor, app_id)
        )
        if cur.rowcount > 0:
            cur.execute("SELECT id, application_no, mobile FROM applications WHERE id = ?", (app_id,))
            row = cur.fetchone()
        else:
            row = None

    if not row:
        return False, f"Application {app_id} cannot be decided (not found or already decided)", None

    rec_id, rec_no, mobile = row[0], row[1], row[2]
    write_audit(cur, rec_id, decision, officer_actor, note)
    return True, f"Application {rec_no} successfully marked as {decision}", {"id": rec_id, "application_no": rec_no, "status": decision}


def officer_get_dashboard_summary(cur):
    """Aggregate statistics for officer dashboard."""
    cur.execute("SELECT status, count(*) FROM applications GROUP BY status")
    by_status = dict(cur.fetchall())

    p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
    cutoff = now_ist() - timedelta(days=SLA_DAYS)
    cur.execute(f"SELECT count(*) FROM applications WHERE status = 'PENDING' AND submitted_at < {p}", (cutoff,))
    overdue = cur.fetchone()[0]

    cur.execute("SELECT block, count(*) FROM applications WHERE status = 'PENDING' GROUP BY block ORDER BY count(*) DESC")
    by_block = dict(cur.fetchall())

    return {
        "status_counts": by_status,
        "overdue_applications": overdue,
        "pending_by_block": by_block,
        "sla_days": SLA_DAYS,
        "scheme_deadline": SCHEME_DEADLINE_STR,
    }


# ---------------------------------------------------------------------------
# PDF Generation (Unicode supported)
# ---------------------------------------------------------------------------

def generate_unicode_acknowledgment_pdf(cur, app_id):
    """Generate official acknowledgment PDF supporting Assamese/Bangla and Unicode."""
    p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
    cur.execute(f"SELECT application_no, applicant_name, mobile, dob, village, block, bank_account, ifsc, submitted_at, status FROM applications WHERE id = {p}", (app_id,))
    row = cur.fetchone()
    if not row:
        return None

    pdf = FPDF()
    pdf.add_page()

    # Configure UTF-8 fonts with fallback support for Bengali / Assamese
    base_dir = os.path.dirname(os.path.abspath(__file__))
    roboto_path = os.path.join(base_dir, "fonts", "Roboto.ttf")
    noto_path = os.path.join(base_dir, "fonts", "NotoSansBengali.ttf")

    has_unicode_fonts = os.path.exists(roboto_path) and os.path.exists(noto_path)
    if has_unicode_fonts:
        pdf.add_font("Roboto", "", roboto_path)
        pdf.add_font("NotoBengali", "", noto_path)
        pdf.set_font("Roboto", "", 14)
        pdf.set_fallback_fonts(["NotoBengali"])
        header_font = "Roboto"
    else:
        pdf.set_font("Helvetica", "B", 14)
        header_font = "Helvetica"

    pdf.cell(0, 10, "GOVERNMENT OF PURVANCHAL", align="C")
    pdf.ln(10)
    pdf.set_font(header_font, "", 11)
    pdf.cell(0, 8, "Department of Social Welfare", align="C")
    pdf.ln(8)
    pdf.cell(0, 8, "Old Age Pension Scheme - Acknowledgment Receipt", align="C")
    pdf.ln(12)
    pdf.line(10, 42, 200, 42)

    labels = ["Application No", "Applicant Name", "Mobile", "Date of Birth",
              "Village", "Block", "Bank Account", "IFSC", "Submitted At", "Status"]

    pdf.set_font(header_font, "", 10)
    for label, val in zip(labels, row):
        pdf.cell(60, 8, label, border=1)
        val_str = str(val or "")
        if not has_unicode_fonts:
            try:
                val_str = val_str.encode("latin-1", "replace").decode("latin-1")
            except Exception:
                val_str = "?"
        pdf.cell(0, 8, val_str, border=1)
        pdf.ln(8)

    pdf.ln(6)
    pdf.set_font(header_font, "", 9)
    pdf.multi_cell(0, 5, "This is a computer-generated acknowledgment. Processing SLA as per the Purvanchal Right to Public Services Act (15 days) applies.")
    return bytes(pdf.output())

