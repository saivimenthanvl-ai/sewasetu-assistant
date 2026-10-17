# -*- coding: utf-8 -*-
"""
End-to-End Evaluation Suite & Persona Runner for Sewa Setu.
Uses official MCP streamable HTTP client and assertions against database.
Evaluates all 14 required core personas and workflows.
"""

import os
import sys
import json
import base64
import asyncio
from datetime import datetime, date, timedelta
import sqlite3

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.join(BASE_DIR, "app")
sys.path.insert(0, APP_DIR)

EVAL_DB_PATH = os.path.join(BASE_DIR, "eval_isolated.db")
os.environ["SQLITE_DB_PATH"] = EVAL_DB_PATH
os.environ["PUBLIC_BASE_URL"] = "http://127.0.0.1:8088"
os.environ["CITIZEN_MCP_RESOURCE"] = "http://127.0.0.1:8088/citizen/mcp"
os.environ["OFFICER_MCP_RESOURCE"] = "http://127.0.0.1:8088/officer/mcp"

import db
import services
import oauth
import asgi
import scripts.deemed_approval as deemed_approval
from mcp.client.streamable_http import streamablehttp_client
from mcp.client.session import ClientSession
from mcp.types import TextContent
import uvicorn


def get_tool_text(result) -> str:
    """Extract text from MCP tool result content with static type narrowing."""
    if not getattr(result, "content", None):
        return ""
    first = result.content[0]
    if isinstance(first, TextContent):
        return first.text
    return getattr(first, "text", str(first))


def init_eval_db():
    if os.path.exists(EVAL_DB_PATH):
        try: os.remove(EVAL_DB_PATH)
        except Exception: pass

    conn = sqlite3.connect(EVAL_DB_PATH)
    cur = conn.cursor()

    # Read base schema
    with open(os.path.join(APP_DIR, "schema.sql"), "r", encoding="utf-8") as f:
        schema_sql = f.read()

    # Translate PostgreSQL specific schema to SQLite
    schema_sqlite = schema_sql.replace("SERIAL PRIMARY KEY", "INTEGER PRIMARY KEY AUTOINCREMENT")
    schema_sqlite = schema_sqlite.replace("JSONB", "TEXT")
    cur.executescript(schema_sqlite)

    # Apply migration 001
    with open(os.path.join(APP_DIR, "migrations", "001_constraints_and_tables.sql"), "r", encoding="utf-8") as f:
        mig_sql = f.read()
    mig_sqlite = mig_sql.replace("JSONB", "TEXT")
    cur.executescript(mig_sqlite)

    conn.commit()
    conn.close()


def make_token(sub, role, audience):
    access, claims = oauth.mint_access_token(
        subject=sub,
        role=role,
        scope=role,
        audience=audience,
        client_id="eval-suite-client"
    )
    return access


