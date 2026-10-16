# -*- coding: utf-8 -*-
"""
Sewa Setu as an OAuth 2.1 authorization server.

Refactored to:
- Use shared db and services modules
- Harden client metadata URL fetching against SSRF, private-network access, and redirects
- Enforce strict audience (resource indicators RFC 8707) and distinct canonical URLs
- Strictly rotate refresh tokens within absolute session window
- Validate redirect URIs and prevent code reuse
- Invalidate revoked tokens across authorization checks
"""

import os
import json
import time
import base64
import hashlib
import secrets
from datetime import datetime, timedelta
from urllib.parse import urlencode, urlparse

import jwt
import requests as http
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from flask import (Blueprint, request, jsonify, redirect, render_template, session,
                   flash, url_for, abort)

import db
import services
from url_security import is_safe_external_url

oauth = Blueprint("oauth", __name__)

ISSUER = os.environ.get("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/")
SESSION = {
    "citizen": {"access": 20 * 60, "session": 2 * 3600},
    "officer": {"access": 30 * 60, "session": 8 * 3600},
}
CODE_TTL = 300
SCOPES = {
    "citizen": "act for you on the Old Age Pension portal: check eligibility, apply, see and manage your own application",
    "officer": "act as a block officer: see applications in the queue, verify them, record approve/reject decisions",
}

ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "admin")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")

_KEY_CACHE = {}


def _b64url(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def signing_key():
    if "priv" in _KEY_CACHE:
        return _KEY_CACHE["kid"], _KEY_CACHE["priv"]
    conn = db.get_db()
    cur = conn.cursor()
    p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
    cur.execute("SELECT kid, private_pem FROM oauth_keys ORDER BY created_at ASC LIMIT 1")
    row = cur.fetchone()
    if not row:
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = key.private_bytes(serialization.Encoding.PEM,
                                serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()).decode("ascii")
        kid = secrets.token_hex(8)
        cur.execute(f"INSERT INTO oauth_keys (kid, private_pem, created_at) VALUES ({p}, {p}, {p})",
                    (kid, pem, services.now_ist()))
        conn.commit()
        cur.execute("SELECT kid, private_pem FROM oauth_keys ORDER BY created_at ASC LIMIT 1")
        row = cur.fetchone()
    cur.close(); conn.close()
    _KEY_CACHE["kid"] = row[0]
    _KEY_CACHE["priv"] = serialization.load_pem_private_key(row[1].encode("ascii"), password=None)
    return _KEY_CACHE["kid"], _KEY_CACHE["priv"]


def public_jwks():
    kid, priv = signing_key()
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(priv.public_key()))
    jwk.update({"kid": kid, "alg": "RS256", "use": "sig"})
    return {"keys": [jwk]}


def mint_access_token(subject, role, scope, audience, client_id, ttl=None, kind="access",
                      session_ends=None):
    kid, priv = signing_key()
    now = int(time.time())
    if ttl is None:
        ttl = SESSION[role]["access"]
    exp = now + ttl
    if session_ends:
        exp = min(exp, int(session_ends.timestamp()))
    claims = {
        "iss": ISSUER, "sub": subject, "aud": audience, "scope": scope, "role": role,
        "client_id": client_id, "iat": now, "exp": exp, "jti": secrets.token_hex(12),
        "kind": kind,
    }
    if session_ends:
        claims["session_ends"] = int(session_ends.timestamp())
    return jwt.encode(claims, priv, algorithm="RS256", headers={"kid": kid}), claims


def verify_token(token, audience):
    kid, priv = signing_key()
    try:
        return jwt.decode(token, priv.public_key(), algorithms=["RS256"],
                          audience=audience, issuer=ISSUER)
    except jwt.PyJWTError:
        return None


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------

