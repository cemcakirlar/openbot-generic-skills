"""Offline end-to-end tests for the dokploy-openbot-setup skill."""

from __future__ import annotations

import base64
import contextlib
import io
import json
import os
import pathlib
import shlex
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

HERE = pathlib.Path(__file__).resolve().parent
CLI = HERE / "skill.py"
REPO_ROOT = HERE.parents[2]
LIB_DIR = REPO_ROOT / "lib"
if str(LIB_DIR) not in sys.path:
    sys.path.insert(0, str(LIB_DIR))
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import container_ops as ops  # noqa: E402
import skill as skill_mod  # noqa: E402

TEST_KEY = "dokploy-test-panel-key-not-real"
CONTAINER_WORK = "/openbot-work"


class _State:
    def __init__(self) -> None:
        self.key = TEST_KEY
        self.projects: list[dict[str, Any]] = [
            {
                "projectId": "proj-1",
                "name": "Open Bot",
                "environments": [
                    {
                        "environmentId": "env-1",
                        "name": "production",
                        "isDefault": True,
                        "compose": [],
                    }
                ],
            }
        ]
        self.providers: list[dict[str, Any]] = [
            {"githubId": "gh-1", "gitProvider": {"name": "demo-github"}}
        ]
        self.composes: dict[str, dict[str, Any]] = {}
        self.containers: dict[str, list[dict[str, Any]]] = {}
        self.container_files: dict[tuple[str, str], str] = {}
        self.schedules: dict[str, dict[str, Any]] = {}
        self.calls: list[tuple[str, str]] = []
        self.register_should_succeed = True
        self.rename_should_succeed = True
        self.current_display_name = "demo-host"
        self.next_id = 1

    def next_seq(self, prefix: str) -> str:
        val = f"{prefix}-{self.next_id}"
        self.next_id += 1
        return val


