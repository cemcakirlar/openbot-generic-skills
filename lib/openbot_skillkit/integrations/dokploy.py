"""Thin Dokploy panel API client.

The panel address and key are passed in by the caller; the key stays private
on the instance and is sent only in the ``x-api-key`` request header.
"""

from __future__ import annotations

import re
from typing import Any

from .. import env, net, paths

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


class DokployResolutionError(RuntimeError):
    """Requested Dokploy project, environment, or GitHub provider is missing/ambiguous."""


def resolve_project(api: Api, wanted: str) -> dict[str, Any]:
    projects = api.get("project.all") or []
    target = wanted.strip()
    for project in projects:
        if project.get("projectId") == target or str(project.get("name") or "").lower() == target.lower():
            return project
    names = ", ".join(f"{p.get('name')} ({p.get('projectId')})" for p in projects) or "none"
    raise DokployResolutionError(f"no project matches '{wanted}'. On the panel: {names}")


def resolve_environment(project: dict[str, Any], wanted: str | None = None) -> dict[str, Any]:
    environments = project.get("environments") or []
    if not environments:
        raise DokployResolutionError(f"project '{project.get('name')}' has no environment")
    if wanted:
        target = wanted.strip()
        for environment in environments:
            if (
                str(environment.get("name") or "").lower() == target.lower()
                or environment.get("environmentId") == target
            ):
                return environment
        names = ", ".join(str(e.get("name") or "") for e in environments)
        raise DokployResolutionError(f"no environment '{wanted}'. Present: {names}")
    for environment in environments:
        if environment.get("isDefault"):
            return environment
    return environments[0]


def resolve_provider(api: Api, wanted: str | None = None) -> dict[str, Any]:
    providers = api.get("github.githubProviders") or []
    if not providers:
        raise DokployResolutionError("no GitHub provider on this panel")
    if wanted:
        target = wanted.strip()
        for provider in providers:
            git_provider = provider.get("gitProvider") or {}
            if (
                provider.get("githubId") == target
                or str(git_provider.get("name") or "").lower() == target.lower()
            ):
                return provider
        names = ", ".join(str((p.get("gitProvider") or {}).get("name") or "") for p in providers)
        raise DokployResolutionError(f"no GitHub provider '{wanted}'. Present: {names}")
    if len(providers) == 1:
        return providers[0]
    names = ", ".join(str((p.get("gitProvider") or {}).get("name") or "") for p in providers)
    raise DokployResolutionError(f"several GitHub providers, pass --provider. Present: {names}")


def _compose_key(value: str) -> str:
    cleaned = str(value or "").strip()
    return paths.slugify(cleaned, max_len=None) or cleaned.lower()


def find_compose(project: dict[str, Any], name: str) -> dict[str, Any] | None:
    target = _compose_key(name)
    for environment in project.get("environments") or []:
        for compose in environment.get("compose") or []:
            if _compose_key(str(compose.get("name") or "")) == target:
                return compose
    return None


def compose_names(project: dict[str, Any]) -> list[str]:
    return [
        _compose_key(str(compose.get("name") or ""))
        for environment in project.get("environments") or []
        for compose in environment.get("compose") or []
    ]


def api_from_config(cfg: dict[str, Any], *, timeout: float = 90) -> tuple[Api, str]:
    """Construct an ``Api`` client from a skill config dict and return ``(api, key_source)``."""
    key, source = env.resolve_api_key(cfg["api_key_env"])
    return Api(cfg["panel_url"], key, timeout=timeout), source
