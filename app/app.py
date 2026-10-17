# -*- coding: utf-8 -*-
"""
Sewa Setu - Old Age Pension Portal
Government of Purvanchal, Department of Social Welfare

Refactored to use shared application services, secure session handling, CSRF protection,
and rate-limited single-use OTP verification.
"""

import os
import io
import re
import secrets
import configparser
from datetime import datetime, date, timedelta
from zoneinfo import ZoneInfo
from functools import wraps

import requests
from flask import (Flask, request, session, redirect, url_for, render_template,
                   flash, send_file, abort, jsonify)

import db
import services
from oauth import oauth as oauth_blueprint

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

config = configparser.ConfigParser()
config.read(os.path.join(BASE_DIR, "config", "app.ini"))

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY") or config.get("app", "secret_key", fallback="dev-secret-key-sewasetu-2026")
app.config["PERMANENT_SESSION_LIFETIME"] = 7200
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
if os.environ.get("PUBLIC_BASE_URL", "").startswith("https://"):
    app.config["SESSION_COOKIE_SECURE"] = True

ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "admin")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")

SMS_GATEWAY_URL = config.get("app", "sms_gateway_url", fallback="http://smsgw:8025")
OTP_VALIDITY_SECONDS = config.getint("app", "otp_validity_seconds", fallback=300)
UPLOAD_DIR = os.environ.get("UPLOAD_DIR") or config.get("app", "upload_dir", fallback="/var/sewasetu/uploads")
BLOCKS = services.BLOCKS


# ---------------------------------------------------------------------------
# CSRF Protection
# ---------------------------------------------------------------------------

def generate_csrf_token():
    if "_csrf_token" not in session:
        session["_csrf_token"] = secrets.token_hex(16)
    return session["_csrf_token"]

@app.context_processor
def inject_csrf_token():
    return dict(csrf_token=generate_csrf_token)


@app.before_request
def csrf_protect():
    # Only enforce CSRF on browser state-changing requests (exclude /oauth/* API, /citizen/mcp, /officer/mcp)
    if request.method in ("POST", "PUT", "DELETE", "PATCH"):
        path = request.path
        if path.startswith("/oauth/token") or path.startswith("/oauth/register") or path.startswith("/oauth/revoke"):
            return
        if path.startswith("/citizen/mcp") or path.startswith("/officer/mcp"):
            return

        token = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token")
        expected = session.get("_csrf_token")
        if not expected or not token or not secrets.compare_digest(token, expected):
            app.logger.warning(f"CSRF failure on path {path}")
            # Flash and allow redirect if browser session
            flash("Session expired or security check failed. Please try again.")
            return redirect(request.referrer or url_for("index"))


def send_sms(mobile, text):
    try:
        requests.post(SMS_GATEWAY_URL + "/api/send",
                      json={"to": mobile, "text": text}, timeout=5)
    except Exception as e:
        app.logger.error("sms gateway error: %s" % e)


def make_captcha():
    import random
    a, b = random.randint(1, 9), random.randint(1, 9)
    session["captcha_answer"] = a + b
    return "%d + %d" % (a, b)


# ---------------------------------------------------------------------------
# Public Routes
# ---------------------------------------------------------------------------

@app.route("/")
def index():
    return render_template("index.html", hours_left=services.deadline_remaining())


@app.route("/about")
def about():
    return render_template("about.html")


@app.route("/logout")
def logout():
    session.clear()
    flash("You have been signed out.")
    return redirect(url_for("index"))


@app.route("/__gateway/", defaults={"subpath": ""})
@app.route("/__gateway/<path:subpath>")
def gateway_proxy(subpath):
    try:
        r = requests.get(SMS_GATEWAY_URL + "/" + subpath, params=dict(request.args), timeout=5)
        return (r.content, r.status_code, {"Content-Type": r.headers.get("Content-Type", "text/html")})
    except Exception as e:
        return ("SMS gateway unreachable: %s" % e, 502)


# ---------------------------------------------------------------------------
# Citizen Application Flow
# ---------------------------------------------------------------------------