@oauth.get("/.well-known/oauth-authorization-server")
def as_metadata():
    return jsonify({
        "issuer": ISSUER,
        "authorization_endpoint": ISSUER + "/oauth/authorize",
        "token_endpoint": ISSUER + "/oauth/token",
        "registration_endpoint": ISSUER + "/oauth/register",
        "jwks_uri": ISSUER + "/.well-known/jwks.json",
        "revocation_endpoint": ISSUER + "/oauth/revoke",
        "scopes_supported": list(SCOPES),
        "response_types_supported": ["code"],
        "response_modes_supported": ["query"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none", "client_secret_post"],
        "authorization_response_iss_parameter_supported": True,
        "client_id_metadata_document_supported": True,
        "service_documentation": ISSUER + "/about",
    })


@oauth.get("/.well-known/jwks.json")
def jwks():
    return jsonify(public_jwks())


@oauth.after_app_request
def _cors(resp):
    if request.path.startswith("/.well-known/") or request.path.startswith("/oauth/"):
        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Access-Control-Allow-Headers"] = "*"
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return resp


# ---------------------------------------------------------------------------
# Clients & SSRF-Protected Registration
# ---------------------------------------------------------------------------

LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "[::1]", "::1")


def redirect_allowed(registered, uri):
    if uri in registered:
        return True
    try:
        u = urlparse(uri)
    except ValueError:
        return False
    if u.scheme != "http" or u.hostname not in LOOPBACK_HOSTS:
        return False
    for r in registered:
        rp = urlparse(r)
        if rp.scheme == "http" and rp.hostname in LOOPBACK_HOSTS and rp.path == u.path \
                and rp.query == u.query and rp.hostname == u.hostname:
            return True
    return False


def load_client(client_id):
    conn = db.get_db()
    cur = conn.cursor()
    p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
    cur.execute(f"SELECT client_id, client_name, redirect_uris, secret_hash, kind, fetched_at FROM oauth_clients WHERE client_id = {p}", (client_id,))
    row = cur.fetchone()
    if row:
        redirects = json.loads(row[2]) if isinstance(row[2], str) else row[2]
        cur.close(); conn.close()
        return {"client_id": row[0], "client_name": row[1], "redirect_uris": redirects,
                "secret_hash": row[3], "kind": row[4]}

    # Client ID metadata document URL
    safe, msg = is_safe_external_url(client_id)
    if not safe:
        cur.close(); conn.close()
        return None

    try:
        doc = http.get(client_id, timeout=4, allow_redirects=False, headers={"Accept": "application/json"}).json()
    except Exception:
        cur.close(); conn.close()
        return None

    if doc.get("client_id") != client_id or not isinstance(doc.get("redirect_uris"), list):
        cur.close(); conn.close()
        return None

    uris_json = json.dumps(doc["redirect_uris"])
    cur.execute(
        f"""INSERT INTO oauth_clients (client_id, client_name, redirect_uris, secret_hash, kind, created_at, fetched_at)
           VALUES ({p}, {p}, {p}, NULL, 'cimd', {p}, {p})
           ON CONFLICT (client_id) DO UPDATE SET client_name = EXCLUDED.client_name,
           redirect_uris = EXCLUDED.redirect_uris, fetched_at = EXCLUDED.fetched_at""" if cur.__class__.__module__ != 'sqlite3' else
        f"""INSERT OR REPLACE INTO oauth_clients (client_id, client_name, redirect_uris, secret_hash, kind, created_at, fetched_at)
           VALUES (?, ?, ?, NULL, 'cimd', ?, ?)""",
        (client_id, doc.get("client_name", client_id), uris_json, services.now_ist(), services.now_ist())
    )
    conn.commit()
    cur.close(); conn.close()
    return {"client_id": client_id, "client_name": doc.get("client_name", client_id),
            "redirect_uris": doc["redirect_uris"], "secret_hash": None, "kind": "cimd"}


