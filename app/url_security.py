# -*- coding: utf-8 -*-
"""
URL safety validation to prevent SSRF and private-network abuse.
"""

import os
import socket
import ipaddress
from urllib.parse import urlparse


def is_safe_external_url(url: str):
    """
    Harden client metadata URL fetching against private-network access and SSRF.
    Rejects loopback, private RFC1918, link-local (169.254), and non-HTTPS schemes.
    """
    try:
        p = urlparse(url)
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
