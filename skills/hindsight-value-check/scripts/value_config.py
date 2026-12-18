"""Per-host configuration and golden-question helpers for Hindsight value check.

Config, curated golden questions, probe state and the ownership manifest live
under ``<Shared>/openbot-config/skills/hindsight-value-check/``. Host-wide files
stay under ``openbot-config/host/``. Nothing is stored inside the installed
skill folder, so an update never erases host data.
"""

from __future__ import annotations

import json
import os
import pathlib
import platform
from typing import Any, Mapping

from openbot_skillkit import config as skill_config
from openbot_skillkit import env, files, paths
from openbot_skillkit.integrations.hindsight import (
    DEFAULT_API_KEY_ENV,
    DEFAULT_URL,
    Api,
    normalise_endpoint,
    optional_api_key,
)

SLUG = "hindsight-value-check"
GOLDEN_NAME = "golden-questions.json"
GOLDEN_DESCRIPTION = (
    "Fixed golden question set for measuring Hindsight recall quality. "
    "Retrieval questions expect a current answer already stored in the bank; "
    "freshness questions expect a current live fact and detect superseded "
    "claims in the top results. Stale-claim patterns are verified against "
    "live sources and carry the UTC time from which the claim became superseded."
)

DEFAULTS: dict[str, str] = {
    "hindsight_url": DEFAULT_URL,
    "api_key_env": DEFAULT_API_KEY_ENV,
    "host_record": "",
    "openbot_db": "",
    "opencode_db": "~/.local/share/opencode/opencode.db",
    "grok_sessions": "~/.grok/sessions",
}
CONFIG_EXAMPLE = dict(DEFAULTS)


class ConfigProblem(RuntimeError):
    """The skill configuration is missing or invalid."""


def default_openbot_dir(
    system: str | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    home: pathlib.Path | None = None,
) -> pathlib.Path:
    """The OS default OpenBot data folder, used only when no record names one."""
    env_map = os.environ if environ is None else environ
    home_dir = home if home is not None else pathlib.Path.home()
    name = system or platform.system()
    if name == "Darwin":
        return home_dir / "Library" / "Application Support" / "OpenBot"
    if name == "Windows":
        appdata = env_map.get("APPDATA")
        if appdata and appdata.strip():
            return pathlib.Path(appdata.strip()).expanduser() / "OpenBot"
        return home_dir / "AppData" / "Roaming" / "OpenBot"
    xdg = env_map.get("XDG_CONFIG_HOME")
    if xdg and xdg.strip():
        return pathlib.Path(xdg.strip()).expanduser() / "OpenBot"
    return home_dir / ".config" / "OpenBot"


def default_openbot_db(
    system: str | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    home: pathlib.Path | None = None,
) -> str:
    return str(default_openbot_dir(system=system, environ=environ, home=home) / "openbot.db")


def validate_url(value: Any) -> str | None:
    if not isinstance(value, str) or not normalise_endpoint(value):
        return "use an http or https base URL without credentials, query or fragment"
    return None


def validate_api_key_env(value: Any) -> str | None:
    if not isinstance(value, str) or not env.is_valid_env_name(value):
        return "use letters, digits and underscore, starting with a letter or underscore"
    return None