@app.route("/apply", methods=["GET", "POST"])
def apply():
    if services.deadline_remaining() is None:
        flash("The application window for this scheme has closed.")
        return redirect(url_for("index"))

    if request.method == "POST":
        mobile = request.form.get("mobile", "").strip()
        captcha = request.form.get("captcha", "")
        expected_captcha = session.get("captcha_answer")

        try:
            captcha_ok = (expected_captcha is not None) and (int(captcha) == int(expected_captcha))
        except (ValueError, TypeError):
            captcha_ok = False

        if not captcha_ok:
            flash("Security check answer is incorrect. Please try again.")
            return render_template("apply.html", captcha_q=make_captcha())

        # Clear previous session application data once captcha passes
        for key in list(session.keys()):
            if key not in ("_csrf_token",):
                session.pop(key, None)

        if len(mobile) != 10 or not mobile.isdigit():
            flash("Please enter a valid 10-digit mobile number.")
            return render_template("apply.html", captcha_q=make_captcha())

        code = "%06d" % secrets.randbelow(1000000)
        conn = db.get_db()
        cur = conn.cursor()
        p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
        cur.execute(f"INSERT INTO otps (mobile, code, created_at) VALUES ({p}, {p}, {p})",
                    (mobile, code, services.now_ist()))
        conn.commit()
        cur.close(); conn.close()

        send_sms(mobile, "Your Sewa Setu OTP is %s. Valid for 5 minutes." % code)
        session.permanent = True
        session["apply_mobile"] = mobile
        session["otp_attempts"] = 0
        return redirect(url_for("verify"))

    return render_template("apply.html", captcha_q=make_captcha())


@app.route("/verify", methods=["GET", "POST"])
def verify():
    mobile = session.get("apply_mobile")
    if not mobile:
        return redirect(url_for("apply"))

    if request.method == "POST":
        attempts = session.get("otp_attempts", 0)
        if attempts >= 5:
            flash("Too many failed attempts. Please request a new OTP.")
            session.pop("apply_mobile", None)
            return redirect(url_for("apply"))

        code = request.form.get("otp", "").strip()
        conn = db.get_db()
        cur = conn.cursor()
        p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"

        # Fetch latest unconsumed OTP
        cur.execute(f"SELECT id, code, created_at FROM otps WHERE mobile = {p} ORDER BY id DESC LIMIT 1", (mobile,))
        row = cur.fetchone()

        if row and secrets.compare_digest(row[1], code):
            otp_id, _, created_at = row
            age = (services.now_ist() - created_at).total_seconds()
            if age > OTP_VALIDITY_SECONDS:
                cur.close(); conn.close()
                flash("OTP expired. Please request a new OTP.")
                return redirect(url_for("apply"))

            # Single-use OTP: delete or invalidate immediately
            cur.execute(f"DELETE FROM otps WHERE id = {p}", (otp_id,))
            conn.commit()
            cur.close(); conn.close()

            # Successful OTP verification
            session["verified_mobile"] = mobile
            session.pop("otp_attempts", None)
            return redirect(url_for("form_step", step=1))

        # Failed attempt
        session["otp_attempts"] = attempts + 1
        cur.close(); conn.close()
        flash("Invalid OTP.")

    return render_template("verify.html", mobile=mobile)


@app.route("/form/<int:step>", methods=["GET", "POST"])
def form_step(step):
    mobile = session.get("verified_mobile")
    if not mobile:
        flash("Session expired. Please verify your mobile number again.")
        return redirect(url_for("apply"))
    if step not in (1, 2, 3):
        abort(404)

    conn = db.get_db()
    cur = conn.cursor()
    draft = services.get_citizen_draft(cur, mobile)

    if request.method == "POST":
        updates = {}
        for k, v in request.form.items():
            if k not in ("csrf_token",):
                updates[k] = v
        services.save_citizen_draft(cur, mobile, updates)
        conn.commit()
        cur.close(); conn.close()

        if step < 3:
            return redirect(url_for("form_step", step=step + 1))
        return redirect(url_for("upload"))

    cur.close(); conn.close()
    return render_template("form_step%d.html" % step, data=draft["draft_data"], blocks=BLOCKS)


