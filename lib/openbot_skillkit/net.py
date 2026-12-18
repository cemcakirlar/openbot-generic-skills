"""Small standard-library HTTP/JSON client.

GET is for queries; POST and the other write methods are for actions. Errors
name the method and path only, never request headers, so an API key placed in
``x-api-key`` cannot leak through an exception. Redirects are refused so the
client never forwards that header to another host.
"""

from __future__ import annotations

import ipaddress
import json
import socket
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Mapping
from urllib.parse import urlsplit


class NetError(RuntimeError):
    """Network or reply-format failure."""


class HttpError(NetError):
    def __init__(self, target: str, status: int, body: str = ""):
        self.target = target
        self.status = int(status)
        self.body = body
        detail = f" {body}" if body else ""
        super().__init__(f"{target}: HTTP {self.status}{detail}")


class UnreachableError(NetError):
    def __init__(self, target: str, reason: object):
        self.target = target
        self.reason = str(reason)
        super().__init__(f"{target}: unreachable ({self.reason})")


def normalise_url(value: object) -> str:
    """Return a clean http(s) base URL, or an empty string when invalid."""
    if not isinstance(value, str):
        return ""
    raw = value.strip()
    if not raw or any(ch.isspace() for ch in raw):
        return ""
    try:
        parts = urlsplit(raw)
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not parts.netloc or not parts.hostname:
        return ""
    if parts.username or parts.password or parts.query or parts.fragment:
        return ""
    host = parts.hostname.lower()
    if host != "localhost" and "." not in host and ":" not in host:
        return ""
    return raw.rstrip("/")


class _RefuseRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect refused", headers, fp)


_DEFAULT_OPENER = urllib.request.build_opener(_RefuseRedirect)
_OPENER = _DEFAULT_OPENER
_DIRECT_OPENER = urllib.request.build_opener(_RefuseRedirect, urllib.request.ProxyHandler({}))


def _is_loopback_host(hostname: str | None) -> bool:
    if not hostname:
        return False
    host = hostname.strip().lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def open_url(
    request: urllib.request.Request,
    *,
    timeout: float = 30,
    direct: bool = False,
):
    """Open ``request`` using the redirect-refusing opener (bypassing proxy on loopback)."""
    parts = urlsplit(request.full_url)
    use_direct = direct or _is_loopback_host(parts.hostname)
    opener = _DIRECT_OPENER if (_OPENER is _DEFAULT_OPENER and use_direct) else _OPENER
    return opener.open(request, timeout=timeout)


def request_json(
    method: str,
    url: str,
    *,
    params: Mapping[str, Any] | None = None,
    payload: Any = None,
    headers: Mapping[str, str] | None = None,
    timeout: float = 30,
    direct: bool = False,
) -> Any:
    verb = method.upper().strip()
    if verb not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
        raise ValueError(f"unsupported HTTP method: {method!r}")
    if params:
        clean = {key: value for key, value in params.items() if value is not None}
        if clean:
            separator = "&" if "?" in url else "?"
            url = url + separator + urllib.parse.urlencode(clean)
    if payload is not None and verb == "GET":
        raise ValueError("GET requests cannot carry a payload")

    request_headers: dict[str, str] = {"accept": "application/json"}
    for key, value in (headers or {}).items():
        request_headers[str(key)] = str(value)
    data: bytes | None = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request_headers.setdefault("content-type", "application/json")

    request = urllib.request.Request(url, data=data, method=verb)
    for key, value in request_headers.items():
        request.add_header(key, value)
    parts = urlsplit(url)
    target = f"{verb} {parts.path or '/'}"

    try:
        with open_url(req := request, timeout=timeout, direct=direct) as response:
            raw_bytes = response.read()
    except urllib.error.HTTPError as error:
        try:
            body = error.read(400).decode("utf-8", errors="replace").strip()
        except Exception:
            body = ""
        finally:
            error.close()
        raise HttpError(target, error.code, body) from None
    except urllib.error.URLError as error:
        raise UnreachableError(target, error.reason) from None
    except (TimeoutError, socket.timeout):
        raise UnreachableError(target, "timeout") from None
    except OSError as error:
        raise UnreachableError(target, error) from None

    raw = raw_bytes.decode("utf-8", errors="replace").strip()
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except ValueError:
        raise NetError(f"{target}: non-JSON reply") from None


def get_json(
    url: str,
    *,
    params: Mapping[str, Any] | None = None,
    headers: Mapping[str, str] | None = None,
    timeout: float = 30,
    direct: bool = False,
) -> Any:
    return request_json("GET", url, params=params, headers=headers, timeout=timeout, direct=direct)


def post_json(
    url: str,
    payload: Any,
    *,
    headers: Mapping[str, str] | None = None,
    timeout: float = 30,
    direct: bool = False,
) -> Any:
    return request_json("POST", url, payload=payload, headers=headers, timeout=timeout, direct=direct)
