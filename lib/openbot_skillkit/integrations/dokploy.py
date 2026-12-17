"""Thin Dokploy panel API client.

The panel address and key are passed in by the caller; the key stays private
on the instance and is sent only in the ``x-api-key`` request header.
"""

from __future__ import annotations

import re
from typing import Any

from .. import net

USER_AGENT = "openbot-dokploy-panel-access/2.0"
ENDPOINT_RE = re.compile(r"^[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+$")


def valid_endpoint(endpoint: object) -> bool:
    return isinstance(endpoint, str) and bool(ENDPOINT_RE.match(endpoint))


class Api:
    def __init__(self, panel_url: str, api_key: str, *, timeout: float = 90):
        panel = net.normalise_url(panel_url)
        if not panel:
            raise ValueError(f"not a panel address: {panel_url!r}")
        if not isinstance(api_key, str) or not api_key.strip():
            raise ValueError("API key is empty")
        self.panel_url = panel
        self._api_key = api_key.strip()
        self.timeout = timeout

    def __repr__(self) -> str:
        return f"Api(panel_url={self.panel_url!r}, api_key=<hidden>)"

    def _headers(self) -> dict[str, str]:
        return {"x-api-key": self._api_key, "user-agent": USER_AGENT}

    def _request(self, method: str, endpoint: str, **kwargs: Any) -> Any:
        if not valid_endpoint(endpoint):
            raise ValueError(f"not a valid endpoint name: {endpoint!r}")
        url = f"{self.panel_url}/api/{endpoint}"
        return net.request_json(
            method,
            url,
            headers=self._headers(),
            timeout=self.timeout,
            **kwargs,
        )

    def get(self, endpoint: str, **params: Any) -> Any:
        return self._request("GET", endpoint, params=params or None)

    def post(self, endpoint: str, payload: dict[str, Any]) -> Any:
        if not isinstance(payload, dict):
            raise ValueError("payload must be a JSON object")
        return self._request("POST", endpoint, payload=payload)
