"""Offline end-to-end tests for the hindsight-value-check skill."""

from __future__ import annotations

import json
import os
import pathlib
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

HERE = pathlib.Path(__file__).resolve().parent
CLI = HERE / "skill.py"


class _State:
    def __init__(self) -> None:
        self.auth: str | None = None
        self.health_fail = False
        self.recalls: list[str] = []
        self.bank_id = "agent@host"


class _Handler(BaseHTTPRequestHandler):
    state: _State

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _authorized(self) -> bool:
        if not self.state.auth:
            return True
        return self.headers.get("Authorization") == f"Bearer {self.state.auth}"

    def _send(self, code: int, payload: Any) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> Any:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        return json.loads(raw.decode("utf-8"))

    def do_GET(self) -> None:  # noqa: N802
        if not self._authorized():
            self._send(401, {"detail": "unauthorized"})
            return
        path, _, _query = self.path.partition("?")
        bid = self.state.bank_id
        if path == "/health":
            if self.state.health_fail:
                self._send(503, {"status": "down"})
            else:
                self._send(200, {"status": "ok"})
            return
        if path == "/v1/default/banks":
            self._send(200, {"banks": [{"bank_id": bid, "last_write_at": "2026-12-17T00:00:00Z"}]})
            return
        prefix = f"/v1/default/banks/{bid}"
        if path == f"{prefix}/stats":
            self._send(
                200,
                {
                    "total_nodes": 3,
                    "total_documents": 1,
                    "total_links": 2,
                    "nodes_by_fact_type": {"world": 2, "experience": 1, "observation": 1},
                    "operations_by_status": {"done": 3},
                    "failed_operations": 0,
                    "failed_consolidation": 0,
                },
            )
            return
        if path == f"{prefix}/llm-requests/stats":
            self._send(
                200,
                {
                    "buckets": [
                        {
                            "total": 3,
                            "tokens": {"input": 100, "output": 50, "cached": 10, "thoughts": 5, "total": 165},
                            "statuses": {"error": 0},
                            "series": {"recall": {"calls": 2, "tokens": 20, "errors": 0, "duration_ms": 10}},
                        }
                    ]
                },
            )
            return
        if path == f"{prefix}/mental-models":
            self._send(200, {"items": [{"id": "mm-1", "name": "Lessons"}]})
            return
        if path == f"{prefix}/mental-models/mm-1":
            self._send(
                200,
                {
                    "id": "mm-1",
                    "name": "Lessons",
                    "content": "Keep lessons concise.",
                    "is_stale": False,
                    "last_refreshed_at": "2026-12-17T00:00:00Z",
                },
            )
            return
        if path == f"{prefix}/directives":
            self._send(200, {"directives": [{"name": "one"}, {"name": "two"}]})
            return
        if path == f"{prefix}/memories/list":
            self._send(
                200,
                {
                    "items": [
                        {
                            "id": "fact-1",
                            "state": "valid",
                            "text": "Versions live in the changelog; no git tag or release is created.",
                        },
                        {
                            "id": "fact-2",
                            "state": "valid",
                            "text": "old deployment uses port 3000 and was replaced",
                        },
                        {
                            "id": "fact-3",
                            "state": "valid",
                            "text": "The current port is 8080.",
                        },
                    ],
                    "total": 3,
                },
            )
            return
        self._send(404, {"detail": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        if not self._authorized():
            self._send(401, {"detail": "unauthorized"})
            return
        path, _, _query = self.path.partition("?")
        bid = self.state.bank_id
        if path == f"/v1/default/banks/{bid}/memories/recall":
            body = self._body()
            query = str(body.get("query") or "")
            self.state.recalls.append(query)
            lower = query.lower()
            if "release" in lower:
                results = [{"id": "fact-1", "type": "world", "text": "Versions live in the changelog; no git tag or release is created."}]
            elif "port" in lower:
                results = [{"id": "fact-3", "type": "world", "text": "The current port is 8080."}]
            else:
                results = []
            self._send(200, {"results": results})
            return
        self._send(404, {"detail": "not found"})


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
        self._tmp = tempfile.TemporaryDirectory(prefix="hindsight-value-")
        self.tmp = pathlib.Path(self._tmp.name)
        self.shared = self.tmp / "Shared"
        self.shared.mkdir()
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.state.auth = None
        self.state.health_fail = False
        self.state.recalls = []
        self.env = {
            key: value
            for key, value in os.environ.items()
            if not key.upper().startswith(("OPENBOT_", "HINDSIGHT_"))
        }
        self.env["HOME"] = str(self.home)
        self.env["USERPROFILE"] = str(self.home)
        self.env["PYTHONDONTWRITEBYTECODE"] = "1"
        self.env.pop("PYTHONPATH", None)
        self.openbot_dir = self.tmp / "openbot-data"
        self.openbot_dir.mkdir()
        self.openbot_db = self.openbot_dir / "openbot.db"
        self.make_openbot_db(self.openbot_db, "Agent")
        self.opencode_db = self.tmp / "opencode.db"
        self.make_opencode_db(self.opencode_db)
        self.grok_sessions = self.tmp / "grok-sessions"
        self.grok_sessions.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def make_openbot_db(self, path: pathlib.Path, agent_name: str) -> None:
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE projection_agents (agent_id TEXT, agent_json TEXT)")
        conn.execute("CREATE TABLE projection_provider_sessions (external_session_id TEXT, thread_id TEXT)")
        conn.execute(
            "INSERT INTO projection_agents VALUES (?, ?)",
            ("agent-1", json.dumps({"name": agent_name})),
        )
        conn.commit()
        conn.close()

    def make_opencode_db(self, path: pathlib.Path) -> None:
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE session_v2 (id TEXT, directory TEXT)")
        conn.execute("CREATE TABLE session_part (session_id TEXT, type TEXT, time_created INTEGER, data TEXT)")
        conn.commit()
        conn.close()

    def write_config(self, **overrides: Any) -> pathlib.Path:
        values = {
            "hindsight_url": self.base,
            "api_key_env": "HINDSIGHT_API_KEY",
            "host_record": "",
            "openbot_db": str(self.openbot_db),
            "opencode_db": str(self.opencode_db),
            "grok_sessions": str(self.grok_sessions),
        }
        values.update(overrides)
        path = self.shared / "openbot-config" / "skills" / "hindsight-value-check" / "config.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(values, indent=2) + "\n", encoding="utf-8")
        return path

    def golden_data(self) -> dict[str, Any]:
        return {
            "schema": 1,
            "description": "Test golden questions",
            "recall": {"budget": "low", "max_tokens": 800, "top_k": 5},
            "banks": {
                self.state.bank_id: {
                    "questions": [
                        {
                            "id": "R1",
                            "kind": "retrieval",
                            "query": "What does the release rule say about version tags?",
                            "expected": "Versions live in the changelog.",
                            "match_any": ["versions live in the changelog"],
                            "expected_fact_ids": ["fact-1"],
                        },
                        {
                            "id": "F1",
                            "kind": "freshness",
                            "query": "What is the current port?",
                            "expected": "The current port is 8080.",
                            "match_any": ["current port is 8080"],
                            "expected_fact_ids": ["fact-3"],
                        },
                    ],
                    "stale_claims": [
                        {
                            "id": "S1",
                            "description": "Old deployment port",
                            "pattern": "old deployment uses port 3000",
                            "truth": "The current port is 8080.",
                            "stale_since": "2026-12-16T00:00:00Z",
                        }
                    ],
                }
            },
        }

    def write_golden(self, data: dict[str, Any] | None = None) -> pathlib.Path:
        path = self.shared / "openbot-config" / "skills" / "hindsight-value-check" / "golden-questions.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data or self.golden_data(), indent=2) + "\n", encoding="utf-8")
        return path

    def run_cli(self, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CLI), *args],
            cwd=str(self.tmp),
            env=env or self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=90,
        )

    def json_out(self, proc: subprocess.CompletedProcess[str]) -> dict[str, Any]:
        return json.loads(proc.stdout)

    def test_describe(self) -> None:
        proc = self.run_cli("describe")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = self.json_out(proc)
        self.assertEqual(data["name"], "hindsight-value-check")
        self.assertIn("report", data["commands"])
        self.assertIn("hindsight_url", data["config_keys"])
        self.assertIn("api_key_env", data["config_keys"])
        self.assertFalse(data["secret"]["required"])
        self.assertEqual(data["skillkit"]["api"], 1)

    def test_setup_asks_url_and_creates_config_manifest_golden(self) -> None:
        proc = self.run_cli("setup", "--url", self.base, "--shared-root", str(self.shared), "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = self.json_out(proc)
        self.assertEqual(data["status"], "configured")
        self.assertEqual(data["banks"], [self.state.bank_id])
        self.assertTrue(data["golden_created"])
        self.assertEqual(data["golden_question_count"], 0)
        config_file = self.shared / "openbot-config" / "skills" / "hindsight-value-check" / "config.json"
        manifest = config_file.parent / "manifest.json"
        golden = config_file.parent / "golden-questions.json"
        self.assertTrue(config_file.is_file())
        self.assertTrue(manifest.is_file())
        self.assertTrue(golden.is_file())
        saved = json.loads(golden.read_text(encoding="utf-8"))
        self.assertIn(self.state.bank_id, saved["banks"])
        manifest_data = json.loads(manifest.read_text(encoding="utf-8"))
        self.assertIn("golden-questions.json", manifest_data["owned"])

    def test_setup_unreachable_and_invalid_url(self) -> None:
        import socket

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
        self.assertIn("--url", data["ask"])

        proc = self.run_cli(
            "setup", "--url", "ftp://wrong.example", "--shared-root", str(self.shared), "--json"
        )
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(self.json_out(proc)["status"], "invalid_value")

    def test_setup_discovers_matching_host_record(self) -> None:
        recorded_dir = self.tmp / "recorded-openbot"
        recorded_dir.mkdir()
        (recorded_dir / "openbot.db").write_bytes(b"")
        host_file = self.shared / "openbot-hosts" / "hosts" / "demo" / "host.json"
        host_file.parent.mkdir(parents=True)
        host_file.write_text(
            json.dumps(
                {
                    "schema": 3,
                    "host": "demo-host",
                    "os": "linux",
                    "runtime": "native",
                    "paths": {"openbot_config": str(recorded_dir)},
                }
            ),
            encoding="utf-8",
        )
        env = dict(self.env)
        env["OPENBOT_CONFIG_DIR"] = str(recorded_dir)
        proc = self.run_cli(
            "setup",
            "--url",
            self.base,
            "--shared-root",
            str(self.shared),
            "--json",
            env=env,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = self.json_out(proc)
        self.assertEqual(data["host_record"], str(host_file))
        self.assertTrue(data["local_sources"]["openbot_db"])
        config_file = self.shared / "openbot-config" / "skills" / "hindsight-value-check" / "config.json"
        saved = json.loads(config_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["host_record"], str(host_file))

    def test_optional_api_key_for_protected_endpoint(self) -> None:
        self.state.auth = "test-key-value"
        proc = self.run_cli(
            "setup", "--url", self.base, "--shared-root", str(self.shared), "--json"
        )
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        data = self.json_out(proc)
        self.assertEqual(data["status"], "api_key_needed")
        self.assertIn("HINDSIGHT_API_KEY", data["ask"])
        self.assertNotIn("test-key-value", proc.stdout + proc.stderr)

        env = dict(self.env)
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

        proc = self.run_cli(
            "verify", "--shared-root", str(self.shared), "--json", env=env
        )
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)

    def test_status_and_verify_need_golden_questions(self) -> None:
        self.assertEqual(
            self.run_cli("setup", "--url", self.base, "--shared-root", str(self.shared)).returncode,
            0,
        )
        proc = self.run_cli("status", "--shared-root", str(self.shared), "--json")
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertEqual(self.json_out(proc)["status"], "golden_questions_needed")

        self.write_golden()
        proc = self.run_cli("status", "--shared-root", str(self.shared), "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = self.json_out(proc)
        self.assertEqual(data["status"], "ready")
        self.assertEqual(data["golden_question_count"], 2)

        proc = self.run_cli("verify", "--shared-root", str(self.shared), "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.json_out(proc)["status"], "verified")

        self.state.health_fail = True
        proc = self.run_cli("verify", "--shared-root", str(self.shared), "--json")
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertEqual(self.json_out(proc)["status"], "not_verified")

    def test_report_skip_golden_and_full_golden(self) -> None:
        dry_setup = self.run_cli("setup", "--url", self.base, "--shared-root", str(self.shared), "--dry-run", "--json")
        self.assertEqual(dry_setup.returncode, 0, dry_setup.stdout + dry_setup.stderr)
        self.assertTrue(self.json_out(dry_setup)["dry_run"])
        self.assertFalse((self.shared / "openbot-config" / "skills" / "hindsight-value-check" / "config.json").exists())

        self.assertEqual(
            self.run_cli("setup", "--url", self.base, "--shared-root", str(self.shared)).returncode,
            0,
        )
        self.write_config(hindsight_url=self.base)
        proc = self.run_cli(
            "report", "--skip-golden", "--shared-root", str(self.shared), "--json"
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        report = self.json_out(proc)
        self.assertEqual(report["banks"][0]["bank_id"], self.state.bank_id)
        self.assertEqual(report["banks"][0]["facts"], 3)
        self.assertEqual(report["tokens"] if "tokens" in report else report["banks"][0]["tokens"]["total"], 165)
        self.assertNotIn("quality", report)

        self.write_golden()
        self.write_config(hindsight_url=self.base)
        recalls_before = len(self.state.recalls)
        dry_report_json = self.run_cli("report", "--dry-run", "--shared-root", str(self.shared), "--json")
        self.assertEqual(dry_report_json.returncode, 0, dry_report_json.stdout + dry_report_json.stderr)
        dry_rep = self.json_out(dry_report_json)
        self.assertTrue(dry_rep["dry_run"])
        self.assertIn("planned_golden_probes", dry_rep)
        self.assertEqual(len(self.state.recalls), recalls_before)
        self.assertFalse((self.shared / "openbot-config" / "skills" / "hindsight-value-check" / "state" / "golden-probes.json").exists())

        dry_report_md = self.run_cli("report", "--dry-run", "--shared-root", str(self.shared))
        self.assertEqual(dry_report_md.returncode, 0, dry_report_md.stdout + dry_report_md.stderr)
        self.assertIn("**Dry run:**", dry_report_md.stdout)
        self.assertIn("Planned golden probes:", dry_report_md.stdout)
        self.assertEqual(len(self.state.recalls), recalls_before)

        proc = self.run_cli("report", "--shared-root", str(self.shared), "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        report = self.json_out(proc)
        quality = report["quality"]["golden"]
        self.assertEqual(quality["summary"]["retrieval_hits"], 1)
        self.assertEqual(quality["summary"]["retrieval_total"], 1)
        self.assertEqual(quality["summary"]["freshness_passed"], 1)
        self.assertEqual(quality["summary"]["freshness_total"], 1)
        self.assertEqual(quality["summary"]["stored_stale_facts"], 1)
        self.assertEqual(quality["summary"]["hits"], 2)
        self.assertTrue((self.shared / "openbot-config" / "skills" / "hindsight-value-check" / "state" / "golden-probes.json").is_file())
        self.assertIn("runtime_audit", report["quality"])

        self.write_config(hindsight_url=self.base)
        proc = self.run_cli("report", "--shared-root", str(self.shared))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("# Hindsight value report", proc.stdout)
        self.assertIn("Recall quality (golden questions)", proc.stdout)

    def test_report_errors_and_host_record(self) -> None:
        proc = self.run_cli("report", "--shared-root", str(self.shared), "--json")
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertEqual(self.run_cli("status", "--shared-root", str(self.shared), "--json").returncode, 2)

        recorded_dir = self.tmp / "recorded-openbot"
        recorded_dir.mkdir()
        recorded_db = recorded_dir / "openbot.db"
        self.make_openbot_db(recorded_db, "Recorded Agent")
        old_db = self.tmp / "old-openbot" / "openbot.db"
        old_db.parent.mkdir()
        self.make_openbot_db(old_db, "Old Agent")
        record = self.tmp / "host.json"
        record.write_text(
            json.dumps(
                {
                    "schema": 3,
                    "host": "demo-host",
                    "os": "linux",
                    "runtime": "native",
                    "paths": {"openbot_config": str(recorded_dir)},
                }
            ),
            encoding="utf-8",
        )
        self.write_config(host_record=str(record), openbot_db=str(old_db), hindsight_url=self.base)
        proc = self.run_cli(
            "report", "--skip-golden", "--shared-root", str(self.shared), "--json"
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        report = self.json_out(proc)
        self.assertIn("Recorded Agent", report["openbot_agents"])
        self.assertNotIn("Old Agent", report["openbot_agents"])

        self.write_config(hindsight_url=self.base)
        bad = self.write_golden({"banks": "not-a-map"})
        self.assertTrue(bad.is_file())
        proc = self.run_cli("report", "--shared-root", str(self.shared), "--json")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        err_payload = self.json_out(proc)
        self.assertFalse(err_payload["ok"])
        self.assertEqual(err_payload["status"], "invalid_golden")

    def test_gate_and_uninstall(self) -> None:
        proc = self.run_cli("gate", "--shared-root", str(self.shared))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(json.loads(proc.stdout.strip().splitlines()[-1]), {"wakeAgent": True, "reason": "setup_required"})

        self.assertEqual(
            self.run_cli("setup", "--url", self.base, "--shared-root", str(self.shared)).returncode,
            0,
        )
        proc = self.run_cli("gate", "--dry-run", "--shared-root", str(self.shared))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(json.loads(proc.stdout.strip().splitlines()[-1]), {"wakeAgent": True, "reason": "changed"})
        proc = self.run_cli("gate", "--shared-root", str(self.shared))
        self.assertEqual(json.loads(proc.stdout.strip().splitlines()[-1]), {"wakeAgent": True, "reason": "changed"})
        proc = self.run_cli("gate", "--dry-run", "--shared-root", str(self.shared))
        self.assertEqual(json.loads(proc.stdout.strip().splitlines()[-1]), {"wakeAgent": False, "reason": "unchanged"})
        proc = self.run_cli("gate", "--shared-root", str(self.shared))
        self.assertEqual(json.loads(proc.stdout.strip().splitlines()[-1]), {"wakeAgent": False, "reason": "unchanged"})

        other = self.shared / "openbot-config" / "skills" / "other-skill" / "config.json"
        other.parent.mkdir(parents=True)
        other.write_text("{}\n", encoding="utf-8")
        skill_dir = self.shared / "openbot-config" / "skills" / "hindsight-value-check"
        proc = self.run_cli("uninstall", "--shared-root", str(self.shared), "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertFalse(self.json_out(proc)["removed"])
        proc = self.run_cli("uninstall", "--shared-root", str(self.shared), "--yes", "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue(self.json_out(proc)["removed"])
        self.assertFalse(skill_dir.exists())
        self.assertTrue(other.is_file())


def run(verbosity: int = 2) -> bool:
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(SkillSelftest)
    result = unittest.TextTestRunner(verbosity=verbosity).run(suite)
    return result.wasSuccessful()


if __name__ == "__main__":
    raise SystemExit(0 if run() else 1)