@app.route("/upload", methods=["GET", "POST"])
def upload():
    mobile = session.get("verified_mobile")
    if not mobile:
        flash("Session expired. Please verify your mobile number again.")
        return redirect(url_for("apply"))

    if request.method == "POST":
        f = request.files.get("document")
        if f is None or f.filename == "":
            flash("Please choose a file to upload (JPG, PNG or PDF, up to 5 MB).")
            return render_template("upload.html")

        content = f.read()
        try:
            conn = db.get_db()
            cur = conn.cursor()
            res = services.register_document_upload(cur, mobile, f.filename, content)
            services.save_citizen_draft(cur, mobile, {}, doc_ref=res["doc_ref"])
            conn.commit()
            cur.close(); conn.close()
            return redirect(url_for("declaration"))
        except ValueError as ve:
            flash(str(ve))
            return render_template("upload.html")

    return render_template("upload.html")


@app.route("/declaration", methods=["GET", "POST"])
def declaration():
    mobile = session.get("verified_mobile")
    if not mobile:
        flash("Session expired. Please verify your mobile number again.")
        return redirect(url_for("apply"))

    conn = db.get_db()
    cur = conn.cursor()
    draft = services.get_citizen_draft(cur, mobile)
    data = draft["draft_data"]
    doc_ref = draft["doc_ref"]

    doc_name = None
    doc_path = ""
    if doc_ref:
        doc = services.get_document_by_ref(cur, mobile, doc_ref)
        if doc:
            doc_name = doc[2]
            doc_path = doc[3]

    if request.method == "POST":
        # Server-side declaration enforcement
        accepted = request.form.get("declaration_accepted") in ("1", "true", "on", "yes")
        if not accepted:
            flash("You must agree to the statutory declaration to submit your application.")
            cur.close(); conn.close()
            return redirect(url_for("declaration"))

        success, msg, res = services.submit_citizen_application(
            cur, mobile,
            declaration_accepted=True,
            draft_version=draft["version"],
            actor=f"citizen:{mobile}"
        )
        if not success:
            conn.rollback()
            cur.close(); conn.close()
            flash("Submission could not be completed: " + msg)
            return redirect(url_for("declaration"))

        conn.commit()
        app_no = res["application_no"]
        new_id = res["id"]
        cur.close(); conn.close()

        # Set authenticated citizen session
        session.clear()
        session["logged_in"] = True
        session["portal_mobile"] = mobile

        send_sms(mobile, "Sewa Setu: application %s received. Track at the status portal "
                         "with mobile no. and password (DOB as DDMMYYYY)." % app_no)
        return render_template("confirmation.html", app_no=app_no, app_id=new_id)

    errors, _ = services.validate_application_data(data, doc_path=doc_path)
    cur.close(); conn.close()
    return render_template("declaration.html", data=data, errors=errors, doc_name=doc_name)


# ---------------------------------------------------------------------------
# Status Portal
# ---------------------------------------------------------------------------

@app.route("/status", methods=["GET", "POST"])
def status_login():
    if request.method == "POST":
        mobile = request.form.get("mobile", "").strip()
        password = request.form.get("password", "")

        conn = db.get_db()
        cur = conn.cursor()
        p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
        cur.execute(f"SELECT password_hash FROM portal_users WHERE mobile = {p}", (mobile,))
        row = cur.fetchone()
        cur.close(); conn.close()

        if row and secrets.compare_digest(row[0], services.hash_password(password)):
            session.clear()
            session["logged_in"] = True
            session["portal_mobile"] = mobile

            conn = db.get_db()
            cur = conn.cursor()
            cur.execute(f"SELECT id FROM applications WHERE mobile = {p} ORDER BY submitted_at DESC LIMIT 1", (mobile,))
            r = cur.fetchone()
            cur.close(); conn.close()
            if r:
                return redirect(url_for("view_application", app_id=r[0]))
            flash("No application found for this mobile number.")
            return redirect(url_for("status_login"))

        flash("Mobile number or password is incorrect. The password is your date of birth as DDMMYYYY.")

    return render_template("status_login.html")