@oauth.post("/oauth/register")
def register():
    body = request.get_json(silent=True) or {}
    uris = body.get("redirect_uris")
    if not isinstance(uris, list) or not uris or not all(isinstance(u, str) for u in uris):
        return jsonify({"error": "invalid_redirect_uri",
                        "error_description": "redirect_uris must be a non-empty list"}), 400
    for u in uris:
        p = urlparse(u)
        if p.scheme not in ("https", "http") or (p.scheme == "http" and p.hostname not in ("localhost", "127.0.0.1")):
            return jsonify({"error": "invalid_redirect_uri",
                            "error_description": "redirect URIs must be https, or http on localhost"}), 400
    method = body.get("token_endpoint_auth_method", "none")
    if method not in ("none", "client_secret_post"):
        return jsonify({"error": "invalid_client_metadata",
                        "error_description": "token_endpoint_auth_method must be none or client_secret_post"}), 400
    client_id = "ssc_" + secrets.token_urlsafe(16)
    secret = secrets.token_urlsafe(32) if method == "client_secret_post" else None

    conn = db.get_db()
    cur = conn.cursor()
    p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
    cur.execute(
        f"INSERT INTO oauth_clients (client_id, client_name, redirect_uris, secret_hash, kind, created_at, fetched_at) VALUES ({p}, {p}, {p}, {p}, 'dcr', {p}, {p})",
        (client_id, (body.get("client_name") or "Unnamed application")[:100], json.dumps(uris),
         hashlib.sha256(secret.encode()).hexdigest() if secret else None,
         services.now_ist(), services.now_ist())
    )
    conn.commit()
    cur.close(); conn.close()

    out = {
        "client_id": client_id, "client_name": body.get("client_name", "Unnamed application"),
        "redirect_uris": uris, "token_endpoint_auth_method": method,
        "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
        "client_id_issued_at": int(time.time()),
    }
    if secret:
        out["client_secret"] = secret
        out["client_secret_expires_at"] = 0
    return jsonify(out), 201


# ---------------------------------------------------------------------------
# Authorization Flow
# ---------------------------------------------------------------------------

def _err_redirect(redirect_uri, state, error, desc):
    q = {"error": error, "error_description": desc, "iss": ISSUER}
    if state:
        q["state"] = state
    return redirect(redirect_uri + ("&" if "?" in redirect_uri else "?") + urlencode(q))


def _load_request(rid):
    conn = db.get_db()
    cur = conn.cursor()
    p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
    cur.execute(f"SELECT id, params, subject, role, pending_mobile, created_at FROM oauth_requests WHERE id = {p}", (rid,))
    row = cur.fetchone()
    cur.close(); conn.close()
    if not row:
        return None
    created = row[5] if isinstance(row[5], datetime) else datetime.fromisoformat(row[5])
    if (services.now_ist() - created).total_seconds() > 900:
        return None
    params = json.loads(row[1]) if isinstance(row[1], str) else row[1]
    return {"id": row[0], "params": params, "subject": row[2], "role": row[3],
            "pending_mobile": row[4]}


def _update_request(rid, **cols):
    conn = db.get_db()
    cur = conn.cursor()
    p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
    sets = ", ".join(f"{k} = {p}" for k in cols)
    cur.execute(f"UPDATE oauth_requests SET {sets} WHERE id = {p}", list(cols.values()) + [rid])
    conn.commit()
    cur.close(); conn.close()


