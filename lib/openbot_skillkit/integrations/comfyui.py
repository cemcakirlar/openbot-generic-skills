"""ComfyUI HTTP and RFC 6455 WebSocket client. Stdlib only.

Reuses ``openbot_skillkit.net.open_url`` so every HTTP call refuses redirects
(never forwarding custom auth headers to another host) and bypasses HTTP
proxies on loopback addresses. Request headers are never echoed in errors.
"""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import socket
import ssl
import struct
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import files, net

DEFAULT_USER_AGENT = "comfyui-server-access/1.0"
DEFAULT_HEADERS = {
    "User-Agent": DEFAULT_USER_AGENT,
    "Accept": "application/json",
}
VALID_MEDIA_TYPES = ("output", "temp", "input")
BYTES_PER_GIB = 1024**3


class ComfyError(RuntimeError):
    """Raised when ComfyUI HTTP, WebSocket, or payload handling fails."""

    def __init__(self, message: str, *, status_code: int | None = None, detail: Any = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.detail = detail


class WebSocketError(ComfyError):
    """Raised on WebSocket handshake, framing, or connection failures."""


@dataclass(frozen=True)
class TargetConfig:
    name: str
    url: str
    headers: dict[str, str]
    note: str = ""
    raw_entry: dict[str, Any] = field(default_factory=dict)
    global_defaults: dict[str, Any] = field(default_factory=dict)


class SimpleWebSocket:
    """Blocking RFC 6455 client supporting ws://, wss://, and custom auth headers."""

    def __init__(self, sock: socket.socket, extra_buf: bytes = b"") -> None:
        self._sock = sock
        self._buf = bytearray(extra_buf)

    @classmethod
    def connect(
        cls,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        timeout: float = 15.0,
    ) -> SimpleWebSocket:
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme not in ("ws", "wss"):
            raise WebSocketError(f"unsupported WebSocket scheme: {parsed.scheme!r}")
        host = parsed.hostname
        if not host:
            raise WebSocketError(f"missing host in WebSocket URL: {url}")
        port = parsed.port or (443 if parsed.scheme == "wss" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        raw_sock = socket.create_connection((host, port), timeout=timeout)
        try:
            sock: socket.socket
            if parsed.scheme == "wss":
                ctx = ssl.create_default_context()
                sock = ctx.wrap_socket(raw_sock, server_hostname=host)
            else:
                sock = raw_sock
            sock.settimeout(timeout)

            ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
            host_header = host if (port in (80, 443) and parsed.port is None) else f"{host}:{port}"
            req_headers = {
                "Host": host_header,
                "Upgrade": "websocket",
                "Connection": "Upgrade",
                "Sec-WebSocket-Key": ws_key,
                "Sec-WebSocket-Version": "13",
            }
            for k, v in (headers or {}).items():
                key = str(k)
                val = str(v)
                if any(ch in key or ch in val for ch in ("\r", "\n", "\x00")):
                    raise WebSocketError("invalid control character in WebSocket header")
                if key.lower() not in ("host", "upgrade", "connection", "sec-websocket-key", "sec-websocket-version"):
                    req_headers[key] = val

            lines = [f"GET {path} HTTP/1.1"]
            lines.extend(f"{k}: {v}" for k, v in req_headers.items())
            payload = ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1")
            sock.sendall(payload)

            raw = bytearray()
            while b"\r\n\r\n" not in raw:
                chunk = sock.recv(4096)
                if not chunk:
                    raise WebSocketError("connection closed during WebSocket handshake")
                raw.extend(chunk)
                if len(raw) > 65536:
                    raise WebSocketError("WebSocket handshake response header too large")

            sep_idx = raw.index(b"\r\n\r\n")
            header_block = bytes(raw[:sep_idx]).decode("latin-1")
            extra_buf = bytes(raw[sep_idx + 4 :])
            header_lines = header_block.split("\r\n")
            status_parts = header_lines[0].split(" ", 2)
            if len(status_parts) < 2 or status_parts[1] != "101":
                raise WebSocketError(f"WebSocket handshake failed: {header_lines[0]}")
            return cls(sock, extra_buf=extra_buf)
        except Exception:
            raw_sock.close()
            raise

    def _read_bytes(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self._sock.recv(max(4096, n - len(self._buf)))
            if not chunk:
                raise WebSocketError("WebSocket connection closed")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _send_frame(self, opcode: int, payload: bytes = b"") -> None:
        mask = os.urandom(4)
        length = len(payload)
        header = bytearray([0x80 | (opcode & 0x0F)])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self._sock.sendall(bytes(header) + masked)

    def settimeout(self, timeout: float | None) -> None:
        self._sock.settimeout(timeout)

    def recv_message(self) -> tuple[str, bytes | str] | None:
        fragments: list[bytes] = []
        msg_opcode: int | None = None
        while True:
            b1, b2 = self._read_bytes(2)
            fin = (b1 & 0x80) != 0
            opcode = b1 & 0x0F
            masked = (b2 & 0x80) != 0
            length = b2 & 0x7F
            if length == 126:
                (length,) = struct.unpack("!H", self._read_bytes(2))
            elif length == 127:
                (length,) = struct.unpack("!Q", self._read_bytes(8))
            mask_key = self._read_bytes(4) if masked else b""
            payload = self._read_bytes(length) if length else b""
            if masked:
                payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
            if opcode == 0x8:
                try:
                    self._send_frame(0x8, b"")
                except OSError:
                    pass
                return None
            if opcode == 0x9:
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:
                continue
            if opcode != 0x0:
                msg_opcode = opcode
            fragments.append(payload)
            if fin:
                data = b"".join(fragments)
                if msg_opcode == 0x1:
                    return ("text", data.decode("utf-8", errors="replace"))
                return ("binary", data)

    def close(self) -> None:
        try:
            self._send_frame(0x8, b"")
        except OSError:
            pass
        try:
            self._sock.close()
        except OSError:
            pass

    def __enter__(self) -> SimpleWebSocket:
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()


def _format_http_error(code: int, method: str, path: str, body_text: str, reason: Any) -> ComfyError:
    raw = body_text.strip()
    if not raw:
        return ComfyError(f"HTTP {code} on {method} {path}: {reason}", status_code=code)
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        snippet = raw if len(raw) <= 2000 else f"{raw[:2000]}... [truncated {len(raw)} chars]"
        return ComfyError(f"HTTP {code} on {method} {path}: {snippet}", status_code=code, detail=raw)

    lines = [f"HTTP {code} on {method} {path}"]
    if isinstance(parsed, dict):
        top_err = parsed.get("error")
        if isinstance(top_err, dict):
            msg = top_err.get("message") or top_err.get("type") or "Error"
            details = top_err.get("details")
            lines.append(f"  {top_err.get('type')}: {msg}" + (f" - {details}" if details else ""))
        elif top_err is not None:
            lines.append(f"  {top_err}")

        node_errors = parsed.get("node_errors")
        if isinstance(node_errors, dict) and node_errors:
            for nid, info in node_errors.items():
                if not isinstance(info, dict):
                    lines.append(f"  node {nid}: {info}")
                    continue
                ctype = info.get("class_type") or "?"
                for err in info.get("errors") or []:
                    if isinstance(err, dict):
                        etype = err.get("type") or "error"
                        emsg = err.get("message") or ""
                        edetails = err.get("details") or ""
                        line = f"  node {nid} ({ctype}): [{etype}] {emsg}"
                        if edetails:
                            line += f" - {edetails}"
                        lines.append(line)
                    else:
                        lines.append(f"  node {nid} ({ctype}): {err}")
        if len(lines) == 1:
            lines.append(json.dumps(parsed, indent=2, ensure_ascii=False))
    else:
        lines.append(json.dumps(parsed, ensure_ascii=False))
    return ComfyError("\n".join(lines), status_code=code, detail=parsed)


def _send_request(req: urllib.request.Request, method: str, path: str, timeout: float) -> bytes:
    try:
        with net.open_url(req, timeout=timeout) as resp:
            return resp.read()
    except urllib.error.HTTPError as exc:
        try:
            body_text = exc.read().decode("utf-8", errors="replace")
        finally:
            exc.close()
        raise _format_http_error(exc.code, method, path, body_text, exc.reason) from None
    except urllib.error.URLError as exc:
        raise ComfyError(f"connection failed for {method} {path}: {exc.reason}") from None
    except (TimeoutError, socket.timeout):
        raise ComfyError(f"timeout for {method} {path}") from None
    except OSError as exc:
        raise ComfyError(f"network error for {method} {path}: {exc}") from None


def _full_url(target: TargetConfig, path: str) -> tuple[str, str]:
    clean_path = path if path.startswith("/") else "/" + path
    return clean_path, f"{target.url}{clean_path}"


def request_json(
    target: TargetConfig,
    path: str,
    *,
    method: str = "GET",
    body: Any = None,
    timeout: float = 10.0,
    allow_empty: bool = False,
) -> Any:
    clean_path, full_url = _full_url(target, path)
    headers = dict(target.headers)
    data: bytes | None = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    verb = method.upper()
    req = urllib.request.Request(full_url, data=data, headers=headers, method=verb)
    raw = _send_request(req, verb, clean_path, timeout).decode("utf-8", errors="replace")
    if allow_empty and not raw.strip():
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        snippet = raw.strip()[:400]
        raise ComfyError(f"non-JSON response from {verb} {clean_path}: {snippet}") from None


def request_raw(
    target: TargetConfig,
    path: str,
    *,
    method: str = "GET",
    body: bytes | None = None,
    content_type: str | None = None,
    timeout: float = 10.0,
) -> tuple[int, dict[str, str], bytes]:
    clean_path, full_url = _full_url(target, path)
    headers = dict(target.headers)
    headers["Accept"] = "*/*"
    if body is not None and content_type:
        headers["Content-Type"] = content_type
    verb = method.upper()
    req = urllib.request.Request(full_url, data=body, headers=headers, method=verb)
    try:
        with net.open_url(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as exc:
        try:
            payload = exc.read()
            resp_headers = dict(exc.headers.items()) if exc.headers else {}
        finally:
            exc.close()
        return exc.code, resp_headers, payload
    except urllib.error.URLError as exc:
        raise ComfyError(f"connection failed for {verb} {clean_path}: {exc.reason}") from None
    except (TimeoutError, socket.timeout):
        raise ComfyError(f"timeout for {verb} {clean_path}") from None
    except OSError as exc:
        raise ComfyError(f"network error for {verb} {clean_path}: {exc}") from None


def download_file(
    target: TargetConfig,
    path: str,
    dest_path: Path,
    *,
    timeout: float = 60.0,
) -> Path:
    if dest_path.is_symlink():
        raise ComfyError(f"refusing to overwrite symlink: {dest_path}")
    clean_path, full_url = _full_url(target, path)
    headers = dict(target.headers)
    headers["Accept"] = "*/*"
    req = urllib.request.Request(full_url, headers=headers, method="GET")
    data = _send_request(req, "GET", clean_path, timeout)

    try:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=".comfy-dl-", dir=str(dest_path.parent))
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            os.replace(temp_name, dest_path)
        except Exception:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise
    except OSError as exc:
        raise ComfyError(f"cannot write {dest_path}: {exc}") from None
    return dest_path


def _sanitize_disposition_token(value: str, *, label: str, is_filename: bool = False) -> str:
    if "\r" in value or "\n" in value or "\x00" in value:
        raise ComfyError(f"invalid control character in multipart {label}")
    cleaned = value.replace('"', "").replace(";", "")
    if is_filename:
        cleaned = Path(cleaned.replace("\\", "/")).name
    if not cleaned:
        raise ComfyError(f"empty multipart {label}")
    return cleaned


def request_multipart(
    target: TargetConfig,
    path: str,
    *,
    file_field: str,
    file_path: Path,
    upload_filename: str | None = None,
    fields: dict[str, str] | None = None,
    timeout: float = 60.0,
) -> Any:
    clean_path, full_url = _full_url(target, path)
    boundary = f"----comfyui-server-access-{uuid.uuid4().hex}"
    safe_field = _sanitize_disposition_token(file_field, label="file_field")
    safe_filename = _sanitize_disposition_token(
        upload_filename or file_path.name,
        label="filename",
        is_filename=True,
    )
    content_type = mimetypes.guess_type(safe_filename)[0] or "application/octet-stream"
    file_bytes = file_path.read_bytes()

    parts: list[bytes] = []
    for k, v in (fields or {}).items():
        safe_key = _sanitize_disposition_token(str(k), label="field name")
        parts.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{safe_key}"\r\n\r\n'
                f"{v}\r\n"
            ).encode("utf-8")
        )
    parts.append(
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{safe_field}"; filename="{safe_filename}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode("utf-8")
        + file_bytes
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    body = b"".join(parts)

    headers = dict(target.headers)
    headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    req = urllib.request.Request(full_url, data=body, headers=headers, method="POST")
    raw = _send_request(req, "POST", clean_path, timeout).decode("utf-8", errors="replace")
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        snippet = raw.strip()[:400]
        raise ComfyError(f"non-JSON response from POST {clean_path}: {snippet}") from None


def websocket_url(target: TargetConfig, client_id: str) -> str:
    parsed = urllib.parse.urlsplit(target.url)
    scheme = "wss" if parsed.scheme == "https" else "ws"
    base_path = parsed.path.rstrip("/")
    query = urllib.parse.urlencode({"clientId": client_id})
    return urllib.parse.urlunsplit((scheme, parsed.netloc, f"{base_path}/ws", query, ""))


def _bytes_to_gib(value: Any) -> float | None:
    if isinstance(value, (int, float)) and value >= 0:
        return round(float(value) / BYTES_PER_GIB, 2)
    return None


def _summarize_devices(raw_devices: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_devices, list):
        return []
    devices: list[dict[str, Any]] = []
    for dev in raw_devices:
        if not isinstance(dev, dict):
            continue
        devices.append(
            {
                "name": dev.get("name"),
                "type": dev.get("type"),
                "vram_free_gib": _bytes_to_gib(dev.get("vram_free")),
                "vram_total_gib": _bytes_to_gib(dev.get("vram_total")),
            }
        )
    return devices


def probe_target(target: TargetConfig, timeout: float = 10.0) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        stats = request_json(target, "/system_stats", timeout=timeout)
        prompt_info = request_json(target, "/prompt", timeout=timeout)
    except ComfyError as exc:
        latency_ms = round((time.perf_counter() - started) * 1000, 1)
        return {
            "ok": False,
            "target": target.name,
            "url": target.url,
            "note": target.note,
            "latency_ms": latency_ms,
            "error": str(exc),
        }

    latency_ms = round((time.perf_counter() - started) * 1000, 1)
    system = stats.get("system") or {}
    exec_info = prompt_info.get("exec_info") or {}
    return {
        "ok": True,
        "target": target.name,
        "url": target.url,
        "note": target.note,
        "latency_ms": latency_ms,
        "comfyui_version": system.get("comfyui_version"),
        "pytorch_version": system.get("pytorch_version"),
        "os": system.get("os"),
        "ram_free_gib": _bytes_to_gib(system.get("ram_free")),
        "ram_total_gib": _bytes_to_gib(system.get("ram_total")),
        "queue_remaining": exec_info.get("queue_remaining"),
        "devices": _summarize_devices(stats.get("devices")),
    }


def extract_outputs(entry: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    outputs = entry.get("outputs") or {}
    if not isinstance(outputs, dict):
        return out
    for node_id, node_out in outputs.items():
        if not isinstance(node_out, dict):
            continue
        for media_key, items in node_out.items():
            if not isinstance(items, list):
                continue
            for item in items:
                if isinstance(item, dict) and item.get("filename"):
                    out.append(
                        {
                            "node_id": str(node_id),
                            "kind": str(media_key),
                            "filename": str(item["filename"]),
                            "subfolder": str(item.get("subfolder") or ""),
                            "type": str(item.get("type") or "output"),
                        }
                    )
    return out


def fetch_history_entry(target: TargetConfig, prompt_id: str, *, timeout: float = 15.0) -> dict[str, Any]:
    encoded_id = urllib.parse.quote(prompt_id, safe="")
    history = request_json(target, f"/history/{encoded_id}", timeout=timeout)
    if not isinstance(history, dict) or prompt_id not in history:
        raise ComfyError(f"prompt '{prompt_id}' not found in /history on target '{target.name}'")
    return history[prompt_id]


def _safe_dest_path(out_dir: Path, subfolder: str, filename: str) -> Path:
    if not filename or "/" in filename or "\\" in filename or filename in (".", ".."):
        raise ComfyError(f"unsafe output filename from server: {filename!r}")
    raw_sub = subfolder.strip()
    if raw_sub.startswith(("/", "\\")):
        raise ComfyError(f"unsafe absolute output subfolder from server: {subfolder!r}")
    clean_sub = raw_sub.replace("\\", "/").rstrip("/")
    rel_sub = Path(clean_sub) if clean_sub else Path()
    if rel_sub.is_absolute() or ".." in rel_sub.parts:
        raise ComfyError(f"unsafe output subfolder from server: {subfolder!r}")

    if out_dir.is_symlink():
        raise ComfyError(f"output directory must not be a symlink: {out_dir}")
    dest_rel = out_dir / rel_sub / filename
    if not files.is_within(dest_rel, out_dir):
        raise ComfyError(f"output path escapes target directory: {subfolder!r}/{filename!r}")
    cursor = out_dir
    for part in (*rel_sub.parts, filename):
        cursor = cursor / part
        if cursor.is_symlink():
            raise ComfyError(f"refusing to write through symlink: {cursor}")
    return dest_rel


def download_outputs(
    target: TargetConfig,
    outputs: list[dict[str, Any]],
    out_dir: Path,
    *,
    timeout: float = 60.0,
) -> list[str]:
    downloaded: list[str] = []
    for item in outputs:
        filename = str(item["filename"])
        subfolder = str(item.get("subfolder") or "")
        params: dict[str, str] = {
            "filename": filename,
            "type": str(item.get("type") or "output"),
        }
        if subfolder:
            params["subfolder"] = subfolder
        query = urllib.parse.urlencode(params)
        dest = _safe_dest_path(out_dir, subfolder, filename)
        download_file(target, f"/view?{query}", dest, timeout=timeout)
        downloaded.append(str(dest))
    return downloaded


def parse_file_spec(
    spec: str,
    *,
    media_type: str | None = None,
    subfolder: str | None = None,
) -> dict[str, Any]:
    clean = spec.strip().replace("\\", "/").lstrip("/")
    if not clean or clean.endswith("/"):
        raise ComfyError(f"invalid file specifier: {spec!r}")
    parts = [p for p in clean.split("/") if p]
    if any(p == ".." for p in parts):
        raise ComfyError(f"invalid path traversal in file specifier: {spec!r}")
    inferred_type = "output"
    if media_type is None and len(parts) >= 2 and parts[0] in VALID_MEDIA_TYPES:
        inferred_type = parts[0]
        parts = parts[1:]
    filename = parts[-1]
    inferred_sub = "/".join(parts[:-1])
    return {
        "filename": filename,
        "subfolder": inferred_sub if subfolder is None else subfolder.strip("/\\"),
        "type": media_type or inferred_type,
    }


def load_workflow(source: str) -> dict[str, Any]:
    if source == "-":
        raw = sys.stdin.read()
        label = "stdin"
    else:
        path = Path(source)
        if not path.is_file():
            raise ComfyError(f"workflow file not found: {path}")
        raw = path.read_text(encoding="utf-8")
        label = str(path)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ComfyError(f"workflow from {label} is not valid JSON: {exc}") from None
    if not isinstance(data, dict):
        raise ComfyError(f"workflow from {label} must be a JSON object mapping node ids to nodes")
    return data


def _node_label(workflow: dict[str, Any], node_id: str | None) -> str:
    if not node_id:
        return "?"
    node = workflow.get(str(node_id))
    if isinstance(node, dict):
        title = (node.get("_meta") or {}).get("title")
        ctype = node.get("class_type")
        if title and ctype and title != ctype:
            return f"{node_id}:{title} ({ctype})"
        return f"{node_id}:{title or ctype or '?'}"
    return str(node_id)


def _last_frame(traceback_lines: Any) -> str | None:
    if not isinstance(traceback_lines, list):
        return None
    for line in reversed(traceback_lines):
        text = str(line).strip()
        if text:
            return text
    return None


def format_runtime_error(err: dict[str, Any]) -> str:
    node_id = err.get("node_id")
    node_type = err.get("node_type") or "?"
    exc_type = err.get("exception_type") or "ExecutionError"
    exc_msg = str(err.get("exception_message") or "Execution failed").strip()
    lines = [f"Node {node_id} ({node_type}): {exc_type}: {exc_msg}"]
    last = _last_frame(err.get("traceback"))
    if last:
        lines.append(f"Last frame: {last}")
    return "\n".join(lines)


def compact_error_detail(err: dict[str, Any]) -> dict[str, Any]:
    detail = {key: value for key, value in err.items() if key != "traceback"}
    last = _last_frame(err.get("traceback"))
    if last:
        detail["traceback_tail"] = last
    return detail


def _extract_history_error(status_block: dict[str, Any]) -> dict[str, Any] | None:
    messages = status_block.get("messages")
    if not isinstance(messages, list):
        return None
    for entry in reversed(messages):
        if (
            isinstance(entry, list)
            and len(entry) == 2
            and entry[0] in ("execution_error", "execution_interrupted")
            and isinstance(entry[1], dict)
        ):
            return entry[1]
    return None


def _wait_via_ws(
    ws: SimpleWebSocket,
    prompt_id: str,
    workflow: dict[str, Any],
    *,
    timeout: float,
    quiet: bool,
) -> tuple[str, dict[str, Any] | None]:
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ComfyError(f"timed out after {timeout:.0f}s waiting for prompt {prompt_id}")
        ws.settimeout(min(remaining, 30.0))
        try:
            frame = ws.recv_message()
        except socket.timeout:
            continue
        if frame is None:
            raise WebSocketError("server closed WebSocket before completion")
        kind, payload = frame
        if kind != "text" or not isinstance(payload, str):
            continue
        try:
            event = json.loads(payload)
        except json.JSONDecodeError:
            continue
        etype = event.get("type")
        data = event.get("data") or {}
        if data.get("prompt_id") != prompt_id:
            continue
        if etype == "execution_start" and not quiet:
            print(f"[ws] started {prompt_id}", file=sys.stderr)
        elif etype == "executing":
            node_id = data.get("node")
            if node_id is None:
                return ("success", None)
            if not quiet:
                print(f"[ws] executing {_node_label(workflow, node_id)}", file=sys.stderr)
        elif etype == "progress" and not quiet:
            val, max_val = data.get("value"), data.get("max")
            if isinstance(val, int) and isinstance(max_val, int) and max_val > 0:
                print(f"[ws] progress {val}/{max_val}", file=sys.stderr)
        elif etype == "execution_success":
            return ("success", None)
        elif etype == "execution_interrupted":
            return ("interrupted", data)
        elif etype == "execution_error":
            return ("error", data)


def _poll_history(
    target: TargetConfig,
    prompt_id: str,
    *,
    timeout: float,
    poll_interval: float,
    quiet: bool,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    encoded_id = urllib.parse.quote(prompt_id, safe="")
    while True:
        history = request_json(target, f"/history/{encoded_id}", timeout=15.0)
        if isinstance(history, dict) and prompt_id in history:
            return history[prompt_id]
        if time.monotonic() >= deadline:
            raise ComfyError(f"timed out after {timeout:.0f}s polling /history/{prompt_id}")
        if not quiet:
            print(f"[poll] waiting for {prompt_id}...", file=sys.stderr)
        time.sleep(poll_interval)


def execute_workflow(
    target: TargetConfig,
    workflow: dict[str, Any],
    *,
    wait: bool = True,
    timeout: float = 600.0,
    http_timeout: float = 30.0,
    poll_interval: float = 1.0,
    out_dir: Path | None = None,
    quiet: bool = False,
) -> dict[str, Any]:
    started = time.perf_counter()
    client_id = uuid.uuid4().hex
    ws: SimpleWebSocket | None = None
    if wait:
        try:
            ws = SimpleWebSocket.connect(
                websocket_url(target, client_id),
                headers=target.headers,
                timeout=min(http_timeout, 15.0),
            )
        except (ComfyError, OSError) as exc:
            if not quiet:
                print(f"[ws] connect failed ({exc}); falling back to /history polling", file=sys.stderr)
            ws = None
    try:
        resp = request_json(
            target,
            "/prompt",
            method="POST",
            body={"prompt": workflow, "client_id": client_id},
            timeout=http_timeout,
        )
        prompt_id = str(resp["prompt_id"])
        if not wait:
            return {
                "ok": True,
                "target": target.name,
                "prompt_id": prompt_id,
                "number": resp.get("number"),
                "status": "queued",
                "outputs": [],
                "downloaded": [],
                "error": None,
                "error_detail": None,
            }
        wait_mode = "poll"
        ws_status: str | None = None
        err_data: dict[str, Any] | None = None
        if ws is not None:
            wait_mode = "ws"
            try:
                ws_status, err_data = _wait_via_ws(
                    ws, prompt_id, workflow, timeout=timeout, quiet=quiet
                )
            except (ComfyError, OSError) as exc:
                if not quiet:
                    print(f"[ws] dropped ({exc}); falling back to /history polling", file=sys.stderr)
                wait_mode = "ws+poll_fallback"
    finally:
        if ws is not None:
            ws.close()

    remaining = max(5.0, timeout - (time.perf_counter() - started))
    entry = _poll_history(
        target,
        prompt_id,
        timeout=remaining,
        poll_interval=poll_interval,
        quiet=True if ws_status is not None else quiet,
    )
    status_block = entry.get("status") or {}
    status_str = ws_status or str(status_block.get("status_str") or "unknown")
    if err_data is None and status_str != "success":
        err_data = _extract_history_error(status_block)
    err_text = format_runtime_error(err_data) if err_data else None
    outputs = extract_outputs(entry)
    downloaded = (
        download_outputs(target, outputs, out_dir, timeout=max(http_timeout, 60.0))
        if out_dir and outputs
        else []
    )
    return {
        "ok": status_str == "success",
        "target": target.name,
        "prompt_id": prompt_id,
        "status": status_str,
        "wait_mode": wait_mode,
        "elapsed_s": round(time.perf_counter() - started, 2),
        "outputs": outputs,
        "downloaded": downloaded,
        "error": err_text,
        "error_detail": compact_error_detail(err_data) if err_data else None,
    }


def _summarize_queue_items(items: Any) -> list[dict[str, Any]]:
    if not isinstance(items, list):
        return []
    return [
        {"number": item[0], "prompt_id": str(item[1])}
        for item in items
        if isinstance(item, list) and len(item) >= 2
    ]


def apply_queue_actions(
    target: TargetConfig,
    *,
    interrupt: bool = False,
    cancel: list[str] | None = None,
    clear: bool = False,
    free: bool = False,
    timeout: float = 10.0,
) -> dict[str, Any]:
    actions_taken: list[str] = []
    if interrupt:
        request_json(target, "/interrupt", method="POST", body={}, timeout=timeout, allow_empty=True)
        actions_taken.append("interrupt")
    if clear or cancel:
        q_body: dict[str, Any] = {}
        if clear:
            q_body["clear"] = True
            actions_taken.append("clear")
        if cancel:
            q_body["delete"] = cancel
            actions_taken.append(f"cancel({len(cancel)})")
        request_json(target, "/queue", method="POST", body=q_body, timeout=timeout, allow_empty=True)
    if free:
        request_json(
            target,
            "/free",
            method="POST",
            body={"unload_models": True, "free_memory": True},
            timeout=timeout,
            allow_empty=True,
        )
        actions_taken.append("free")
    raw_queue = request_json(target, "/queue", timeout=timeout)
    return {
        "ok": True,
        "target": target.name,
        "actions": actions_taken,
        "running": _summarize_queue_items(raw_queue.get("queue_running")),
        "pending": _summarize_queue_items(raw_queue.get("queue_pending")),
    }


def build_node_ref(name: str, subfolder: str) -> str:
    clean_sub = subfolder.strip().strip("/\\").replace("\\", "/")
    return f"{clean_sub}/{name}" if clean_sub else name


def upload_file(
    target: TargetConfig,
    file_path: Path,
    *,
    name: str | None = None,
    media_type: str = "input",
    subfolder: str = "",
    overwrite: bool = False,
    timeout: float = 60.0,
) -> dict[str, Any]:
    if not file_path.is_file():
        raise ComfyError(f"file not found: {file_path}")
    if media_type not in VALID_MEDIA_TYPES:
        raise ComfyError(
            f"invalid destination type '{media_type}'. Expected one of: {', '.join(VALID_MEDIA_TYPES)}"
        )
    fields: dict[str, str] = {"type": media_type}
    if subfolder:
        fields["subfolder"] = subfolder.strip("/\\")
    if overwrite:
        fields["overwrite"] = "true"
    resp = request_multipart(
        target,
        "/upload/image",
        file_field="image",
        file_path=file_path,
        upload_filename=name,
        fields=fields,
        timeout=timeout,
    )
    stored_name = str(resp["name"])
    stored_sub = str(resp.get("subfolder") or "")
    stored_type = str(resp.get("type") or media_type)
    return {
        "name": stored_name,
        "subfolder": stored_sub,
        "type": stored_type,
        "ref": build_node_ref(stored_name, stored_sub),
    }


def filter_items(items: list[str], substr: str | None) -> list[str]:
    if not substr:
        return items
    needle = substr.lower()
    return [item for item in items if needle in item.lower()]


def fetch_node_schema(target: TargetConfig, node_class: str, *, timeout: float = 15.0) -> dict[str, Any]:
    encoded = urllib.parse.quote(node_class, safe="")
    raw = request_json(target, f"/object_info/{encoded}", timeout=timeout)
    if not isinstance(raw, dict) or node_class not in raw:
        raise ComfyError(f"node class '{node_class}' not found on target '{target.name}'")
    return raw[node_class]


def fetch_discovery_list(
    target: TargetConfig,
    *,
    models_folder: str | None = None,
    embeddings: bool = False,
    nodes: bool = False,
    filter_text: str | None = None,
    timeout: float = 15.0,
) -> tuple[str, list[str]]:
    if models_folder:
        encoded = urllib.parse.quote(models_folder, safe="")
        items = request_json(target, f"/models/{encoded}", timeout=timeout)
        kind = f"models/{models_folder}"
    elif embeddings:
        items = request_json(target, "/embeddings", timeout=timeout)
        kind = "embeddings"
    elif nodes:
        obj_info = request_json(target, "/object_info", timeout=max(timeout, 30.0))
        items = sorted(obj_info.keys()) if isinstance(obj_info, dict) else []
        kind = "nodes"
    else:
        items = request_json(target, "/models", timeout=timeout)
        kind = "folders"
    if not isinstance(items, list):
        raise ComfyError(f"unexpected response for {kind}: expected a list")
    return kind, filter_items([str(x) for x in items], filter_text)