class _Handler(BaseHTTPRequestHandler):
    state: _State

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send(self, code: int, payload: Any) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        return json.loads(raw.decode("utf-8"))

    def _auth(self) -> bool:
        return self.headers.get("x-api-key") == self.state.key

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        endpoint = parsed.path.removeprefix("/api/")
        params = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        self.state.calls.append(("GET", endpoint))
        if not self._auth():
            self._send(401, {"message": "unauthorized"})
            return

        if endpoint == "project.all":
            self._send(200, self.state.projects)
            return
        if endpoint == "github.githubProviders":
            self._send(200, self.state.providers)
            return
        if endpoint == "compose.one":
            cid = params.get("composeId", "")
            rec = self.state.composes.get(cid)
            if not rec:
                self._send(404, {"message": "not found"})
            else:
                self._send(200, rec)
            return
        if endpoint == "docker.getContainersByAppNameMatch":
            app_name = params.get("appName", "")
            if params.get("appType") != "docker-compose":
                self._send(200, [])
                return
            self._send(200, self.state.containers.get(app_name, []))
            return
        if endpoint == "docker.readContainerFile":
            cid = params.get("containerId", "")
            path = params.get("path", "")
            key = (cid, path)
            if key not in self.state.container_files:
                self._send(404, {"message": "missing file"})
                return
            encoded = base64.b64encode(self.state.container_files[key].encode("utf-8")).decode("ascii")
            self._send(200, {"content": encoded})
            return
        self._send(404, {"message": f"unknown GET {endpoint}"})

    def do_POST(self) -> None:  # noqa: N802
        endpoint = urlparse(self.path).path.removeprefix("/api/")
        body = self._body()
        self.state.calls.append(("POST", endpoint))
        if not self._auth():
            self._send(401, {"message": "unauthorized"})
            return

        if endpoint == "compose.create":
            cid = self.state.next_seq("compose")
            app_name = f"{body['appName']}-abc"
            rec = {
                "composeId": cid,
                "name": body["name"],
                "appName": app_name,
                "composeStatus": "idle",
                "sourceType": "github",
                # Simulate Dokploy dropping git fields on create until compose.update runs.
                "owner": "",
                "repository": "",
                "branch": "",
                "composePath": "",
                "composeType": body.get("composeType", "docker-compose"),
            }
            self.state.composes[cid] = rec
            self.state.projects[0]["environments"][0]["compose"].append(rec)
            self._send(200, {"composeId": cid, "appName": app_name})
            return

        if endpoint == "compose.update":
            cid = body["composeId"]
            rec = self.state.composes.get(cid)
            if not rec:
                self._send(404, {"message": "not found"})
                return
            for k, v in body.items():
                if k != "composeId":
                    rec[k] = v
            self._send(200, rec)
            return

        if endpoint == "compose.deploy":
            cid = body["composeId"]
            rec = self.state.composes[cid]
            rec["composeStatus"] = "done"
            app_name = rec["appName"]
            self.state.containers[app_name] = [
                {
                    "containerId": f"ctr-{cid}",
                    "name": f"openbot-{rec['name']}",
                    "state": "running",
                }
            ]
            self._send(200, {"ok": True})
            return

        if endpoint == "compose.delete":
            cid = body["composeId"]
            rec = self.state.composes.pop(cid, None)
            if not rec:
                self._send(404, {"message": "not found"})
                return
            env_compose = self.state.projects[0]["environments"][0]["compose"]
            self.state.projects[0]["environments"][0]["compose"] = [
                item for item in env_compose if item.get("composeId") != cid
            ]
            self.state.containers.pop(rec["appName"], None)
            self._send(200, rec)
            return

        if endpoint == "docker.writeContainerFile":
            self.state.container_files[(body["containerId"], body["path"])] = body["content"]
            self._send(200, {"ok": True})
            return

        if endpoint == "docker.deleteContainerFile":
            self.state.container_files.pop((body["containerId"], body["path"]), None)
            self._send(200, {"ok": True})
            return

        if endpoint == "schedule.create":
            sid = self.state.next_seq("sched")
            self.state.schedules[sid] = body
            self._send(200, {"scheduleId": sid})
            return

        if endpoint == "schedule.runManually":
            sid = body["scheduleId"]
            sched = self.state.schedules[sid]
            cmd = sched["command"]
            compose = self.state.composes[sched["composeId"]]
            containers = self.state.containers.get(compose["appName"], [])
            cid = containers[0]["containerId"]
            out_path = f"{CONTAINER_WORK}/hostctl-out.txt"
            run_script = self.state.container_files.get((cid, f"{CONTAINER_WORK}/hostctl-run"), "")
            if "openbot login --claim" in run_script:
                claim_val = self.state.container_files.get((cid, f"{CONTAINER_WORK}/hostctl-claim.txt"), "")
                m = shlex.split(cmd)
                server_arg = m[2] if len(m) > 2 else "demo-host"
                if self.state.register_should_succeed and claim_val == "one-time-claim-xyz":
                    self.state.current_display_name = server_arg
                    out = (
                        "== host ctr ==\n"
                        "== before ==\n"
                        "Server: signed out\n"
                        "login exit=0\n"
                        "== after ==\n"
                        f"Server: {server_arg}\n"
                        "Account: owner@example.test\n"
                        "== done ==\n"
                    )
                else:
                    out = (
                        "== before ==\n"
                        "Server: signed out\n"
                        "login exit=1\n"
                        "== after ==\n"
                        "Server: signed out\n"
                        "== done ==\n"
                    )
            elif "openbot name" in run_script:
                m = shlex.split(cmd)
                new_name = m[2] if len(m) > 2 else ""
                if self.state.rename_should_succeed and new_name:
                    self.state.current_display_name = new_name
                out = (
                    f"Server: {self.state.current_display_name}\n"
                    "--- status ---\n"
                    f"Server: {self.state.current_display_name}\n"
                    "== done ==\n"
                )
            else:
                out = f"Server: {self.state.current_display_name}\nAccount: owner@example.test\n== done ==\n"
            self.state.container_files[(cid, out_path)] = out
            self._send(200, {"ok": True})
            return

        if endpoint == "schedule.delete":
            self.state.schedules.pop(body["scheduleId"], None)
            self._send(200, {"ok": True})
            return

        self._send(404, {"message": f"unknown POST {endpoint}"})