@oauth.get("/oauth/authorize")
def authorize():
    q = request.args
    client_id = q.get("client_id", "")
    redirect_uri = q.get("redirect_uri", "")
    client = load_client(client_id) if client_id else None
    if not client:
        return render_template("oauth_error.html", error="Unknown application",
                               detail="client_id is not registered and is not a valid client metadata URL."), 400
    if not redirect_allowed(client["redirect_uris"], redirect_uri):
        return render_template("oauth_error.html", error="Bad redirect URI",
                               detail="redirect_uri is not one the application registered."), 400
    state = q.get("state")
    if q.get("response_type") != "code":
        return _err_redirect(redirect_uri, state, "unsupported_response_type", "only code is supported")
    if q.get("code_challenge_method", "S256") != "S256" or not q.get("code_challenge"):
        return _err_redirect(redirect_uri, state, "invalid_request", "PKCE with S256 is required")

    scopes = [s for s in (q.get("scope") or "citizen").split() if s]
    unknown = [s for s in scopes if s not in SCOPES]
    if unknown or len(scopes) != 1:
        return _err_redirect(redirect_uri, state, "invalid_scope", "request exactly one of: " + ", ".join(SCOPES))

    role = scopes[0]
    # Set canonical resource default according to role
    if role == "citizen":
        default_resource = ISSUER + "/citizen/mcp"
    else:
        default_resource = ISSUER + "/officer/mcp"
    resource = q.get("resource") or default_resource

    rid = secrets.token_urlsafe(24)
    params = {
        "client_id": client_id, "client_name": client["client_name"], "redirect_uri": redirect_uri,
        "state": state, "code_challenge": q["code_challenge"], "scope": role,
        "resource": resource,
    }
    conn = db.get_db()
    cur = conn.cursor()
    p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
    cur.execute(f"INSERT INTO oauth_requests (id, params, role, created_at) VALUES ({p}, {p}, {p}, {p})",
                (rid, json.dumps(params), role, services.now_ist()))
    conn.commit()
    cur.close(); conn.close()
    return redirect(url_for("oauth.login", rid=rid))


@oauth.route("/oauth/login", methods=["GET", "POST"])
def login():
    rid = request.args.get("rid", "")
    req = _load_request(rid)
    if not req:
        return render_template("oauth_error.html", error="Request expired",
                               detail="Please start again from your application."), 400
    role = req["role"]
    if request.method == "POST":
        if role == "citizen":
            if request.form.get("otp"):
                mobile = req["pending_mobile"] or ""
                code = request.form.get("otp", "").strip()
                conn = db.get_db()
                cur = conn.cursor()
                p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
                cur.execute(f"SELECT id, code, created_at FROM otps WHERE mobile = {p} ORDER BY id DESC LIMIT 1",
                            (mobile,))
                row = cur.fetchone()
                if row and secrets.compare_digest(row[1], code):
                    otp_id, _, created_at = row
                    created = created_at if isinstance(created_at, datetime) else datetime.fromisoformat(created_at)
                    if (services.now_ist() - created).total_seconds() <= services.config.getint("app", "otp_validity_seconds", fallback=300):
                        # Invalidate OTP immediately
                        cur.execute(f"DELETE FROM otps WHERE id = {p}", (otp_id,))
                        conn.commit()
                        cur.close(); conn.close()
                        _update_request(rid, subject="citizen:" + mobile)
                        return redirect(url_for("oauth.consent", rid=rid))
                cur.close(); conn.close()
                flash("Invalid or expired OTP.")
            else:
                mobile = request.form.get("mobile", "").strip()
                if len(mobile) != 10 or not mobile.isdigit():
                    flash("Please enter a valid 10-digit mobile number.")
                else:
                    code = "%06d" % secrets.randbelow(1000000)
                    conn = db.get_db()
                    cur = conn.cursor()
                    p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
                    cur.execute(f"INSERT INTO otps (mobile, code, created_at) VALUES ({p}, {p}, {p})",
                                (mobile, code, services.now_ist()))
                    conn.commit()
                    cur.close(); conn.close()

                    try:
                        http.post(services.SMS_GATEWAY_URL + "/api/send",
                                  json={"to": mobile, "text": "Your Sewa Setu OTP is %s. Valid for 5 minutes." % code}, timeout=5)
                    except Exception:
                        pass
                    _update_request(rid, pending_mobile=mobile)
                    req["pending_mobile"] = mobile
        else:
            if (ADMIN_PASSWORD and request.form.get("username") == ADMIN_USERNAME and
                    request.form.get("password") == ADMIN_PASSWORD):
                _update_request(rid, subject="officer:" + ADMIN_USERNAME)
                return redirect(url_for("oauth.consent", rid=rid))
            flash("Invalid credentials.")

    return render_template("oauth_login.html", rid=rid, role=role,
                           client_name=req["params"]["client_name"],
                           pending_mobile=req["pending_mobile"])


