#!/usr/bin/env python3
"""Offline unit and end-to-end selftest for fleet-sync."""

from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import tempfile
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = pathlib.Path(__file__).resolve()
SCRIPTS_DIR = HERE.parent
SKILL_DIR = SCRIPTS_DIR.parent
SKILL_SCRIPT = SCRIPTS_DIR / "skill.py"
REPO_ROOT = SKILL_DIR.parent.parent

if str(REPO_ROOT / "lib") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "lib"))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from openbot_skillkit import security  # noqa: E402
import fleet_ops as ops  # noqa: E402


class FakeOpenBotState:
    def __init__(self, agents_root: pathlib.Path, config_dir: pathlib.Path) -> None:
        self.agents_root = agents_root
        self.config_dir = config_dir
        self.agents: dict[str, dict] = {}
        self.api_disabled: set[str] = set()
        self.fail_profile_for: set[str] = set()
        self.profile_updates: list[dict] = []
        self.instruction_updates: list[dict] = []

    def add_agent(
        self,
        agent_id: str,
        name: str,
        title: str,
        description: str,
        instructions: str,
        *,
        filename: str = "AGENTS.md",
    ) -> pathlib.Path:
        ws = self.agents_root / agent_id
        ws.mkdir(parents=True, exist_ok=True)
        (ws / filename).write_text(instructions, encoding="utf-8")
        self.agents[agent_id] = {
            "id": agent_id,
            "name": name,
            "title": title,
            "description": description,
            "workspacePath": str(ws),
            "instructionFile": filename,
        }
        return ws

    def write_db(self) -> None:
        self.config_dir.mkdir(parents=True, exist_ok=True)
        db_path = self.config_dir / "openbot.db"
        if db_path.exists():
            db_path.unlink()
        con = sqlite3.connect(db_path)
        try:
            con.execute("CREATE TABLE projection_agents (agent_id TEXT PRIMARY KEY, agent_json TEXT)")
            for aid, doc in self.agents.items():
                con.execute("INSERT INTO projection_agents VALUES (?, ?)", (aid, json.dumps(doc)))
            con.commit()
        finally:
            con.close()


