"""Offline end-to-end tests for the hindsight-setup skill."""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

HERE = pathlib.Path(__file__).resolve().parent
CLI = HERE / "skill.py"
REPO_ROOT = HERE.parents[2]


class _State:
    def __init__(self) -> None:
        self.banks: dict[str, dict[str, Any]] = {}
        self.imports: list[dict[str, Any]] = []
        self.auth: str | None = None
        self.health_fail = False


class _Handler(BaseHTTPRequestHandler):
    state: _State

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _authorized(self) -> bool:
        if not self.state.auth:
            return True
        return self.headers.get("Authorization") == f"Bearer {self.state.auth}"

    def _send(self, code: int, payload: Any = None) -> None:
        body = b"" if payload is None else json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _body(self) -> Any:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        return json.loads(raw.decode("utf-8"))

    def do_GET(self) -> None:  # noqa: N802
        if not self._authorized():
            self._send(401, {"detail": "unauthorized"})
            return
        if self.path == "/health":
            if self.state.health_fail:
                self._send(503, {"status": "down"})
            else:
                self._send(200, {"status": "ok"})
            return
        if self.path == "/v1/default/banks":
            items = [
                {"bank_id": bank_id, "name": info.get("name", bank_id)}
                for bank_id, info in sorted(self.state.banks.items())
            ]
            self._send(200, {"banks": items})
            return
        self._send(404, {"detail": "not found"})

    def do_PUT(self) -> None:  # noqa: N802
        if not self._authorized():
            self._send(401, {"detail": "unauthorized"})
            return
        prefix = "/v1/default/banks/"
        if not self.path.startswith(prefix):
            self._send(404, {"detail": "not found"})
            return
        bank_id = self.path[len(prefix):]
        if bank_id in self.state.banks:
            self._send(409, {"detail": "already exists"})
            return
        body = self._body()
        self.state.banks[bank_id] = {"name": body.get("name", bank_id)}
        self._send(200, {"bank_id": bank_id})

    def do_POST(self) -> None:  # noqa: N802
        if not self._authorized():
            self._send(401, {"detail": "unauthorized"})
            return
        path, _, query = self.path.partition("?")
        prefix = "/v1/default/banks/"
        suffix = "/import"
        if not (path.startswith(prefix) and path.endswith(suffix)):
            self._send(404, {"detail": "not found"})
            return
        bank_id = path[len(prefix):-len(suffix)]
        if bank_id not in self.state.banks:
            self._send(404, {"detail": "bank not found"})
            return
        body = self._body()
        dry_run = "dry_run=true" in query
        self.state.imports.append({"bank_id": bank_id, "dry_run": dry_run, "body": body})
        self._send(200, {"ok": True, "dry_run": dry_run, "bank_id": bank_id})


class _Server(ThreadingHTTPServer):
    allow_reuse_address = True