@oauth.route("/oauth/consent", methods=["GET", "POST"])
def consent():
    rid = request.args.get("rid", "")
    req = _load_request(rid)
    if not req or not req["subject"]:
        return render_template("oauth_error.html", error="Request expired",
                               detail="Please start again from your application."), 400
    p = req["params"]
    if request.method == "POST":
        if request.form.get("decision") != "allow":
            _update_request(rid, subject=None)
            return _err_redirect(p["redirect_uri"], p["state"], "access_denied", "the user declined")

        code = secrets.token_urlsafe(32)
        conn = db.get_db()
        cur = conn.cursor()
        pl = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
        cur.execute(
            f"INSERT INTO oauth_codes (code_hash, client_id, redirect_uri, scope, code_challenge, resource, subject, role, created_at) VALUES ({pl}, {pl}, {pl}, {pl}, {pl}, {pl}, {pl}, {pl}, {pl})",
            (hashlib.sha256(code.encode()).hexdigest(), p["client_id"], p["redirect_uri"],
             p["scope"], p["code_challenge"], p["resource"], req["subject"], req["role"],
             services.now_ist())
        )
        cur.execute(f"DELETE FROM oauth_requests WHERE id = {pl}", (rid,))
        conn.commit()
        cur.close(); conn.close()

        q = {"code": code, "iss": ISSUER}
        if p["state"]:
            q["state"] = p["state"]
        return redirect(p["redirect_uri"] + ("&" if "?" in p["redirect_uri"] else "?") + urlencode(q))

    who = req["subject"].split(":", 1)[1]
    hours = SESSION[req["role"]]["session"] // 3600
    return render_template("oauth_consent.html", rid=rid, client_name=p["client_name"],
                           scope=p["scope"], scope_text=SCOPES[p["scope"]], who=who,
                           role=req["role"], resource=p["resource"], session_hours=hours)


# ---------------------------------------------------------------------------
# Token Endpoint with Strict Grant Validation & Rotation
# ---------------------------------------------------------------------------

def _token_error(error, desc, status=400):
    return jsonify({"error": error, "error_description": desc}), status


def _issue(subject, role, scope, audience, client_id, session_ends=None, client_name=""):
    if session_ends is None:
        session_ends = services.now_ist() + timedelta(seconds=SESSION[role]["session"])
    access, claims = mint_access_token(subject, role, scope, audience, client_id, session_ends=session_ends)
    refresh = secrets.token_urlsafe(32)

    conn = db.get_db()
    cur = conn.cursor()
    p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
    cur.execute(
        f"INSERT INTO oauth_refresh_tokens (token_hash, client_id, client_name, subject, role, scope, resource, created_at, expires_at) VALUES ({p}, {p}, {p}, {p}, {p}, {p}, {p}, {p}, {p})",
        (hashlib.sha256(refresh.encode()).hexdigest(), client_id, client_name, subject, role,
         scope, audience, services.now_ist(), session_ends)
    )
    conn.commit()
    cur.close(); conn.close()

    return jsonify({
        "access_token": access,
        "token_type": "Bearer",
        "expires_in": claims["exp"] - int(time.time()),
        "refresh_token": refresh,
        "scope": scope,
        "session_ends": session_ends.isoformat(timespec="seconds")
    })