@app.route("/application/<int:app_id>")
def view_application(app_id):
    if not session.get("logged_in") or not session.get("portal_mobile"):
        flash("Please login to view application status.")
        return redirect(url_for("status_login"))

    mobile = session.get("portal_mobile")
    conn = db.get_db()
    cur = conn.cursor()
    p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
    cur.execute(
        f"""SELECT application_no, applicant_name, mobile, dob, village, block,
                   bank_account, ifsc, status, submitted_at, decided_at
            FROM applications WHERE id = {p} AND mobile = {p}""",
        (app_id, mobile)
    )
    row = cur.fetchone()
    cur.close(); conn.close()
    if not row:
        abort(404)
    return render_template("application.html", a=row, app_id=app_id)


@app.route("/application/<int:app_id>/withdraw", methods=["POST"])
def withdraw_application(app_id):
    if not session.get("logged_in") or not session.get("portal_mobile"):
        flash("Please login to manage your application.")
        return redirect(url_for("status_login"))

    mobile = session["portal_mobile"]
    conn = db.get_db()
    cur = conn.cursor()
    success, msg = services.withdraw_citizen_application(cur, mobile, app_id=app_id, actor=f"citizen:{mobile}")
    if success:
        conn.commit()
        flash(msg)
    else:
        conn.rollback()
        flash(msg)
    cur.close(); conn.close()
    return redirect(url_for("view_application", app_id=app_id))


@app.route("/ack/<int:app_id>.pdf")
def ack_pdf(app_id):
    if not session.get("admin"):
        mobile = session.get("portal_mobile")
        if not mobile:
            abort(403)
        conn0 = db.get_db(); c0 = conn0.cursor()
        p = "%s" if c0.__class__.__module__ != 'sqlite3' else "?"
        c0.execute(f"SELECT 1 FROM applications WHERE id = {p} AND mobile = {p}", (app_id, mobile))
        owned = c0.fetchone()
        c0.close(); conn0.close()
        if not owned:
            abort(403)

    conn = db.get_db()
    cur = conn.cursor()
    pdf_bytes = services.generate_unicode_acknowledgment_pdf(cur, app_id)
    cur.close(); conn.close()

    if not pdf_bytes:
        abort(404)

    return send_file(io.BytesIO(pdf_bytes), mimetype="application/pdf",
                     download_name=f"acknowledgment_{app_id}.pdf")


@app.route("/status/reset", methods=["GET", "POST"])
def reset_password():
    if request.method == "POST":
        mobile = request.form.get("mobile", "").strip()
        conn = db.get_db()
        cur = conn.cursor()
        p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
        cur.execute(f"SELECT mobile FROM portal_users WHERE mobile = {p}", (mobile,))
        row = cur.fetchone()
        if row:
            cur.execute(f"SELECT dob FROM applications WHERE mobile = {p} LIMIT 1", (mobile,))
            r2 = cur.fetchone()
            if r2 and r2[0]:
                dob_val = r2[0] if isinstance(r2[0], (datetime, date)) else services.parse_dob(str(r2[0]))
                if dob_val:
                    newpass = dob_val.strftime("%d%m%Y")
                    cur.execute(f"UPDATE portal_users SET password_hash = {p} WHERE mobile = {p}",
                                (services.hash_password(newpass), mobile))
                    conn.commit()
                    send_sms(mobile, "Sewa Setu: your password has been reset to your date of birth (DDMMYYYY).")
        cur.close(); conn.close()
        flash("If the mobile number exists, the password has been reset and sent by SMS.")
    return render_template("reset.html")


# ---------------------------------------------------------------------------
# Departmental Admin / Officer Portal
# ---------------------------------------------------------------------------

