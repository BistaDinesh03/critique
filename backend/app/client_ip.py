"""Shared trusted client-IP resolution for rate limiting and IP hashing."""

import ipaddress

from fastapi import Request


def get_client_ip(request: Request) -> str:
    """Return the best available client IP for rate limiting and IP hashing.

    Prefers the ``CF-Connecting-IP`` header, which Cloudflare sets on proxied
    requests and which clients cannot spoof when the origin is only reachable
    through Cloudflare. The header is trusted only when it parses as a literal
    IP address; malformed values are ignored. Falls back to the TCP peer IP.

    Deliberately ignores ``X-Forwarded-For`` and ``X-Real-IP``: Render appends
    to the forwarded-for header rather than stripping it, so trusting either
    would allow rate-limit and duplicate-detection bypass by rotation.
    """
    cf_ip = (request.headers.get("cf-connecting-ip") or "").strip()
    if cf_ip:
        try:
            ipaddress.ip_address(cf_ip)
            return cf_ip
        except ValueError:
            pass
    return request.client.host if request.client else "unknown"