@oauth.post("/oauth/token")
def token():
    f = request.form
    grant = f.get("grant_type")
    client_id = f.get("client_id", "")
    client = load_client(client_id) if client_id else None
    if not client:
        return _token_error("invalid_client", "unknown client", 401)

    if client["secret_hash"]:
        given = f.get("client_secret", "")
        if not secrets.compare_digest(hashlib.sha256(given.encode()).hexdigest(), client["secret_hash"]):
            return _token_error("invalid_client", "client authentication failed", 401)

    if grant == "authorization_code":
        code = f.get("code", "")
        verifier = f.get("code_verifier", "")
        conn = db.get_db()
        cur = conn.cursor()
        p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"

        code_hash = hashlib.sha256(code.encode()).hexdigest()
        cur.execute(f"SELECT client_id, redirect_uri, scope, code_challenge, resource, subject, role, created_at FROM oauth_codes WHERE code_hash = {p}", (code_hash,))
        row = cur.fetchone()
        if not row:
            cur.close(); conn.close()
            return _token_error("invalid_grant", "code is unknown or already used")

        # Invalidate code immediately (single-use)
        cur.execute(f"DELETE FROM oauth_codes WHERE code_hash = {p}", (code_hash,))
        conn.commit()
        cur.close(); conn.close()

        c_client, c_redirect, c_scope, c_challenge, c_resource, subject, role, created = row
        if c_client != client_id:
            return _token_error("invalid_grant", "code was issued to a different client")
        if f.get("redirect_uri") and f.get("redirect_uri") != c_redirect:
            return _token_error("invalid_grant", "redirect_uri mismatch")

        created_dt = created if isinstance(created, datetime) else datetime.fromisoformat(created)
        if (services.now_ist() - created_dt).total_seconds() > CODE_TTL:
            return _token_error("invalid_grant", "code expired")
        if not verifier or _b64url(hashlib.sha256(verifier.encode()).digest()) != c_challenge:
            return _token_error("invalid_grant", "PKCE verification failed")
        if f.get("resource") and f.get("resource") != c_resource:
            return _token_error("invalid_target", "resource differs from the authorization request")

        return _issue(subject, role, c_scope, c_resource, client_id, client_name=client["client_name"])

    if grant == "refresh_token":
        rt = f.get("refresh_token", "")
        conn = db.get_db()
        cur = conn.cursor()
        p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"

        rt_hash = hashlib.sha256(rt.encode()).hexdigest()
        cur.execute(f"SELECT client_id, subject, role, scope, resource, expires_at, client_name FROM oauth_refresh_tokens WHERE token_hash = {p} AND revoked_at IS NULL AND expires_at > {p}",
                    (rt_hash, services.now_ist()))
        row = cur.fetchone()
        if not row:
            cur.close(); conn.close()
            return _token_error("invalid_grant", "refresh token is invalid, expired or revoked; the person must sign in again")

        # Revoke current token on rotation
        cur.execute(f"UPDATE oauth_refresh_tokens SET revoked_at = {p} WHERE token_hash = {p}", (services.now_ist(), rt_hash))
        conn.commit()
        cur.close(); conn.close()

        c_client, subject, role, scope, resource, session_ends, client_name = row
        if c_client != client_id:
            return _token_error("invalid_grant", "refresh token was issued to a different client")
        if f.get("resource") and f.get("resource") != resource:
            return _token_error("invalid_target", "resource differs from original grant")

        s_ends = session_ends if isinstance(session_ends, datetime) else datetime.fromisoformat(session_ends)
        return _issue(subject, role, scope, resource, client_id, session_ends=s_ends, client_name=client_name)

    return _token_error("unsupported_grant_type", "use authorization_code or refresh_token")


@oauth.post("/oauth/revoke")
def revoke():
    tok = request.form.get("token", "")
    conn = db.get_db()
    cur = conn.cursor()
    p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
    cur.execute(f"UPDATE oauth_refresh_tokens SET revoked_at = {p} WHERE token_hash = {p} AND revoked_at IS NULL",
                (services.now_ist(), hashlib.sha256(tok.encode()).hexdigest()))
    conn.commit()
    cur.close(); conn.close()
    return ("", 200)