def start_fake_api(state: FakeOpenBotState, token: str) -> tuple[ThreadingHTTPServer, str]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def _auth(self) -> bool:
            return self.headers.get("authorization") == f"Bearer {token}"

        def _send_json(self, code: int, payload: object) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if not self._auth():
                self._send_json(401, {"error": "unauthorized"})
                return
            if self.path == "/v1/agents":
                # Real OpenBot GET /v1/agents returns {id, name, routines} only
                listing = [
                    {"id": a["id"], "name": a["name"], "routines": []}
                    for a in state.agents.values()
                    if a["id"] not in state.api_disabled
                ]
                self._send_json(200, listing)
                return
            if self.path.startswith("/v1/agents/") and self.path.endswith("/instructions"):
                aid = self.path.split("/")[3]
                if aid not in state.agents or aid in state.api_disabled:
                    self._send_json(404, {"error": "missing"})
                    return
                ws = pathlib.Path(state.agents[aid]["workspacePath"])
                fname = state.agents[aid].get("instructionFile", "AGENTS.md")
                fpath = ws / fname
                if not fpath.is_file():
                    self._send_json(200, {"fileName": "AGENTS.md", "exists": False, "text": ""})
                    return
                text = fpath.read_text(encoding="utf-8")
                if getattr(state, "redact_api_instructions", False):
                    text = re.sub(
                        r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}",
                        "[redacted-email]",
                        text,
                        flags=re.IGNORECASE,
                    )
                self._send_json(200, {"fileName": fname, "exists": True, "text": text})
                return
            self._send_json(404, {"error": "not found"})

        def do_POST(self) -> None:
            if not self._auth():
                self._send_json(401, {"error": "unauthorized"})
                return
            ctype = (self.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
            if ctype != "application/json":
                self._send_json(415, {"error": "expected application/json"})
                return
            length = int(self.headers.get("content-length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(body, dict):
                self._send_json(400, {"error": "body must be JSON object"})
                return
            parts = self.path.split("/")
            aid = parts[3]
            if aid not in state.agents or aid in state.api_disabled:
                self._send_json(404, {"error": "missing"})
                return
            if self.path.endswith("/profile"):
                if aid in state.fail_profile_for:
                    self._send_json(500, {"error": "injected profile error"})
                    return
                allowed = {"name", "title", "description"}
                if not body or set(body) - allowed:
                    self._send_json(400, {"error": "invalid or empty profile fields"})
                    return
                if "name" in body and (not isinstance(body["name"], str) or not body["name"].strip() or len(body["name"]) > 80):
                    self._send_json(400, {"error": "name is invalid."})
                    return
                if "description" in body and (not isinstance(body["description"], str) or not body["description"].strip() or len(body["description"]) > 2000):
                    self._send_json(400, {"error": "description is invalid."})
                    return
                if "title" in body and (not isinstance(body["title"], str) or len(body["title"]) > 120):
                    self._send_json(400, {"error": "title is invalid."})
                    return
                for key in ("name", "title", "description"):
                    if key in body:
                        state.agents[aid][key] = body[key].strip()
                state.write_db()
                state.profile_updates.append({"agent_id": aid, **body})
                agent_row = state.agents[aid]
                self._send_json(
                    200,
                    {
                        "id": agent_row["id"],
                        "name": agent_row["name"],
                        "title": agent_row["title"],
                        "description": agent_row["description"],
                    },
                )
                return
            if self.path.endswith("/instructions"):
                text = body.get("text")
                if not isinstance(text, str) or len(text) > 32_000:
                    self._send_json(400, {"error": "text is invalid or too long"})
                    return
                ws = pathlib.Path(state.agents[aid]["workspacePath"])
                fname = state.agents[aid].get("instructionFile", "AGENTS.md")
                fpath = ws / fname
                current = fpath.read_text(encoding="utf-8") if fpath.is_file() else ""
                if "expected" in body:
                    if not isinstance(body["expected"], str):
                        self._send_json(400, {"error": "expected must be a string"})
                        return
                    if body["expected"] != current:
                        self._send_json(409, {"error": "instruction conflict"})
                        return
                fpath.write_text(text, encoding="utf-8")
                state.instruction_updates.append({"agent_id": aid, "length": len(text)})
                self._send_json(200, {"fileName": fname, "exists": True, "text": text})
                return
            self._send_json(404, {"error": "not found"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


class FleetSyncSelftest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="fleet-sync-test-"))
        self.shared = self.tmp / "OpenBot" / "Shared"
        self.agents_root = self.tmp / "OpenBot" / "Agents"
        self.openbot_config = self.tmp / "OpenBotConfig"
        self.shared.mkdir(parents=True)
        self.agents_root.mkdir(parents=True)
        self.openbot_config.mkdir(parents=True)

        self.fleet_repo = self.tmp / "openbot-fleet"
        (self.fleet_repo / "directives").mkdir(parents=True)
        (self.fleet_repo / "hosts").mkdir(parents=True)
        (self.fleet_repo / "directives" / "00-base.md").write_text(
            '---\nenabled: true\nreason: ""\n---\n\n# Standing Directives\n\n- Follow shared behavior directives.\n',
            encoding="utf-8",
        )
        (self.fleet_repo / "directives" / "10-disabled.md").write_text(
            "---\nenabled: false\nreason: disabled in test\n---\n\n# Disabled Block\n\n- Should not appear.\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "init", "-q"], cwd=str(self.fleet_repo), check=True)
        subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(self.fleet_repo), check=True)
        subprocess.run(["git", "config", "user.email", "test@example.test"], cwd=str(self.fleet_repo), check=True)
        subprocess.run(["git", "add", "."], cwd=str(self.fleet_repo), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(self.fleet_repo), check=True)

        self.state = FakeOpenBotState(self.agents_root, self.openbot_config)
        self.state.add_agent(
            "agent-alpha01",
            "Alice",
            "QA Engineer",
            "Tests features thoroughly.",
            "# Standing Directives\n\n- Old line.\n\n# Role Specifics: Alice\n\n- Always write reproduction steps.\n",
        )
        self.state.add_agent(
            "agent-beta02",
            "Bob",
            "Planner",
            "Plans releases.",
            "Custom standalone instructions without split heading.\n",
        )
        self.state.write_db()

        self.token = "selftest-token-value"
        self.server, self.url = start_fake_api(self.state, self.token)
        auto_dir = self.openbot_config / "automation"
        auto_dir.mkdir(parents=True)
        (auto_dir / "url").write_text(self.url + "\n", encoding="utf-8")
        (auto_dir / "token").write_text(self.token + "\n", encoding="utf-8")

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_skill(
        self,
        *args: str,
        cwd: pathlib.Path | None = None,
        shared_env: bool = True,
        isolate_home: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        env["OPENBOT_SKILLKIT_PATH"] = str(REPO_ROOT / "lib")
        env["OPENBOT_CONFIG_DIR"] = str(self.openbot_config)
        if shared_env:
            env["OPENBOT_SHARED_DIR"] = str(self.shared)
        else:
            for key in ("OPENBOT_SHARED_DIR", "OPENBOT_HOME", "OPENBOT_SKILLS_HOME"):
                env.pop(key, None)
        if isolate_home:
            empty_home = self.tmp / "empty-home"
            empty_home.mkdir(exist_ok=True)
            env["HOME"] = str(empty_home)
            env["USERPROFILE"] = str(empty_home)
            env["HOMEDRIVE"] = ""
            env["HOMEPATH"] = ""
        return subprocess.run(
            [sys.executable, str(SKILL_SCRIPT), *args],
            env=env,
            cwd=str(cwd or self.tmp),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )

    def test_unit_helpers(self) -> None:
        # split_agents_md prefers AGENT_MARKER and ignores markers/headings inside fenced blocks
        marked_doc = (
            f"{ops.MANAGED_HEADER}\n\n# Common\n\n````markdown\n{ops.AGENT_MARKER}\n````\n\n"
            f"{ops.AGENT_MARKER}\n\n# Custom Agent Heading\n\n- Agent bullet.\n"
        )
        m_mode, m_upper, m_agent = ops.split_agents_md(marked_doc)
        self.assertEqual(m_mode, "composed")
        self.assertIn("# Common", m_upper)
        self.assertTrue(m_agent.startswith("# Custom Agent Heading"))

        # split_agents_md falls back to # Role Specifics for legacy pre-marker docs
        doc = (
            "# Common\n\n````markdown\n```python\n# Role Specifics: Inside Nested\n```\n"
            "# Role Specifics: Still Nested\n````\n\n~~~text\n# Role Specifics: Tilde\n~~~\n\n"
            "# Role Specifics: Real\n\n- Real bullet.\n"
        )
        mode, upper, role = ops.split_agents_md(doc)
        self.assertEqual(mode, "composed")
        self.assertIn("# Role Specifics: Still Nested", upper)
        self.assertIn("# Role Specifics: Tilde", upper)
        self.assertTrue(role.startswith("# Role Specifics: Real"))

        # render_fragments_dir sorts recursively in plain alphabetical order (02- before 05-group/ before 10-)
        # and accepts plain markdown without frontmatter alongside optional metadata
        nested_dir = self.tmp / "nested-directives"
        (nested_dir / "05-group").mkdir(parents=True)
        (nested_dir / "02-early.md").write_text("# Early\n", encoding="utf-8")
        (nested_dir / "05-group" / "00-sub.md").write_text("---\nenabled: true\n---\n\n# Sub\n", encoding="utf-8")
        (nested_dir / "10-late.md").write_text(
            '---\nenabled: true\nversion: "1.0.0"\ndescription: "note"\n---\n\n# Late\n', encoding="utf-8"
        )
        (nested_dir / "2-after-ten.md").write_text("# After Ten\n", encoding="utf-8")
        nested_rendered = ops.render_fragments_dir(nested_dir)
        self.assertLess(nested_rendered.index("# Early"), nested_rendered.index("# Sub"))
        self.assertLess(nested_rendered.index("# Sub"), nested_rendered.index("# Late"))
        self.assertLess(nested_rendered.index("# Late"), nested_rendered.index("# After Ten"))
        self.assertNotIn("version:", nested_rendered)

        # unclosed frontmatter or frontmatter missing required 'enabled' raises FleetError
        self.assertEqual(ops.parse_fragment("# Plain markdown\n"), (True, "# Plain markdown"))
        with self.assertRaises(ops.FleetError):
            ops.parse_fragment("---\nenabled: false\n\n# Unclosed heading\n")
        with self.assertRaises(ops.FleetError):
            ops.parse_fragment("---\nreason: missing enabled\n---\n\n# Body\n")

        # redact_lines masks full multiline PEM key bodies, not just BEGIN header
        pem_hdr = "-----BEGIN " + "PRIVATE KEY-----"
        pem_ftr = "-----END " + "PRIVATE KEY-----"
        redacted = security.redact_lines(["+ok", f"+{pem_hdr}", "+BASE64SECRETBODY==", f"+{pem_ftr}", "+after"])
        self.assertEqual(redacted[0], "+ok")
        self.assertTrue(all("REDACTED" in item for item in redacted[1:4]))
        self.assertEqual(redacted[4], "+after")

        # unclosed frontmatter already covered above; check resolve_fleet_repo next
        # initial_role_markdown wraps legacy instructions under # Role Specifics: <Name>
        legacy_with_h1 = "<!-- openbot-fleet:managed -->\n\n# Letticia\n\n## Hindsight memory\n\n- Keep notes.\n"
        self.assertEqual(
            ops.initial_role_markdown(legacy_with_h1, "Letticia"),
            "# Role Specifics: Letticia\n\n## Hindsight memory\n\n- Keep notes.\n",
        )
        self.assertEqual(
            ops.initial_role_markdown("Plain body only.\n", "Bob"),
            "# Role Specifics: Bob\n\nPlain body only.\n",
        )
        self.assertEqual(
            ops.initial_role_markdown("", "Empty"),
            "# Role Specifics: Empty\n\n- Role details go here.\n",
        )

        # detach_agents_md strips managed header, agent marker & shared directives unless kept
        composed_live = (
            f"{ops.MANAGED_HEADER}\n\n# Standing Directives\n\n- Shared.\n\n"
            f"{ops.AGENT_MARKER}\n\n# Role Specifics: Alice\n\n- Role only.\n"
        )
        self.assertEqual(
            ops.detach_agents_md(composed_live, "# Role Specifics: Alice\n\n- Fallback.\n"),
            "# Role Specifics: Alice\n\n- Role only.\n",
        )
        kept = ops.detach_agents_md(
            composed_live,
            "# Role Specifics: Alice\n\n- Fallback.\n",
            keep_live_directives=True,
        )
        self.assertIsNotNone(kept)
        self.assertNotIn(ops.MANAGED_HEADER, kept or "")
        self.assertNotIn(ops.AGENT_MARKER, kept or "")
        self.assertIn("# Standing Directives", kept or "")
        self.assertIn("# Role Specifics: Alice", kept or "")

        # resolve_fleet_repo does NOT scan sibling agent workspaces and blocks relative '..' escapes
        ws_a = self.agents_root / "agent-a" / "developer" / "openbot-fleet"
        (ws_a / "directives").mkdir(parents=True)
        (ws_a / "hosts").mkdir(parents=True)
        (ws_a / "directives" / "00-base.md").write_text("---\nenabled: true\n---\n\n# Sibling\n", encoding="utf-8")

        ws_b_skill = self.agents_root / "agent-b" / ".agents" / "skills" / "fleet-sync"
        ws_b_skill.mkdir(parents=True)
        resolved = ops.resolve_fleet_repo("developer/openbot-fleet", cwd=ws_b_skill)
        self.assertNotEqual(resolved, ws_a.resolve())
        with self.assertRaises(ops.FleetError):
            ops.resolve_fleet_repo("../agent-a/developer/openbot-fleet", cwd=self.agents_root / "agent-b")

    def test_setup_checks_local_scripts_prerequisite(self) -> None:
        # Empty openbot_config missing openbot.db is rejected before local scripts check
        empty_cfg = self.tmp / "NoDbConfig"
        empty_cfg.mkdir(parents=True)
        res_nodb = self.run_skill(
            "setup",
            "--shared-root",
            str(self.shared),
            "--fleet-repo-path",
            str(self.fleet_repo),
            "--host",
            "alpha-host",
            "--agents-root",
            str(self.agents_root),
            "--openbot-config",
            str(empty_cfg),
            "--json",
        )
        self.assertEqual(res_nodb.returncode, 2, res_nodb.stdout + res_nodb.stderr)
        self.assertEqual(json.loads(res_nodb.stdout)["status"], "openbot_db_needed")

        # DB exists but automation listener off
        no_auto_cfg = self.tmp / "NoAutoConfig"
        no_auto_cfg.mkdir(parents=True)
        shutil.copy2(self.openbot_config / "openbot.db", no_auto_cfg / "openbot.db")
        res = self.run_skill(
            "setup",
            "--shared-root",
            str(self.shared),
            "--fleet-repo-path",
            str(self.fleet_repo),
            "--host",
            "alpha-host",
            "--agents-root",
            str(self.agents_root),
            "--openbot-config",
            str(no_auto_cfg),
            "--json",
        )
        self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
        self.assertEqual(json.loads(res.stdout)["status"], "local_scripts_needed")

        # Add a DB agent not exposed by /v1/agents (Local scripts off on Charlie)
        self.state.add_agent("agent-charlie3", "Charlie", "Ops", "Runs ops.", "Standalone.\n")
        self.state.api_disabled.add("agent-charlie3")
        self.state.write_db()
        res = self.run_skill(
            "setup",
            "--shared-root",
            str(self.shared),
            "--fleet-repo-path",
            str(self.fleet_repo),
            "--host",
            "alpha-host",
            "--agents-root",
            str(self.agents_root),
            "--openbot-config",
            str(self.openbot_config),
            "--json",
        )
        self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
        payload = json.loads(res.stdout)
        self.assertEqual(payload["status"], "local_scripts_missing_on_agents")
        self.assertEqual(payload["local_scripts"]["missing_agents"][0]["name"], "Charlie")

        res = self.run_skill(
            "setup",
            "--shared-root",
            str(self.shared),
            "--fleet-repo-path",
            str(self.fleet_repo),
            "--host",
            "alpha-host",
            "--agents-root",
            str(self.agents_root),
            "--openbot-config",
            str(self.openbot_config),
            "--allow-partial-local-scripts",
            "--json",
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def test_end_to_end_lifecycle(self) -> None:
        res = self.run_skill("describe", "--json")
        self.assertEqual(res.returncode, 0, res.stderr)
        desc = json.loads(res.stdout)
        self.assertEqual(desc["name"], "fleet-sync")
        self.assertEqual(desc["kind"], "capability")

        # Gate without resolvable shared root exits 0 with shared_root_needed
        res_gate_missing_root = self.run_skill(
            "gate",
            "--dry-run",
            cwd=self.openbot_config,
            shared_env=False,
            isolate_home=True,
        )
        self.assertEqual(res_gate_missing_root.returncode, 0, res_gate_missing_root.stderr)
        self.assertEqual(json.loads(res_gate_missing_root.stdout.strip()), {"wakeAgent": True, "reason": "shared_root_needed"})

        # Unconfigured verify returns EXIT_DIFF (3)
        res_unconf = self.run_skill("verify", "--shared-root", str(self.shared), "--json")
        self.assertEqual(res_unconf.returncode, 3, res_unconf.stdout)
        self.assertEqual(json.loads(res_unconf.stdout)["status"], "not_verified")

        # Without --host, setup deterministically resolves host slug from openbot-team-server-v2.json
        team_store = self.openbot_config / "openbot-team-server-v2.json"
        team_store.write_text(
            json.dumps(
                {
                    "version": 2,
                    "activeAccountId": "acct-home",
                    "hosts": [
                        {
                            "version": 1,
                            "serverId": "srv-home",
                            "serverName": "Home Server",
                            "members": [{"id": "m-1", "role": "owner", "accountId": "acct-home"}],
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        res_auto_host = self.run_skill(
            "setup",
            "--shared-root",
            str(self.shared),
            "--fleet-repo-path",
            str(self.fleet_repo),
            "--agents-root",
            str(self.agents_root),
            "--openbot-config",
            str(self.openbot_config),
            "--dry-run",
            "--json",
        )
        self.assertEqual(res_auto_host.returncode, 0, res_auto_host.stdout + res_auto_host.stderr)
        auto_payload = json.loads(res_auto_host.stdout)
        self.assertEqual(auto_payload["host"], "home-server")
        self.assertEqual(auto_payload["host_source"], "openbot-team-server")

        res = self.run_skill(
            "setup",
            "--shared-root",
            str(self.shared),
            "--fleet-repo-path",
            str(self.fleet_repo),
            "--host",
            "alpha-host",
            "--agents-root",
            str(self.agents_root),
            "--openbot-config",
            str(self.openbot_config),
            "--dry-run",
            "--json",
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        dry_setup = json.loads(res.stdout)
        self.assertTrue(dry_setup["dry_run"])
        self.assertFalse((self.shared / "openbot-config" / "skills" / "fleet-sync" / "config.json").exists())
        self.assertFalse((self.shared / "openbot-config" / "skills" / "fleet-sync" / "manifest.json").exists())

        res = self.run_skill(
            "setup",
            "--shared-root",
            str(self.shared),
            "--fleet-repo-path",
            str(self.fleet_repo),
            "--host",
            "alpha-host",
            "--agents-root",
            str(self.agents_root),
            "--openbot-config",
            str(self.openbot_config),
            "--json",
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

        # Re-running setup without --host preserves already configured host slug
        res_recheck = self.run_skill("setup", "--shared-root", str(self.shared), "--dry-run", "--json")
        self.assertEqual(res_recheck.returncode, 0, res_recheck.stdout + res_recheck.stderr)
        self.assertEqual(json.loads(res_recheck.stdout)["host"], "alpha-host")

        res = self.run_skill("verify", "--shared-root", str(self.shared), "--json")
        self.assertEqual(res.returncode, 3, res.stdout)
        self.assertEqual(json.loads(res.stdout)["status"], "not_verified")

        # Register --dry-run writes nothing
        res_reg_dry = self.run_skill("register", "--shared-root", str(self.shared), "--dry-run", "--json")
        self.assertEqual(res_reg_dry.returncode, 0, res_reg_dry.stdout + res_reg_dry.stderr)
        self.assertTrue(json.loads(res_reg_dry.stdout)["dry_run"])
        self.assertFalse((self.fleet_repo / "hosts" / "alpha-host").exists())

        res = self.run_skill(
            "register", "--shared-root", str(self.shared), "--dokploy-app", "alpha-app", "--commit", "--json"
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        reg = json.loads(res.stdout)
        self.assertEqual(len(reg["agents"]), 2)
        modes = {a["id"]: a["agents_md_mode"] for a in reg["agents"]}
        self.assertEqual(modes["alice@alpha-host"], "composed")
        self.assertEqual(modes["bob@alpha-host"], "composed")
        self.assertIn("apply", reg["next"])
        host_json = json.loads((self.fleet_repo / "hosts" / "alpha-host" / "host.json").read_text(encoding="utf-8"))
        self.assertEqual(host_json.get("dokploy_app"), "alpha-app")
        self.assertTrue((self.fleet_repo / "hosts" / "alpha-host" / "directives" / ".gitkeep").is_file())
        self.assertTrue(
            (self.fleet_repo / "hosts" / "alpha-host" / "agents" / "alice" / "directives" / "00-role.md").is_file()
        )

        # Re-register without --force is refused with structured error
        res_dup = self.run_skill("register", "--shared-root", str(self.shared), "--json")
        self.assertEqual(res_dup.returncode, 1)
        self.assertIn("error", json.loads(res_dup.stdout))

        # Edit fleet directives/ + add nested host directives/ -> apply
        (self.fleet_repo / "directives" / "00-base.md").write_text(
            "---\nenabled: true\n---\n\n# Standing Directives\n\n- Updated fleet-wide rule.\n",
            encoding="utf-8",
        )
        host_dir_d = self.fleet_repo / "hosts" / "alpha-host" / "directives" / "10-group"
        host_dir_d.mkdir(parents=True)
        (host_dir_d / "00-host.md").write_text(
            "---\nenabled: true\n---\n\n# Host Rules\n\n- Alpha host extra rule.\n",
            encoding="utf-8",
        )
        alice_profile = self.fleet_repo / "hosts" / "alpha-host" / "agents" / "alice" / "profile.json"
        doc = json.loads(alice_profile.read_text(encoding="utf-8"))
        doc["title"] = "Lead QA"
        alice_profile.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")

        # Verify detects drift (exit 3) before apply
        res_v_drift = self.run_skill("verify", "--shared-root", str(self.shared), "--json")
        self.assertEqual(res_v_drift.returncode, 3, res_v_drift.stdout)
        v_drift = json.loads(res_v_drift.stdout)
        self.assertEqual(v_drift["status"], "not_verified")
        self.assertGreater(v_drift["drift_count"], 0)

        # Dry-run lists exact per-agent changes & diff without modifying live state
        inst_before = len(self.state.instruction_updates)
        prof_before = len(self.state.profile_updates)
        res_dry_json = self.run_skill("apply", "--shared-root", str(self.shared), "--dry-run", "--json")
        self.assertEqual(res_dry_json.returncode, 0, res_dry_json.stdout + res_dry_json.stderr)
        dry_payload = json.loads(res_dry_json.stdout)
        self.assertTrue(dry_payload["dry_run"])
        self.assertEqual(len(self.state.instruction_updates), inst_before)
        self.assertEqual(len(self.state.profile_updates), prof_before)

        res_dry_txt = self.run_skill("apply", "--shared-root", str(self.shared), "--dry-run")
        self.assertEqual(res_dry_txt.returncode, 0, res_dry_txt.stdout + res_dry_txt.stderr)
        self.assertIn("alice@alpha-host: would_apply [AGENTS.md, title]", res_dry_txt.stdout)
        self.assertIn("title: 'QA Engineer' -> 'Lead QA'", res_dry_txt.stdout)
        self.assertIn("+- Updated fleet-wide rule.", res_dry_txt.stdout)
        self.assertIn("bob@alpha-host: would_apply [AGENTS.md]", res_dry_txt.stdout)
        self.assertEqual(self.state.agents["agent-alpha01"]["title"], "QA Engineer")

        # Unknown --agent fails cleanly
        res_unknown = self.run_skill("apply", "--shared-root", str(self.shared), "--agent", "nonexistent", "--json")
        self.assertEqual(res_unknown.returncode, 1)
        self.assertIn("error", json.loads(res_unknown.stdout))

        # Apply updates Alice (title + AGENTS.md, sending only title in /profile) and Bob (AGENTS.md)
        updates_before = len(self.state.profile_updates)
        res = self.run_skill("apply", "--shared-root", str(self.shared), "--json")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(len(self.state.profile_updates), updates_before + 1)
        self.assertEqual(self.state.profile_updates[-1], {"agent_id": "agent-alpha01", "title": "Lead QA"})
        alice_md = (self.agents_root / "agent-alpha01" / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("Updated fleet-wide rule.", alice_md)
        self.assertIn("Alpha host extra rule.", alice_md)
        self.assertNotIn("Disabled Block", alice_md)
        self.assertIn("# Role Specifics: Alice", alice_md)
        self.assertEqual(self.state.agents["agent-alpha01"]["title"], "Lead QA")

        bob_md = (self.agents_root / "agent-beta02" / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("Updated fleet-wide rule.", bob_md)
        self.assertIn("Alpha host extra rule.", bob_md)
        self.assertIn("# Role Specifics: Bob", bob_md)
        self.assertIn("Custom standalone instructions", bob_md)

        # Explicit later opt-out: owner changes Bob's profile.json to standalone -> apply stops injecting common.d
        bob_profile = self.fleet_repo / "hosts" / "alpha-host" / "agents" / "bob" / "profile.json"
        bdoc = json.loads(bob_profile.read_text(encoding="utf-8"))
        bdoc["agents_md_mode"] = "standalone"
        bob_profile.write_text(json.dumps(bdoc, indent=2) + "\n", encoding="utf-8")
        res_bob_optout = self.run_skill("apply", "--shared-root", str(self.shared), "--agent", "bob", "--json")
        self.assertEqual(res_bob_optout.returncode, 0, res_bob_optout.stdout + res_bob_optout.stderr)
        bob_md_standalone = (self.agents_root / "agent-beta02" / "AGENTS.md").read_text(encoding="utf-8")
        self.assertNotIn("Updated fleet-wide rule.", bob_md_standalone)
        self.assertIn("Custom standalone instructions", bob_md_standalone)

        res = self.run_skill("verify", "--shared-root", str(self.shared), "--json")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(json.loads(res.stdout)["status"], "verified")

        gate_file = self.shared / "openbot-config" / "skills" / "fleet-sync" / "state" / "sync.json"
        res = self.run_skill("gate", "--shared-root", str(self.shared), "--dry-run")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(json.loads(res.stdout.strip()), {"wakeAgent": True, "reason": "first_run"})
        self.assertFalse(gate_file.exists())

        res = self.run_skill("gate", "--shared-root", str(self.shared))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(json.loads(res.stdout.strip()), {"wakeAgent": True, "reason": "first_run"})
        gate_before = gate_file.read_text(encoding="utf-8")

        res = self.run_skill("gate", "--shared-root", str(self.shared), "--dry-run")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(json.loads(res.stdout.strip()), {"wakeAgent": False, "reason": "unchanged"})
        self.assertEqual(gate_file.read_text(encoding="utf-8"), gate_before)

        # register --force preserves dokploy_app and --prune removes stale folders
        stale_dir = self.fleet_repo / "hosts" / "alpha-host" / "agents" / "stale-ghost"
        (stale_dir / "directives").mkdir(parents=True)
        (stale_dir / "profile.json").write_text(
            json.dumps({"schema": 1, "slug": "stale-ghost", "name": "Ghost", "title": "", "description": "Old."}),
            encoding="utf-8",
        )
        (stale_dir / "directives" / "00-role.md").write_text("---\nenabled: true\n---\n\n# Old\n", encoding="utf-8")

        # Partial Local scripts off: CLAUDE.md file fallback + blocked profile update
        self.state.add_agent(
            "agent-delta04",
            "Delta",
            "Writer",
            "Writes docs.",
            "Original delta.\n",
            filename="CLAUDE.md",
        )
        self.state.api_disabled.add("agent-delta04")
        self.state.write_db()
        res_force_reg = self.run_skill("register", "--shared-root", str(self.shared), "--force", "--prune", "--json")
        self.assertEqual(res_force_reg.returncode, 0, res_force_reg.stdout + res_force_reg.stderr)
        self.assertEqual(json.loads(res_force_reg.stdout)["pruned"], ["stale-ghost"])
        self.assertFalse(stale_dir.exists())
        host_json_after = json.loads((self.fleet_repo / "hosts" / "alpha-host" / "host.json").read_text(encoding="utf-8"))
        self.assertEqual(host_json_after.get("dokploy_app"), "alpha-app")

        delta_role = self.fleet_repo / "hosts" / "alpha-host" / "agents" / "delta" / "directives" / "00-role.md"
        self.assertTrue(delta_role.is_file())
        delta_role.write_text("---\nenabled: true\n---\n\nUpdated delta role.\n", encoding="utf-8")
        res_delta = self.run_skill("apply", "--shared-root", str(self.shared), "--agent", "delta", "--json")
        self.assertEqual(res_delta.returncode, 0, res_delta.stdout + res_delta.stderr)
        self.assertIn("Updated delta role.", (self.agents_root / "agent-delta04" / "CLAUDE.md").read_text(encoding="utf-8"))

        # apply partial failure when instructions succeed via API and profile fails
        self.state.fail_profile_for.add("agent-alpha01")
        doc = json.loads(alice_profile.read_text(encoding="utf-8"))
        doc["title"] = "Principal QA"
        alice_profile.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        alice_role = self.fleet_repo / "hosts" / "alpha-host" / "agents" / "alice" / "directives" / "00-role.md"
        orig_alice_role = alice_role.read_text(encoding="utf-8")
        alice_role.write_text(orig_alice_role + "- Partial failure check.\n", encoding="utf-8")
        res_partial = self.run_skill("apply", "--shared-root", str(self.shared), "--agent", "alice", "--json")
        self.assertEqual(res_partial.returncode, 1)
        self.assertEqual(json.loads(res_partial.stdout)["results"][0]["action"], "partial")
        self.state.fail_profile_for.discard("agent-alpha01")
        # Restore role & finish applying title cleanly
        alice_role.write_text(orig_alice_role, encoding="utf-8")
        self.assertEqual(self.run_skill("apply", "--shared-root", str(self.shared), "--agent", "alice", "--json").returncode, 0)

        # Oversized > 32,000 char AGENTS.md fails pre-flight cleanly
        saved_delta_role = delta_role.read_text(encoding="utf-8")
        delta_role.write_text("---\nenabled: true\n---\n\n" + "x" * 32_100 + "\n", encoding="utf-8")
        res_oversize = self.run_skill("apply", "--shared-root", str(self.shared), "--agent", "delta", "--json")
        self.assertEqual(res_oversize.returncode, 1)
        self.assertEqual(json.loads(res_oversize.stdout)["results"][0]["action"], "failed")
        delta_role.write_text(saved_delta_role, encoding="utf-8")

        # When title also drifted while Local scripts is off, pre-flight fails without writing CLAUDE.md
        delta_role.write_text("---\nenabled: true\n---\n\nShould not write partially.\n", encoding="utf-8")
        delta_profile = self.fleet_repo / "hosts" / "alpha-host" / "agents" / "delta" / "profile.json"
        ddoc = json.loads(delta_profile.read_text(encoding="utf-8"))
        ddoc["title"] = "Editor"
        delta_profile.write_text(json.dumps(ddoc, indent=2) + "\n", encoding="utf-8")
        res_blocked = self.run_skill("apply", "--shared-root", str(self.shared), "--agent", "delta", "--json")
        self.assertEqual(res_blocked.returncode, 1)
        self.assertEqual(json.loads(res_blocked.stdout)["results"][0]["action"], "failed")
        self.assertNotIn("Should not write partially", (self.agents_root / "agent-delta04" / "CLAUDE.md").read_text(encoding="utf-8"))

        # Live change -> capture --dry-run -> capture description/role/title/name (preserving custom frontmatter)
        alice_role.write_text(
            '---\nenabled: true\nversion: "1.0.0"\n---\n\n# Role Specifics: Alice\n\n- Old bullet.\n',
            encoding="utf-8",
        )
        self.state.agents["agent-alpha01"]["description"] = "Captured live description."
        self.state.agents["agent-alpha01"]["title"] = "Staff QA"
        self.state.agents["agent-alpha01"]["name"] = "Alice Ren"
        (self.agents_root / "agent-alpha01" / "AGENTS.md").write_text(
            f"{ops.MANAGED_HEADER}\n\n# Common\n\n{ops.AGENT_MARKER}\n\n# Role Specifics: Alice\n\n- Captured role edit.\n",
            encoding="utf-8",
        )
        self.state.write_db()
        res_cap_dry = self.run_skill("capture", "--shared-root", str(self.shared), "--agent", "alice", "--dry-run")
        self.assertEqual(res_cap_dry.returncode, 0, res_cap_dry.stdout + res_cap_dry.stderr)
        self.assertIn("would_capture", res_cap_dry.stdout)
        self.assertNotEqual(json.loads(alice_profile.read_text(encoding="utf-8"))["description"], "Captured live description.")

        res = self.run_skill("capture", "--shared-root", str(self.shared), "--agent", "alice", "--json")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        captured_profile = json.loads(alice_profile.read_text(encoding="utf-8"))
        self.assertEqual(captured_profile["description"], "Captured live description.")
        self.assertEqual(captured_profile["title"], "Staff QA")
        self.assertEqual(captured_profile["name"], "Alice Ren")
        captured_role_text = alice_role.read_text(encoding="utf-8")
        self.assertIn("- Captured role edit.", captured_role_text)
        self.assertIn('version: "1.0.0"', captured_role_text)

        # Multi-file agent directives/: capture refuses changed instructions, allows profile-only change
        alice_extra = alice_role.parent / "10-extra.md"
        alice_extra.write_text("---\nenabled: true\n---\n\n# Extra\n\n- Extra bullet.\n", encoding="utf-8")
        self.assertEqual(self.run_skill("apply", "--shared-root", str(self.shared), "--agent", "alice", "--json").returncode, 0)
        self.state.agents["agent-alpha01"]["title"] = "Principal QA"
        self.state.write_db()
        res_multi_profile = self.run_skill("capture", "--shared-root", str(self.shared), "--agent", "alice", "--json")
        self.assertEqual(res_multi_profile.returncode, 0, res_multi_profile.stdout + res_multi_profile.stderr)
        self.assertEqual(json.loads(alice_profile.read_text(encoding="utf-8"))["title"], "Principal QA")

        live_alice_md = (self.agents_root / "agent-alpha01" / "AGENTS.md").read_text(encoding="utf-8")
        (self.agents_root / "agent-alpha01" / "AGENTS.md").write_text(
            live_alice_md + "\n- Uncaptured inline edit.\n", encoding="utf-8"
        )
        res_multi_refused = self.run_skill("capture", "--shared-root", str(self.shared), "--agent", "alice", "--json")
        self.assertEqual(res_multi_refused.returncode, 1)
        self.assertTrue(any("2 files" in w for w in json.loads(res_multi_refused.stdout)["warnings"]))
        alice_extra.unlink()

        # capture refuses composed -> standalone without --allow-standalone, allows with --allow-standalone
        (self.agents_root / "agent-alpha01" / "AGENTS.md").write_text(
            "# No Marker Heading\n\n- Flat instructions.\n", encoding="utf-8"
        )
        res_no_std = self.run_skill("capture", "--shared-root", str(self.shared), "--agent", "alice", "--json")
        self.assertEqual(res_no_std.returncode, 1)
        res_std = self.run_skill(
            "capture", "--shared-root", str(self.shared), "--agent", "alice", "--allow-standalone", "--json"
        )
        self.assertEqual(res_std.returncode, 0, res_std.stdout + res_std.stderr)
        self.assertEqual(json.loads(alice_profile.read_text(encoding="utf-8"))["agents_md_mode"], "standalone")

        # Unregister requires --yes (without --yes it stays dry-run)
        res_unreg_dry = self.run_skill("unregister", "--shared-root", str(self.shared), "--json")
        self.assertEqual(res_unreg_dry.returncode, 0, res_unreg_dry.stdout)
        self.assertTrue(json.loads(res_unreg_dry.stdout)["dry_run"])
        self.assertTrue((self.fleet_repo / "hosts" / "alpha-host").exists())

        res = self.run_skill("unregister", "--shared-root", str(self.shared), "--yes", "--json")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertFalse((self.fleet_repo / "hosts" / "alpha-host").exists())
        self.assertTrue((self.agents_root / "agent-alpha01" / "AGENTS.md").is_file())

        # Uninstall --dry-run keeps files, --yes removes only skill data
        res_uninst_dry = self.run_skill("uninstall", "--shared-root", str(self.shared), "--dry-run", "--json")
        self.assertEqual(res_uninst_dry.returncode, 0, res_uninst_dry.stdout + res_uninst_dry.stderr)
        uninst_dry = json.loads(res_uninst_dry.stdout)
        self.assertTrue(uninst_dry["dry_run"])
        self.assertFalse(uninst_dry["removed"])
        self.assertTrue((self.shared / "openbot-config" / "skills" / "fleet-sync").exists())

        res = self.run_skill("uninstall", "--shared-root", str(self.shared), "--yes", "--json")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertFalse((self.shared / "openbot-config" / "skills" / "fleet-sync").exists())

    def test_leave_detaches_host_cleanly(self) -> None:
        self.assertEqual(
            self.run_skill(
                "setup",
                "--shared-root",
                str(self.shared),
                "--fleet-repo-path",
                str(self.fleet_repo),
                "--host",
                "alpha-host",
                "--agents-root",
                str(self.agents_root),
                "--openbot-config",
                str(self.openbot_config),
                "--json",
            ).returncode,
            0,
        )
        self.assertEqual(
            self.run_skill("register", "--shared-root", str(self.shared), "--commit", "--json").returncode,
            0,
        )
        self.assertEqual(
            self.run_skill("apply", "--shared-root", str(self.shared), "--json").returncode,
            0,
        )
        # Dry-run leave changes nothing on server, fleet repo, or skill config
        dry_leave = self.run_skill("leave", "--shared-root", str(self.shared), "--json")
        self.assertEqual(dry_leave.returncode, 0, dry_leave.stdout + dry_leave.stderr)
        dry_payload = json.loads(dry_leave.stdout)
        self.assertTrue(dry_payload["dry_run"])
        self.assertTrue(dry_payload["fleet_host"]["existed"])
        self.assertFalse(dry_payload["fleet_host"]["removed"])
        self.assertTrue((self.fleet_repo / "hosts" / "alpha-host").is_dir())
        self.assertIn(ops.MANAGED_HEADER, (self.agents_root / "agent-alpha01" / "AGENTS.md").read_text(encoding="utf-8"))

        # Confirming --yes --commit detaches live AGENTS.md, deletes hosts/alpha-host + commits, removes skill data
        real_leave = self.run_skill("leave", "--shared-root", str(self.shared), "--yes", "--commit", "--json")
        self.assertEqual(real_leave.returncode, 0, real_leave.stdout + real_leave.stderr)
        payload = json.loads(real_leave.stdout)
        self.assertTrue(payload["ok"])
        self.assertFalse(payload["dry_run"])
        self.assertTrue(payload["fleet_host"]["removed"])
        self.assertTrue(payload["skill_data"]["removed"])
        self.assertFalse((self.fleet_repo / "hosts" / "alpha-host").exists())
        self.assertFalse((self.shared / "openbot-config" / "skills" / "fleet-sync").exists())
        alice_after = (self.agents_root / "agent-alpha01" / "AGENTS.md").read_text(encoding="utf-8")
        bob_after = (self.agents_root / "agent-beta02" / "AGENTS.md").read_text(encoding="utf-8")
        self.assertNotIn(ops.MANAGED_HEADER, alice_after)
        self.assertNotIn(ops.AGENT_MARKER, alice_after)
        self.assertNotIn("# Standing Directives", alice_after)
        self.assertIn("# Role Specifics: Alice", alice_after)
        self.assertNotIn(ops.MANAGED_HEADER, bob_after)
        self.assertNotIn(ops.AGENT_MARKER, bob_after)
        self.assertNotIn("# Standing Directives", bob_after)
        self.assertIn("Custom standalone instructions", bob_after)
        self.assertTrue(any("push origin main" in step for step in payload["next"]))
        self.assertTrue(any("openbot.uninstall_skill" in step for step in payload["next"]))

    def test_sync_skills_lifecycle(self) -> None:
        self.assertEqual(
            self.run_skill(
                "setup",
                "--shared-root",
                str(self.shared),
                "--fleet-repo-path",
                str(self.fleet_repo),
                "--host",
                "alpha-host",
                "--agents-root",
                str(self.agents_root),
                "--openbot-config",
                str(self.openbot_config),
                "--json",
            ).returncode,
            0,
        )
        self.assertEqual(
            self.run_skill("register", "--shared-root", str(self.shared), "--commit", "--json").returncode,
            0,
        )

        # Install the real hindsight-memory skill template into Alice's workspace only
        alice_ws = self.agents_root / "agent-alpha01"
        hm_src = REPO_ROOT / "skills" / "hindsight-memory"
        hm_dst = alice_ws / ".agents" / "skills" / "hindsight-memory"
        shutil.copytree(hm_src, hm_dst)
        (alice_ws / ".openbot").mkdir(parents=True, exist_ok=True)
        lock_file = alice_ws / ".openbot" / "skills-lock.json"
        lock_file.write_text(
            json.dumps(
                {
                    "version": 1,
                    "skills": {
                        "local-skill-hm": {
                            "slug": "hindsight-memory",
                            "name": "hindsight-memory",
                            "version": 2,
                        }
                    },
                }
            ),
            encoding="utf-8",
        )

        # Dry-run sync-skills reports would_create without writing to fleet repo
        dry = self.run_skill("sync-skills", "--shared-root", str(self.shared), "--dry-run", "--json")
        self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
        dry_data = json.loads(dry.stdout)
        self.assertTrue(dry_data["dry_run"])
        self.assertEqual(dry_data["items"][0]["action"], "would_create")
        injected = self.fleet_repo / "hosts" / "alpha-host" / "agents" / "alice" / "directives" / "50-skills" / "30-hindsight-memory.md"
        self.assertFalse(injected.exists())

        # Live sync-skills writes 50-skills/30-hindsight-memory.md with rendered bank & fleet rule
        res = self.run_skill("sync-skills", "--shared-root", str(self.shared), "--commit", "--json")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertTrue(injected.is_file())
        content = injected.read_text(encoding="utf-8")
        self.assertIn("managed_by: fleet-sync", content)
        self.assertIn("source_skill: hindsight-memory", content)
        self.assertIn("`alice@alpha-host`", content)
        self.assertIn("Shared fleet bank", content)
        self.assertIn("from:alice@alpha-host", content)
        self.assertNotIn("{{", content)

        # Unchanged re-run is a no-op
        res_noop = self.run_skill("sync-skills", "--shared-root", str(self.shared), "--json")
        self.assertEqual(res_noop.returncode, 0, res_noop.stdout + res_noop.stderr)
        self.assertEqual(json.loads(res_noop.stdout)["changed_count"], 0)

        # Apply + verify propagates injected Hindsight directive to Alice only, not Bob
        self.assertEqual(self.run_skill("apply", "--shared-root", str(self.shared), "--json").returncode, 0)
        alice_md = (alice_ws / "AGENTS.md").read_text(encoding="utf-8")
        bob_md = (self.agents_root / "agent-beta02" / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("Hindsight is primary memory", alice_md)
        self.assertIn("`alice@alpha-host`", alice_md)
        self.assertNotIn("Hindsight is primary memory", bob_md)
        self.assertEqual(self.run_skill("verify", "--shared-root", str(self.shared), "--json").returncode, 0)

        # Verify hindsight-memory's own verify command accepts the injected AGENTS.md
        hm_verify = subprocess.run(
            [sys.executable, str(hm_src / "scripts" / "skill.py"), "verify", "--workspace", str(alice_ws), "--json"],
            env={**os.environ, "OPENBOT_SKILLKIT_PATH": str(REPO_ROOT / "lib"), "OPENBOT_SHARED_DIR": str(self.shared)},
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(hm_verify.returncode, 0, hm_verify.stdout + hm_verify.stderr)
        self.assertEqual(json.loads(hm_verify.stdout)["bank_id"], "alice@alpha-host")

        # Unknown template variable fails cleanly without corrupting fleet repo
        bad_skill = alice_ws / ".agents" / "skills" / "bad-tpl"
        (bad_skill / "directives").mkdir(parents=True)
        (bad_skill / "directives" / "10-bad.md").write_text("Bad {{unknown_token}}.\n", encoding="utf-8")
        lock_file.write_text(
            json.dumps(
                {
                    "version": 1,
                    "skills": {
                        "local-skill-hm": {"slug": "hindsight-memory", "name": "hindsight-memory", "version": 2},
                        "local-skill-bad": {"slug": "bad-tpl", "name": "bad-tpl", "version": 1},
                    },
                }
            ),
            encoding="utf-8",
        )
        res_bad = self.run_skill("sync-skills", "--shared-root", str(self.shared), "--json")
        self.assertEqual(res_bad.returncode, 1)
        self.assertTrue(any("unknown template variable" in w for w in json.loads(res_bad.stdout)["warnings"]))

        # Disabling skill flips managed file to enabled: false (audit trace kept!)
        lock_file.write_text(
            json.dumps(
                {
                    "version": 1,
                    "skills": {
                        "local-skill-hm": {
                            "slug": "hindsight-memory",
                            "name": "hindsight-memory",
                            "version": 2,
                            "enabled": False,
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        res_dis = self.run_skill("sync-skills", "--shared-root", str(self.shared), "--json")
        self.assertEqual(res_dis.returncode, 0, res_dis.stdout + res_dis.stderr)
        self.assertEqual(json.loads(res_dis.stdout)["items"][0]["action"], "disabled")
        self.assertTrue(injected.is_file())
        self.assertIn("enabled: false", injected.read_text(encoding="utf-8"))

        # locked: true prevents overwrite/prune even when skill is removed
        locked_text = injected.read_text(encoding="utf-8").replace("enabled: false", "enabled: true\nlocked: true", 1)
        injected.write_text(locked_text, encoding="utf-8")
        lock_file.write_text(json.dumps({"version": 1, "skills": {}}), encoding="utf-8")
        res_lock = self.run_skill("sync-skills", "--shared-root", str(self.shared), "--prune", "--json")
        self.assertEqual(res_lock.returncode, 0, res_lock.stdout + res_lock.stderr)
        self.assertEqual(json.loads(res_lock.stdout)["items"][0]["action"], "locked")
        self.assertTrue(injected.is_file())

        # Removing locked: true + --prune deletes the file cleanly
        injected.write_text(locked_text.replace("locked: true\n", ""), encoding="utf-8")
        res_prune = self.run_skill("sync-skills", "--shared-root", str(self.shared), "--prune", "--json")
        self.assertEqual(res_prune.returncode, 0, res_prune.stdout + res_prune.stderr)
        self.assertEqual(json.loads(res_prune.stdout)["items"][0]["action"], "pruned")
        self.assertFalse(injected.exists())

    def test_auto_repo_url_identity_and_name_sync(self) -> None:
        # Configure origin with embedded credentials; setup should auto-detect and strip creds.
        subprocess.run(
            ["git", "-C", str(self.fleet_repo), "remote", "add", "origin", "https://user:tok@example.test/org/openbot-fleet.git"],
            check=True,
            capture_output=True,
            text=True,
        )
        res_setup = self.run_skill(
            "setup",
            "--fleet-repo-path", str(self.fleet_repo),
            "--host", "alpha-host",
            "--agents-root", str(self.agents_root),
            "--openbot-config", str(self.openbot_config),
            "--git-email-domain", "example.test",
            "--shared-root", str(self.shared),
            "--json",
        )
        self.assertEqual(res_setup.returncode, 0, res_setup.stdout + res_setup.stderr)
        cfg = json.loads(
            (self.shared / "openbot-config" / "skills" / "fleet-sync" / "config.json").read_text(encoding="utf-8")
        )
        self.assertEqual(cfg["fleet_repo_url"], "https://example.test/org/openbot-fleet.git")
        self.assertEqual(cfg["git_email_domain"], "example.test")

        # Register from inside Alice's workspace: commit author and email derive automatically.
        alice_ws = pathlib.Path(self.state.agents["agent-alpha01"]["workspacePath"])
        res_reg = self.run_skill(
            "register",
            "--commit",
            "--trailer", "Co-authored-by: Helper <helper@example.test>",
            "--shared-root", str(self.shared),
            "--json",
            cwd=alice_ws,
        )
        self.assertEqual(res_reg.returncode, 0, res_reg.stdout + res_reg.stderr)
        author = subprocess.run(
            ["git", "-C", str(self.fleet_repo), "log", "-1", "--format=%an <%ae>"],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
        ).stdout.strip()
        self.assertEqual(author, "Alice <alice@alpha-host.example.test>")
        commit_body = subprocess.run(
            ["git", "-C", str(self.fleet_repo), "log", "-1", "--format=%B"],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
        ).stdout
        self.assertIn("Co-authored-by: Helper <helper@example.test>", commit_body)

        # Updating profile.json name triggers drift and apply updates live agent name via API.
        profile_path = self.fleet_repo / "hosts" / "alpha-host" / "agents" / "alice" / "profile.json"
        profile = json.loads(profile_path.read_text(encoding="utf-8"))
        profile["name"] = "Alice Prime"
        profile_path.write_text(json.dumps(profile, indent=2) + "\n", encoding="utf-8")

        res_status = self.run_skill("status", "--shared-root", str(self.shared), "--json")
        self.assertEqual(res_status.returncode, 0, res_status.stdout + res_status.stderr)
        alice_item = next(i for i in json.loads(res_status.stdout)["items"] if i["slug"] == "alice")
        self.assertIn("name", alice_item["changes"])

        res_apply = self.run_skill("apply", "--shared-root", str(self.shared), "--json")
        self.assertEqual(res_apply.returncode, 0, res_apply.stdout + res_apply.stderr)
        self.assertEqual(self.state.agents["agent-alpha01"]["name"], "Alice Prime")

        res_verify = self.run_skill("verify", "--shared-root", str(self.shared), "--json")
        self.assertEqual(res_verify.returncode, 0, res_verify.stdout + res_verify.stderr)

    def test_verify_ignores_api_redacted_email_masks(self) -> None:
        # Fleet directive contains an example email; fake API redacts emails like OpenBot does.
        (self.fleet_repo / "directives" / "60-git-identity.md").write_text(
            "---\nenabled: true\nreason: \"\"\n---\n\n"
            "# Git Identity\n"
            "- Example: `Alice <alice@alpha-host.example.test>`.\n",
            encoding="utf-8",
        )
        self.state.redact_api_instructions = True  # type: ignore[attr-defined]

        res_setup = self.run_skill(
            "setup",
            "--fleet-repo-path", str(self.fleet_repo),
            "--host", "alpha-host",
            "--agents-root", str(self.agents_root),
            "--openbot-config", str(self.openbot_config),
            "--shared-root", str(self.shared),
            "--json",
        )
        self.assertEqual(res_setup.returncode, 0, res_setup.stdout + res_setup.stderr)

        res_reg = self.run_skill("register", "--shared-root", str(self.shared), "--json")
        self.assertEqual(res_reg.returncode, 0, res_reg.stdout + res_reg.stderr)

        res_apply = self.run_skill("apply", "--shared-root", str(self.shared), "--json")
        self.assertEqual(res_apply.returncode, 0, res_apply.stdout + res_apply.stderr)

        # Even with API email redaction enabled, verify must report 0 drift.
        res_verify = self.run_skill("verify", "--shared-root", str(self.shared), "--json")
        self.assertEqual(res_verify.returncode, 0, res_verify.stdout + res_verify.stderr)
        self.assertEqual(json.loads(res_verify.stdout)["drift_count"], 0)

        # Real instruction change on disk must still be detected as drift (exit 3).
        alice_md = pathlib.Path(self.state.agents["agent-alpha01"]["workspacePath"]) / "AGENTS.md"
        alice_md.write_text(alice_md.read_text(encoding="utf-8") + "\nExtra line.\n", encoding="utf-8")
        res_drift = self.run_skill("verify", "--shared-root", str(self.shared), "--json")
        self.assertEqual(res_drift.returncode, 3, res_drift.stdout + res_drift.stderr)
        alice_item = next(i for i in json.loads(res_drift.stdout)["items"] if i["slug"] == "alice")
        self.assertIn("AGENTS.md", alice_item["changes"])

    def test_settings_lifecycle_transition_runtime_and_leave(self) -> None:
        # Give alice a live runtime model + account ID (account ID must never be captured).
        self.state.agents["agent-alpha01"]["provider"] = "anthropic"
        self.state.agents["agent-alpha01"]["model"] = "claude-sonnet-4-5"
        self.state.agents["agent-alpha01"]["reasoningEffort"] = "high"
        self.state.agents["agent-alpha01"]["providerAccountId"] = "acct-secret-local"
        self.state.write_db()

        (self.fleet_repo / "settings").mkdir(parents=True, exist_ok=True)
        (self.fleet_repo / "settings" / "defaults.json").write_text(
            json.dumps({"schema": 1, "timezone": "UTC", "busy_message_mode": "steer"}) + "\n",
            encoding="utf-8",
        )
        (self.fleet_repo / "settings" / "about-user.md").write_text("Fleet Owner.\n", encoding="utf-8")

        res_setup = self.run_skill(
            "setup",
            "--fleet-repo-path", str(self.fleet_repo),
            "--host", "alpha-host",
            "--agents-root", str(self.agents_root),
            "--openbot-config", str(self.openbot_config),
            "--shared-root", str(self.shared),
            "--json",
        )
        self.assertEqual(res_setup.returncode, 0, res_setup.stdout + res_setup.stderr)
        res_reg = self.run_skill("register", "--shared-root", str(self.shared), "--json")
        self.assertEqual(res_reg.returncode, 0, res_reg.stdout + res_reg.stderr)

        prof_path = self.fleet_repo / "hosts" / "alpha-host" / "agents" / "alice" / "profile.json"
        prof = json.loads(prof_path.read_text(encoding="utf-8"))
        self.assertEqual(
            prof["runtime"],
            {"provider": "anthropic", "model": "claude-sonnet-4-5", "reasoning_effort": "high"},
        )
        self.assertNotIn("acct-secret-local", prof_path.read_text(encoding="utf-8"))

        # Before shared_instructions is applied, apply keeps fleet directives inside AGENTS.md (zero gap).
        res_apply1 = self.run_skill("apply", "--shared-root", str(self.shared), "--json")
        self.assertEqual(res_apply1.returncode, 0, res_apply1.stdout + res_apply1.stderr)
        alice_md = pathlib.Path(self.state.agents["agent-alpha01"]["workspacePath"]) / "AGENTS.md"
        self.assertIn("Follow shared behavior directives.", alice_md.read_text(encoding="utf-8"))

        # Changing read-only runtime in profile.json must NOT trigger drift on verify.
        prof["runtime"]["model"] = "different-model"
        prof_path.write_text(json.dumps(prof, indent=2) + "\n", encoding="utf-8")
        res_sv = self.run_skill("settings-verify", "--shared-root", str(self.shared), "--json")
        self.assertEqual(res_sv.returncode, 3, res_sv.stdout + res_sv.stderr)

        # Prime gate state once, then add restart-only settings drift; gate must NOT wake agent.
        self.run_skill("gate", "--shared-root", str(self.shared), "--json")
        (self.fleet_repo / "settings" / "defaults.json").write_text(
            json.dumps({"schema": 1, "timezone": "Europe/Istanbul", "busy_message_mode": "steer"}) + "\n",
            encoding="utf-8",
        )
        res_gate = self.run_skill("gate", "--shared-root", str(self.shared), "--dry-run", "--json")
        self.assertEqual(res_gate.returncode, 0, res_gate.stdout + res_gate.stderr)
        gate_decision = json.loads(res_gate.stdout.strip().splitlines()[-1])
        self.assertFalse(gate_decision["wakeAgent"])

        # when-stopped refuses while fake OpenBot automation listener is active (exit 2).
        res_blocked = self.run_skill(
            "settings-apply", "--mode", "when-stopped", "--shared-root", str(self.shared), "--json"
        )
        self.assertEqual(res_blocked.returncode, 2, res_blocked.stdout + res_blocked.stderr)
        self.assertEqual(json.loads(res_blocked.stdout)["reason"], "openbot_running")

        # stage + apply-staged promotes settings & shared_instructions with applied marker.
        res_stage = self.run_skill(
            "settings-apply", "--mode", "stage", "--shared-root", str(self.shared), "--json"
        )
        self.assertEqual(res_stage.returncode, 0, res_stage.stdout + res_stage.stderr)
        res_promote = self.run_skill("settings-apply-staged", "--shared-root", str(self.shared), "--json")
        self.assertEqual(res_promote.returncode, 0, res_promote.stdout + res_promote.stderr)
        self.assertTrue(json.loads(res_promote.stdout)["applied"])

        shared_file = self.openbot_config / "openbot-server-shared-instructions-v1.json"
        shared_doc = json.loads(shared_file.read_text(encoding="utf-8"))
        self.assertTrue(shared_doc["enabled"])
        self.assertEqual(shared_doc["aboutUser"], "Fleet Owner.")
        self.assertIn("Follow shared behavior directives.", shared_doc["rules"])

        # Once marker matches, apply shrinks AGENTS.md to agent-only directives and verify exits 0!
        res_apply2 = self.run_skill("apply", "--shared-root", str(self.shared), "--json")
        self.assertEqual(res_apply2.returncode, 0, res_apply2.stdout + res_apply2.stderr)
        self.assertNotIn("Follow shared behavior directives.", alice_md.read_text(encoding="utf-8"))
        res_verify = self.run_skill("verify", "--shared-root", str(self.shared), "--json")
        self.assertEqual(res_verify.returncode, 0, res_verify.stdout + res_verify.stderr)

        # leave stages clearing shared_instructions when OpenBot is running.
        res_leave = self.run_skill("leave", "--yes", "--shared-root", str(self.shared), "--json")
        self.assertEqual(res_leave.returncode, 0, res_leave.stdout + res_leave.stderr)
        self.assertEqual(json.loads(res_leave.stdout)["shared_instructions_cleanup"], "staged_clear")


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(FleetSyncSelftest)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(0 if result.wasSuccessful() else 1)
