"""The visitor's address for the per-address AI limit (app.llm.usage), behind a proxy or not.

``BARATIE_TRUSTED_PROXY_HOPS`` says how many proxies the service sits behind. 0 (the
default): the TCP peer is the visitor, and ``X-Forwarded-For`` is ignored. With ``n``
proxies, each appends the address it received the request from, so the ``n``-th entry
from the right of ``X-Forwarded-For`` is the visitor as the outermost trusted proxy saw
it; entries further left are whatever the client sent and are never used. A missing or
short header falls back to the TCP peer.

Uvicorn's own ``FORWARDED_ALLOW_IPS`` is left at its loopback default: trusting every
address there would take the leftmost entry, which any client can set.
"""

import ipaddress

from starlette.requests import Request

MAX_FORWARDED_ENTRIES = 32


def client_address(request: Request, trusted_hops: int) -> str | None:
    peer = request.client.host if request.client else None
    if trusted_hops <= 0:
        return peer
    values = request.headers.getlist("x-forwarded-for")
    entries = [part.strip() for value in values for part in value.split(",")]
    entries = [entry for entry in entries if entry][-MAX_FORWARDED_ENTRIES:]
    if len(entries) < trusted_hops:
        return peer
    candidate = entries[-trusted_hops]
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return peer