def _revoke_grants(subject, token_hash=None):
    conn = db.get_db()
    cur = conn.cursor()
    p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
    if token_hash:
        cur.execute(f"UPDATE oauth_refresh_tokens SET revoked_at = {p} WHERE subject = {p} AND token_hash = {p} AND revoked_at IS NULL",
                    (services.now_ist(), subject, token_hash))
    else:
        cur.execute(f"UPDATE oauth_refresh_tokens SET revoked_at = {p} WHERE subject = {p} AND revoked_at IS NULL",
                    (services.now_ist(), subject))
    n = cur.rowcount
    conn.commit()
    cur.close(); conn.close()
    return n


def _active_grants(subject):
    conn = db.get_db()
    cur = conn.cursor()
    p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
    cur.execute(f"SELECT token_hash, client_name, client_id, created_at, expires_at FROM oauth_refresh_tokens WHERE subject = {p} AND revoked_at IS NULL AND expires_at > {p} ORDER BY created_at DESC",
                (subject, services.now_ist()))
    rows = cur.fetchall()
    cur.close(); conn.close()
    return rows


@oauth.route("/status/connections", methods=["GET", "POST"])
def citizen_connections():
    if not session.get("logged_in") or not session.get("portal_mobile"):
        flash("Please login to manage connected applications.")
        return redirect(url_for("status_login"))
    subject = "citizen:" + session["portal_mobile"]
    if request.method == "POST":
        n = _revoke_grants(subject, request.form.get("token_hash") or None)
        flash("%d sign-in(s) ended." % n)
        return redirect(url_for("oauth.citizen_connections"))
    return render_template("connections.html", rows=_active_grants(subject), who=session["portal_mobile"],
                           post_url=url_for("oauth.citizen_connections"))


@oauth.route("/admin/tokens", methods=["GET", "POST"])
def admin_tokens():
    if not session.get("admin"):
        return redirect(url_for("admin_login"))
    issued = None
    if request.method == "POST" and not request.form.get("revoke_subject"):
        label = (request.form.get("label") or "program").strip()[:100]
        audience = (request.form.get("audience") or "").strip() or (ISSUER + "/officer/mcp")
        days = max(1, min(int(request.form.get("days") or 90), 365))
        subject = "officer:" + session.get("admin_user", ADMIN_USERNAME)
        issued, claims = mint_access_token(subject, "officer", "officer", audience,
                                           "admin-issued", ttl=days * 86400, kind="program")
        conn = db.get_db()
        cur = conn.cursor()
        p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"
        cur.execute(
            f"INSERT INTO oauth_program_tokens (jti, label, subject, audience, issued_by, created_at, expires_at) VALUES ({p}, {p}, {p}, {p}, {p}, {p}, {p})",
            (claims["jti"], label, subject, audience, session.get("admin_user", ADMIN_USERNAME),
             services.now_ist(), datetime.fromtimestamp(claims["exp"]))
        )
        conn.commit()
        cur.close(); conn.close()

    if request.method == "POST" and request.form.get("revoke_subject"):
        n = _revoke_grants(request.form["revoke_subject"], request.form.get("token_hash") or None)
        flash("%d officer sign-in(s) ended." % n)

    conn = db.get_db()
    cur = conn.cursor()
    cur.execute("SELECT label, subject, audience, issued_by, created_at, expires_at FROM oauth_program_tokens ORDER BY id DESC LIMIT 20")
    rows = cur.fetchall()
    cur.execute("SELECT client_name, kind, created_at FROM oauth_clients ORDER BY id DESC LIMIT 20")
    clients = cur.fetchall()
    cur.close(); conn.close()
    grants = _active_grants("officer:" + session.get("admin_user", ADMIN_USERNAME))
    return render_template("admin_tokens.html", token=issued, rows=rows, clients=clients, issuer=ISSUER,
                           grants=grants, subject="officer:" + session.get("admin_user", ADMIN_USERNAME))
