"""Cross-platform tests for openbot_skillkit (run with unittest on all OSes)."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import pathlib
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock
from urllib.parse import parse_qs, urlsplit

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
LIB_DIR = REPO_ROOT / "lib"
if str(LIB_DIR) not in sys.path:
    sys.path.insert(0, str(LIB_DIR))

from openbot_skillkit import (  # noqa: E402
    config,
    console,
    env,
    files,
    gates,
    install as install_mod,
    net,
    paths,
    scratch,
    setup as setup_mod,
    sqlite_ro,
    uninstall as uninstall_mod,
)
from openbot_skillkit.integrations.dokploy import Api, valid_endpoint  # noqa: E402


@contextlib.contextmanager
def isolated_root(tmp: pathlib.Path, cwd: pathlib.Path):
    home = tmp / "home"
    home.mkdir(exist_ok=True)
    old = os.getcwd()
    os.chdir(cwd)
    try:
        with mock.patch.dict(
            os.environ, {"HOME": str(home), "USERPROFILE": str(home)}, clear=True
        ):
            yield
    finally:
        os.chdir(old)


def capture_stdout(func, *args, **kwargs) -> tuple[int, str]:
    stream = io.StringIO()
    with contextlib.redirect_stdout(stream):
        result = func(*args, **kwargs)
    return result, stream.getvalue()


class PathsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="skillkit-paths-")
        self.tmp = pathlib.Path(self._tmp.name)
        self.shared = self.tmp / "Shared"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_paths_from_shared_root(self) -> None:
        home = paths.config_home(self.shared)
        self.assertEqual(home, self.shared / "openbot-config")
        self.assertEqual(paths.skill_root("my-skill", self.shared), home / "skills" / "my-skill")
        self.assertEqual(paths.config_path("my-skill", self.shared), home / "skills" / "my-skill" / "config.json")
        self.assertEqual(paths.state_dir("my-skill", self.shared), home / "skills" / "my-skill" / "state")
        self.assertEqual(paths.temp_root("my-skill", self.shared), home / "skills" / "my-skill" / "temp")
        self.assertEqual(
            paths.manifest_path("my-skill", self.shared), home / "skills" / "my-skill" / "manifest.json"
        )
        self.assertEqual(paths.host_dir(self.shared), home / "host")

    def test_invalid_slugs_are_rejected(self) -> None:
        for bad in ("", "../escape", "Bad_Slug", "a/b", "-leading", "x" * 80, None, 5):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    paths.require_slug(bad)
                with self.assertRaises(ValueError):
                    paths.skill_root(bad, self.shared)
        self.assertEqual(paths.require_slug("good-skill-2"), "good-skill-2")

    def test_env_override_points_at_openbot_config(self) -> None:
        custom = self.tmp / "custom-config"
        with mock.patch.dict(os.environ, {"OPENBOT_SKILLS_HOME": str(custom)}, clear=True):
            self.assertEqual(paths.config_home(), custom)

    def test_discovery_from_cwd(self) -> None:
        root = self.tmp / "OpenBot"
        (root / "Agents" / "agent-1").mkdir(parents=True)
        expected = root / "Shared" / "openbot-config"
        expected.mkdir(parents=True)
        with isolated_root(self.tmp, root / "Agents" / "agent-1"):
            self.assertEqual(paths.config_home(), expected.resolve())

    def test_missing_root_raises_path_error(self) -> None:
        work = self.tmp / "empty-work"
        work.mkdir()
        with isolated_root(self.tmp, work):
            with self.assertRaises(paths.PathError):
                paths.config_home()

    def test_ambiguous_roots_raise(self) -> None:
        a = self.tmp / "one" / "openbot-config"
        b = self.tmp / "two" / "openbot-config"
        a.mkdir(parents=True)
        b.mkdir(parents=True)
        work = self.tmp / "work"
        work.mkdir()
        with isolated_root(self.tmp, work):
            with mock.patch.dict(
                os.environ,
                {"OPENBOT_SHARED_DIR": str(a.parent), "OPENBOT_HOME": str(b.parent.parent)},
            ):
                with self.assertRaises(paths.PathError):
                    paths.config_home()


class FilesTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="skillkit-files-")
        self.tmp = pathlib.Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_atomic_write_utf8_lf_and_overwrite(self) -> None:
        target = self.tmp / "nested" / "data.txt"
        text = "İstanbul ığüşöç\nikinci satır\n"
        files.atomic_write_text(target, text, private=True)
        raw = target.read_bytes()
        self.assertEqual(raw.decode("utf-8"), text)
        self.assertNotIn(b"\r\n", raw)
        self.assertEqual([item.name for item in target.parent.iterdir()], ["data.txt"])

        files.atomic_write_text(target, "kısa\n")
        self.assertEqual(target.read_text(encoding="utf-8"), "kısa\n")
        self.assertEqual([item.name for item in target.parent.iterdir()], ["data.txt"])

    def test_atomic_write_json_roundtrip(self) -> None:
        target = self.tmp / "data.json"
        value = {"başlık": "değer", "items": ["ç", "ğ", "ı"]}
        files.atomic_write_json(target, value, private=True)
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), value)

    def test_private_permissions_are_guarded(self) -> None:
        target = self.tmp / "private.txt"
        files.atomic_write_text(target, "secret\n", private=True)
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        files.guarded_chmod(target, 0o600)
        files.guarded_chmod(self.tmp / "missing.txt", 0o600)
        self.assertEqual(target.read_text(encoding="utf-8"), "secret\n")

    def test_is_within(self) -> None:
        parent = self.tmp / "a"
        child = parent / "b" / "c"
        sibling = self.tmp / "ab"
        child.mkdir(parents=True)
        sibling.mkdir()
        self.assertTrue(files.is_within(child, parent))
        self.assertTrue(files.is_within(parent, parent))
        self.assertFalse(files.is_within(sibling, parent))

    def test_remove_tree_clears_read_only_files(self) -> None:
        folder = self.tmp / "tree" / "nested"
        folder.mkdir(parents=True)
        target = folder / "file.txt"
        target.write_text("data\n", encoding="utf-8")
        if os.name == "nt":
            os.chmod(target, stat.S_IREAD)
        files.remove_tree(self.tmp / "tree")
        self.assertFalse((self.tmp / "tree").exists())


class ConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="skillkit-config-")
        self.tmp = pathlib.Path(self._tmp.name)
        self.shared = self.tmp / "Shared"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_save_load_and_manifest(self) -> None:
        saved = config.save(
            "my-skill",
            {"panel_url": "https://example.com", "title": "Türkçe değer"},
            shared_root=self.shared,
        )
        self.assertEqual(saved, paths.config_path("my-skill", self.shared))
        loaded = config.load(
            "my-skill",
            defaults={"panel_url": "", "api_key_env": "DEFAULT_KEY"},
            shared_root=self.shared,
        )
        self.assertEqual(loaded["panel_url"], "https://example.com")
        self.assertEqual(loaded["title"], "Türkçe değer")
        self.assertEqual(loaded["api_key_env"], "DEFAULT_KEY")
        self.assertEqual(config.require("my-skill", ["panel_url"], shared_root=self.shared)["panel_url"], "https://example.com")

        manifest_path = config.write_manifest("my-skill", shared_root=self.shared)
        manifest, error = config.read_manifest("my-skill", shared_root=self.shared)
        self.assertIsNone(error)
        self.assertEqual(manifest["slug"], "my-skill")
        self.assertEqual(manifest["owned"], ["config.json", "state", "temp"])
        before = manifest_path.read_text(encoding="utf-8")
        config.write_manifest("my-skill", shared_root=self.shared)
        self.assertEqual(before, manifest_path.read_text(encoding="utf-8"))
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(manifest_path.stat().st_mode), 0o600)

    def test_manifest_validation(self) -> None:
        manifest_path = config.write_manifest("my-skill", shared_root=self.shared)
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        bad_cases = [
            {**manifest, "slug": "other-skill"},
            {**manifest, "schema_version": 2},
            {**manifest, "owned": ["../escape"]},
            {**manifest, "owned": []},
            {**manifest, "shared_refs": "nope"},
        ]
        for bad in bad_cases:
            with self.subTest(bad=bad):
                manifest_path.write_text(json.dumps(bad), encoding="utf-8")
                _, error = config.read_manifest("my-skill", shared_root=self.shared)
                self.assertIsNotNone(error)
        with self.assertRaises(ValueError):
            config.write_manifest("my-skill", owned=("../escape",), shared_root=self.shared)
        manifest_path.unlink()
        _, error = config.read_manifest("my-skill", shared_root=self.shared)
        self.assertEqual(error, "manifest.json missing")

    def test_config_errors(self) -> None:
        with self.assertRaises(config.ConfigMissing):
            config.read_raw("missing-skill", shared_root=self.shared)
        with self.assertRaises(ValueError):
            config.save("my-skill", ["not", "a", "dict"], shared_root=self.shared)  # type: ignore[arg-type]
        config.save("my-skill", {"panel_url": ""}, shared_root=self.shared)
        with self.assertRaises(config.ConfigMissing):
            config.require("my-skill", ["panel_url"], shared_root=self.shared)
        paths.config_path("my-skill", self.shared).write_text("{broken", encoding="utf-8")
        with self.assertRaises(config.ConfigMissing):
            config.load("my-skill", shared_root=self.shared)


class EnvTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="skillkit-env-")
        self.tmp = pathlib.Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_environment_key_status_and_resolve(self) -> None:
        secret = "sk-test-secret-value"
        environ = {"MY_TEST_KEY": secret}
        status = env.api_key_status("MY_TEST_KEY", environ=environ, vault_root=self.tmp)
        self.assertTrue(status["present"])
        self.assertEqual(status["source"], "env")
        self.assertNotIn(secret, json.dumps(status))
        value, source = env.resolve_api_key("MY_TEST_KEY", environ=environ, vault_root=self.tmp)
        self.assertEqual((value, source), (secret, "env"))

    def test_vault_direct_scan_and_ambiguity(self) -> None:
        vault = self.tmp / "vault"
        vault.mkdir()
        (vault / "MY_KEY").write_text("vault-secret\n", encoding="utf-8")
        status = env.api_key_status("MY_KEY", environ={}, vault_root=vault)
        self.assertTrue(status["present"])
        self.assertEqual(status["source"], "vault")
        self.assertNotIn("vault-secret", json.dumps(status))
        self.assertEqual(env.resolve_api_key("MY_KEY", environ={}, vault_root=vault), ("vault-secret", "vault"))

        scan = self.tmp / "scan"
        (scan / "agent-a").mkdir(parents=True)
        (scan / "agent-a" / "MY_KEY").write_text("vault-alpha\n", encoding="utf-8")
        self.assertEqual(
            env.resolve_api_key("MY_KEY", environ={}, vault_root=scan), ("vault-alpha", "vault")
        )
        (scan / "agent-b").mkdir()
        (scan / "agent-b" / "MY_KEY").write_text("vault-beta\n", encoding="utf-8")
        status = env.api_key_status("MY_KEY", environ={}, vault_root=scan)
        self.assertFalse(status["present"])
        self.assertEqual(status["source"], "ambiguous")
        with self.assertRaises(env.KeyMissing) as caught:
            env.resolve_api_key("MY_KEY", environ={}, vault_root=scan)
        self.assertEqual(caught.exception.status["source"], "ambiguous")
        self.assertNotIn("vault-alpha", str(caught.exception))
        self.assertNotIn("vault-beta", str(caught.exception))

    def test_environment_wins_over_vault(self) -> None:
        vault = self.tmp / "vault"
        vault.mkdir()
        (vault / "MY_KEY").write_text("vault-value\n", encoding="utf-8")
        value, source = env.resolve_api_key(
            "MY_KEY", environ={"MY_KEY": "env-value"}, vault_root=vault
        )
        self.assertEqual((value, source), ("env-value", "env"))

    def test_missing_and_invalid_names(self) -> None:
        status = env.api_key_status("MISSING_KEY", environ={}, vault_root=self.tmp / "absent")
        self.assertFalse(status["present"])
        self.assertEqual(status["source"], "missing")
        with self.assertRaises(env.KeyMissing):
            env.resolve_api_key("MISSING_KEY", environ={}, vault_root=self.tmp / "absent")
        self.assertEqual(env.api_key_status("bad name", environ={}, vault_root=self.tmp)["source"], "invalid_name")
        self.assertFalse(env.is_valid_env_name("1BAD"))
        self.assertTrue(env.is_valid_env_name("GOOD_KEY_2"))


class SetupTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="skillkit-setup-")
        self.tmp = pathlib.Path(self._tmp.name)
        self.shared = self.tmp / "Shared"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_setup_asks_for_input_and_shared_root(self) -> None:
        code, output = capture_stdout(
            setup_mod.run_setup,
            "test-skill",
            defaults={"url": ""},
            required=("url",),
            prompts={"url": "the service address"},
            shared_root=self.shared,
            as_json=True,
        )
        self.assertEqual(code, 2)
        payload = json.loads(output)
        self.assertEqual(payload["status"], "input_needed")
        self.assertEqual(payload["field"], "url")
        self.assertEqual(payload["ask"], "the service address")
        code, output = capture_stdout(
            setup_mod.run_setup,
            "test-skill",
            defaults={"url": ""},
            required=("url",),
            prompts={"url": "the service address"},
            shared_root=self.shared,
            as_json=False,
        )
        self.assertEqual(code, 2)
        self.assertIn("ASK: the service address", output)

        work = self.tmp / "work"
        work.mkdir()
        with isolated_root(self.tmp, work):
            code, output = capture_stdout(
                setup_mod.run_setup,
                "test-skill",
                defaults={"url": ""},
                required=("url",),
                as_json=True,
            )
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(output)["status"], "shared_root_needed")

    def test_setup_validates_and_is_idempotent(self) -> None:
        code, output = capture_stdout(
            setup_mod.run_setup,
            "test-skill",
            provided={"url": "not-a-url"},
            validate=lambda key, value: "bad url" if key == "url" and not value.startswith("https://") else None,
            shared_root=self.shared,
            as_json=True,
        )
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(output)["status"], "invalid_value")

        state = {"ready": False}

        def readiness(cfg):
            if state["ready"]:
                return {
                    "ready": True,
                    "status": "configured",
                    "details": {"url": cfg["url"]},
                    "line": f"configured: {cfg['url']}",
                }
            return {
                "ready": False,
                "status": "key_needed",
                "details": {"url": cfg["url"]},
                "ask": "provide the key",
                "line": f"saved: {cfg['url']}",
            }

        code, output = capture_stdout(
            setup_mod.run_setup,
            "test-skill",
            defaults={"url": "", "key_name": "SERVICE_KEY"},
            provided={"url": "https://panel.example.com"},
            required=("url", "key_name"),
            shared_root=self.shared,
            as_json=True,
            readiness=readiness,
        )
        self.assertEqual(code, 2)
        payload = json.loads(output)
        self.assertEqual(payload["status"], "key_needed")
        self.assertTrue(pathlib.Path(payload["config"]).is_file())
        self.assertTrue(paths.manifest_path("test-skill", self.shared).is_file())

        state["ready"] = True
        original_save = config.save
        with mock.patch.object(setup_mod.config, "save", wraps=original_save) as save_spy:
            code, output = capture_stdout(
                setup_mod.run_setup,
                "test-skill",
                defaults={"url": "", "key_name": "SERVICE_KEY"},
                provided={"url": "https://panel.example.com"},
                required=("url", "key_name"),
                shared_root=self.shared,
                as_json=True,
                readiness=readiness,
            )
            self.assertEqual(code, 0, output)
            self.assertEqual(save_spy.call_count, 0)
        payload = json.loads(output)
        self.assertEqual(payload["status"], "configured")
        self.assertEqual(payload["url"], "https://panel.example.com")
        self.assertEqual(
            config.load("test-skill", shared_root=self.shared),
            {"url": "https://panel.example.com", "key_name": "SERVICE_KEY"},
        )

        config.save("test-skill", {"url": "not-a-url", "key_name": "SERVICE_KEY"}, shared_root=self.shared)
        code, output = capture_stdout(
            setup_mod.run_setup,
            "test-skill",
            defaults={"url": "", "key_name": "SERVICE_KEY"},
            required=("url", "key_name"),
            shared_root=self.shared,
            as_json=True,
            validate=lambda key, value: "bad url" if key == "url" and not value.startswith("https://") else None,
        )
        self.assertEqual(code, 1)
        payload = json.loads(output)
        self.assertEqual(payload["status"], "invalid_value")
        self.assertEqual(payload["field"], "url")


class GatesTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="skillkit-gates-")
        self.tmp = pathlib.Path(self._tmp.name)
        self.shared = self.tmp / "Shared"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _gate(self, **kwargs):
        stream = io.StringIO()
        decision, state = gates.run_gate(
            "test-skill", "check", shared_root=self.shared, stream=stream, **kwargs
        )
        return decision, state, json.loads(stream.getvalue().strip().splitlines()[-1])

    def test_gate_lifecycle(self) -> None:
        decision, state, line = self._gate(
            fingerprint_value=gates.fingerprint({"a": 1}), read_only=True
        )
        self.assertEqual(line, {"wakeAgent": True, "reason": "first_run"})
        self.assertIsNone(gates.read_state("test-skill", "check", self.shared))

        decision, state, line = self._gate(fingerprint_value=gates.fingerprint({"a": 1}))
        self.assertEqual(line, {"wakeAgent": True, "reason": "first_run"})
        self.assertTrue(gates.read_state("test-skill", "check", self.shared)["fingerprint"])

        _, _, line = self._gate(fingerprint_value=gates.fingerprint({"a": 1}))
        self.assertEqual(line, {"wakeAgent": False, "reason": "unchanged"})

        _, _, line = self._gate(fingerprint_value=gates.fingerprint({"a": 2}))
        self.assertEqual(line, {"wakeAgent": True, "reason": "changed"})

        _, _, line = self._gate(
            fingerprint_value=gates.fingerprint({"a": 2}), blockers=["key_missing"]
        )
        self.assertEqual(line, {"wakeAgent": True, "reason": "key_missing"})

        state_path = paths.state_dir("test-skill", self.shared) / "check.json"
        before = state_path.read_text(encoding="utf-8")
        _, _, line = self._gate(
            fingerprint_value=gates.fingerprint({"a": 2}),
            blockers=["key_missing"],
            read_only=True,
        )
        self.assertEqual(line, {"wakeAgent": True, "reason": "key_missing"})
        self.assertEqual(before, state_path.read_text(encoding="utf-8"))

        _, _, line = self._gate(
            fingerprint_value=gates.fingerprint({"a": 2}), force=True
        )
        self.assertEqual(line, {"wakeAgent": True, "reason": "forced"})
        _, _, line = self._gate(fingerprint_value=gates.fingerprint({"a": 2}))
        self.assertEqual(line, {"wakeAgent": False, "reason": "unchanged"})

    def test_corrupt_state_wakes_and_fingerprint_files(self) -> None:
        state_path = paths.state_dir("test-skill", self.shared) / "check.json"
        state_path.parent.mkdir(parents=True)
        state_path.write_text("not json", encoding="utf-8")
        _, _, line = self._gate(fingerprint_value="abc")
        self.assertEqual(line, {"wakeAgent": True, "reason": "first_run"})

        file_a = self.tmp / "a.txt"
        file_a.write_text("one\n", encoding="utf-8")
        first = gates.fingerprint_files([file_a, self.tmp / "missing.txt"])
        file_a.write_text("two\n", encoding="utf-8")
        second = gates.fingerprint_files([file_a, self.tmp / "missing.txt"])
        self.assertNotEqual(first, second)
        self.assertEqual(gates.fingerprint({"b": 2, "a": 1}), gates.fingerprint({"a": 1, "b": 2}))
        with self.assertRaises(ValueError):
            gates.run_gate("test-skill", "bad gate name", fingerprint_value="x", shared_root=self.shared)


class ScratchTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="skillkit-scratch-")
        self.tmp = pathlib.Path(self._tmp.name)
        self.shared = self.tmp / "Shared"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_new_list_clean_and_guards(self) -> None:
        run = scratch.new_run("test-skill", "job", shared_root=self.shared)
        self.assertTrue(run.is_dir())
        self.assertEqual(run.parent, paths.temp_root("test-skill", self.shared))
        self.assertEqual(scratch.list_runs("test-skill", self.shared), [run])
        with self.assertRaises(ValueError):
            scratch.new_run("test-skill", "Bad Name", shared_root=self.shared)
        outside = self.tmp / "outside"
        outside.mkdir()
        with self.assertRaises(ValueError):
            scratch.clean_run(outside, "test-skill", self.shared)
        root = paths.temp_root("test-skill", self.shared)
        with self.assertRaises(ValueError):
            scratch.clean_run(root, "test-skill", self.shared)
        self.assertTrue(scratch.clean_run(run, "test-skill", self.shared))
        self.assertFalse(run.exists())
        self.assertEqual(scratch.list_runs("test-skill", self.shared), [])

    def test_module_cli_via_subprocess(self) -> None:
        env_vars = os.environ.copy()
        existing = env_vars.get("PYTHONPATH")
        env_vars["PYTHONPATH"] = str(LIB_DIR) + (os.pathsep + existing if existing else "")
        env_vars["PYTHONIOENCODING"] = "utf-8"
        base = [sys.executable, "-m", "openbot_skillkit.scratch"]
        created = subprocess.run(
            base + ["new", "test-skill", "--name", "run", "--shared-root", str(self.shared), "--json"],
            env=env_vars,
            cwd=str(self.tmp),
            capture_output=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(created.returncode, 0, created.stderr)
        run_path = pathlib.Path(json.loads(created.stdout)["path"])
        self.assertTrue(run_path.is_dir())
        listed = subprocess.run(
            base + ["list", "test-skill", "--shared-root", str(self.shared), "--json"],
            env=env_vars,
            cwd=str(self.tmp),
            capture_output=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertEqual(json.loads(listed.stdout)["runs"], [str(run_path)])
        cleaned = subprocess.run(
            base + ["clean", "test-skill", str(run_path), "--shared-root", str(self.shared), "--json"],
            env=env_vars,
            cwd=str(self.tmp),
            capture_output=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(cleaned.returncode, 0, cleaned.stderr)
        self.assertFalse(run_path.exists())


class _NetHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # noqa: A002
        return

    def _reply(self, status: int, payload: bytes, content_type: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _handle(self) -> None:
        parsed = urlsplit(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        self.server.seen.append(  # type: ignore[attr-defined]
            {
                "method": self.command,
                "path": parsed.path,
                "query": parse_qs(parsed.query),
                "headers": {key.lower(): value for key, value in self.headers.items()},
                "body": body,
            }
        )
        if parsed.path == "/get":
            self._reply(
                200,
                json.dumps({"ok": True, "text": "İstanbul", "query": parse_qs(parsed.query)}).encode("utf-8"),
            )
        elif parsed.path == "/post":
            parsed_body = json.loads(body.decode("utf-8"))
            self._reply(
                200,
                json.dumps({"echo": parsed_body, "content_type": self.headers.get("Content-Type")}).encode("utf-8"),
            )
        elif parsed.path == "/api/project.all":
            self._reply(200, json.dumps([{"projectId": "p1"}]).encode("utf-8"))
        elif parsed.path == "/empty":
            self._reply(200, b"")
        elif parsed.path == "/html":
            self._reply(200, b"<html>not json</html>", content_type="text/html")
        elif parsed.path == "/bad":
            self._reply(400, b'{"error":"bad request"}')
        elif parsed.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/get")
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self._reply(404, b'{"error":"missing"}')

    do_GET = _handle
    do_POST = _handle


class NetTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="skillkit-net-")
        self.tmp = pathlib.Path(self._tmp.name)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _NetHandler)
        self.server.seen = []  # type: ignore[attr-defined]
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self._tmp.cleanup()

    def test_normalise_url(self) -> None:
        self.assertEqual(net.normalise_url(" https://example.com/ "), "https://example.com")
        self.assertEqual(net.normalise_url("http://localhost:8080/"), "http://localhost:8080")
        self.assertEqual(net.normalise_url("http://127.0.0.1:9000"), "http://127.0.0.1:9000")
        for bad in (
            "",
            "example.com",
            "ftp://example.com",
            "https://",
            "https://example.com?x=1",
            "https://example.com#frag",
            "https://user:pass@example.com",
            "https://exa mple.com",
            123,
            None,
        ):
            with self.subTest(bad=bad):
                self.assertEqual(net.normalise_url(bad), "")

    def test_get_post_unicode_and_headers(self) -> None:
        result = net.get_json(
            self.base + "/get",
            params={"q": "değer", "empty": None, "n": 2},
            headers={"x-api-key": "test-key"},
        )
        self.assertEqual(result["text"], "İstanbul")
        self.assertEqual(result["query"], {"q": ["değer"], "n": ["2"]})
        request = self.server.seen[-1]  # type: ignore[attr-defined]
        self.assertEqual(request["method"], "GET")
        self.assertEqual(request["headers"].get("x-api-key"), "test-key")

        posted = net.post_json(self.base + "/post", {"name": "İkinci Proje"}, headers={"x-api-key": "test-key"})
        self.assertEqual(posted["echo"], {"name": "İkinci Proje"})
        self.assertIn("application/json", posted["content_type"])
        request = self.server.seen[-1]  # type: ignore[attr-defined]
        self.assertEqual(request["method"], "POST")
        self.assertEqual(json.loads(request["body"].decode("utf-8")), {"name": "İkinci Proje"})
        self.assertEqual(net.get_json(self.base + "/empty"), {})

    def test_errors_and_redirect_refusal(self) -> None:
        with self.assertRaises(net.HttpError) as caught:
            net.get_json(self.base + "/bad", headers={"x-api-key": "super-secret"})
        self.assertEqual(caught.exception.status, 400)
        self.assertIn("bad request", str(caught.exception))
        self.assertNotIn("super-secret", str(caught.exception))

        with self.assertRaises(net.HttpError) as caught:
            net.get_json(self.base + "/missing")
        self.assertEqual(caught.exception.status, 404)
        with self.assertRaises(net.NetError):
            net.get_json(self.base + "/html")
        with self.assertRaises(net.HttpError) as caught:
            net.get_json(self.base + "/redirect", headers={"x-api-key": "super-secret"})
        self.assertEqual(caught.exception.status, 302)
        self.assertNotIn("super-secret", str(caught.exception))

        with self.assertRaises(ValueError):
            net.request_json("GET", self.base + "/get", payload={"x": 1})
        with self.assertRaises(ValueError):
            net.request_json("TRACE", self.base + "/get")

    def test_unreachable(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        with self.assertRaises(net.UnreachableError):
            net.get_json(f"http://127.0.0.1:{port}/get", timeout=2)

    def test_dokploy_api_hides_key_and_validates(self) -> None:
        api = Api(self.base, "super-secret-key")
        self.assertNotIn("super-secret-key", repr(api))
        self.assertEqual(api.get("project.all"), [{"projectId": "p1"}])
        self.assertEqual(self.server.seen[-1]["headers"].get("x-api-key"), "super-secret-key")  # type: ignore[attr-defined]
        self.assertIn("openbot-dokploy-panel-access", self.server.seen[-1]["headers"].get("user-agent", ""))  # type: ignore[attr-defined]
        with self.assertRaises(ValueError):
            Api("ftp://bad", "key")
        with self.assertRaises(ValueError):
            Api(self.base, "   ")
        with self.assertRaises(ValueError):
            api.get("bad/endpoint")
        with self.assertRaises(ValueError):
            api.post("project.create", ["not", "object"])  # type: ignore[arg-type]
        self.assertTrue(valid_endpoint("project.all"))
        self.assertFalse(valid_endpoint("project"))
        self.assertFalse(valid_endpoint("../etc.passwd"))


class SqliteTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="skillkit-sqlite-")
        self.tmp = pathlib.Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_readonly_connection_uri_with_spaces_and_unicode(self) -> None:
        folder = self.tmp / "boşluk lu klasör"
        folder.mkdir()
        db_path = folder / "veri tabanı.sqlite3"
        conn = sqlite3.connect(str(db_path))
        conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT)")
        conn.execute("INSERT INTO notes (body) VALUES (?)", ("İstanbul ığüşöç",))
        conn.commit()
        conn.close()

        ro = sqlite_ro.connect_ro(db_path)
        try:
            self.assertEqual(sqlite_ro.tables(ro), ["notes"])
            self.assertEqual(sqlite_ro.columns(ro, "notes"), ["id", "body"])
            rows = ro.execute("SELECT body FROM notes").fetchall()
            self.assertEqual(rows[0][0], "İstanbul ığüşöç")
            with self.assertRaises(sqlite3.OperationalError):
                ro.execute("INSERT INTO notes (body) VALUES ('x')")
            with self.assertRaises(sqlite3.OperationalError):
                ro.execute("CREATE TABLE other (id INTEGER)")
            with self.assertRaises(ValueError):
                sqlite_ro.columns(ro, "missing table")
        finally:
            ro.close()
        self.assertEqual(db_path.stat().st_size > 0, True)

    def test_missing_database_is_not_created(self) -> None:
        missing = self.tmp / "missing.sqlite3"
        with self.assertRaises(FileNotFoundError):
            sqlite_ro.connect_ro(missing)
        self.assertFalse(missing.exists())


class UninstallTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="skillkit-uninstall-")
        self.tmp = pathlib.Path(self._tmp.name)
        self.shared = self.tmp / "Shared"
        self.config_home = paths.config_home(self.shared)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _make_skill(self, slug: str = "test-skill") -> pathlib.Path:
        folder = paths.skill_root(slug, self.shared)
        config.save(slug, {"panel_url": "https://example.com"}, shared_root=self.shared)
        config.write_manifest(slug, shared_root=self.shared)
        state = folder / "state" / "gate.json"
        state.parent.mkdir(parents=True)
        state.write_text(json.dumps({"wakeAgent": False}) + "\n", encoding="utf-8")
        return folder

    def test_dry_run_then_yes_keeps_other_data(self) -> None:
        folder = self._make_skill()
        host_file = self.config_home / "host" / "directives.md"
        host_file.parent.mkdir(parents=True)
        host_file.write_text("host\n", encoding="utf-8")
        other = paths.skill_root("other-skill", self.shared)
        other.mkdir(parents=True)
        (other / "config.json").write_text("{}\n", encoding="utf-8")

        code, output = capture_stdout(
            uninstall_mod.uninstall, "test-skill", shared_root=self.shared, as_json=True
        )
        self.assertEqual(code, 0)
        payload = json.loads(output)
        self.assertFalse(payload["removed"])
        self.assertIn("config.json", payload["files"])
        self.assertIn("state/gate.json", payload["files"])
        self.assertTrue(folder.is_dir())

        code, output = capture_stdout(
            uninstall_mod.uninstall, "test-skill", shared_root=self.shared, yes=True, as_json=True
        )
        self.assertEqual(code, 0)
        payload = json.loads(output)
        self.assertTrue(payload["removed"])
        self.assertFalse(folder.exists())
        self.assertTrue(host_file.is_file())
        self.assertTrue((other / "config.json").is_file())

        code, output = capture_stdout(
            uninstall_mod.uninstall, "test-skill", shared_root=self.shared, yes=True, as_json=True
        )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output)["status"], "absent")

    def test_invalid_manifest_and_symlinks_refuse_removal(self) -> None:
        folder = paths.skill_root("bad-skill", self.shared)
        folder.mkdir(parents=True)
        (folder / "manifest.json").write_text(
            json.dumps({"schema_version": 1, "slug": "bad-skill", "owned": ["../escape"]}),
            encoding="utf-8",
        )
        (folder / "config.json").write_text("{}\n", encoding="utf-8")
        code, output = capture_stdout(
            uninstall_mod.uninstall, "bad-skill", shared_root=self.shared, yes=True, as_json=True
        )
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(output)["removed"])
        self.assertTrue((folder / "config.json").is_file())

        link_folder = self._make_skill("link-skill")
        outside = self.tmp / "outside.txt"
        outside.write_text("keep\n", encoding="utf-8")
        try:
            (link_folder / "link.txt").symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available on this platform")
        entry = uninstall_mod.inspect("link-skill", shared_root=self.shared)
        self.assertEqual(entry["status"], "unsafe")
        code, output = capture_stdout(
            uninstall_mod.uninstall, "link-skill", shared_root=self.shared, yes=True, as_json=True
        )
        self.assertEqual(code, 1)
        self.assertTrue((link_folder / "config.json").is_file())
        self.assertTrue(outside.is_file())

        with self.assertRaises(ValueError):
            uninstall_mod.inspect("../escape", shared_root=self.shared)

    def test_empty_or_link_skill_folder_refuses(self) -> None:
        skills = self.config_home / "skills"
        skills.mkdir(parents=True)
        outside = self.tmp / "real-folder"
        outside.mkdir()
        (outside / "keep.txt").write_text("keep\n", encoding="utf-8")
        link = skills / "linked-skill"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("directory symlinks are not available on this platform")
        code, output = capture_stdout(
            uninstall_mod.uninstall, "linked-skill", shared_root=self.shared, yes=True, as_json=True
        )
        self.assertEqual(code, 1)
        self.assertTrue((outside / "keep.txt").is_file())


class InstallTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="skillkit-install-"))
        self.shared = self.tmp / "Shared"
        self.shared.mkdir()
        self.source = self.tmp / "source" / "openbot_skillkit"
        shutil.copytree(
            LIB_DIR / "openbot_skillkit",
            self.source,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
        )

    def tearDown(self) -> None:
        files.remove_tree(self.tmp)

    def _isolated_env(self, home: pathlib.Path) -> dict[str, str]:
        env_vars = {
            key: value
            for key, value in os.environ.items()
            if not key.upper().startswith("OPENBOT_") and key.upper() != "PYTHONPATH"
        }
        env_vars["HOME"] = str(home)
        env_vars["USERPROFILE"] = str(home)
        return env_vars

    def test_install_status_idempotent_and_update(self) -> None:
        result = install_mod.install(shared_root=self.shared, source=self.source)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["status"], "installed")
        self.assertEqual(result["skillkit_api"], 1)
        self.assertIsInstance(result["version"], str)
        package = self.shared / "openbot-skillkit" / "lib" / "openbot_skillkit"
        manifest_path = self.shared / "openbot-skillkit" / "install.json"
        self.assertTrue((package / "__init__.py").is_file())
        self.assertTrue((package / "integrations" / "dokploy.py").is_file())
        self.assertFalse(any(path.name == "__pycache__" for path in package.rglob("*")))

        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema_version"], 1)
        self.assertEqual(manifest["name"], "openbot-skillkit")
        self.assertEqual(manifest["skillkit_api"], 1)
        expected_files = {
            path.relative_to(self.source).as_posix()
            for path in self.source.rglob("*.py")
        }
        self.assertEqual(set(manifest["files"]), expected_files)
        for rel, digest in manifest["files"].items():
            self.assertEqual(
                hashlib.sha256((package / rel).read_bytes()).hexdigest(), digest
            )

        before = manifest_path.read_text(encoding="utf-8")
        again = install_mod.install(shared_root=self.shared, source=self.source)
        self.assertEqual(again["status"], "up_to_date")
        self.assertTrue(again["up_to_date"])
        self.assertEqual(manifest_path.read_text(encoding="utf-8"), before)

        current = install_mod.status(shared_root=self.shared, source=self.source)
        self.assertTrue(current["ok"])
        self.assertEqual(current["status"], "installed")
        self.assertTrue(current["up_to_date"])

        target = package / "files.py"
        original = target.read_bytes()
        target.write_bytes(original + b"\n# tampered\n")
        current = install_mod.status(shared_root=self.shared, source=self.source)
        self.assertFalse(current["ok"])
        self.assertEqual(current["status"], "invalid")
        self.assertTrue(current["problems"])

        repaired = install_mod.install(shared_root=self.shared, source=self.source)
        self.assertEqual(repaired["status"], "updated")
        self.assertEqual(target.read_bytes(), original)

        (package / "stale.py").write_text("stale\n", encoding="utf-8")
        current = install_mod.status(shared_root=self.shared, source=self.source)
        self.assertFalse(current["ok"])
        self.assertEqual(current["status"], "invalid")
        repaired = install_mod.install(shared_root=self.shared, source=self.source)
        self.assertEqual(repaired["status"], "updated")
        self.assertFalse((package / "stale.py").exists())

        source_file = self.source / "files.py"
        source_file.write_bytes(source_file.read_bytes() + b"\n# source change\n")
        current = install_mod.status(shared_root=self.shared, source=self.source)
        self.assertTrue(current["ok"], current)
        self.assertFalse(current["up_to_date"])
        updated = install_mod.install(shared_root=self.shared, source=self.source)
        self.assertEqual(updated["status"], "updated")
        self.assertEqual((package / "files.py").read_bytes(), source_file.read_bytes())

    def test_cli_install_status_and_missing_root(self) -> None:
        env_vars = self._isolated_env(self.tmp / "home")
        (self.tmp / "home").mkdir()
        work = self.tmp / "work"
        work.mkdir()
        cli = REPO_ROOT / "bootstrap.py"

        proc = subprocess.run(
            [sys.executable, str(cli), "status", "--shared-root", str(self.shared), "--json"],
            env=env_vars,
            cwd=str(work),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["status"], "not_installed")

        proc = subprocess.run(
            [sys.executable, str(cli), "--shared-root", str(self.shared), "--json"],
            env=env_vars,
            cwd=str(work),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["status"], "installed")

        proc = subprocess.run(
            [sys.executable, str(cli), "status", "--shared-root", str(self.shared), "--json"],
            env=env_vars,
            cwd=str(work),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["up_to_date"])

        proc = subprocess.run(
            [sys.executable, str(cli), "--json"],
            env=env_vars,
            cwd=str(work),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["status"], "shared_root_needed")
        self.assertIn("bootstrap.py --shared-root", payload["ask"])

    def test_status_rejects_unsafe_manifest(self) -> None:
        install_mod.install(shared_root=self.shared, source=self.source)
        manifest_path = self.shared / "openbot-skillkit" / "install.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["files"] = {"../escape.py": "0" * 64}
        files.atomic_write_json(manifest_path, manifest)
        current = install_mod.status(shared_root=self.shared, source=self.source)
        self.assertFalse(current["ok"])
        self.assertEqual(current["status"], "invalid")
        self.assertTrue(any("escapes" in item for item in current["problems"]))

    def test_install_refuses_missing_source(self) -> None:
        with self.assertRaises(install_mod.InstallError):
            install_mod.install(
                shared_root=self.shared, source=self.tmp / "missing-package"
            )


class ConsoleTests(unittest.TestCase):
    def test_print_json_is_ascii_safe_and_roundtrips(self) -> None:
        stream = io.StringIO()
        console.print_json({"metin": "İstanbul ığüşöç"}, stream=stream)
        output = stream.getvalue()
        self.assertTrue(all(ord(char) < 128 for char in output))
        self.assertEqual(json.loads(output), {"metin": "İstanbul ığüşöç"})

    def test_configure_stdio_does_not_fail(self) -> None:
        console.configure_stdio()

    def test_parser_bad_usage_exits_one(self) -> None:
        parser = console.Parser(prog="test.py")
        parser.add_argument("--known", action="store_true")
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as caught:
                parser.parse_args(["--unknown"])
        self.assertEqual(caught.exception.code, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
