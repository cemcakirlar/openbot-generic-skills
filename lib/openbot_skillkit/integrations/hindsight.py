"""Thin Hindsight HTTP API client and shared bank helpers.

The base URL and optional Bearer token are passed in by the caller; the token
stays private on the instance and is sent only in the Authorization header.
Internal Docker service names such as ``http://hindsight:8888`` are accepted as
well as ordinary public ``http`` and ``https`` addresses.
"""

from __future__ import annotations

import re
import urllib.parse
from typing import Any

from .. import env, net

USER_AGENT = "openbot-hindsight/1.0"
DEFAULT_URL = "http://hindsight:8888"
DEFAULT_API_KEY_ENV = "HINDSIGHT_API_KEY"
EXPECTED_MCP_TOOLS = (
    "recall",
    "reflect",
    "retain",
    "sync_retain",
    "list_memories",
    "update_memory",
    "invalidate_memory",
)
BANK_ID_RE = re.compile(
    r"^[a-z0-9][a-z0-9._-]{0,62}@[a-z0-9][a-z0-9._-]{0,62}$"
)


def normalise_endpoint(value: object) -> str:
    """Return a clean http(s) base URL, including single-label service hosts."""
    if not isinstance(value, str):
        return ""
    raw = value.strip()
    if not raw or any(ch.isspace() for ch in raw):
        return ""
    try:
        parts = urllib.parse.urlsplit(raw)
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not parts.netloc or not parts.hostname:
        return ""
    if parts.username or parts.password or parts.query or parts.fragment:
        return ""
    return raw.rstrip("/")


def valid_endpoint(value: object) -> bool:
    return bool(normalise_endpoint(value))


def bank_id_problem(value: object) -> str | None:
    """Describe why a bank id is invalid, or return None when it is valid."""
    if not isinstance(value, str) or not value.strip():
        return "bank id is empty"
    text = value.strip()
    if text == "fleet":
        return None
    if "/" in text or "\\" in text:
        return "bank id must not contain a slash"
    if not BANK_ID_RE.match(text):
        return (
            "bank id must be lowercase ASCII as <agent>@<host> using letters, "
            "digits, dots, underscores and hyphens"
        )
    return None


def valid_bank_id(value: object) -> bool:
    return bank_id_problem(value) is None


def require_bank_id(value: object) -> str:
    problem = bank_id_problem(value)
    if problem:
        raise ValueError(f"not a valid Hindsight bank id: {value!r} ({problem})")
    assert isinstance(value, str)
    return value.strip()


def optional_api_key(api_key_env: str) -> tuple[str | None, dict[str, Any]]:
    """Resolve an optional API key without leaking it in status dictionaries."""
    status = env.api_key_status(api_key_env)
    if not status.get("present"):
        if status.get("source") in ("ambiguous", "invalid_name"):
            raise env.KeyMissing(status)
        return None, status
    value, source = env.resolve_api_key(api_key_env)
    return value, {**status, "resolved_from": source}