@app.route("/admin", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        if (ADMIN_PASSWORD and request.form.get("username") == ADMIN_USERNAME and
                request.form.get("password") == ADMIN_PASSWORD):
            session.clear()
            session["logged_in"] = True
            session["admin"] = True
            session["admin_user"] = ADMIN_USERNAME
            return redirect(url_for("admin_dashboard"))
        flash("Invalid credentials.")
    return render_template("admin_login.html")


@app.route("/admin/dashboard")
def admin_dashboard():
    if not session.get("admin"):
        return redirect(url_for("admin_login"))

    conn = db.get_db()
    cur = conn.cursor()
    summary = services.officer_get_dashboard_summary(cur)
    cur.close(); conn.close()

    by_status = list(summary["status_counts"].items())
    by_block = list(summary["pending_by_block"].items())

    return render_template("admin_dashboard.html", by_status=by_status,
                           overdue=summary["overdue_applications"], by_block=by_block, sla=services.SLA_DAYS)


@app.route("/admin/applications")
def admin_list():
    if not session.get("admin"):
        return redirect(url_for("admin_login"))

    status = request.args.get("status", "PENDING")
    mobile = request.args.get("mobile", "").strip()
    try:
        page = max(1, int(request.args.get("page", 1)))
    except (ValueError, TypeError):
        page = 1

    conn = db.get_db()
    cur = conn.cursor()
    res = services.officer_list_applications(cur, status=status, mobile=mobile, page=page, limit=50)
    cur.close(); conn.close()

    return render_template("admin_list.html", rows=res["items"], status=status, page=page, mobile=mobile)


@app.route("/admin/application/<int:app_id>")
def admin_view(app_id):
    if not session.get("admin"):
        return redirect(url_for("admin_login"))

    conn = db.get_db()
    cur = conn.cursor()
    app_data = services.officer_get_application(cur, app_id=app_id)
    if not app_data:
        cur.close(); conn.close()
        abort(404)

    audit = services.officer_get_audit(cur, app_id)
    cur.close(); conn.close()

    # Convert audit to tuples for template compatibility
    audit_tuples = [(a["at"], a["action"], a["actor"], a["note"]) for a in audit]
    row_tuple = (
        app_data["application_no"], app_data["applicant_name"], app_data["mobile"],
        app_data["dob"], app_data["gender"], app_data["marital_status"], app_data["village"],
        app_data["block"], app_data["bank_account"], app_data["ifsc"], app_data["doc_path"],
        app_data["status"], app_data["submitted_at"], app_data["decided_at"], app_data["decided_by"]
    )
    return render_template("admin_view.html", a=row_tuple, app_id=app_id, audit=audit_tuples)


def _admin_decide(app_id, new_status, note):
    if not session.get("admin"):
        abort(403)
    actor = session.get("admin_user", ADMIN_USERNAME)
    conn = db.get_db()
    cur = conn.cursor()
    success, msg, res = services.officer_decide_application(cur, app_id, new_status, f"admin:{actor}", note)
    if success and res:
        conn.commit()
        flash(f"Application {res.get('application_no', app_id)} {new_status.lower()}.")
    else:
        conn.rollback()
        flash(msg)
    cur.close(); conn.close()
    return redirect(url_for("admin_view", app_id=app_id))


@app.route("/admin/approve/<int:app_id>", methods=["POST"])
def admin_approve(app_id):
    return _admin_decide(app_id, "APPROVED", request.form.get("note", ""))


@app.route("/admin/reject/<int:app_id>", methods=["POST"])
def admin_reject(app_id):
    return _admin_decide(app_id, "REJECTED", request.form.get("note", ""))


# Register OAuth blueprint
app.register_blueprint(oauth_blueprint)

# ---------------------------------------------------------------------------
# Evaluation Dashboard Route
# ---------------------------------------------------------------------------

@app.route("/eval-dashboard")
def eval_dashboard():
    from eval_results_loader import load_evaluation_summary
    summary = load_evaluation_summary()
    return render_template("eval_dashboard.html", summary=summary)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000, debug=False)