class SkillSelftest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.state = _State()
        handler = type("Handler", (_Handler,), {"state": cls.state})
        cls.server = _Server(("127.0.0.1", 0), handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="hindsight-setup-")
        self.tmp = pathlib.Path(self._tmp.name)
        self.shared = self.tmp / "Shared"
        self.shared.mkdir()
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.state.banks = {}
        self.state.imports = []
        self.state.auth = None
        self.state.health_fail = False
        self.env = {
            key: value
            for key, value in os.environ.items()
            if not key.upper().startswith(("OPENBOT_", "HINDSIGHT_"))
        }
        self.env["HOME"] = str(self.home)
        self.env["USERPROFILE"] = str(self.home)
        self.env["PYTHONDONTWRITEBYTECODE"] = "1"
        self.env.pop("PYTHONPATH", None)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def run_cli(self, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CLI), *args],
            cwd=str(self.tmp),
            env=env or self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )

    def json_out(self, proc: subprocess.CompletedProcess[str]) -> dict[str, Any]:
        return json.loads(proc.stdout)

    def test_describe(self) -> None:
        proc = self.run_cli("describe")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = self.json_out(proc)
        self.assertEqual(data["name"], "hindsight-setup")
        self.assertEqual(data["config_keys"], ["hindsight_url", "api_key_env"])
        self.assertIn("probe", data["commands"])
        self.assertIn("create-bank", data["commands"])
        self.assertIn("import-template", data["commands"])
        self.assertIn("recall", data["expected_mcp_tools"])
        self.assertEqual(data["skillkit"]["api"], 1)

    def test_setup_asks_for_reachable_url_and_rejects_invalid(self) -> None:
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        closed_port = sock.getsockname()[1]
        sock.close()
        proc = self.run_cli(
            "setup", "--url", f"http://127.0.0.1:{closed_port}", "--shared-root", str(self.shared), "--json"
        )
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        data = self.json_out(proc)
        self.assertEqual(data["status"], "url_needed")
        self.assertIn("ASK", data["next"][0].upper())
        self.assertIn("--url", data["ask"])
        config_file = self.shared / "openbot-config" / "skills" / "hindsight-setup" / "config.json"
        self.assertFalse(config_file.exists())

        proc = self.run_cli(
            "setup", "--url", "ftp://wrong.example", "--shared-root", str(self.shared), "--json"
        )
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(self.json_out(proc)["status"], "invalid_value")

    def test_setup_saves_config_and_probes_server(self) -> None:
        config_file = self.shared / "openbot-config" / "skills" / "hindsight-setup" / "config.json"
        manifest_file = config_file.parent / "manifest.json"
        dry = self.run_cli("setup", "--url", self.base, "--shared-root", str(self.shared), "--dry-run", "--json")
        self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
        self.assertTrue(self.json_out(dry)["dry_run"])
        self.assertFalse(config_file.exists())
        self.assertFalse(manifest_file.exists())

        proc = self.run_cli(
            "setup", "--url", self.base, "--shared-root", str(self.shared), "--json"
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = self.json_out(proc)
        self.assertEqual(data["status"], "configured")
        self.assertEqual(data["hindsight_url"], self.base)
        self.assertEqual(data["banks"], [])
        self.assertTrue(config_file.is_file())
        self.assertTrue(manifest_file.is_file())
        saved = json.loads(config_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["hindsight_url"], self.base)
        self.assertEqual(saved["api_key_env"], "HINDSIGHT_API_KEY")

    def test_setup_asks_for_api_key_when_server_requires_auth(self) -> None:
        self.state.auth = "test-key-value"
        env = dict(self.env)
        proc = self.run_cli(
            "setup",
            "--url",
            self.base,
            "--shared-root",
            str(self.shared),
            "--json",
            env=env,
        )
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        data = self.json_out(proc)
        self.assertEqual(data["status"], "api_key_needed")
        self.assertIn("HINDSIGHT_API_KEY", data["ask"])
        self.assertNotIn("test-key-value", proc.stdout + proc.stderr)

        env["HINDSIGHT_TEST_KEY"] = "test-key-value"
        proc = self.run_cli(
            "setup",
            "--url",
            self.base,
            "--api-key-env",
            "HINDSIGHT_TEST_KEY",
            "--shared-root",
            str(self.shared),
            "--json",
            env=env,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = self.json_out(proc)
        self.assertEqual(data["status"], "configured")
        self.assertEqual(data["api_key"]["source"], "env")
        self.assertNotIn("test-key-value", proc.stdout + proc.stderr)

    def test_probe_banks_status_verify_and_gate(self) -> None:
        self.state.banks = {"one@host": {"name": "One @ host"}}
        proc = self.run_cli("probe", "--url", self.base, "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = self.json_out(proc)
        self.assertEqual(data["status"], "healthy")
        self.assertEqual(data["banks"], ["one@host"])

        proc = self.run_cli(
            "setup", "--url", self.base, "--shared-root", str(self.shared)
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

        proc = self.run_cli("status", "--shared-root", str(self.shared), "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.json_out(proc)["status"], "ready")

        proc = self.run_cli("banks", "--shared-root", str(self.shared), "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.json_out(proc)["bank_ids"], ["one@host"])

        proc = self.run_cli("verify", "--shared-root", str(self.shared), "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.json_out(proc)["status"], "verified")

        proc = self.run_cli("gate", "--shared-root", str(self.shared))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(
            json.loads(proc.stdout.strip().splitlines()[-1]),
            {"wakeAgent": True, "reason": "first_run"},
        )
        proc = self.run_cli("gate", "--shared-root", str(self.shared))
        self.assertEqual(
            json.loads(proc.stdout.strip().splitlines()[-1]),
            {"wakeAgent": False, "reason": "unchanged"},
        )
        gate_file = self.shared / "openbot-config" / "skills" / "hindsight-setup" / "state" / "gate.json"
        gate_before = gate_file.read_text(encoding="utf-8")
        proc = self.run_cli(
            "gate", "--shared-root", str(self.shared), "--dry-run", "--force"
        )
        self.assertEqual(
            json.loads(proc.stdout.strip().splitlines()[-1]),
            {"wakeAgent": True, "reason": "forced"},
        )
        self.assertEqual(gate_file.read_text(encoding="utf-8"), gate_before)

        self.state.health_fail = True
        proc = self.run_cli("verify", "--shared-root", str(self.shared), "--json")
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertEqual(self.json_out(proc)["status"], "not_verified")

    def test_create_bank_dry_run_existing_and_real(self) -> None:
        self.state.banks = {"existing@host": {"name": "Existing"}}
        self.assertEqual(
            self.run_cli("setup", "--url", self.base, "--shared-root", str(self.shared)).returncode,
            0,
        )
        proc = self.run_cli(
            "create-bank", "new@host", "--name", "New @ host", "--dry-run",
            "--shared-root", str(self.shared), "--json",
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = self.json_out(proc)
        self.assertEqual(data["status"], "dry_run")
        self.assertTrue(data["would_create"])
        self.assertNotIn("new@host", self.state.banks)

        proc = self.run_cli(
            "create-bank", "new@host", "--name", "New @ host",
            "--shared-root", str(self.shared), "--json",
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue(self.json_out(proc)["created"])
        self.assertIn("new@host", self.state.banks)

        proc = self.run_cli(
            "create-bank", "existing@host", "--shared-root", str(self.shared), "--json"
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = self.json_out(proc)
        self.assertEqual(data["status"], "exists")
        self.assertFalse(data["changed"])
        self.assertEqual(self.state.banks["existing@host"]["name"], "Existing")

        proc = self.run_cli(
            "create-bank", "Bad/ID", "--shared-root", str(self.shared), "--json"
        )
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(self.json_out(proc)["status"], "invalid_value")

    def test_import_template_dry_run_apply_and_missing_bank(self) -> None:
        self.state.banks = {"agent@host": {"name": "Agent"}}
        self.assertEqual(
            self.run_cli("setup", "--url", self.base, "--shared-root", str(self.shared)).returncode,
            0,
        )
        proc = self.run_cli(
            "import-template", "missing@host", "--shared-root", str(self.shared), "--json"
        )
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(self.json_out(proc)["status"], "bank_missing")

        proc = self.run_cli(
            "import-template", "agent@host", "--dry-run",
            "--shared-root", str(self.shared), "--json",
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = self.json_out(proc)
        self.assertEqual(data["status"], "dry_run")
        self.assertFalse(data["applied"])
        self.assertEqual(len(self.state.imports), 1)
        self.assertTrue(self.state.imports[0]["dry_run"])
        self.assertEqual(self.state.imports[0]["body"].get("version"), "1")

        proc = self.run_cli(
            "import-template", "agent@host", "--shared-root", str(self.shared), "--json"
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = self.json_out(proc)
        self.assertEqual(data["status"], "imported")
        self.assertTrue(data["applied"])
        self.assertEqual(len(self.state.imports), 2)
        self.assertFalse(self.state.imports[1]["dry_run"])

        bad = self.tmp / "bad.json"
        bad.write_text("{not json", encoding="utf-8")
        proc = self.run_cli(
            "import-template", "agent@host", "--file", str(bad),
            "--shared-root", str(self.shared), "--json",
        )
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(self.json_out(proc)["status"], "invalid_template")

    def test_uninstall_is_dry_run_by_default_and_scoped(self) -> None:
        self.assertEqual(
            self.run_cli("setup", "--url", self.base, "--shared-root", str(self.shared)).returncode,
            0,
        )
        other = self.shared / "openbot-config" / "skills" / "other-skill" / "config.json"
        other.parent.mkdir(parents=True)
        other.write_text("{}\n", encoding="utf-8")
        skill_dir = self.shared / "openbot-config" / "skills" / "hindsight-setup"
        proc = self.run_cli("uninstall", "--shared-root", str(self.shared), "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = self.json_out(proc)
        self.assertFalse(data["removed"])
        self.assertTrue(skill_dir.exists())
        proc = self.run_cli(
            "uninstall", "--shared-root", str(self.shared), "--yes", "--json"
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = self.json_out(proc)
        self.assertTrue(data["removed"])
        self.assertFalse(skill_dir.exists())
        self.assertTrue(other.is_file())


def run(verbosity: int = 2) -> bool:
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(SkillSelftest)
    result = unittest.TextTestRunner(verbosity=verbosity).run(suite)
    return result.wasSuccessful()


if __name__ == "__main__":
    raise SystemExit(0 if run() else 1)
