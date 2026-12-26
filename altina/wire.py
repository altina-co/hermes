"""One JSON request at a time. No redirects, no proxies, and nothing from a request in an error."""

import http.client
import json
import ssl
from dataclasses import dataclass
from urllib.parse import urlsplit

ALTINA = "https://mcp.altina.co"
MAX_BYTES = 4 * 1024 * 1024


class NoAnswer(Exception):
    """No usable answer came back. The other side may still have acted on the request."""


@dataclass
class Reply:
    status: int
    data: dict
    retry_after: float | None = None


def altina_address(url, allow_loopback=False):
    """Only Altina's own address. The tests also pass a loopback one, and say so."""
    if url == ALTINA:
        return url
    parts = urlsplit(url)
    if (allow_loopback and parts.scheme == "http" and parts.hostname in ("127.0.0.1", "::1")
            and "@" not in parts.netloc):
        return url
    raise ValueError("not Altina's address")


def request(base, method, path, key=None, body=None, headers=None, timeout=10):
    """Send one request. http.client never follows a redirect, so a 3xx is just another status."""
    parts = urlsplit(base)
    if parts.scheme == "https":
        conn = http.client.HTTPSConnection(
            parts.hostname, parts.port, timeout=timeout, context=ssl.create_default_context())
    else:
        conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=timeout)
    headers = {"Accept": "application/json", **(headers or {})}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    payload = None
    if body is not None:
        payload = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    try:
        conn.request(method, path, payload, headers)
        response = conn.getresponse()
        raw = response.read(MAX_BYTES)
    except (OSError, http.client.HTTPException, ValueError):
        # "from None": http.client puts the header itself (the key) in some of its messages.
        raise NoAnswer("no answer") from None
    finally:
        conn.close()
    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        if response.status < 300:
            raise NoAnswer("unreadable answer")  # cut off on the way, for example
        data = {}
    return Reply(response.status, data, _seconds(response.getheader("Retry-After")))


def _seconds(value):
    return min(float(value), 3600.0) if value and value.isascii() and value.isdigit() else None
