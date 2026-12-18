"""Offline tests for the hindsight-memory skill."""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from typing import Any

HERE = pathlib.Path(__file__).resolve().parent
CLI = HERE / "skill.py"

VALID_AGENTS = """# Agent instructions

# Role Specifics: Test Agent

## Hindsight memory

- **Your bank:** `agent@host`. Follow the `hindsight-memory` skill for recall,
  retain and correction, pass this bank on every call, and never read or write
  another agent's bank.
"""


class SkillSelftest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="hindsight-memory-")
        self.tmp = pathlib.Path(self._tmp.name)
        self.workspace = self.tmp / "workspace"
        self.workspace.mkdir()
        (self.workspace / ".openbot").mkdir()
        self.shared = self.tmp / "Shared"
        self.shared.mkdir()
        self.home = self.tmp / "home"
        self.home.mkdir()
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

    def write_agents(self, text: str) -> pathlib.Path:
        path = self.workspace / "AGENTS.md"
        path.write_text(text, encoding="utf-8")
        return path

    def run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CLI), *args],
            cwd=str(self.tmp),
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )

    def json_out(self, proc: subprocess.CompletedProcess[str]) -> dict[str, Any]:
        return json.loads(proc.stdout)

    def common(self, *extra: str) -> tuple[str, ...]:
        return (
            "--workspace",
            str(self.workspace),
            "--shared-root",
            str(self.shared),
            *extra,
        )

    def test_describe(self) -> None:
        proc = self.run_cli("describe")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = self.json_out(proc)
        self.assertEqual(data["name"], "hindsight-memory")
        self.assertFalse(data["requires_config"])
        self.assertEqual(data["config_keys"], [])
        self.assertEqual(data["bank_source"], "AGENTS.md")
        self.assertIn("recall", data["mcp_tools"])
        self.assertIn("verify", data["commands"])

    def test_status_detects_enrollment_problems(self) -> None:
        proc = self.run_cli("status", "--workspace", str(self.workspace), "--shared-root", str(self.shared), "--json")
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        data = self.json_out(proc)
        self.assertEqual(data["status"], "agents_file_missing")
        self.assertIn("--workspace", data["ask"])

        self.write_agents("# Agent\n\nNo memory section yet.\n")
        proc = self.run_cli("status", "--workspace", str(self.workspace), "--shared-root", str(self.shared), "--json")
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(self.json_out(proc)["status"], "enrollment_required")

        self.write_agents(VALID_AGENTS)
        proc = self.run_cli("status", "--workspace", str(self.workspace), "--shared-root", str(self.shared), "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = self.json_out(proc)
        self.assertEqual(data["status"], "enrolled")
        self.assertEqual(data["bank_id"], "agent@host")
        self.assertEqual(data["section_count"], 1)

        self.write_agents(VALID_AGENTS + "\n" + VALID_AGENTS)
        proc = self.run_cli("status", "--workspace", str(self.workspace), "--shared-root", str(self.shared), "--json")
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(self.json_out(proc)["status"], "bank_ambiguous")

        self.write_agents(VALID_AGENTS.replace("agent@host", "fleet"))
        proc = self.run_cli("status", "--workspace", str(self.workspace), "--shared-root", str(self.shared), "--json")
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(self.json_out(proc)["status"], "bank_invalid")

        self.write_agents(VALID_AGENTS.replace("agent@host", "Agent@Host"))
        proc = self.run_cli("status", "--workspace", str(self.workspace), "--shared-root", str(self.shared), "--json")
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(self.json_out(proc)["status"], "bank_invalid")

        self.write_agents(VALID_AGENTS.replace("**Your bank:** `agent@host`", "no bank configured"))
        proc = self.run_cli("status", "--workspace", str(self.workspace), "--shared-root", str(self.shared), "--json")
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(self.json_out(proc)["status"], "bank_missing")

    def test_status_accepts_legacy_inline_line(self) -> None:
        self.write_agents("# Agent\n\nHindsight memory: your bank is legacy@host.\n")
        proc = self.run_cli("status", "--workspace", str(self.workspace), "--shared-root", str(self.shared), "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.json_out(proc)["bank_id"], "legacy@host")

    def test_setup_writes_manifest_without_host_config(self) -> None:
        self.write_agents(VALID_AGENTS)
        skill_dir = self.shared / "openbot-config" / "skills" / "hindsight-memory"
        manifest = skill_dir / "manifest.json"
        dry = self.run_cli("setup", *self.common("--dry-run", "--json"))
        self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
        self.assertTrue(self.json_out(dry)["dry_run"])
        self.assertFalse(manifest.exists())

        proc = self.run_cli("setup", *self.common("--json"))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = self.json_out(proc)
        self.assertEqual(data["status"], "enrolled")
        self.assertEqual(data["bank_id"], "agent@host")
        self.assertTrue(manifest.is_file())
        self.assertFalse((skill_dir / "config.json").exists())
        saved = json.loads(manifest.read_text(encoding="utf-8"))
        self.assertEqual(saved["slug"], "hindsight-memory")
        self.assertEqual(saved["owned"], ["state", "temp"])

        self.write_agents("# Agent\n")
        proc = self.run_cli("setup", *self.common("--json"))
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertEqual(self.json_out(proc)["status"], "enrollment_required")

    def test_verify_and_gate(self) -> None:
        self.write_agents("# Agent\n")
        proc = self.run_cli("verify", *self.common("--json"))
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertEqual(self.json_out(proc)["status"], "not_verified")

        proc = self.run_cli("gate", *self.common())
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        decision = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(decision["wakeAgent"])
        self.assertEqual(decision["reason"], "bank_missing")

        self.write_agents(VALID_AGENTS)
        proc = self.run_cli("verify", *self.common("--json"))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.json_out(proc)["status"], "verified")

        proc = self.run_cli("gate", *self.common())
        self.assertEqual(json.loads(proc.stdout.strip().splitlines()[-1]), {"wakeAgent": True, "reason": "changed"})
        proc = self.run_cli("gate", *self.common())
        self.assertEqual(json.loads(proc.stdout.strip().splitlines()[-1]), {"wakeAgent": False, "reason": "unchanged"})

        self.write_agents(VALID_AGENTS.replace("agent@host", "other@host"))
        proc = self.run_cli("gate", *self.common())
        self.assertEqual(json.loads(proc.stdout.strip().splitlines()[-1]), {"wakeAgent": True, "reason": "changed"})

        gate_file = self.shared / "openbot-config" / "skills" / "hindsight-memory" / "state" / "gate.json"
        gate_before = gate_file.read_text(encoding="utf-8")
        proc = self.run_cli("gate", *self.common("--force", "--dry-run"))
        self.assertEqual(json.loads(proc.stdout.strip().splitlines()[-1]), {"wakeAgent": True, "reason": "forced"})
        self.assertEqual(gate_file.read_text(encoding="utf-8"), gate_before)

    def test_uninstall_removes_only_skill_data(self) -> None:
        self.write_agents(VALID_AGENTS)
        self.assertEqual(self.run_cli("setup", *self.common()).returncode, 0)
        other = self.shared / "openbot-config" / "skills" / "other-skill" / "config.json"
        other.parent.mkdir(parents=True)
        other.write_text("{}\n", encoding="utf-8")
        skill_dir = self.shared / "openbot-config" / "skills" / "hindsight-memory"
        proc = self.run_cli("uninstall", "--shared-root", str(self.shared), "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertFalse(self.json_out(proc)["removed"])
        self.assertTrue(skill_dir.exists())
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
