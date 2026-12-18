#!/usr/bin/env python3
"""Offline end-to-end tests for the dokploy-panel-access skill.

The suite uses a temporary shared root and vault, strips DOKPLOY_API_KEY and
DOKPLOY_URL from every subprocess environment, and starts a fake HTTP server on
127.0.0.1. The real host config and vault are never read or changed.
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import cast
from urllib.parse import parse_qs, urlsplit

HERE = pathlib.Path(__file__).resolve()
SKILL_DIR = HERE.parents[1]
SCRIPTS_DIR = HERE.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from skillkit_bootstrap import SkillkitUnavailable, load_skillkit  # noqa: E402

try:
    load_skillkit(HERE, sys.argv[1:], required_api=1)
except SkillkitUnavailable as exc:
    print(f"ASK: {exc.payload.get('ask', 'shared openbot_skillkit is unavailable')}")
    raise SystemExit(2)

from openbot_skillkit import console, install as install_mod  # noqa: E402

SKILL_SCRIPT = HERE.parent / "skill.py"
KEY_NAME = "DOKPLOY_TEST_API_KEY"
TEST_KEY = "sk-selftest-fake-key-123"
ROOT_COMMANDS = {"setup", "status", "gate", "get", "post", "verify", "uninstall"}


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # noqa: A002
        return

    def _send(self, status: int, payload: object) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _handle(self) -> None:
        server = cast(_Server, self.server)
        parsed = urlsplit(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        raw_body = self.rfile.read(length) if length else b""
        server.requests.append(
            {
                "method": self.command,
                "path": parsed.path,
                "query": parse_qs(parsed.query),
                "headers": {key.lower(): value for key, value in self.headers.items()},
                "body": raw_body,
            }
        )
        if parsed.path == "/api/project.all":
            if self.command != "GET":
                self._send(405, {"error": "method"})
                return
            if self.headers.get("x-api-key") != server.key:
                self._send(401, {"error": "unauthorized"})
                return
            self._send(
                200,
                [
                    {"projectId": "p1", "name": "Demo"},
                    {"projectId": "p2", "name": "Ikinci"},
                ],
            )
            return
        if parsed.path == "/api/project.create":
            if self.command != "POST":
                self._send(405, {"error": "method"})
                return
            if self.headers.get("x-api-key") != server.key:
                self._send(401, {"error": "unauthorized"})
                return
            try:
                payload = json.loads(raw_body.decode("utf-8"))
            except ValueError:
                self._send(400, {"error": "bad json"})
                return
            self._send(
                200,
                {
                    "projectId": "p3",
                    "name": payload.get("name"),
                    "echo": "cagis-unicode",
                },
            )
            return
        self._send(404, {"error": "not found"})

    do_GET = _handle
    do_POST = _handle


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, key: str):
        super().__init__(address, _Handler)
        self.key = key
        self.requests: list[dict] = []


class SkillSelftest(unittest.TestCase):
    maxDiff = None

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="dokploy-selftest-")
        self.root = pathlib.Path(self._tmp.name)
        self.shared = self.root / "Shared"
        self.vault = self.root / "vault"
        self.vault.mkdir()
        self.home = self.root / "home"
        self.home.mkdir()
        self.work = self.root / "work"
        self.work.mkdir()
        self.server = _Server(("127.0.0.1", 0), TEST_KEY)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        port = self.server.server_address[1]
        self.panel_url = f"http://127.0.0.1:{port}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self._tmp.cleanup()

    @property
    def skill_data(self) -> pathlib.Path:
        return self.shared / "openbot-config" / "skills" / "dokploy-panel-access"

    def _env(self, extra: dict[str, str | None] | None = None) -> dict[str, str]:
        blocked = {
            "DOKPLOY_API_KEY",
            "DOKPLOY_URL",
            "DOKPLOY_TEST_API_KEY",
            "OPENBOT_SKILLS_HOME",
            "OPENBOT_SKILLS_CONFIG",
            "OPENBOT_SHARED_DIR",
            "OPENBOT_HOME",
            "OPENBOT_SKILLKIT_PATH",
            "OPENBOT_VAULT_DIR",
        }
        env = {key: value for key, value in os.environ.items() if key.upper() not in blocked}
        env["OPENBOT_VAULT_DIR"] = str(self.vault)
        env["HOME"] = str(self.home)
        env["USERPROFILE"] = str(self.home)
        env["APPDATA"] = str(self.root / "appdata")
        env["XDG_CONFIG_HOME"] = str(self.root / "xdg-config")
        for key, value in (extra or {}).items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value
        return env

    def _run(
        self,
        *args: str,
        env_extra: dict[str, str | None] | None = None,
        input_text: str | None = None,
        include_shared: bool = True,
    ) -> subprocess.CompletedProcess:
        command = [sys.executable, str(SKILL_SCRIPT), *args]
        if include_shared and args and args[0] in ROOT_COMMANDS and "--shared-root" not in args:
            command += ["--shared-root", str(self.shared)]
        return self._run_command(
            command, env_extra=env_extra, input_text=input_text, cwd=self.work
        )

    def _run_command(
        self,
        command: list[str],
        *,
        env_extra: dict[str, str | None] | None = None,
        input_text: str | None = None,
        cwd: str | pathlib.Path | None = None,
    ) -> subprocess.CompletedProcess:
        kwargs: dict = {
            "env": self._env(env_extra),
            "cwd": str(cwd if cwd is not None else self.work),
            "capture_output": True,
            "encoding": "utf-8",
            "errors": "replace",
            "timeout": 60,
        }
        if input_text is None:
            kwargs["stdin"] = subprocess.DEVNULL
        else:
            kwargs["input"] = input_text
        return subprocess.run(command, **kwargs)

    def _json(self, proc: subprocess.CompletedProcess) -> dict:
        return json.loads(proc.stdout)

    def _last_json(self, proc: subprocess.CompletedProcess) -> dict:
        lines = [line for line in proc.stdout.splitlines() if line.strip()]
        self.assertTrue(lines, proc.stdout + proc.stderr)
        return json.loads(lines[-1])

    def _setup_ready(self) -> dict:
        proc = self._run(
            "setup",
            "--url",
            self.panel_url,
            "--api-key-env",
            KEY_NAME,
            "--json",
            env_extra={KEY_NAME: TEST_KEY},
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return self._json(proc)

    # ------------------------------------------------------------------ commands
    def test_describe_contract(self) -> None:
        proc = self._run("describe")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = self._json(proc)
        self.assertEqual(data["name"], "dokploy-panel-access")
        for name in ("describe", "setup", "status", "gate", "get", "post", "verify", "uninstall", "selftest"):
            self.assertIn(name, data["commands"])
        self.assertEqual(data["secret"]["config_key"], "api_key_env")
        self.assertEqual(data["secret"]["default"], "DOKPLOY_API_KEY")

    def test_setup_asks_for_panel_url_and_shared_root(self) -> None:
        proc = self._run("setup", "--json")
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        data = self._json(proc)
        self.assertEqual(data["status"], "input_needed")
        self.assertEqual(data["field"], "panel_url")
        self.assertFalse((self.skill_data / "config.json").exists())

        proc = self._run("setup", "--json", include_shared=False)
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        data = self._json(proc)
        self.assertEqual(data["status"], "shared_root_needed")

    def test_setup_rejects_invalid_values(self) -> None:
        proc = self._run("setup", "--url", "ftp://example.com", "--json")
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(self._json(proc)["status"], "invalid_value")
        proc = self._run("setup", "--url", self.panel_url, "--api-key-env", "bad name", "--json")
        self.assertEqual(proc.returncode, 1)
        data = self._json(proc)
        self.assertEqual(data["field"], "api_key_env")
        self.assertFalse((self.skill_data / "config.json").exists())

    def test_setup_reports_missing_key_then_ready(self) -> None:
        dry = self._run(
            "setup",
            "--url",
            self.panel_url,
            "--api-key-env",
            KEY_NAME,
            "--dry-run",
            "--json",
        )
        self.assertEqual(dry.returncode, 2, dry.stdout + dry.stderr)
        dry_data = self._json(dry)
        self.assertTrue(dry_data["dry_run"])
        self.assertFalse((self.skill_data / "config.json").exists())

        proc = self._run(
            "setup",
            "--url",
            self.panel_url,
            "--api-key-env",
            KEY_NAME,
            "--json",
        )
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        data = self._json(proc)
        self.assertEqual(data["status"], "api_key_needed")
        self.assertFalse(data["api_key"]["present"])
        config_path = self.skill_data / "config.json"
        manifest_path = self.skill_data / "manifest.json"
        self.assertTrue(config_path.is_file())
        self.assertTrue(manifest_path.is_file())
        config_text = config_path.read_text(encoding="utf-8")
        self.assertIn(self.panel_url, config_text)
        self.assertIn(KEY_NAME, config_text)
        manifest_before = manifest_path.read_text(encoding="utf-8")

        proc = self._run(
            "setup",
            "--url",
            self.panel_url,
            "--api-key-env",
            KEY_NAME,
            "--json",
            env_extra={KEY_NAME: TEST_KEY},
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = self._json(proc)
        self.assertEqual(data["status"], "configured")
        self.assertTrue(data["api_key"]["present"])
        self.assertEqual(data["api_key"]["source"], "env")
        self.assertNotIn(TEST_KEY, proc.stdout + proc.stderr)
        self.assertNotIn(TEST_KEY, config_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest_before, manifest_path.read_text(encoding="utf-8"))
        self.assertNotIn(TEST_KEY, manifest_path.read_text(encoding="utf-8"))

    def test_setup_human_line_explains_key_source(self) -> None:
        proc = self._run(
            "setup",
            "--url",
            self.panel_url,
            "--api-key-env",
            KEY_NAME,
            env_extra={KEY_NAME: TEST_KEY},
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("configured:", proc.stdout)
        self.assertIn(KEY_NAME, proc.stdout)
        self.assertIn("from env", proc.stdout)
        self.assertNotIn(TEST_KEY, proc.stdout + proc.stderr)

    # -------------------------------------------------------------------- status
    def test_status_ready_missing_and_wrong_key(self) -> None:
        proc = self._run("status", "--json", env_extra={KEY_NAME: TEST_KEY})
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(self._json(proc)["status"], "setup_required")

        self._setup_ready()
        proc = self._run("status", "--json", env_extra={KEY_NAME: TEST_KEY})
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = self._json(proc)
        self.assertTrue(data["ok"])
        self.assertEqual(data["status"], "ready")
        self.assertEqual(data["projects"], 2)
        self.assertEqual(data["api_key"]["source"], "env")
        self.assertEqual(data["api_key"]["resolved_from"], "env")
        self.assertNotIn(TEST_KEY, proc.stdout + proc.stderr)
        self.assertEqual(len(self.server.requests), 1)
        request = self.server.requests[0]
        self.assertEqual(request["method"], "GET")
        self.assertEqual(request["path"], "/api/project.all")
        self.assertEqual(request["headers"].get("x-api-key"), TEST_KEY)
        self.assertIn("openbot-dokploy-panel-access", request["headers"].get("user-agent", ""))

        proc = self._run("status", "--json")
        self.assertEqual(proc.returncode, 2)
        data = self._json(proc)
        self.assertEqual(data["status"], "api_key_needed")
        self.assertEqual(len(self.server.requests), 1, "missing key must not call the panel")

        proc = self._run("status", "--json", env_extra={KEY_NAME: "definitely-wrong-key"})
        self.assertEqual(proc.returncode, 1)
        data = self._json(proc)
        self.assertFalse(data["ok"])
        self.assertEqual(data["status"], "auth_failed")
        self.assertNotIn("definitely-wrong-key", proc.stdout + proc.stderr)
        self.assertEqual(len(self.server.requests), 2)

    def test_vault_lookup_and_ambiguous_vault(self) -> None:
        self._setup_ready()
        (self.vault / KEY_NAME).write_text(TEST_KEY + "\n", encoding="utf-8")
        proc = self._run("status", "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = self._json(proc)
        self.assertEqual(data["api_key"]["source"], "vault")
        self.assertEqual(data["api_key"]["resolved_from"], "vault")
        self.assertNotIn(TEST_KEY, proc.stdout + proc.stderr)

        scan_root = self.home / ".config" / "OpenBot" / "agent-api-keys" / ".vault"
        for agent in ("agent-one", "agent-two"):
            folder = scan_root / agent
            folder.mkdir(parents=True)
            (folder / KEY_NAME).write_text("other-fake-key", encoding="utf-8")
        requests_before = len(self.server.requests)
        proc = self._run("status", "--json", env_extra={"OPENBOT_VAULT_DIR": None})
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        data = self._json(proc)
        self.assertEqual(data["status"], "api_key_needed")
        self.assertEqual(data["api_key"]["source"], "ambiguous")
        self.assertEqual(len(self.server.requests), requests_before)

        proc = self._run(
            "status",
            "--json",
            env_extra={"OPENBOT_VAULT_DIR": None, "APPDATA": None, "XDG_CONFIG_HOME": None},
        )
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertEqual(self._json(proc)["api_key"]["source"], "ambiguous")

    # --------------------------------------------------------------- get / post
    def test_get_query_params_and_errors(self) -> None:
        self._setup_ready()
        proc = self._run(
            "get",
            "project.all",
            "--param",
            "filter=all",
            "--param",
            "page=2",
            env_extra={KEY_NAME: TEST_KEY},
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(len(data), 2)
        self.assertNotIn(TEST_KEY, proc.stdout + proc.stderr)
        self.assertEqual(len(self.server.requests), 1)
        request = self.server.requests[0]
        self.assertEqual(request["method"], "GET")
        self.assertEqual(request["query"], {"filter": ["all"], "page": ["2"]})
        self.assertEqual(request["headers"].get("x-api-key"), TEST_KEY)

        proc = self._run("get", "project.all", "--param", "broken", env_extra={KEY_NAME: TEST_KEY})
        self.assertEqual(proc.returncode, 1)
        proc = self._run("get", "bad/endpoint", env_extra={KEY_NAME: TEST_KEY})
        self.assertEqual(proc.returncode, 1)
        proc = self._run("get", "project.all")
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(len(self.server.requests), 1)

    def test_post_dry_run_stdin_and_live(self) -> None:
        self._setup_ready()
        secret_value = "super-secret-payload-value"
        body = json.dumps({"name": "Yeni Proje", "databasePassword": secret_value}, ensure_ascii=False)
        proc = self._run("post", "project.create", "--json", body, "--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = self._json(proc)
        self.assertTrue(data["dry_run"])
        self.assertFalse(data["sent"])
        self.assertEqual(data["method"], "POST")
        self.assertTrue(data["url"].endswith("/api/project.create"))
        self.assertEqual(data["payload_keys"], ["databasePassword", "name"])
        self.assertNotIn(secret_value, proc.stdout + proc.stderr)
        self.assertEqual(len(self.server.requests), 0)

        payload_file = self.root / "payload.json"
        payload_file.write_text(body, encoding="utf-8")
        proc = self._run(
            "post",
            "project.create",
            "--json-file",
            str(payload_file),
            env_extra={KEY_NAME: TEST_KEY},
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["name"], "Yeni Proje")
        self.assertNotIn(TEST_KEY, proc.stdout + proc.stderr)
        self.assertEqual(len(self.server.requests), 1)
        request = self.server.requests[0]
        self.assertEqual(request["method"], "POST")
        self.assertEqual(request["headers"].get("x-api-key"), TEST_KEY)
        self.assertIn("application/json", request["headers"].get("content-type", ""))
        self.assertEqual(json.loads(request["body"].decode("utf-8"))["name"], "Yeni Proje")

        proc = self._run(
            "post",
            "project.create",
            "--json",
            "-",
            input_text='{"name":"Stdin Türkçe Proje"}',
            env_extra={KEY_NAME: TEST_KEY},
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["name"], "Stdin Türkçe Proje")
        self.assertEqual(len(self.server.requests), 2)

        proc = self._run(
            "post",
            "project.create",
            "--json",
            '{"name":"Nope"}',
            env_extra={KEY_NAME: "wrong-key-value"},
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("401", proc.stderr)
        self.assertNotIn("wrong-key-value", proc.stdout + proc.stderr)

    # ---------------------------------------------------------------------- gate
    def test_gate_lifecycle(self) -> None:
        self._setup_ready()
        state_path = self.skill_data / "state" / "gate.json"

        proc = self._run("gate", "--dry-run", env_extra={KEY_NAME: TEST_KEY})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self._last_json(proc), {"wakeAgent": True, "reason": "first_run"})
        self.assertFalse(state_path.exists())

        proc = self._run("gate", env_extra={KEY_NAME: TEST_KEY})
        self.assertEqual(self._last_json(proc), {"wakeAgent": True, "reason": "first_run"})
        self.assertTrue(state_path.is_file())
        state_before = state_path.read_text(encoding="utf-8")

        proc = self._run("gate", "--dry-run", env_extra={KEY_NAME: TEST_KEY})
        self.assertEqual(self._last_json(proc), {"wakeAgent": False, "reason": "unchanged"})
        self.assertEqual(state_before, state_path.read_text(encoding="utf-8"))

        proc = self._run("gate", env_extra={KEY_NAME: TEST_KEY})
        self.assertEqual(self._last_json(proc), {"wakeAgent": False, "reason": "unchanged"})

        proc = self._run("gate")
        self.assertEqual(self._last_json(proc), {"wakeAgent": True, "reason": "api_key_needed"})

        port = self.server.server_address[1]
        proc = self._run(
            "setup",
            "--url",
            f"http://localhost:{port}",
            "--json",
            env_extra={KEY_NAME: TEST_KEY},
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        proc = self._run("gate", env_extra={KEY_NAME: TEST_KEY})
        self.assertEqual(self._last_json(proc), {"wakeAgent": True, "reason": "changed"})

        proc = self._run("gate", "--force", env_extra={KEY_NAME: TEST_KEY})
        self.assertEqual(self._last_json(proc), {"wakeAgent": True, "reason": "forced"})
        proc = self._run("gate", env_extra={KEY_NAME: TEST_KEY})
        self.assertEqual(self._last_json(proc), {"wakeAgent": False, "reason": "unchanged"})

    def test_gate_missing_config_and_root(self) -> None:
        proc = self._run("gate", include_shared=False, env_extra={KEY_NAME: TEST_KEY})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self._last_json(proc), {"wakeAgent": True, "reason": "shared_root_needed"})

        empty_shared = self.root / "SharedEmpty"
        proc = self._run(
            "gate",
            "--shared-root",
            str(empty_shared),
            env_extra={KEY_NAME: TEST_KEY},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self._last_json(proc), {"wakeAgent": True, "reason": "setup_required"})
        self.assertTrue(
            (
                empty_shared
                / "openbot-config"
                / "skills"
                / "dokploy-panel-access"
                / "state"
                / "gate.json"
            ).is_file()
        )

    # -------------------------------------------------------------------- verify
    def test_verify(self) -> None:
        proc = self._run("verify", "--json")
        self.assertEqual(proc.returncode, 3)
        self.assertFalse(self._json(proc)["ok"])

        self._setup_ready()
        proc = self._run(
            "verify",
            "--json",
            "--shared-root",
            str(self.shared),
            env_extra={KEY_NAME: TEST_KEY},
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = self._json(proc)
        self.assertTrue(data["ok"])
        self.assertEqual(data["status"], "verified")
        self.assertEqual(data["projects"], 2)

        proc = self._run(
            "verify",
            "--json",
            "--shared-root",
            str(self.shared),
            env_extra={KEY_NAME: "wrong-key"},
        )
        self.assertEqual(proc.returncode, 3)
        self.assertFalse(self._json(proc)["ok"])

    # ----------------------------------------------------------------- uninstall
    def test_uninstall_is_dry_run_by_default_and_scoped(self) -> None:
        self._setup_ready()
        host_file = self.shared / "openbot-config" / "host" / "directives.md"
        host_file.parent.mkdir(parents=True)
        host_file.write_text("host data\n", encoding="utf-8")
        other_file = self.shared / "openbot-config" / "skills" / "other-skill" / "config.json"
        other_file.parent.mkdir(parents=True)
        other_file.write_text("{}\n", encoding="utf-8")

        proc = self._run("uninstall", "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = self._json(proc)
        self.assertFalse(data["removed"])
        self.assertIn("config.json", data["files"])
        self.assertIn("manifest.json", data["files"])
        self.assertTrue((self.skill_data / "config.json").is_file())

        proc = self._run("uninstall", "--yes", "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = self._json(proc)
        self.assertTrue(data["removed"])
        self.assertFalse(self.skill_data.exists())
        self.assertTrue(host_file.is_file())
        self.assertTrue(other_file.is_file())

        proc = self._run("uninstall", "--yes", "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = self._json(proc)
        self.assertEqual(data["status"], "absent")
        self.assertFalse(data["removed"])
        self.assertTrue(host_file.is_file())
        self.assertTrue(other_file.is_file())


    # ------------------------------------------------------------ shared skillkit
    def _installed_copy(self, host_name: str, *, with_shared: bool) -> tuple[pathlib.Path, pathlib.Path, pathlib.Path]:
        host_root = self.root / host_name
        skill_parent = host_root / "Agents" / "agent-test" / ".agents" / "skills"
        skill_parent.mkdir(parents=True)
        shared = host_root / "Shared"
        shared.mkdir(parents=True)
        config_dir = shared / "openbot-config" / "skills" / "openbot-generic-skills"
        config_dir.mkdir(parents=True)
        (config_dir / "config.json").write_text(
            json.dumps(
                {
                    "repo_url": "https://git.example.test/team/openbot-generic-skills.git",
                    "repo_path": "developer/openbot-generic-skills",
                }
            )
            + "\n",
            encoding="utf-8",
        )
        copy = skill_parent / "dokploy-panel-access"
        shutil.copytree(
            SKILL_DIR,
            copy,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
        )
        if with_shared:
            import openbot_skillkit

            source = pathlib.Path(openbot_skillkit.__file__).resolve().parent
            result = install_mod.install(shared_root=shared, source=source)
            self.assertEqual(result["status"], "installed", result)
        return host_root, shared, copy

    def _run_external_skill(
        self,
        skill_copy: pathlib.Path,
        *args: str,
        env_extra: dict[str, str | None] | None = None,
        cwd: pathlib.Path | None = None,
    ) -> subprocess.CompletedProcess:
        command = [sys.executable, str(skill_copy / "scripts" / "skill.py"), *args]
        return self._run_command(command, env_extra=env_extra, cwd=cwd or self.work)

    def test_installed_copy_uses_host_shared_skillkit(self) -> None:
        _host_root, shared, copy = self._installed_copy("InstalledHost", with_shared=True)
        proc = self._run_external_skill(copy, "describe")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = self._json(proc)
        self.assertEqual(data["name"], "dokploy-panel-access")
        self.assertEqual(data["skillkit"]["source"], "host")
        expected_lib = (shared / "openbot-skillkit" / "lib").resolve()
        self.assertEqual(pathlib.Path(data["skillkit"]["path"]).resolve(), expected_lib)

    def _assert_recovery_options(self, data: dict, *, expect_override: bool = False) -> None:
        recovery = data["recovery"]
        self.assertFalse(recovery["automatic"])
        options = recovery["options"]
        self.assertGreaterEqual(len(options), 3)
        self.assertTrue(any("bootstrap.py --shared-root" in item for item in options))
        self.assertTrue(
            any(
                "git clone -- https://git.example.test/team/openbot-generic-skills.git developer/openbot-generic-skills"
                in item
                for item in options
            )
        )
        if expect_override:
            self.assertTrue(any("OPENBOT_SKILLKIT_PATH" in item for item in options))
        self.assertIn("no automatic repair was attempted", data["ask"])
        for index, option in enumerate(options, 1):
            self.assertIn(f"[{index}] {option}", data["ask"])

    def test_installed_copy_asks_when_skillkit_missing(self) -> None:
        _host_root, shared, copy = self._installed_copy("BareHost", with_shared=False)
        proc = self._run_external_skill(copy, "describe")
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertIn("ASK:", proc.stdout)
        self.assertIn("bootstrap.py --shared-root", proc.stdout)
        self.assertIn(str(shared.resolve()), proc.stdout)
        self.assertIn(
            "git clone -- https://git.example.test/team/openbot-generic-skills.git developer/openbot-generic-skills",
            proc.stdout,
        )
        self.assertIn("no automatic repair was attempted", proc.stdout)
        self.assertIn("[1]", proc.stdout)
        self.assertIn("[2]", proc.stdout)
        self.assertIn("[3]", proc.stdout)

        proc = self._run_external_skill(copy, "status", "--json")
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        data = self._json(proc)
        self.assertEqual(data["status"], "skillkit_missing")
        self.assertEqual(data["reason"], "not_installed")
        self.assertIn("bootstrap.py --shared-root", data["ask"])
        self.assertTrue(data["searched"])
        self._assert_recovery_options(data)
        self.assertTrue(any("OPENBOT_SKILLKIT_PATH" in item for item in data["recovery"]["options"]))

    def test_installed_copy_without_repo_config_uses_generic_clone_hint(self) -> None:
        _host_root, shared, copy = self._installed_copy("NoConfigHost", with_shared=False)
        config_file = shared / "openbot-config" / "skills" / "openbot-generic-skills" / "config.json"
        config_file.unlink()
        proc = self._run_external_skill(copy, "status", "--json")
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        data = self._json(proc)
        options = data["recovery"]["options"]
        self.assertTrue(any("set repo_url in the host config" in item for item in options))
        self.assertFalse(any("https://" in item or "http://" in item for item in options))

    def test_installed_copy_deleted_host_lib_offers_options_without_repair(self) -> None:
        _host_root, shared, copy = self._installed_copy("DeletedLibHost", with_shared=True)
        lib_pkg = shared / "openbot-skillkit" / "lib" / "openbot_skillkit"
        self.assertTrue((lib_pkg / "__init__.py").is_file())
        shutil.rmtree(lib_pkg)
        proc = self._run_external_skill(copy, "status", "--json")
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        data = self._json(proc)
        self.assertEqual(data["status"], "skillkit_missing")
        self.assertEqual(data["reason"], "not_installed")
        self._assert_recovery_options(data)
        options = data["recovery"]["options"]
        self.assertTrue(
            any(str(shared.resolve()) in item and "bootstrap.py --shared-root" in item for item in options)
        )
        self.assertFalse(lib_pkg.exists())
        self.assertTrue((shared / "openbot-skillkit" / "install.json").is_file())

    def test_installed_copy_reports_unusable_library_with_options(self) -> None:
        _host_root, shared, copy = self._installed_copy("BrokenLibHost", with_shared=True)
        init_file = shared / "openbot-skillkit" / "lib" / "openbot_skillkit" / "__init__.py"
        init_file.write_text("this is not valid python !!!\n", encoding="utf-8")
        proc = self._run_external_skill(copy, "status", "--json")
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        data = self._json(proc)
        self.assertEqual(data["status"], "skillkit_unusable")
        self.assertEqual(data["reason"], "import_failed")
        self._assert_recovery_options(data)
        self.assertIn("could not be imported", data["ask"])

    def test_installed_copy_rejects_invalid_override(self) -> None:
        _host_root, _shared, copy = self._installed_copy("OverrideHost", with_shared=True)
        missing = self.root / "missing-lib"
        proc = self._run_external_skill(
            copy,
            "status",
            "--json",
            env_extra={"OPENBOT_SKILLKIT_PATH": str(missing)},
        )
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        data = self._json(proc)
        self.assertEqual(data["status"], "skillkit_missing")
        self.assertEqual(data["reason"], "override_missing")
        self.assertIn("OPENBOT_SKILLKIT_PATH", data["ask"])
        self._assert_recovery_options(data, expect_override=True)
        self.assertIn(str(missing), data["recovery"]["options"][0])

    def test_installed_copy_rejects_incompatible_skillkit_api(self) -> None:
        _host_root, shared, copy = self._installed_copy("CompatHost", with_shared=True)
        init_file = shared / "openbot-skillkit" / "lib" / "openbot_skillkit" / "__init__.py"
        text = init_file.read_text(encoding="utf-8")
        updated = text.replace("SKILLKIT_API = 1", "SKILLKIT_API = 999")
        self.assertNotEqual(text, updated)
        init_file.write_text(updated, encoding="utf-8")
        proc = self._run_external_skill(copy, "status", "--json")
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        data = self._json(proc)
        self.assertEqual(data["status"], "skillkit_incompatible")
        self.assertEqual(data["found_api"], 999)
        self.assertEqual(data["required_api"], 1)
        self.assertIn("bootstrap.py --shared-root", data["ask"])
        self._assert_recovery_options(data)
        self.assertTrue(any("API 1" in item for item in data["recovery"]["options"]))


def run(verbosity: int = 1) -> bool:
    console.configure_stdio()
    suite = unittest.TestLoader().loadTestsFromTestCase(SkillSelftest)
    result = unittest.TextTestRunner(verbosity=verbosity, stream=sys.stdout).run(suite)
    return result.wasSuccessful()


if __name__ == "__main__":
    sys.exit(0 if run(verbosity=2) else 1)