class SkillSelftest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="dokploy-openbot-selftest-")
        self.root = pathlib.Path(self._tmp.name)
        self.shared = self.root / "Shared"
        self.shared.mkdir()
        self.home = self.root / "home"
        self.home.mkdir()
        self.vault = self.root / "vault"
        self.vault.mkdir()
        self.work = self.root / "work"
        self.work.mkdir()

        self.state = _State()

        class BoundHandler(_Handler):
            state = self.state

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), BoundHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.panel_url = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self._tmp.cleanup()

    def _env(self, extra: dict[str, str | None] | None = None) -> dict[str, str]:
        blocked = {
            "DOKPLOY_API_KEY",
            "DOKPLOY_URL",
            "DOKPLOY_PANEL",
            "OPENBOT_SKILLS_HOME",
            "OPENBOT_SKILLS_CONFIG",
            "OPENBOT_SHARED_DIR",
            "OPENBOT_HOME",
            "OPENBOT_SKILLKIT_PATH",
            "OPENBOT_VAULT_DIR",
        }
        env = {k: v for k, v in os.environ.items() if k.upper() not in blocked}
        env["HOME"] = str(self.home)
        env["USERPROFILE"] = str(self.home)
        env["APPDATA"] = str(self.root / "appdata")
        env["XDG_CONFIG_HOME"] = str(self.root / "xdg-config")
        env["OPENBOT_VAULT_DIR"] = str(self.vault)
        for k, v in (extra or {}).items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v
        return env

    def _run(
        self,
        *args: str,
        env_extra: dict[str, str | None] | None = None,
        input_text: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        cmd = [sys.executable, str(CLI), *args]
        if args and args[0] not in ("describe", "selftest") and "--shared-root" not in args:
            cmd += ["--shared-root", str(self.shared)]
        return subprocess.run(
            cmd,
            env=self._env(env_extra),
            cwd=str(self.work),
            input=input_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )

    def _setup_ready(self) -> None:
        (self.vault / "DOKPLOY_API_KEY").write_text(TEST_KEY + "\n", encoding="utf-8")
        proc = self._run(
            "setup",
            "--url",
            self.panel_url,
            "--project",
            "Open Bot",
            "--template-owner",
            "demo-owner",
            "--template-repository",
            "hosts-repo",
            "--container-work-dir",
            CONTAINER_WORK,
            "--json",
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_describe_and_setup_probes_dokploy_panel_access(self) -> None:
        desc = self._run("describe")
        self.assertEqual(desc.returncode, 0, desc.stdout + desc.stderr)
        info = json.loads(desc.stdout)
        self.assertEqual(info["name"], "dokploy-openbot-setup")
        for cmd in ("describe", "setup", "status", "gate", "create", "register", "host-status", "rename", "delete", "verify", "uninstall", "selftest"):
            self.assertIn(cmd, info["commands"])

        # Seed dokploy-panel-access config to verify setup probes panel_url from it.
        panel_cfg = self.shared / "openbot-config" / "skills" / "dokploy-panel-access" / "config.json"
        panel_cfg.parent.mkdir(parents=True)
        panel_cfg.write_text(
            json.dumps({"panel_url": self.panel_url, "api_key_env": "DOKPLOY_API_KEY"}),
            encoding="utf-8",
        )
        # Missing project asks with exit 2.
        proc = self._run("setup", "--json")
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["field"], "project")

        # Missing key with --dry-run does NOT write config, then real setup saves config and exits 2.
        cfg_file = self.shared / "openbot-config" / "skills" / "dokploy-openbot-setup" / "config.json"
        dry_setup = self._run(
            "setup",
            "--project",
            "Open Bot",
            "--template-owner",
            "demo-owner",
            "--template-repository",
            "hosts-repo",
            "--container-work-dir",
            CONTAINER_WORK,
            "--dry-run",
            "--json",
        )
        self.assertEqual(dry_setup.returncode, 2, dry_setup.stdout + dry_setup.stderr)
        self.assertTrue(json.loads(dry_setup.stdout)["dry_run"])
        self.assertFalse(cfg_file.exists())

        proc = self._run(
            "setup",
            "--project",
            "Open Bot",
            "--template-owner",
            "demo-owner",
            "--template-repository",
            "hosts-repo",
            "--container-work-dir",
            CONTAINER_WORK,
            "--json",
        )
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["status"], "api_key_needed")

        # With vault key present, setup --dry-run leaves config unchanged (would_write == []), then real setup succeeds.
        (self.vault / "DOKPLOY_API_KEY").write_text(TEST_KEY + "\n", encoding="utf-8")
        dry_ready = self._run("setup", "--dry-run", "--json")
        self.assertEqual(dry_ready.returncode, 0, dry_ready.stdout + dry_ready.stderr)
        dry_payload = json.loads(dry_ready.stdout)
        self.assertTrue(dry_payload["dry_run"])
        self.assertEqual(dry_payload["would_write"], [])

        proc = self._run("setup", "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["status"], "ready")

    def test_gate_dry_run_verify_and_uninstall(self) -> None:
        proc = self._run("gate", "--json")
        self.assertEqual(proc.returncode, 0)
        self.assertTrue(json.loads(proc.stdout)["wakeAgent"])

        self._setup_ready()
        proc = self._run("status", "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["project"]["name"], "Open Bot")

        proc = self._run("verify", "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue(json.loads(proc.stdout)["verified"])

        # Gate wakes once on first ready run, then stays quiet; --dry-run does not write readiness.json.
        gate_file = self.shared / "openbot-config" / "skills" / "dokploy-openbot-setup" / "state" / "readiness.json"
        gate_before_first = gate_file.read_text(encoding="utf-8")
        self.assertTrue(json.loads(self._run("gate", "--dry-run", "--json").stdout)["wakeAgent"])
        self.assertEqual(gate_file.read_text(encoding="utf-8"), gate_before_first)
        self.assertTrue(json.loads(self._run("gate", "--json").stdout)["wakeAgent"])
        self.assertFalse(json.loads(self._run("gate", "--json").stdout)["wakeAgent"])
        gate_before = gate_file.read_text(encoding="utf-8")
        self.assertTrue(json.loads(self._run("gate", "--force", "--dry-run", "--json").stdout)["wakeAgent"])
        self.assertEqual(gate_file.read_text(encoding="utf-8"), gate_before)
        self.assertTrue(json.loads(self._run("gate", "--force", "--json").stdout)["wakeAgent"])

        # Wrong key causes verify mismatch (exit 3).
        (self.vault / "DOKPLOY_API_KEY").write_text("wrong-key\n", encoding="utf-8")
        proc = self._run("verify", "--json")
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)

        # Uninstall --dry-run preserves, --yes deletes only this skill's folder.
        dry = self._run("uninstall", "--dry-run", "--json")
        self.assertEqual(dry.returncode, 0)
        self.assertFalse(json.loads(dry.stdout)["removed"])
        yes = self._run("uninstall", "--yes", "--json")
        self.assertEqual(yes.returncode, 0)
        self.assertTrue(json.loads(yes.stdout)["removed"])
        self.assertFalse((self.shared / "openbot-config" / "skills" / "dokploy-openbot-setup").exists())

    def test_full_host_lifecycle_create_register_rename_status_delete(self) -> None:
        self._setup_ready()

        # Dry-run create makes no panel POST calls.
        calls_before = len(self.state.calls)
        dry = self._run(
            "create",
            "--name",
            "Ayşe Test",
            "--compose-path",
            "./hosts/ayse-test/docker/docker-compose.yml",
            "--dry-run",
            "--json",
        )
        self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
        self.assertEqual(json.loads(dry.stdout)["slug"], "ayse-test")
        self.assertEqual(len(self.state.calls), calls_before)

        # Real create + reconcile + deploy.
        created = self._run(
            "create",
            "--name",
            "Ayşe Test",
            "--compose-path",
            "./hosts/ayse-test/docker/docker-compose.yml",
            "--poll-interval",
            "0.01",
            "--json",
        )
        self.assertEqual(created.returncode, 0, created.stdout + created.stderr)
        created_data = json.loads(created.stdout)
        self.assertEqual(created_data["name"], "ayse-test")
        self.assertEqual(created_data["composeStatus"], "done")
        self.assertTrue(created_data["running"])
        compose_id = created_data["composeId"]
        self.assertEqual(
            self.state.composes[compose_id]["composePath"],
            "./hosts/ayse-test/docker/docker-compose.yml",
        )

        # Status & verify with target.
        v = self._run("verify", "--slug", "ayse-test", "--json")
        self.assertEqual(v.returncode, 0, v.stdout + v.stderr)

        # Dry-run register does not write claim or call panel.
        calls_before = len(self.state.calls)
        dry_reg = self._run("register", "--name", "Ayşe Test", "--dry-run", "--json")
        self.assertEqual(dry_reg.returncode, 0)
        self.assertTrue(json.loads(dry_reg.stdout)["dry_run"])
        self.assertEqual(len(self.state.calls), calls_before)

        # Real register via stdin claim + display rename + helper cleanup.
        reg = self._run(
            "register",
            "--name",
            "Ayşe Test",
            "--claim-stdin",
            "--json",
            input_text="one-time-claim-xyz\n",
        )
        self.assertEqual(reg.returncode, 0, reg.stdout + reg.stderr)
        reg_data = json.loads(reg.stdout)
        self.assertEqual(reg_data["display_name"], "Ayşe Test")
        self.assertEqual(self.state.container_files, {})
        self.assertEqual(self.state.schedules, {})

        # Host status.
        hst = self._run("host-status", "--slug", "ayse-test", "--json")
        self.assertEqual(hst.returncode, 0, hst.stdout + hst.stderr)
        self.assertIn("Ayşe Test", json.loads(hst.stdout)["output"])
        self.assertEqual(self.state.container_files, {})

        # Rename without --slug or --compose-id must fail without calling panel.
        calls_before = len(self.state.calls)
        bad_ren = self._run("rename", "--name", "Yeni İsim", "--json")
        self.assertEqual(bad_ren.returncode, 1, bad_ren.stdout + bad_ren.stderr)
        self.assertEqual(json.loads(bad_ren.stdout)["status"], "invalid_args")
        self.assertEqual(len(self.state.calls), calls_before)

        # Rename with explicit --slug and via --compose-id.
        calls_before = len(self.state.calls)
        dry_ren = self._run("rename", "--name", "Yeni İsim", "--slug", "ayse-test", "--dry-run", "--json")
        self.assertEqual(dry_ren.returncode, 0)
        self.assertEqual(json.loads(dry_ren.stdout)["slug"], "ayse-test")
        self.assertEqual(len(self.state.calls), calls_before)

        ren = self._run("rename", "--name", "Yeni İsim", "--slug", "ayse-test", "--json")
        self.assertEqual(ren.returncode, 0, ren.stdout + ren.stderr)
        self.assertEqual(self.state.current_display_name, "Yeni İsim")

        ren2 = self._run("rename", "--name", "Tekrar İsim", "--compose-id", compose_id, "--json")
        self.assertEqual(ren2.returncode, 0, ren2.stdout + ren2.stderr)
        self.assertEqual(self.state.current_display_name, "Tekrar İsim")

        # Delete dry-run then real delete with volumes.
        calls_before = len(self.state.calls)
        dry_del = self._run("delete", "--slug", "ayse-test", "--delete-volumes", "--dry-run", "--json")
        self.assertEqual(dry_del.returncode, 0)
        self.assertIn(compose_id, self.state.composes)
        self.assertEqual(len(self.state.calls), calls_before)

        deleted = self._run(
            "delete",
            "--slug",
            "ayse-test",
            "--delete-volumes",
            "--poll-interval",
            "0.01",
            "--json",
        )
        self.assertEqual(deleted.returncode, 0, deleted.stdout + deleted.stderr)
        self.assertTrue(json.loads(deleted.stdout)["delete_volumes"])
        self.assertNotIn(compose_id, self.state.composes)

    def test_quoting_and_registration_parser_unit(self) -> None:
        calls: list[str] = []
        orig_write, orig_exec = ops.write_file, ops.exec_sync
        try:
            ops.write_file = lambda api, cid, path, content: None
            ops.exec_sync = lambda api, cid, comp, svc, cmd, out_path, timeout=180: calls.append(cmd) or "ok"
            ops.run_script("api", "cid", "comp", "svc", "echo hi", "/work", args=["two words", "it's $HOME"])
            parts = shlex.split(calls[-1])
            self.assertEqual(parts[1:4], ["/work/hostctl-run", "two words", "it's $HOME"])
            with self.assertRaises(TypeError):
                ops.run_script("api", "cid", "comp", "svc", "echo hi", "/work", args="raw string")
        finally:
            ops.write_file, ops.exec_sync = orig_write, orig_exec

        # Before block saying signed out must not fail a successful after block.
        good = "== before ==\nServer: signed out\nlogin exit=0\n== after ==\nServer: demo-host\n"
        self.assertTrue(skill_mod.registration_state(good, "demo-host"))
        bad = "== before ==\nServer: signed out\nlogin exit=0\n== after ==\nServer: signed out\n"
        self.assertFalse(skill_mod.registration_state(bad, "demo-host"))

    def test_short_name_target_slug_and_lifecycle(self) -> None:
        for sample in ("Test", "Ab", "Ayşe", "a---"):
            _, expected_slug, _ = skill_mod.names_for(sample)
            self.assertEqual(skill_mod._target_slug(sample, None), expected_slug)
        self.assertIsNone(skill_mod._target_slug("!!!", None))

        self._setup_ready()
        created = self._run(
            "create",
            "--name",
            "Test",
            "--compose-path",
            "./hosts/test01/docker/docker-compose.yml",
            "--poll-interval",
            "0.01",
            "--json",
        )
        self.assertEqual(created.returncode, 0, created.stdout + created.stderr)
        self.assertEqual(json.loads(created.stdout)["name"], "test01")

        self.assertEqual(self._run("status", "--name", "Test", "--json").returncode, 0)
        self.assertEqual(self._run("verify", "--name", "Test", "--json").returncode, 0)
        self.assertEqual(self._run("host-status", "--name", "Test", "--json").returncode, 0)
        deleted = self._run("delete", "--name", "Test", "--delete-volumes", "--poll-interval", "0.01", "--json")
        self.assertEqual(deleted.returncode, 0, deleted.stdout + deleted.stderr)

    def test_blank_cleanup_warnings_and_fallback(self) -> None:
        class FailingBothApi:
            def post(self, endpoint: str, payload: dict[str, Any]) -> Any:
                if endpoint == "docker.deleteContainerFile":
                    raise RuntimeError("delete denied")
                if endpoint == "docker.writeContainerFile":
                    raise RuntimeError("write denied")
                raise AssertionError(endpoint)

        stderr_buf = io.StringIO()
        with contextlib.redirect_stderr(stderr_buf):
            failures = ops.blank(FailingBothApi(), "cid-1", ("/work/claim", "/work/out"))
        self.assertEqual(len(failures), 2)
        self.assertIn("/work/claim", failures[0][0])
        self.assertIn("delete denied", failures[0][1])
        self.assertIn("write denied", failures[0][1])
        self.assertIn("warning: could not clear /work/claim", stderr_buf.getvalue())

        class FallbackWriteApi:
            def __init__(self) -> None:
                self.written: list[tuple[str, str]] = []

            def post(self, endpoint: str, payload: dict[str, Any]) -> Any:
                if endpoint == "docker.deleteContainerFile":
                    raise RuntimeError("delete denied")
                if endpoint == "docker.writeContainerFile":
                    self.written.append((payload["path"], payload["content"]))
                    return {"ok": True}
                raise AssertionError(endpoint)

        fb = FallbackWriteApi()
        stderr_buf2 = io.StringIO()
        with contextlib.redirect_stderr(stderr_buf2):
            failures2 = ops.blank(fb, "cid-1", ("/work/claim",))
        self.assertEqual(failures2, [])
        self.assertEqual(fb.written, [("/work/claim", "")])
        self.assertEqual(stderr_buf2.getvalue(), "")

    def test_render_docker_dry_run_write_and_guards(self) -> None:
        out_dir = self.root / "rendered" / "docker"
        dry = self._run(
            "render-docker",
            "--slug",
            "alpha-host",
            "--output-dir",
            str(out_dir),
            "--dry-run",
            "--json",
        )
        self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
        dry_data = json.loads(dry.stdout)
        self.assertEqual(dry_data["status"], "dry_run")
        self.assertEqual(dry_data["names"]["container"], "openbot-alpha-host")
        self.assertEqual(dry_data["names"]["network"], "openbot-alpha-host-net")
        self.assertEqual(dry_data["names"]["volume"], "openbot-alpha-host-data")
        self.assertFalse(out_dir.exists())

        real = self._run(
            "render-docker",
            "--slug",
            "alpha-host",
            "--output-dir",
            str(out_dir),
            "--base-image",
            "ghcr.io/example/openbot:1.0",
            "--json",
        )
        self.assertEqual(real.returncode, 0, real.stdout + real.stderr)
        compose_text = (out_dir / "docker-compose.yml").read_text(encoding="utf-8")
        dockerfile_text = (out_dir / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn('name: "openbot-alpha-host"', compose_text)
        self.assertIn('name: "openbot-alpha-host-net"', compose_text)
        self.assertIn('name: "openbot-alpha-host-data"', compose_text)
        self.assertNotIn("{{", compose_text)
        self.assertIn("FROM ghcr.io/example/openbot:1.0", dockerfile_text)
        self.assertNotIn("{{", dockerfile_text)

        refused = self._run(
            "render-docker",
            "--slug",
            "alpha-host",
            "--output-dir",
            str(out_dir),
            "--json",
        )
        self.assertEqual(refused.returncode, 1)
        self.assertEqual(json.loads(refused.stdout)["status"], "file_exists")

        forced = self._run(
            "render-docker",
            "--slug",
            "beta-host",
            "--output-dir",
            str(out_dir),
            "--force",
            "--json",
        )
        self.assertEqual(forced.returncode, 0, forced.stdout + forced.stderr)
        self.assertIn('name: "openbot-beta-host"', (out_dir / "docker-compose.yml").read_text(encoding="utf-8"))

        bad_img = self._run(
            "render-docker",
            "--slug",
            "alpha-host",
            "--output-dir",
            str(self.root / "bad-out"),
            "--base-image",
            "bad image; rm -rf /",
            "--json",
        )
        self.assertEqual(bad_img.returncode, 1)
        self.assertEqual(json.loads(bad_img.stdout)["status"], "invalid_base_image")

        # Deterministic resolution via --repo-dir and default pattern docker/{slug}
        repo_dir = self.root / "template-repo"
        repo_dir.mkdir()
        by_repo = self._run(
            "render-docker",
            "--slug",
            "gamma-host",
            "--repo-dir",
            str(repo_dir),
            "--dry-run",
            "--json",
        )
        self.assertEqual(by_repo.returncode, 0, by_repo.stdout + by_repo.stderr)
        by_repo_data = json.loads(by_repo.stdout)
        self.assertEqual(by_repo_data["relative_dir"], "docker/gamma-host")
        self.assertEqual(by_repo_data["compose_path"], "./docker/gamma-host/docker-compose.yml")
        self.assertEqual(pathlib.Path(by_repo_data["output_dir"]), repo_dir / "docker" / "gamma-host")

        # Invalid compose_dir_pattern values are rejected
        for bad_pat in ("docker/static", "../escape/{slug}", "/abs/{slug}", "docker/{host}"):
            with self.subTest(bad_pat=bad_pat):
                bad_res = self._run(
                    "render-docker",
                    "--slug",
                    "gamma-host",
                    "--repo-dir",
                    str(repo_dir),
                    "--compose-dir-pattern",
                    bad_pat,
                    "--json",
                )
                self.assertEqual(bad_res.returncode, 1)
                self.assertEqual(json.loads(bad_res.stdout)["status"], "invalid_compose_dir_pattern")

        # Missing repo-dir / output-dir / configured template_repo_path asks (exit 2)
        ask_res = self._run("render-docker", "--slug", "gamma-host", "--shared-root", str(self.shared), "--json")
        self.assertEqual(ask_res.returncode, 2, ask_res.stdout + ask_res.stderr)
        self.assertEqual(json.loads(ask_res.stdout)["status"], "template_repo_needed")

        # Configured template_repo_path + compose_dir_pattern works without extra flags
        self._setup_ready()
        cfg_update = self._run(
            "setup",
            "--shared-root",
            str(self.shared),
            "--template-repo-path",
            str(repo_dir),
            "--compose-dir-pattern",
            "docker/{slug}",
            "--json",
        )
        self.assertEqual(cfg_update.returncode, 0, cfg_update.stdout + cfg_update.stderr)
        auto_render = self._run("render-docker", "--slug", "delta-host", "--shared-root", str(self.shared), "--json")
        self.assertEqual(auto_render.returncode, 0, auto_render.stdout + auto_render.stderr)
        self.assertTrue((repo_dir / "docker" / "delta-host" / "docker-compose.yml").is_file())
        self.assertEqual(json.loads(auto_render.stdout)["compose_path"], "./docker/delta-host/docker-compose.yml")

        # create derives composePath automatically when --compose-path is omitted
        create_dry = self._run(
            "create",
            "--name",
            "delta-host",
            "--shared-root",
            str(self.shared),
            "--dry-run",
            "--json",
        )
        self.assertEqual(create_dry.returncode, 0, create_dry.stdout + create_dry.stderr)
        self.assertEqual(
            json.loads(create_dry.stdout)["template"]["composePath"],
            "./docker/delta-host/docker-compose.yml",
        )

    def test_create_detects_turkish_unicode_and_container_collisions(self) -> None:
        self._setup_ready()
        # Case 1: existing Turkish-named compose "Kızlar" blocks "Kızlar" (slug "kizlar")
        self.state.projects[0]["environments"][0]["compose"].append(
            {
                "composeId": "cid-kizlar-legacy",
                "name": "Kızlar",
                "appName": "open-bot-main-openbot-wki261",
                "composeStatus": "done",
            }
        )
        # Case 2: legacy running container already occupies openbot-legacyhost
        self.state.containers["openbot-legacyhost"] = [
            {
                "containerId": "legacy-cid-1",
                "name": "openbot-legacyhost",
                "state": "running",
            }
        ]
        create_calls_before = sum(1 for method, ep in self.state.calls if method == "POST" and ep == "compose.create")

        res_turkish = self._run(
            "create",
            "--name",
            "Kızlar",
            "--compose-path",
            "./hosts/kizlar/docker/docker-compose.yml",
            "--json",
        )
        self.assertEqual(res_turkish.returncode, 1, res_turkish.stdout + res_turkish.stderr)
        self.assertEqual(json.loads(res_turkish.stdout)["status"], "already_exists")

        res_container = self._run(
            "create",
            "--name",
            "legacyhost",
            "--compose-path",
            "./hosts/legacyhost/docker/docker-compose.yml",
            "--json",
        )
        self.assertEqual(res_container.returncode, 1, res_container.stdout + res_container.stderr)
        self.assertEqual(json.loads(res_container.stdout)["status"], "container_exists")

        # Case 3: existing compose occupying target appName even with different display name
        self.state.projects[0]["environments"][0]["compose"].append(
            {
                "composeId": "cid-appname-legacy",
                "name": "Old Display",
                "appName": "openbot-apphost",
                "composeStatus": "done",
            }
        )
        res_appname = self._run(
            "create",
            "--name",
            "apphost",
            "--compose-path",
            "./hosts/apphost/docker/docker-compose.yml",
            "--json",
        )
        self.assertEqual(res_appname.returncode, 1, res_appname.stdout + res_appname.stderr)
        self.assertEqual(json.loads(res_appname.stdout)["status"], "already_exists")

        create_calls_after = sum(1 for method, ep in self.state.calls if method == "POST" and ep == "compose.create")
        self.assertEqual(create_calls_after, create_calls_before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
