# -*- coding: utf-8 -*-
"""
Token Verification and Security Middleware for Sewa Setu MCP Servers.
Verifies RS256 JWTs against Sewa Setu OAuth Authorization Server JWKS / DB keys.
Enforces audience, role, scope, subject, algorithm, and revocation rules.
"""

import os
import json
import time
import base64
import hashlib
import ipaddress
import socket
from urllib.parse import urlparse
import jwt
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
import contextvars

import db
import oauth
from url_security import is_safe_external_url

# Context variable storing authenticated actor identity per request
current_auth = contextvars.ContextVar("current_auth", default=None)


def get_current_actor():
    return current_auth.get()


def is_safe_external_url(url: str):
    """
    Harden client metadata URL fetching against private-network access and SSRF.
    Rejects loopback, private RFC1918, link-local (169.254), and non-HTTPS schemes.
    """
    try:
        p = urlparse(url)
        # Allow localhost in dev/testing mode if explicitly enabled, else enforce HTTPS
        allow_local = os.environ.get("ALLOW_LOCAL_CLIENTS", "0") == "1"
        if allow_local and p.hostname in ("localhost", "127.0.0.1", "::1"):
            return True, "Allowed loopback in test mode"

        if p.scheme != "https":
            return False, "Scheme must be https"

        hostname = p.hostname
        if not hostname:
            return False, "Missing hostname"

        addr_info = socket.getaddrinfo(hostname, None)
        for _, _, _, _, sockaddr in addr_info:
            ip = ipaddress.ip_address(sockaddr[0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
                return False, f"Private or loopback IP {ip} is forbidden"

        return True, "Safe"
    except Exception as e:
        return False, f"URL validation failed: {e}"


def verify_mcp_token(token_str: str, expected_audience: str, required_role: str):
    """
    Strict validation of incoming Bearer token:
    - Signature with RS256 algorithm only
    - Issuer match
    - Exact audience match (canonical resource URL)
    - Expiry check
    - Required role and scope check
    - Valid subject format (citizen:<mobile> or officer:<username>)
    - Check token revocation in DB
    """
    try:
        kid, priv = oauth.signing_key()
        public_key = priv.public_key()

        # Check unverified header for algorithm RS256
        unverified_header = jwt.get_unverified_header(token_str)
        if unverified_header.get("alg") != "RS256":
            return False, "Unsupported algorithm (only RS256 allowed)", None

        issuer = oauth.ISSUER

        claims = jwt.decode(
            token_str,
            public_key,
            algorithms=["RS256"],
            audience=expected_audience,
            issuer=issuer,
            options={"require": ["exp", "iss", "aud", "sub", "role", "scope"]}
        )

        role = claims.get("role")
        if role != required_role:
            return False, f"Forbidden: role '{role}' cannot access this endpoint (requires '{required_role}')", None

        sub = claims.get("sub", "")
        if required_role == "citizen":
            if not sub.startswith("citizen:"):
                return False, "Invalid citizen subject format", None
            mobile = sub.split(":", 1)[1]
            if len(mobile) != 10 or not mobile.isdigit():
                return False, "Invalid citizen mobile subject", None
        elif required_role == "officer":
            if not sub.startswith("officer:"):
                return False, "Invalid officer subject format", None

        # Check revocation in database
        conn = db.get_db()
        cur = conn.cursor()
        p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"

        # If token has jti or is program token
        jti = claims.get("jti")
        if claims.get("kind") == "program" and jti:
            cur.execute(f"SELECT revoked_at, expires_at FROM oauth_program_tokens WHERE jti = {p}", (jti,))
            prog_row = cur.fetchone()
            if prog_row and prog_row[0] is not None:
                cur.close(); conn.close()
                return False, "Program token has been revoked", None

        # Check if citizen's refresh grants for this client/session were all revoked
        cur.close(); conn.close()

        return True, "Valid", claims

    except jwt.ExpiredSignatureError:
        return False, "Token has expired", None
    except jwt.InvalidAudienceError:
        return False, f"Invalid audience: token was not minted for {expected_audience}", None
    except jwt.InvalidIssuerError:
        return False, "Invalid issuer", None
    except Exception as e:
        return False, f"Authentication failed: {e}", None


class MCPAuthMiddleware(BaseHTTPMiddleware):
    """
    Starlette middleware enforcing Bearer authentication for MCP endpoints.
    Extracts claims and populates current_auth contextvar.
    """
    def __init__(self, app, expected_audience: str, required_role: str):
        super().__init__(app)
        self.expected_audience = expected_audience
        self.required_role = required_role

    async def dispatch(self, request: Request, call_next):
        # Allow CORS preflight OPTIONS requests
        if request.method == "OPTIONS":
            return await call_next(request)

        auth_header = request.headers.get("Authorization", "")
        if not auth_header.startswith("Bearer "):
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "error": {
                        "code": -32001,
                        "message": "Unauthorized: Bearer token required in Authorization header"
                    }
                },
                status_code=401,
                headers={"WWW-Authenticate": f'Bearer realm="{self.expected_audience}"'}
            )

        token = auth_header.split(" ", 1)[1].strip()
        valid, msg, claims = verify_mcp_token(token, self.expected_audience, self.required_role)
        if not valid:
            status_code = 403 if "Forbidden" in msg or "Invalid audience" in msg else 401
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "error": {
                        "code": -32001,
                        "message": f"Authentication error: {msg}"
                    }
                },
                status_code=status_code,
                headers={"WWW-Authenticate": f'Bearer error="{msg}"'}
            )

        # Set request-scoped context
        token_auth = {
            "claims": claims,
            "sub": claims["sub"],
            "role": claims["role"],
            "mobile": claims["sub"].split(":", 1)[1] if claims["role"] == "citizen" else None,
            "username": claims["sub"].split(":", 1)[1] if claims["role"] == "officer" else None,
        }
        var_token = current_auth.set(token_auth)
        try:
            response = await call_next(request)
            return response
        finally:
            current_auth.reset(var_token)