def read_existing(shared_root: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    path = paths.config_path(SLUG, shared_root)
    if not path.is_file():
        return {}
    try:
        return skill_config.read_raw(SLUG, shared_root)
    except (skill_config.ConfigMissing, OSError) as exc:
        raise ConfigProblem(f"config exists but is unusable: {exc}") from None


def merged(values: dict[str, Any] | None = None) -> dict[str, Any]:
    result = dict(DEFAULTS)
    for key, value in (values or {}).items():
        if value not in (None, ""):
            result[key] = value
    return result


def load_config(
    shared_root: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    path = paths.config_path(SLUG, shared_root)
    if not path.is_file():
        raise ConfigProblem(
            f"config not found at {path}; run python3 scripts/skill.py setup"
        )
    try:
        raw = skill_config.read_raw(SLUG, shared_root)
    except skill_config.ConfigMissing as exc:
        raise ConfigProblem(str(exc)) from None
    values = merged(raw)
    if not normalise_endpoint(values.get("hindsight_url")):
        raise ConfigProblem("hindsight_url is empty or not an http(s) base URL")
    if not env.is_valid_env_name(values.get("api_key_env")):
        raise ConfigProblem("api_key_env is not a valid environment or vault key name")
    return values


def skill_root(shared_root: str | os.PathLike[str] | None = None) -> pathlib.Path:
    return paths.skill_root(SLUG, shared_root)


def golden_path(shared_root: str | os.PathLike[str] | None = None) -> pathlib.Path:
    return skill_root(shared_root) / GOLDEN_NAME


def state_path(shared_root: str | os.PathLike[str] | None = None) -> pathlib.Path:
    return paths.state_dir(SLUG, shared_root) / "golden-probes.json"


def record_openbot_config(values: dict[str, Any]) -> str:
    """paths.openbot_config from this host's record file, or an empty string."""
    record = str((values or {}).get("host_record") or "").strip()
    if not record:
        return ""
    path = pathlib.Path(os.path.expanduser(record))
    if not path.is_file():
        return ""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if not isinstance(document, dict):
        return ""
    recorded = document.get("paths")
    if not isinstance(recorded, dict):
        return ""
    value = recorded.get("openbot_config")
    if not isinstance(value, str) or not value.strip():
        return ""
    return os.path.expanduser(value.strip())


def openbot_db_path(values: dict[str, Any]) -> str:
    """The OpenBot chat store: env override, host record, config path, then OS default."""
    override = os.environ.get("OPENBOT_CONFIG_DIR")
    if override:
        return str(pathlib.Path(override).expanduser() / "openbot.db")
    recorded = record_openbot_config(values)
    if recorded:
        return str(pathlib.Path(recorded).expanduser() / "openbot.db")
    configured = str((values or {}).get("openbot_db") or "").strip()
    if configured:
        return os.path.expanduser(configured)
    return default_openbot_db()


def effective_values(values: dict[str, Any]) -> dict[str, str]:
    """Apply per-command environment overrides without writing them to config."""
    out = dict(values)
    base_override = os.environ.get("HINDSIGHT_BASE_URL") or os.environ.get("HINDSIGHT_URL")
    if base_override and normalise_endpoint(base_override):
        out["hindsight_url"] = normalise_endpoint(base_override)
    out["openbot_db"] = os.path.expanduser(
        os.environ.get("OPENBOT_DB") or openbot_db_path(values)
    )
    out["opencode_db"] = os.path.expanduser(
        os.environ.get("OPENCODE_DB") or str(values.get("opencode_db") or "")
    )
    out["grok_sessions"] = os.path.expanduser(
        os.environ.get("GROK_SESSIONS") or str(values.get("grok_sessions") or "")
    )
    return out


def api_from_config(
    values: dict[str, Any], *, timeout: float = 30
) -> tuple[Api, dict[str, Any]]:
    key_name = str(values.get("api_key_env") or DEFAULT_API_KEY_ENV)
    token, key_status = optional_api_key(key_name)
    return Api(str(values["hindsight_url"]), token=token, timeout=timeout), key_status


def source_status(values: dict[str, Any]) -> dict[str, bool]:
    return {
        "openbot_db": pathlib.Path(openbot_db_path(values)).is_file(),
        "opencode_db": pathlib.Path(values["opencode_db"]).is_file(),
        "grok_sessions": pathlib.Path(values["grok_sessions"]).is_dir(),
    }


def find_openbot_dir(values: dict[str, Any]) -> pathlib.Path | None:
    """The OpenBot data folder that actually holds openbot.db."""
    override = os.environ.get("OPENBOT_CONFIG_DIR")
    if override:
        return pathlib.Path(override).expanduser()
    seen: list[str] = []
    record = record_openbot_config(values)
    if record:
        seen.append(record)
    current = str(values.get("openbot_db") or "")
    if current and pathlib.Path(current).name == "openbot.db":
        seen.append(str(pathlib.Path(os.path.expanduser(current)).parent))
    seen.append(str(default_openbot_dir()))
    seen.append(str(pathlib.Path.home() / ".openbot"))
    for candidate in seen:
        folder = pathlib.Path(candidate)
        if (folder / "openbot.db").is_file():
            return folder
    return None


def discover_host_record(
    openbot_dir: pathlib.Path | None,
    shared_root: str | os.PathLike[str] | None = None,
) -> str:
    """Unique host record whose openbot_config matches this OpenBot folder."""
    if openbot_dir is None:
        return ""
    try:
        home = paths.config_home(shared_root)
    except paths.PathError:
        return ""
    if home.name == "openbot-config":
        shared = home.parent
    else:
        env_shared = os.environ.get("OPENBOT_SHARED_DIR")
        env_home = os.environ.get("OPENBOT_HOME")
        if env_shared:
            shared = pathlib.Path(env_shared).expanduser()
        elif env_home:
            shared = pathlib.Path(env_home).expanduser() / "Shared"
        else:
            shared = home
    hosts = shared / "openbot-hosts" / "hosts"
    if not hosts.is_dir():
        return ""
    wanted = str(openbot_dir.expanduser().resolve())
    matches: list[str] = []
    for path in sorted(hosts.glob("*/host.json")):
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(document, dict):
            continue
        recorded = document.get("paths")
        if not isinstance(recorded, dict):
            continue
        value = recorded.get("openbot_config")
        if not isinstance(value, str) or not value.strip():
            continue
        if str(pathlib.Path(os.path.expanduser(value.strip())).resolve()) == wanted:
            matches.append(str(path))
    return matches[0] if len(matches) == 1 else ""


def ensure_golden(path: pathlib.Path, banks: list[str]) -> tuple[bool, list[str], int]:
    """Add missing banks to the golden file. Return (created, added, questions)."""
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"golden questions file is not valid JSON: {exc}") from None
        if not isinstance(data, dict) or not isinstance(data.get("banks"), dict):
            raise ValueError(
                "golden questions file must hold a JSON object with a banks map"
            )
        added: list[str] = []
        for bank in banks:
            if bank not in data["banks"]:
                data["banks"][bank] = {"questions": [], "stale_claims": []}
                added.append(bank)
        if added:
            files.atomic_write_json(path, data)
        questions = sum(
            len(entry.get("questions") or [])
            for entry in data["banks"].values()
            if isinstance(entry, dict)
        )
        return False, added, questions
    data = {
        "schema": 1,
        "description": GOLDEN_DESCRIPTION,
        "recall": {"budget": "low", "max_tokens": 800, "top_k": 5},
        "banks": {bank: {"questions": [], "stale_claims": []} for bank in banks},
    }
    files.atomic_write_json(path, data)
    return True, list(banks), 0


def load_golden(path: pathlib.Path) -> dict[str, Any]:
    if not path.is_file():
        raise ConfigProblem(f"golden questions are missing at {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigProblem(f"golden questions file is not valid JSON: {exc}") from None
    if not isinstance(data, dict) or not isinstance(data.get("banks"), dict):
        raise ConfigProblem(
            "golden questions file must hold a JSON object with a banks map"
        )
    return data


def golden_question_count(data: dict[str, Any]) -> int:
    return sum(
        len(entry.get("questions") or [])
        for entry in (data.get("banks") or {}).values()
        if isinstance(entry, dict)
    )


def write_manifest(shared_root: str | os.PathLike[str] | None = None) -> pathlib.Path:
    return skill_config.write_manifest(
        SLUG,
        owned=("config.json", GOLDEN_NAME, "state", "temp"),
        routine_patterns=(SLUG,),
        shared_root=shared_root,
    )