class Api:
    """Minimal Hindsight REST client; no method mutates a bank except explicit writes."""

    def __init__(self, base_url: str, *, token: str | None = None, timeout: float = 30):
        base = normalise_endpoint(base_url)
        if not base:
            raise ValueError(f"not a Hindsight base URL: {base_url!r}")
        clean_token: str | None = None
        if token is not None:
            if not isinstance(token, str) or not token.strip():
                raise ValueError("API token is empty")
            clean_token = token.strip()
            if any(ch in clean_token for ch in "\r\n"):
                raise ValueError("API token contains a line break")
        self.base_url = base
        self._token = clean_token
        self.timeout = timeout

    def __repr__(self) -> str:
        return f"Api(base_url={self.base_url!r}, token=<hidden>)"

    def _headers(self) -> dict[str, str]:
        headers = {"user-agent": USER_AGENT}
        if self._token:
            headers["authorization"] = f"Bearer {self._token}"
        return headers

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        payload: Any = None,
        timeout: float | None = None,
    ) -> Any:
        if not isinstance(path, str) or not path.startswith("/"):
            raise ValueError(f"not an absolute API path: {path!r}")
        return net.request_json(
            method,
            self.base_url + path,
            params=params,
            payload=payload,
            headers=self._headers(),
            timeout=self.timeout if timeout is None else timeout,
        )

    def get(
        self, path: str, *, params: dict[str, Any] | None = None, timeout: float | None = None
    ) -> Any:
        return self.request("GET", path, params=params, timeout=timeout)

    def post(
        self,
        path: str,
        payload: Any = None,
        *,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> Any:
        return self.request("POST", path, payload=payload, params=params, timeout=timeout)

    def put(self, path: str, payload: Any = None, *, timeout: float | None = None) -> Any:
        return self.request("PUT", path, payload=payload, timeout=timeout)

    def health(self, *, timeout: float = 3) -> Any:
        return self.get("/health", timeout=timeout)

    def list_banks(self, *, timeout: float = 8) -> list[dict[str, Any]]:
        data = self.get("/v1/default/banks", timeout=timeout)
        entries = data.get("banks") if isinstance(data, dict) else None
        if not isinstance(entries, list):
            raise net.NetError("GET /v1/default/banks: response has no banks array")
        banks = [
            dict(item)
            for item in entries
            if isinstance(item, dict) and item.get("bank_id")
        ]
        banks.sort(key=lambda item: str(item.get("bank_id")))
        return banks

    def bank_ids(self, *, timeout: float = 8) -> list[str]:
        return sorted(str(item["bank_id"]) for item in self.list_banks(timeout=timeout))

    def probe(self, *, timeout: float = 8) -> tuple[list[str] | None, str]:
        """Return (bank ids, error); checks /health and the bank list."""
        try:
            self.health(timeout=min(3, timeout))
        except net.NetError as exc:
            return None, f"health check failed: {exc}"
        try:
            banks = self.bank_ids(timeout=timeout)
        except net.NetError as exc:
            return None, f"bank list failed: {exc}"
        return banks, ""

    @staticmethod
    def _bank_path(bank_id: str, suffix: str = "") -> str:
        clean = require_bank_id(bank_id)
        safe = urllib.parse.quote(clean, safe="@._-")
        return f"/v1/default/banks/{safe}{suffix}"

    def create_bank(self, bank_id: str, name: str) -> Any:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("bank name is empty")
        return self.put(self._bank_path(bank_id), {"name": name.strip()})

    def import_template(
        self, bank_id: str, manifest: dict[str, Any], *, dry_run: bool = True
    ) -> Any:
        if not isinstance(manifest, dict):
            raise ValueError("template manifest must be a JSON object")
        params = {"dry_run": "true"} if dry_run else None
        return self.post(
            self._bank_path(bank_id, "/import"),
            manifest,
            params=params,
            timeout=60,
        )

    def bank_stats(self, bank_id: str) -> Any:
        return self.get(self._bank_path(bank_id, "/stats"))

    def llm_stats(
        self, bank_id: str, period: str = "7d", split_by: str = "operation"
    ) -> Any:
        return self.get(
            self._bank_path(bank_id, "/llm-requests/stats"),
            params={"period": period, "split_by": split_by},
        )

    def mental_models(self, bank_id: str) -> Any:
        return self.get(self._bank_path(bank_id, "/mental-models"))

    def mental_model(self, bank_id: str, model_id: str) -> Any:
        safe = urllib.parse.quote(str(model_id), safe="")
        return self.get(self._bank_path(bank_id, f"/mental-models/{safe}"))

    def directives(self, bank_id: str) -> Any:
        return self.get(self._bank_path(bank_id, "/directives"))

    def memories_page(
        self, bank_id: str, *, limit: int = 500, offset: int = 0
    ) -> Any:
        return self.get(
            self._bank_path(bank_id, "/memories/list"),
            params={"limit": int(limit), "offset": int(offset)},
        )

    def fetch_memories(self, bank_id: str, *, limit: int = 500) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        offset = 0
        while True:
            data = self.memories_page(bank_id, limit=limit, offset=offset)
            page = data.get("items") or [] if isinstance(data, dict) else []
            if not isinstance(page, list):
                page = []
            items.extend(item for item in page if isinstance(item, dict))
            total = data.get("total") if isinstance(data, dict) else None
            if not page or len(page) < limit or (isinstance(total, int) and len(items) >= total):
                break
            offset += len(page)
        return items

    def recall(
        self,
        bank_id: str,
        query: str,
        *,
        budget: str = "low",
        max_tokens: int = 800,
    ) -> list[dict[str, Any]]:
        response = self.post(
            self._bank_path(bank_id, "/memories/recall"),
            {"query": query, "budget": budget, "max_tokens": int(max_tokens)},
            timeout=60,
        )
        results = response.get("results") if isinstance(response, dict) else None
        return [item for item in results if isinstance(item, dict)] if isinstance(results, list) else []