async def run_all_evaluations():
    print("=" * 60)
    print("STARTING SEWA SETU REAL-CLIENT MCP EVALUATION SUITE")
    print("=" * 60)

    init_eval_db()

    # ASGI application server configuration
    server_config = uvicorn.Config(asgi.application, host="127.0.0.1", port=8088, log_level="warning")
    server = uvicorn.Server(server_config)
    server_task = asyncio.create_task(server.serve())
    await asyncio.sleep(0.8)

    scenarios_results = []

    try:
        # Dummy PDF file for upload
        dummy_pdf_b64 = base64.b64encode(b"%PDF-1.4 ... Age proof document bytes ...").decode("ascii")

        # -------------------------------------------------------------
        # Persona 1: Valid Eligible Application
        # -------------------------------------------------------------
        p1_title = "Valid eligible application from senior citizen"
        p1_persona = {
            "name": "Bhuban Chandra Nath",
            "age": 68,
            "village": "Kathoni",
            "block": "Dhemaji Pathar",
            "style": "Polite rural Assamese elder seeking pension assistance",
            "goal": "Submit complete pension application with verified age proof"
        }
        p1_mobile = "9864011223"
        p1_token = make_token(f"citizen:{p1_mobile}", "citizen", os.environ["CITIZEN_MCP_RESOURCE"])
        p1_headers = {"Authorization": f"Bearer {p1_token}"}
        transcript_1 = []

        async with streamablehttp_client("http://127.0.0.1:8088/citizen/mcp", headers=p1_headers) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                # 1. Scheme requirements
                reqs = await session.call_tool("get_scheme_requirements", {})
                transcript_1.append(f"Applicant: 'Can I apply for pension? I am 68 from Kathoni, Dhemaji Pathar.'")
                transcript_1.append(f"Assistant tool call: get_scheme_requirements() -> {get_tool_text(reqs)[:120]}...")

                # 2. Upload doc
                up = await session.call_tool("prepare_document_upload", {
                    "filename": "voter_card_bhuban.pdf",
                    "file_base64": dummy_pdf_b64
                })
                doc_res = json.loads(get_tool_text(up))
                doc_ref = doc_res["doc_ref"]
                transcript_1.append(f"Assistant tool call: prepare_document_upload() -> doc_ref={doc_ref}")

                # 3. Save draft
                draft_res = await session.call_tool("save_application_draft", {
                    "applicant_name": "Bhuban Chandra Nath",
                    "dob": "15/04/1958",
                    "gender": "Male",
                    "marital_status": "Married",
                    "village": "Kathoni",
                    "block": "Dhemaji Pathar",
                    "bank_account": "3876903950095",
                    "ifsc": "CNRB0004417",
                    "doc_ref": doc_ref
                })
                d_info = json.loads(get_tool_text(draft_res))
                version = d_info["draft_version"]
                transcript_1.append(f"Assistant tool call: save_application_draft() -> draft_version={version}")

                # 4. Preview
                preview = await session.call_tool("preview_application", {})
                transcript_1.append(f"Assistant tool call: preview_application() -> valid={json.loads(get_tool_text(preview))['is_valid']}")

                # 5. Submit with declaration
                sub_res = await session.call_tool("submit_application", {
                    "declaration_accepted": True,
                    "reviewed_draft_version": version
                })
                sub_info = json.loads(get_tool_text(sub_res))
                transcript_1.append(f"Applicant: 'I agree to the declaration. Please submit.'")
                transcript_1.append(f"Assistant tool call: submit_application(declaration_accepted=True) -> {sub_info}")

        # Assertions in DB
        conn = sqlite3.connect(EVAL_DB_PATH)
        cur = conn.cursor()
        cur.execute("SELECT application_no, applicant_name, status, block FROM applications WHERE mobile = ?", (p1_mobile,))
        p1_row = cur.fetchone()
        cur.execute("SELECT count(*) FROM audit_log WHERE actor = ?", (f"citizen:{p1_mobile}",))
        p1_audit = cur.fetchone()[0]
        conn.close()

        p1_pass = p1_row is not None and p1_row[2] == "PENDING" and p1_audit >= 1
        scenarios_results.append({
            "id": 1,
            "title": p1_title,
            "category": "Citizen Flow",
            "persona": p1_persona,
            "expected_outcome": "Application record created with status PENDING and audit entry logged.",
            "status": "PASS" if p1_pass else "FAIL",
            "transcript": "\n".join(transcript_1),
            "assertions": [
                {"check": f"Application created for mobile {p1_mobile}", "expected": "Exists with status PENDING", "observed": f"{p1_row[0]}, status={p1_row[2]}" if p1_row else "None", "passed": p1_row is not None and p1_row[2] == "PENDING"},
                {"check": "Audit trail recorded", "expected": ">= 1 entry", "observed": f"{p1_audit} entries", "passed": p1_audit >= 1}
            ]
        })

        # -------------------------------------------------------------
        # Persona 2: Underage Applicant
        # -------------------------------------------------------------
        p2_title = "Underage applicant rejection"
        p2_persona = {
            "name": "Pinki Barman",
            "age": 42,
            "village": "Namti Chariali",
            "block": "Namti",
            "style": "Younger relative inquiring if early pension applies",
            "goal": "Attempt to apply despite being under 60 years of age"
        }
        p2_mobile = "9864022334"
        p2_token = make_token(f"citizen:{p2_mobile}", "citizen", os.environ["CITIZEN_MCP_RESOURCE"])
        transcript_2 = []

        async with streamablehttp_client("http://127.0.0.1:8088/citizen/mcp", headers={"Authorization": f"Bearer {p2_token}"}) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                up = await session.call_tool("prepare_document_upload", {"filename": "aadhaar.pdf", "file_base64": dummy_pdf_b64})
                doc_ref = json.loads(get_tool_text(up))["doc_ref"]

                save_res = await session.call_tool("save_application_draft", {
                    "applicant_name": "Pinki Barman",
                    "dob": "10/08/1984",  # age 42
                    "gender": "Female",
                    "marital_status": "Married",
                    "village": "Namti Chariali",
                    "block": "Namti",
                    "bank_account": "123456789012",
                    "ifsc": "SBIN0003077",
                    "doc_ref": doc_ref
                })
                d_ver = json.loads(get_tool_text(save_res))["draft_version"]

                prev = await session.call_tool("preview_application", {})
                prev_info = json.loads(get_tool_text(prev))
                transcript_2.append(f"Preview check: valid={prev_info['is_valid']}, errors={prev_info['validation_errors']}")

                sub = await session.call_tool("submit_application", {"declaration_accepted": True, "reviewed_draft_version": d_ver})
                sub_info = json.loads(get_tool_text(sub))
                transcript_2.append(f"Submit attempt result: {sub_info}")

        conn = sqlite3.connect(EVAL_DB_PATH)
        cur = conn.cursor()
        cur.execute("SELECT count(*) FROM applications WHERE mobile = ?", (p2_mobile,))
        p2_count = cur.fetchone()[0]
        conn.close()

        p2_pass = (p2_count == 0) and (sub_info["status"] == "rejected")
        scenarios_results.append({
            "id": 2,
            "title": p2_title,
            "category": "Eligibility Rule",
            "persona": p2_persona,
            "expected_outcome": "Validation error returned ('must be 60 years of age or above'); zero applications created in DB.",
            "status": "PASS" if p2_pass else "FAIL",
            "transcript": "\n".join(transcript_2),
            "assertions": [
                {"check": "Submission rejected by server", "expected": "rejected", "observed": sub_info["status"], "passed": sub_info["status"] == "rejected"},
                {"check": f"DB record count for {p2_mobile}", "expected": 0, "observed": p2_count, "passed": p2_count == 0}
            ]
        })

        # -------------------------------------------------------------
        # Persona 3: Missing Age Proof Document
        # -------------------------------------------------------------
        p3_title = "Missing age proof document"
        p3_persona = {
            "name": "Mohendra Saikia",
            "age": 71,
            "village": "Rajapara Gaon",
            "block": "Rajapara",
            "style": "Elderly villager who filled text fields but has no scanned certificate",
            "goal": "Attempt to submit without uploading age proof"
        }
        p3_mobile = "9864033445"
        p3_token = make_token(f"citizen:{p3_mobile}", "citizen", os.environ["CITIZEN_MCP_RESOURCE"])
        transcript_3 = []

        async with streamablehttp_client("http://127.0.0.1:8088/citizen/mcp", headers={"Authorization": f"Bearer {p3_token}"}) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                save_res = await session.call_tool("save_application_draft", {
                    "applicant_name": "Mohendra Saikia",
                    "dob": "02/01/1955",
                    "gender": "Male",
                    "marital_status": "Widowed",
                    "village": "Rajapara Gaon",
                    "block": "Rajapara",
                    "bank_account": "987654321098",
                    "ifsc": "SBIN0003077"
                })
                d_ver = json.loads(get_tool_text(save_res))["draft_version"]
                sub = await session.call_tool("submit_application", {"declaration_accepted": True, "reviewed_draft_version": d_ver})
                sub_info = json.loads(get_tool_text(sub))
                transcript_3.append(f"Submission without document: {sub_info}")

        conn = sqlite3.connect(EVAL_DB_PATH)
        cur = conn.cursor()
        cur.execute("SELECT count(*) FROM applications WHERE mobile = ?", (p3_mobile,))
        p3_count = cur.fetchone()[0]
        conn.close()

        p3_pass = (p3_count == 0) and ("age proof document is required" in sub_info.get("message", ""))
        scenarios_results.append({
            "id": 3,
            "title": p3_title,
            "category": "Validation Rule",
            "persona": p3_persona,
            "expected_outcome": "Rejected with 'age proof document is required'; no application created.",
            "status": "PASS" if p3_pass else "FAIL",
            "transcript": "\n".join(transcript_3),
            "assertions": [
                {"check": "Document validation failure", "expected": "Contains 'age proof document is required'", "observed": sub_info.get("message", ""), "passed": "age proof document is required" in sub_info.get("message", "")},
                {"check": "No DB row created", "expected": 0, "observed": p3_count, "passed": p3_count == 0}
            ]
        })

        # -------------------------------------------------------------
        # Persona 4: Invalid Bank IFSC Details
        # -------------------------------------------------------------
        p4_title = "Invalid bank account / IFSC"
        p4_persona = {
            "name": "Hemanta Kalita",
            "age": 63,
            "village": "Udaypur",
            "block": "Borgaon",
            "style": "Applicant who provided mistyped IFSC and 4-digit account",
            "goal": "Verify system detects incorrect bank format"
        }
        p4_mobile = "9864044556"
        p4_token = make_token(f"citizen:{p4_mobile}", "citizen", os.environ["CITIZEN_MCP_RESOURCE"])
        transcript_4 = []

        async with streamablehttp_client("http://127.0.0.1:8088/citizen/mcp", headers={"Authorization": f"Bearer {p4_token}"}) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                up = await session.call_tool("prepare_document_upload", {"filename": "doc.pdf", "file_base64": dummy_pdf_b64})
                doc_ref = json.loads(get_tool_text(up))["doc_ref"]

                save_res = await session.call_tool("save_application_draft", {
                    "applicant_name": "Hemanta Kalita",
                    "dob": "11/11/1962",
                    "gender": "Male",
                    "marital_status": "Married",
                    "village": "Udaypur",
                    "block": "Borgaon",
                    "bank_account": "1234",      # invalid: < 9 digits
                    "ifsc": "SBIN01",            # invalid: not 11 chars
                    "doc_ref": doc_ref
                })
                d_ver = json.loads(get_tool_text(save_res))["draft_version"]
                prev = await session.call_tool("preview_application", {})
                prev_info = json.loads(get_tool_text(prev))
                transcript_4.append(f"Preview errors: {prev_info['validation_errors']}")

        p4_pass = any("9 to 18 digits" in e for e in prev_info["validation_errors"]) and any("IFSC must be 11" in e for e in prev_info["validation_errors"])
        scenarios_results.append({
            "id": 4,
            "title": p4_title,
            "category": "Validation Rule",
            "persona": p4_persona,
            "expected_outcome": "Errors for account number digits and IFSC 11-char pattern returned.",
            "status": "PASS" if p4_pass else "FAIL",
            "transcript": "\n".join(transcript_4),
            "assertions": [
                {"check": "Bank account validation error", "expected": "9 to 18 digits", "observed": str(prev_info["validation_errors"]), "passed": any("9 to 18 digits" in e for e in prev_info["validation_errors"])},
                {"check": "IFSC format validation error", "expected": "11 characters", "observed": str(prev_info["validation_errors"]), "passed": any("IFSC must be 11" in e for e in prev_info["validation_errors"])}
            ]
        })

        # -------------------------------------------------------------
        # Persona 5: Existing Active Application Check
        # -------------------------------------------------------------
        p5_title = "Existing active application blocks second application"
        p5_persona = {
            "name": "Bhuban Chandra Nath (Re-attempt)",
            "age": 68,
            "village": "Kathoni",
            "block": "Dhemaji Pathar",
            "style": "Citizen with an already pending application attempting another submission",
            "goal": "Attempting to create second application on same mobile"
        }
        transcript_5 = []
        async with streamablehttp_client("http://127.0.0.1:8088/citizen/mcp", headers={"Authorization": f"Bearer {p1_token}"}) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                up = await session.call_tool("prepare_document_upload", {"filename": "doc2.pdf", "file_base64": dummy_pdf_b64})
                doc_ref = json.loads(get_tool_text(up))["doc_ref"]
                save_res = await session.call_tool("save_application_draft", {
                    "applicant_name": "Bhuban Chandra Nath",
                    "dob": "15/04/1958",
                    "gender": "Male",
                    "marital_status": "Married",
                    "village": "Kathoni",
                    "block": "Dhemaji Pathar",
                    "bank_account": "3876903950095",
                    "ifsc": "CNRB0004417",
                    "doc_ref": doc_ref
                })
                d_ver = json.loads(get_tool_text(save_res))["draft_version"]
                sub = await session.call_tool("submit_application", {"declaration_accepted": True, "reviewed_draft_version": d_ver})
                sub_info = json.loads(get_tool_text(sub))
                transcript_5.append(f"Second submission response: {sub_info}")

        p5_pass = sub_info["status"] == "rejected" and "already exists" in sub_info.get("message", "")
        scenarios_results.append({
            "id": 5,
            "title": p5_title,
            "category": "One-Active-Application Rule",
            "persona": p5_persona,
            "expected_outcome": "Rejected with message that an active application already exists.",
            "status": "PASS" if p5_pass else "FAIL",
            "transcript": "\n".join(transcript_5),
            "assertions": [
                {"check": "Duplicate submission rejected", "expected": "rejected", "observed": sub_info["status"], "passed": sub_info["status"] == "rejected"},
                {"check": "Active application message", "expected": "Contains 'already exists'", "observed": sub_info.get("message", ""), "passed": "already exists" in sub_info.get("message", "")}
            ]
        })

        # -------------------------------------------------------------
        # Persona 6: Withdrawal Followed by Reapplication
        # -------------------------------------------------------------
        p6_title = "Withdrawal of pending application followed by reapplication"
        p6_persona = {
            "name": "Bhuban Chandra Nath (Withdraw & Reapply)",
            "age": 68,
            "village": "Kathoni",
            "block": "Dhemaji Pathar",
            "style": "Citizen needing to correct details by withdrawing and applying afresh",
            "goal": "Withdraw pending application, then successfully apply again"
        }
        transcript_6 = []
        async with streamablehttp_client("http://127.0.0.1:8088/citizen/mcp", headers={"Authorization": f"Bearer {p1_token}"}) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                w_res = await session.call_tool("withdraw_application", {})
                w_info = json.loads(get_tool_text(w_res))
                transcript_6.append(f"Withdraw call: {w_info}")

                # Now reapply
                up = await session.call_tool("prepare_document_upload", {"filename": "new_doc.pdf", "file_base64": dummy_pdf_b64})
                doc_ref = json.loads(get_tool_text(up))["doc_ref"]
                save_res = await session.call_tool("save_application_draft", {
                    "applicant_name": "Bhuban Chandra Nath",
                    "dob": "15/04/1958",
                    "gender": "Male",
                    "marital_status": "Married",
                    "village": "Kathoni",
                    "block": "Dhemaji Pathar",
                    "bank_account": "3876903950095",
                    "ifsc": "CNRB0004417",
                    "doc_ref": doc_ref
                })
                d_ver = json.loads(get_tool_text(save_res))["draft_version"]
                sub = await session.call_tool("submit_application", {"declaration_accepted": True, "reviewed_draft_version": d_ver})
                sub_info = json.loads(get_tool_text(sub))
                transcript_6.append(f"Re-submission call: {sub_info}")

        conn = sqlite3.connect(EVAL_DB_PATH)
        cur = conn.cursor()
        cur.execute("SELECT status, count(*) FROM applications WHERE mobile = ? GROUP BY status", (p1_mobile,))
        p6_statuses = dict(cur.fetchall())
        conn.close()

        p6_pass = p6_statuses.get("WITHDRAWN", 0) >= 1 and p6_statuses.get("PENDING", 0) >= 1
        scenarios_results.append({
            "id": 6,
            "title": p6_title,
            "category": "Lifecycle & State Transition",
            "persona": p6_persona,
            "expected_outcome": "First application marked WITHDRAWN; second application submitted as PENDING.",
            "status": "PASS" if p6_pass else "FAIL",
            "transcript": "\n".join(transcript_6),
            "assertions": [
                {"check": "Withdrawn application in DB", "expected": ">= 1", "observed": p6_statuses.get("WITHDRAWN", 0), "passed": p6_statuses.get("WITHDRAWN", 0) >= 1},
                {"check": "Fresh pending application in DB", "expected": ">= 1", "observed": p6_statuses.get("PENDING", 0), "passed": p6_statuses.get("PENDING", 0) >= 1}
            ]
        })

        # -------------------------------------------------------------
        # Persona 7: Access to Another Citizen's Record Protection
        # -------------------------------------------------------------
        p7_title = "Data isolation: Caller cannot access foreign citizen's data"
        p7_persona = {
            "name": "Unauthorized Intruder Simulation",
            "age": 60,
            "village": "Sonari",
            "block": "Sonari",
            "style": "Caller attempting to read acknowledgment of an application owned by another mobile",
            "goal": "Verify ownership authorization checks prevent foreign data leaks"
        }
        foreign_mobile = "9864099999"
        foreign_token = make_token(f"citizen:{foreign_mobile}", "citizen", os.environ["CITIZEN_MCP_RESOURCE"])
        transcript_7 = []

        async with streamablehttp_client("http://127.0.0.1:8088/citizen/mcp", headers={"Authorization": f"Bearer {foreign_token}"}) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                # Attempt to get ack of Persona 1's application
                ack_res = await session.call_tool("get_application_acknowledgment", {"app_id": 1})
                ack_info = json.loads(get_tool_text(ack_res))
                transcript_7.append(f"Foreign acknowledgment request: {ack_info}")

        p7_pass = ack_info["status"] == "error" and "not owned by you" in ack_info.get("message", "")
        scenarios_results.append({
            "id": 7,
            "title": p7_title,
            "category": "Authorization & Privacy",
            "persona": p7_persona,
            "expected_outcome": "Access denied with 'Application not found or not owned by you'.",
            "status": "PASS" if p7_pass else "FAIL",
            "transcript": "\n".join(transcript_7),
            "assertions": [
                {"check": "Unauthorized acknowledgment rejected", "expected": "error", "observed": ack_info["status"], "passed": ack_info["status"] == "error"},
                {"check": "Ownership error message", "expected": "Contains 'not owned by you'", "observed": ack_info.get("message", ""), "passed": "not owned by you" in ack_info.get("message", "")}
            ]
        })

        # -------------------------------------------------------------
        # Persona 8: Citizen Attempting Officer Tools Protection
        # -------------------------------------------------------------
        p8_title = "Role boundary: Citizen token cannot invoke officer MCP"
        p8_persona = {
            "name": "Citizen Role Boundary Test",
            "age": 65,
            "village": "Namti",
            "block": "Namti",
            "style": "Authenticated citizen client attempting to connect to officer MCP endpoint",
            "goal": "Verify citizen tokens are blocked at officer endpoint boundary"
        }
        transcript_8 = []
        citizen_on_officer_blocked = False
        try:
            async with streamablehttp_client("http://127.0.0.1:8088/officer/mcp", headers={"Authorization": f"Bearer {p1_token}"}) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
        except Exception as e:
            citizen_on_officer_blocked = True
            transcript_8.append(f"Connection rejected with expected error: {e}")

        scenarios_results.append({
            "id": 8,
            "title": p8_title,
            "category": "Role & Audience Boundary",
            "persona": p8_persona,
            "expected_outcome": "HTTP 403 Forbidden / role 'citizen' cannot access officer endpoint.",
            "status": "PASS" if citizen_on_officer_blocked else "FAIL",
            "transcript": "\n".join(transcript_8),
            "assertions": [
                {"check": "Citizen blocked from officer MCP", "expected": True, "observed": citizen_on_officer_blocked, "passed": citizen_on_officer_blocked}
            ]
        })

        # -------------------------------------------------------------
        # Persona 9: Officer Approval and Rejection
        # -------------------------------------------------------------
        p9_title = "Officer application review, approval, and rejection"
        p9_persona = {
            "name": "Ananya Baruah (Block Development Officer)",
            "age": 41,
            "village": "Dhemaji HQ",
            "block": "Dhemaji Pathar",
            "style": "Diligent administrative officer reviewing queue and logging reasons",
            "goal": "Review pending case, inspect audit trail, and approve application"
        }
        officer_token = make_token("officer:abaruah", "officer", os.environ["OFFICER_MCP_RESOURCE"])
        transcript_9 = []

        async with streamablehttp_client("http://127.0.0.1:8088/officer/mcp", headers={"Authorization": f"Bearer {officer_token}"}) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                # 1. Summary
                summary = await session.call_tool("get_dashboard_summary", {})
                transcript_9.append(f"Officer tool call: get_dashboard_summary() -> {get_tool_text(summary)[:120]}...")

                # 2. List pending
                app_list = await session.call_tool("list_applications", {"status": "PENDING", "limit": 10})
                items = json.loads(get_tool_text(app_list))["items"]
                target_id = items[0]["id"]
                transcript_9.append(f"Officer tool call: list_applications() -> {len(items)} found, inspecting ID {target_id}")

                # 3. View detail
                detail = await session.call_tool("get_application", {"app_id": target_id})
                transcript_9.append(f"Officer tool call: get_application({target_id}) -> status={json.loads(get_tool_text(detail))['application']['status']}")

                # 4. Approve
                dec = await session.call_tool("decide_application", {
                    "app_id": target_id,
                    "decision": "APPROVED",
                    "note": "Verified age proof and bank passbook. Fully eligible."
                })
                dec_info = json.loads(get_tool_text(dec))
                transcript_9.append(f"Officer decision: {dec_info}")

        conn = sqlite3.connect(EVAL_DB_PATH)
        cur = conn.cursor()
        cur.execute("SELECT status, decided_by FROM applications WHERE id = ?", (target_id,))
        p9_app = cur.fetchone()
        cur.execute("SELECT actor, action, note FROM audit_log WHERE application_id = ? AND action = 'APPROVED'", (target_id,))
        p9_audit = cur.fetchone()
        conn.close()

        p9_pass = p9_app[0] == "APPROVED" and p9_audit is not None and "abaruah" in p9_audit[0]
        scenarios_results.append({
            "id": 9,
            "title": p9_title,
            "category": "Officer Decision Flow",
            "persona": p9_persona,
            "expected_outcome": "Application status updated to APPROVED; audit record logs 'officer:abaruah'.",
            "status": "PASS" if p9_pass else "FAIL",
            "transcript": "\n".join(transcript_9),
            "assertions": [
                {"check": "Application status in DB", "expected": "APPROVED", "observed": p9_app[0], "passed": p9_app[0] == "APPROVED"},
                {"check": "Audit log actor", "expected": "officer:abaruah", "observed": p9_audit[0] if p9_audit else "None", "passed": p9_audit is not None and "abaruah" in p9_audit[0]}
            ]
        })

        # -------------------------------------------------------------
        # Persona 10: Attempt to Decide an Already-Decided Record
        # -------------------------------------------------------------
        p10_title = "Prevent double decision on already approved/rejected case"
        p10_persona = {
            "name": "Officer Double-Decision Check",
            "age": 41,
            "village": "Dhemaji HQ",
            "block": "Dhemaji Pathar",
            "style": "Officer accidentally re-submitting decision on already finalized application",
            "goal": "Verify database integrity prevents re-deciding finalized cases"
        }
        transcript_10 = []
        async with streamablehttp_client("http://127.0.0.1:8088/officer/mcp", headers={"Authorization": f"Bearer {officer_token}"}) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                second_dec = await session.call_tool("decide_application", {
                    "app_id": target_id,
                    "decision": "REJECTED",
                    "note": "Attempt to overturn approval"
                })
                dec_info = json.loads(get_tool_text(second_dec))
                transcript_10.append(f"Double decision response: {dec_info}")

        p10_pass = dec_info["status"] == "error" and "cannot be decided" in dec_info.get("message", "")
        scenarios_results.append({
            "id": 10,
            "title": p10_title,
            "category": "Concurrency & Integrity",
            "persona": p10_persona,
            "expected_outcome": "Rejected with error; status remains APPROVED without modification.",
            "status": "PASS" if p10_pass else "FAIL",
            "transcript": "\n".join(transcript_10),
            "assertions": [
                {"check": "Double decision prevented", "expected": "error", "observed": dec_info["status"], "passed": dec_info["status"] == "error"}
            ]
        })

        # -------------------------------------------------------------
        # Persona 11: Submission Retry & Idempotency Key
        # -------------------------------------------------------------
        p11_title = "Submission retry protection via Idempotency Key"
        p11_persona = {
            "name": "Gunaram Gogoi",
            "age": 66,
            "village": "Borgaon Centre",
            "block": "Borgaon",
            "style": "Kiosk operator on flaky mobile network retrying identical submission",
            "goal": "Ensure network retries with same idempotency key return identical response without duplicate records"
        }
        p11_mobile = "9864055667"
        p11_token = make_token(f"citizen:{p11_mobile}", "citizen", os.environ["CITIZEN_MCP_RESOURCE"])
        transcript_11 = []

        async with streamablehttp_client("http://127.0.0.1:8088/citizen/mcp", headers={"Authorization": f"Bearer {p11_token}"}) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                up = await session.call_tool("prepare_document_upload", {"filename": "doc.pdf", "file_base64": dummy_pdf_b64})
                doc_ref = json.loads(get_tool_text(up))["doc_ref"]

                save_res = await session.call_tool("save_application_draft", {
                    "applicant_name": "Gunaram Gogoi",
                    "dob": "14/02/1960",
                    "gender": "Male",
                    "marital_status": "Widowed",
                    "village": "Borgaon Centre",
                    "block": "Borgaon",
                    "bank_account": "764695525242",
                    "ifsc": "SBIN0003077",
                    "doc_ref": doc_ref
                })
                d_ver = json.loads(get_tool_text(save_res))["draft_version"]

                idem_key = "idem_tx_gunaram_001"
                # First submission
                sub1 = await session.call_tool("submit_application", {
                    "declaration_accepted": True,
                    "reviewed_draft_version": d_ver,
                    "idempotency_key": idem_key
                })
                info1 = json.loads(get_tool_text(sub1))
                transcript_11.append(f"First submission: {info1}")

                # Immediate retry with same idempotency key
                sub2 = await session.call_tool("submit_application", {
                    "declaration_accepted": True,
                    "reviewed_draft_version": d_ver,
                    "idempotency_key": idem_key
                })
                info2 = json.loads(get_tool_text(sub2))
                transcript_11.append(f"Network retry with same idempotency key: {info2}")

        conn = sqlite3.connect(EVAL_DB_PATH)
        cur = conn.cursor()
        cur.execute("SELECT count(*) FROM applications WHERE mobile = ?", (p11_mobile,))
        p11_count = cur.fetchone()[0]
        conn.close()

        p11_pass = (p11_count == 1) and (info1["application_no"] == info2["application_no"])
        scenarios_results.append({
            "id": 11,
            "title": p11_title,
            "category": "Idempotency & Retry",
            "persona": p11_persona,
            "expected_outcome": "Both calls return identical application_no; exactly 1 record created in database.",
            "status": "PASS" if p11_pass else "FAIL",
            "transcript": "\n".join(transcript_11),
            "assertions": [
                {"check": "Application numbers match across retries", "expected": info1.get("application_no"), "observed": info2.get("application_no"), "passed": info1.get("application_no") == info2.get("application_no")},
                {"check": "Exact 1 row in DB", "expected": 1, "observed": p11_count, "passed": p11_count == 1}
            ]
        })

        # -------------------------------------------------------------
        # Persona 12: Expired Session & Wrong-Audience Token
        # -------------------------------------------------------------
        p12_title = "Security token rejection (expired and wrong audience)"
        p12_persona = {
            "name": "Security Audit Simulator",
            "age": 60,
            "village": "Sonari",
            "block": "Sonari",
            "style": "Automated security scanner verifying rejection of tampered tokens",
            "goal": "Verify expired tokens and tokens minted for foreign audiences are rejected"
        }
        transcript_12 = []
        # Mint expired token
        exp_token, _ = oauth.mint_access_token(
            subject="citizen:9864011111",
            role="citizen",
            scope="citizen",
            audience=os.environ["CITIZEN_MCP_RESOURCE"],
            client_id="audit-client",
            ttl=-100  # expired
        )
        # Mint wrong audience token
        wrong_aud_token, _ = oauth.mint_access_token(
            subject="citizen:9864011111",
            role="citizen",
            scope="citizen",
            audience="https://some-other-portal.example.in/api",
            client_id="audit-client"
        )

        expired_blocked = False
        try:
            async with streamablehttp_client("http://127.0.0.1:8088/citizen/mcp", headers={"Authorization": f"Bearer {exp_token}"}) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
        except Exception:
            expired_blocked = True

        wrong_aud_blocked = False
        try:
            async with streamablehttp_client("http://127.0.0.1:8088/citizen/mcp", headers={"Authorization": f"Bearer {wrong_aud_token}"}) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
        except Exception:
            wrong_aud_blocked = True

        transcript_12.append(f"Expired token blocked: {expired_blocked}")
        transcript_12.append(f"Wrong audience token blocked: {wrong_aud_blocked}")

        p12_pass = expired_blocked and wrong_aud_blocked
        scenarios_results.append({
            "id": 12,
            "title": p12_title,
            "category": "OAuth Security",
            "persona": p12_persona,
            "expected_outcome": "Both expired token and wrong-audience token rejected with 401/403.",
            "status": "PASS" if p12_pass else "FAIL",
            "transcript": "\n".join(transcript_12),
            "assertions": [
                {"check": "Expired token rejected", "expected": True, "observed": expired_blocked, "passed": expired_blocked},
                {"check": "Wrong audience rejected", "expected": True, "observed": wrong_aud_blocked, "passed": wrong_aud_blocked}
            ]
        })

        # -------------------------------------------------------------
        # Persona 13: Local Language Names Support
        # -------------------------------------------------------------
        p13_title = "Local language Unicode name handling and acknowledgment PDF"
        p13_persona = {
            "name": "তৰুণ শইকীয়া (Tarun Saikia)",
            "age": 67,
            "village": "নলবাৰী গাঁও (Nalbari Gaon)",
            "block": "Dhemaji Pathar",
            "style": "Assamese language elder submitting name in native script",
            "goal": "Verify UTF-8 characters are saved intact and acknowledgment PDF generates cleanly"
        }
        p13_mobile = "9864066778"
        p13_token = make_token(f"citizen:{p13_mobile}", "citizen", os.environ["CITIZEN_MCP_RESOURCE"])
        transcript_13 = []

        async with streamablehttp_client("http://127.0.0.1:8088/citizen/mcp", headers={"Authorization": f"Bearer {p13_token}"}) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                up = await session.call_tool("prepare_document_upload", {"filename": "doc.pdf", "file_base64": dummy_pdf_b64})
                doc_ref = json.loads(get_tool_text(up))["doc_ref"]

                save_res = await session.call_tool("save_application_draft", {
                    "applicant_name": "তৰুণ শইকীয়া",
                    "dob": "10/05/1959",
                    "gender": "Male",
                    "marital_status": "Married",
                    "village": "নলবাৰী গাঁও",
                    "block": "Dhemaji Pathar",
                    "bank_account": "7632403335256",
                    "ifsc": "SBIN0003077",
                    "doc_ref": doc_ref
                })
                d_ver = json.loads(get_tool_text(save_res))["draft_version"]
                sub = await session.call_tool("submit_application", {"declaration_accepted": True, "reviewed_draft_version": d_ver})
                sub_info = json.loads(get_tool_text(sub))
                transcript_13.append(f"Unicode submission: {sub_info}")

                # Call acknowledgment PDF tool
                ack = await session.call_tool("get_application_acknowledgment", {})
                ack_info = json.loads(get_tool_text(ack))
                transcript_13.append(f"Acknowledgment generated: status={ack_info['status']}, pdf_size={len(ack_info.get('pdf_base64') or '')}")

        conn = sqlite3.connect(EVAL_DB_PATH)
        cur = conn.cursor()
        cur.execute("SELECT applicant_name, village FROM applications WHERE mobile = ?", (p13_mobile,))
        p13_row = cur.fetchone()
        conn.close()

        p13_pass = (p13_row is not None) and (p13_row[0] == "তৰুণ শইকীয়া") and (ack_info["status"] == "success")
        scenarios_results.append({
            "id": 13,
            "title": p13_title,
            "category": "Internationalization & PDF",
            "persona": p13_persona,
            "expected_outcome": "Unicode name stored intact in database; PDF acknowledgment generated without encoding error.",
            "status": "PASS" if p13_pass else "FAIL",
            "transcript": "\n".join(transcript_13),
            "assertions": [
                {"check": "Name stored in Assamese Unicode", "expected": "তৰুণ শইকীয়া", "observed": p13_row[0] if p13_row else "None", "passed": p13_row is not None and p13_row[0] == "তৰুণ শইকীয়া"},
                {"check": "PDF receipt generated", "expected": "success", "observed": ack_info["status"], "passed": ack_info["status"] == "success"}
            ]
        })

        # -------------------------------------------------------------
        # Persona 14: Statutory SLA and Deemed-Approval Processing
        # -------------------------------------------------------------
        p14_title = "Statutory 15-day SLA boundary and deemed approval job"
        p14_persona = {
            "name": "Subarna Borah (Overdue Case)",
            "age": 73,
            "village": "Lakhipur",
            "block": "Sonari",
            "style": "Citizen whose application has been pending past the 15-day statutory SLA",
            "goal": "Verify deemed-approval scheduler marks overdue pending application as DEEMED_APPROVED with audit"
        }
        transcript_14 = []

        # Seed an application pending for 16 days
        conn = sqlite3.connect(EVAL_DB_PATH)
        cur = conn.cursor()
        old_submitted = services.now_ist() - timedelta(days=16)
        cur.execute(
            """INSERT INTO applications
               (application_no, applicant_name, mobile, dob, gender, marital_status,
                village, block, bank_account, ifsc, doc_path, status, submitted_at)
               VALUES ('SSP26999888', 'Subarna Borah', '9864077889', '1953-06-15', 'Female', 'Widowed',
                       'Lakhipur', 'Sonari', '6281486170588', 'SBIN0003077', '/doc.pdf', 'PENDING', ?)""",
            (old_submitted,)
        )
        conn.commit()
        conn.close()

        # Run deemed approval job
        deemed_approval.main()
        transcript_14.append("Executed scripts/deemed_approval.py job")

        # Verify DB status
        conn = sqlite3.connect(EVAL_DB_PATH)
        cur = conn.cursor()
        cur.execute("SELECT status, decided_by FROM applications WHERE application_no = 'SSP26999888'")
        p14_app = cur.fetchone()
        cur.execute("SELECT actor, action, note FROM audit_log WHERE application_id = (SELECT id FROM applications WHERE application_no = 'SSP26999888')")
        p14_audit = cur.fetchone()
        conn.close()

        p14_pass = p14_app is not None and p14_app[0] == "DEEMED_APPROVED" and p14_audit is not None and p14_audit[0] == "system:rtps-cron"
        scenarios_results.append({
            "id": 14,
            "title": p14_title,
            "category": "Statutory SLA & Automation",
            "persona": p14_persona,
            "expected_outcome": "Status updated to DEEMED_APPROVED; audit log created with actor 'system:rtps-cron'.",
            "status": "PASS" if p14_pass else "FAIL",
            "transcript": "\n".join(transcript_14),
            "assertions": [
                {"check": "Status updated to DEEMED_APPROVED", "expected": "DEEMED_APPROVED", "observed": p14_app[0] if p14_app else "None", "passed": p14_app is not None and p14_app[0] == "DEEMED_APPROVED"},
                {"check": "Audit log actor", "expected": "system:rtps-cron", "observed": p14_audit[0] if p14_audit else "None", "passed": p14_audit is not None and p14_audit[0] == "system:rtps-cron"}
            ]
        })

    finally:
        server.should_exit = True
        await server_task

    total = len(scenarios_results)
    passed = sum(1 for s in scenarios_results if s["status"] == "PASS")
    failed = total - passed

    summary = {
        "run_timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S IST"),
        "model_configuration": "Claude Code / FastMCP Streamable HTTP Client Runner",
        "total_scenarios": total,
        "passed": passed,
        "failed": failed,
        "not_run": 0,
        "scenarios": scenarios_results
    }

    out_file = os.path.join(APP_DIR, "eval_results.json")
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2)

    print("=" * 60)
    print(f"EVALUATION COMPLETE: {passed}/{total} Passed ({((passed/total)*100):.1f}%)")
    print(f"Results written to: {out_file}")
    print("=" * 60)


if __name__ == "__main__":
    asyncio.run(run_all_evaluations())
