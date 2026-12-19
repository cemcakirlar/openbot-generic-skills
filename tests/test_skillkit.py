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
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import cast
from unittest import mock
from urllib.parse import parse_qs, urlsplit

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
LIB_DIR = REPO_ROOT / "lib"
for _path in (LIB_DIR, REPO_ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import bootstrap as repo_bootstrap  # noqa: E402
from openbot_skillkit import (  # noqa: E402
    audit,
    config,
    console,
    directives,
    env,
    files,
    gates,
    git_ops,
    install as install_mod,
    net,
    paths,
    scratch,
    security,
    setup as setup_mod,
    sqlite_ro,
    uninstall as uninstall_mod,
)
from openbot_skillkit.integrations import openbot as openbot_api  # noqa: E402
from openbot_skillkit.integrations.dokploy import Api, api_from_config, valid_endpoint  # noqa: E402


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

    def test_detect_server_name_priority(self) -> None:
        openbot_cfg = self.tmp / "OpenBotUserData"
        openbot_cfg.mkdir()
        (openbot_cfg / "openbot-team-server-v2.json").write_text(
            json.dumps(
                {
                    "version": 2,
                    "activeAccountId": "acct-owner",
                    "hosts": [
                        {
                            "version": 1,
                            "serverId": "srv-other",
                            "serverName": "Other Box",
                            "members": [{"id": "m-1", "role": "owner", "accountId": "acct-other"}],
                        },
                        {
                            "version": 1,
                            "serverId": "srv-home",
                            "serverName": "Home Server",
                            "members": [{"id": "m-2", "role": "owner", "accountId": "acct-owner"}],
                        },
                    ],
                }
            ),
            encoding="utf-8",
        )
        with mock.patch("socket.gethostname", return_value="openbot-home-server.local"):
            slug, src = paths.detect_server_name(openbot_cfg)
        self.assertEqual((slug, src), ("home-server", "openbot-team-server"))

        # Generic placeholder "OpenBot" falls back to hostname
        (openbot_cfg / "openbot-team-server-v2.json").write_text(
            json.dumps(
                {
                    "version": 2,
                    "activeAccountId": None,
                    "hosts": [{"version": 1, "serverId": "srv-1", "serverName": "OpenBot", "members": []}],
                }
            ),
            encoding="utf-8",
        )
        with mock.patch("socket.gethostname", return_value="generic-box"):
            self.assertEqual(
                paths.detect_server_name(openbot_cfg),
                ("generic-box", "hostname"),
            )

    def test_openbot_user_data_dirs_handles_missing_home(self) -> None:
        with mock.patch.object(pathlib.Path, "home", side_effect=RuntimeError("no home")):
            self.assertEqual(paths.openbot_user_data_dirs(environ={}, platform_name="win32"), [])
            appdata = str(self.tmp / "AppData")
            found = paths.openbot_user_data_dirs(
                environ={"APPDATA": appdata}, platform_name="win32"
            )
            self.assertEqual(found, [pathlib.Path(appdata) / "OpenBot"])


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

    def test_platform_vault_candidates_and_lookup(self) -> None:
        home = self.tmp / "home"
        mac_vault = home / "Library" / "Application Support" / "OpenBot" / "agent-api-keys" / ".vault" / "agent-1"
        mac_vault.mkdir(parents=True)
        (mac_vault / "MAC_KEY").write_text("mac-secret\n", encoding="utf-8")
        self.assertEqual(
            env._vault_lookup("MAC_KEY", environ={}, home=home, platform="darwin"),
            ("vault", mac_vault / "MAC_KEY"),
        )

        appdata = self.tmp / "appdata"
        win_vault = appdata / "OpenBot" / "agent-api-keys" / ".vault" / "agent-1"
        win_vault.mkdir(parents=True)
        (win_vault / "WIN_KEY").write_text("win-secret\n", encoding="utf-8")
        self.assertEqual(
            env._vault_lookup("WIN_KEY", environ={"APPDATA": str(appdata)}, home=home, platform="win32"),
            ("vault", win_vault / "WIN_KEY"),
        )

        xdg = self.tmp / "xdg"
        xdg_vault = xdg / "OpenBot" / "agent-api-keys" / ".vault"
        xdg_vault.mkdir(parents=True)
        (xdg_vault / "XDG_KEY").write_text("xdg-secret\n", encoding="utf-8")
        self.assertEqual(
            env._vault_lookup("XDG_KEY", environ={"XDG_CONFIG_HOME": str(xdg)}, home=home, platform="linux"),
            ("vault", xdg_vault / "XDG_KEY"),
        )

        override = self.tmp / "override"
        override.mkdir()
        (override / "OVR_KEY").write_text("ovr-secret\n", encoding="utf-8")
        self.assertEqual(
            env.resolve_api_key("OVR_KEY", environ={"OPENBOT_VAULT_DIR": str(override)}),
            ("ovr-secret", "vault"),
        )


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
        server = cast(_NetServer, self.server)
        server.seen.append(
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


class _NetServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address):
        super().__init__(address, _NetHandler)
        self.seen: list[dict] = []


class NetTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="skillkit-net-")
        self.tmp = pathlib.Path(self._tmp.name)
        self.server = _NetServer(("127.0.0.1", 0))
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
        request = self.server.seen[-1]
        self.assertEqual(request["method"], "GET")
        self.assertEqual(request["headers"].get("x-api-key"), "test-key")

        posted = net.post_json(self.base + "/post", {"name": "İkinci Proje"}, headers={"x-api-key": "test-key"})
        self.assertEqual(posted["echo"], {"name": "İkinci Proje"})
        self.assertIn("application/json", posted["content_type"])
        request = self.server.seen[-1]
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

    def test_loopback_bypasses_http_proxy(self) -> None:
        with mock.patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:9", "http_proxy": "http://127.0.0.1:9"}):
            result = net.get_json(self.base + "/get", headers={"x-api-key": "loopback-secret"})
        self.assertEqual(result["text"], "İstanbul")

    def test_http_error_closes_response_stream(self) -> None:
        stream = io.BytesIO(b'{"error":"bad"}')
        error = urllib.error.HTTPError(
            "http://127.0.0.1/bad", 400, "Bad Request", {}, stream
        )

        class FakeOpener:
            def open(self, request, timeout=0):
                raise error

        with mock.patch.object(net, "_OPENER", FakeOpener()):
            with self.assertRaises(net.HttpError) as caught:
                net.request_json("GET", "http://127.0.0.1/bad")
        self.assertEqual(caught.exception.status, 400)
        self.assertTrue(stream.closed)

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
        self.assertEqual(self.server.seen[-1]["headers"].get("x-api-key"), "super-secret-key")
        self.assertIn("openbot-dokploy-panel-access", self.server.seen[-1]["headers"].get("user-agent", ""))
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

    def test_dokploy_resolution_helpers(self) -> None:
        from openbot_skillkit.integrations import dokploy as dokploy_mod

        class FakeApi:
            def get(self, endpoint: str, **_kwargs: Any) -> Any:
                if endpoint == "project.all":
                    return [
                        {
                            "projectId": "p1",
                            "name": "Open Bot",
                            "environments": [
                                {"environmentId": "e1", "name": "staging", "isDefault": False, "compose": []},
                                {
                                    "environmentId": "e2",
                                    "name": "production",
                                    "isDefault": True,
                                    "compose": [
                                        {"composeId": "c1", "name": "host-one"},
                                        {"composeId": "c2", "name": "Kızlar"},
                                        {"composeId": "c3", "name": "İstanbul Şğçöü"},
                                    ],
                                },
                            ],
                        }
                    ]
                if endpoint == "github.githubProviders":
                    return [{"githubId": "gh-1", "gitProvider": {"name": "demo"}}]
                return []

        fake: Any = FakeApi()
        project = dokploy_mod.resolve_project(fake, "open bot")
        self.assertEqual(project["projectId"], "p1")
        self.assertEqual(dokploy_mod.resolve_environment(project)["environmentId"], "e2")
        self.assertEqual(dokploy_mod.resolve_environment(project, "staging")["environmentId"], "e1")
        self.assertEqual(dokploy_mod.resolve_provider(fake)["githubId"], "gh-1")
        self.assertEqual(dokploy_mod.find_compose(project, "HOST-ONE")["composeId"], "c1")
        self.assertEqual(dokploy_mod.find_compose(project, "kizlar")["composeId"], "c2")
        self.assertEqual(dokploy_mod.find_compose(project, "istanbul-sgcou")["composeId"], "c3")
        self.assertEqual(
            dokploy_mod.compose_names(project),
            ["host-one", "kizlar", "istanbul-sgcou"],
        )
        with self.assertRaises(dokploy_mod.DokployResolutionError):
            dokploy_mod.resolve_project(fake, "missing")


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
        self.assertTrue(payload["dry_run"])
        self.assertFalse(payload["removed"])
        self.assertIn("config.json", payload["files"])
        self.assertIn("state/gate.json", payload["files"])
        self.assertTrue(folder.is_dir())

        code, output = capture_stdout(
            uninstall_mod.uninstall, "test-skill", shared_root=self.shared, yes=True, as_json=True
        )
        self.assertEqual(code, 0)
        payload = json.loads(output)
        self.assertFalse(payload["dry_run"])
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

    def test_owner_refresh_phrase_is_documented(self) -> None:
        for relative in ("AGENTS.md", "SKILL.md", "skills/dokploy-panel-access/SKILL.md"):
            text = (REPO_ROOT / relative).read_text(encoding="utf-8")
            self.assertIn("dokploy skill son sürümü al", text, relative)
            self.assertIn("refresh-guide", text, relative)
            self.assertIn("openbot.revise_skill", text, relative)

    def test_skill_lists_are_reported_as_tables(self) -> None:
        for relative in ("AGENTS.md", "SKILL.md", "README.md"):
            text = (REPO_ROOT / relative).read_text(encoding="utf-8")
            self.assertIn("Markdown table", text, relative)
            self.assertIn("comma-separated", text, relative)
        workflow = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("python bootstrap.py selftest", workflow)
        self.assertNotIn("skill.py selftest", workflow)
        catalog = repo_bootstrap.build_catalog(REPO_ROOT)
        self.assertEqual(
            [item["slug"] for item in catalog],
            [
                "dokploy-panel-access",
                "dokploy-openbot-setup",
                "hindsight-setup",
                "hindsight-memory",
                "hindsight-value-check",
                "fleet-sync",
                "comfyui-server-access",
                "openbot-linked-servers",
            ],
        )

    def test_repo_entry_point_contract(self) -> None:
        env_vars = self._isolated_env(self.tmp / "home")
        (self.tmp / "home").mkdir()
        work = self.tmp / "work"
        work.mkdir()
        cli = str(REPO_ROOT / "bootstrap.py")
        shared = str(self.shared)

        def run(*args: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [sys.executable, cli, *args],
                env=env_vars,
                cwd=str(work),
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=90,
            )

        proc = run("status", "--shared-root", shared, "--json")
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["status"], "not_installed")
        self.assertFalse(payload["ready"])
        self.assertEqual(payload["skills_installed_by_bootstrap"], [])
        self.assertEqual(payload["recommended_install_order"], ["dokploy-panel-access", "dokploy-openbot-setup", "hindsight-setup", "hindsight-memory", "hindsight-value-check", "fleet-sync", "comfyui-server-access", "openbot-linked-servers"])
        self.assertEqual(payload["skills"][0]["slug"], "dokploy-panel-access")
        self.assertIn("get", payload["skills"][0]["commands"])
        self.assertIn("setup", payload["skills"][0]["commands"])
        self.assertEqual(payload["install_guidance"]["method"], "openbot-local-skill-tools")
        self.assertFalse(payload["install_guidance"]["automatic"])
        self.assertTrue(payload["install_guidance"]["never"])
        self.assertTrue(
            any("openbot.create_skill" in step for step in payload["skills"][0]["install_steps"])
        )
        self.assertTrue(
            any("never copy" in item or ".agents/skills" in item for item in payload["install_guidance"]["never"])
        )

        proc = run("setup", "--shared-root", shared, "--dry-run", "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        dry_payload = json.loads(proc.stdout)
        self.assertTrue(dry_payload["dry_run"])
        self.assertEqual(dry_payload["status"], "would_install")
        self.assertTrue(dry_payload["would_write"])
        self.assertFalse((self.shared / "openbot-skillkit" / "install.json").exists())
        self.assertFalse((self.shared / "openbot-config" / "skills" / "openbot-generic-skills" / "config.json").exists())

        # Unsafe repo_url/repo_path values (git flag injection or ext:: helper) are rejected
        for bad_arg in (
            "--repo-url=--upload-pack=evil",
            "--repo-url=ext::sh",
            "--repo-path=-badpath",
        ):
            bad_proc = run("setup", "--shared-root", shared, bad_arg, "--json")
            self.assertEqual(bad_proc.returncode, 1, bad_proc.stdout + bad_proc.stderr)
            self.assertEqual(json.loads(bad_proc.stdout)["status"], "invalid_value")

        proc = run("--shared-root", shared, "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["status"], "ready")
        self.assertTrue(payload["ready"])
        self.assertEqual(payload["skillkit"]["status"], "installed")
        self.assertTrue(payload["skillkit"]["up_to_date"])
        self.assertEqual(payload["skillkit"]["skillkit_api"], 1)
        self.assertEqual(payload["skills_installed_by_bootstrap"], [])
        self.assertEqual(payload["recommended_install_order"], ["dokploy-panel-access", "dokploy-openbot-setup", "hindsight-setup", "hindsight-memory", "hindsight-value-check", "fleet-sync", "comfyui-server-access", "openbot-linked-servers"])
        config_file = self.shared / "openbot-config" / "skills" / "openbot-generic-skills" / "config.json"
        manifest_file = self.shared / "openbot-config" / "skills" / "openbot-generic-skills" / "manifest.json"
        self.assertTrue(config_file.is_file())
        self.assertTrue(manifest_file.is_file())
        config_data = json.loads(config_file.read_text(encoding="utf-8"))
        self.assertEqual(config_data["repo_path"], "developer/openbot-generic-skills")
        self.assertEqual(payload["repo_config"]["repo_path"], "developer/openbot-generic-skills")
        self.assertEqual(payload["repo_config"].get("repo_url"), config_data.get("repo_url"))
        self.assertEqual(
            sorted(path.name for path in (self.shared / "openbot-config" / "skills").iterdir()),
            ["openbot-generic-skills"],
        )
        self.assertFalse((work / ".agents").exists())
        self.assertFalse((work / ".claude").exists())

        config_before = config_file.read_text(encoding="utf-8")
        manifest_before = manifest_file.read_text(encoding="utf-8")
        proc = run("--shared-root", shared, "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["status"], "ready")
        self.assertEqual(payload["skillkit"]["status"], "up_to_date")
        self.assertEqual(config_file.read_text(encoding="utf-8"), config_before)
        self.assertEqual(manifest_file.read_text(encoding="utf-8"), manifest_before)

        proc = run("status", "--shared-root", shared, "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["status"], "ready")
        self.assertTrue(payload["skillkit"]["up_to_date"])

        proc = run("describe")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        described = json.loads(proc.stdout)
        self.assertEqual(described["name"], "openbot-generic-skills")
        self.assertFalse(described["automatic_skill_install"])
        self.assertEqual(
            set(described["commands"]),
            {
                "describe",
                "setup",
                "status",
                "gate",
                "doctor",
                "audit",
                "catalog",
                "availability",
                "install-guide",
                "refresh-guide",
                "verify",
                "uninstall",
                "selftest",
            },
        )
        self.assertEqual(described["recommended_install_order"], ["dokploy-panel-access", "dokploy-openbot-setup", "hindsight-setup", "hindsight-memory", "hindsight-value-check", "fleet-sync", "comfyui-server-access", "openbot-linked-servers"])
        self.assertEqual(described["config_keys"], ["repo_url", "repo_path"])
        self.assertEqual(described["install_guidance"]["method"], "openbot-local-skill-tools")
        self.assertEqual(described["skillkit"]["source"], "repo")
        self.assertEqual(described["skillkit"]["api"], 1)

        proc = run("doctor", "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        doctor_payload = json.loads(proc.stdout)
        self.assertTrue(doctor_payload["ok"])
        self.assertEqual(doctor_payload["status"], "clean")
        self.assertGreater(doctor_payload["files_checked"], 0)
        self.assertGreater(doctor_payload["fixtures_checked"], 0)
        self.assertEqual(doctor_payload["findings"], [])
        self.assertEqual(doctor_payload["fixture_failures"], [])
        self.assertIn("clean:", doctor_payload["summary"])

        proc = run("doctor")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("clean:", proc.stdout)

        proc = run("catalog", "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        catalog = json.loads(proc.stdout)
        self.assertEqual(catalog["recommended_install_order"], ["dokploy-panel-access", "dokploy-openbot-setup", "hindsight-setup", "hindsight-memory", "hindsight-value-check", "fleet-sync", "comfyui-server-access", "openbot-linked-servers"])
        self.assertIn("get", catalog["skills"][0]["commands"])
        self.assertEqual(catalog["skills_installed_by_bootstrap"], [])
        self.assertEqual(catalog["install_guidance"]["method"], "openbot-local-skill-tools")
        self.assertIn("workspace_relative_path", catalog["skills"][0])
        self.assertIn("absolute_path", catalog["skills"][0])
        self.assertEqual([item["slug"] for item in catalog["skills"]], [
            "dokploy-panel-access",
            "dokploy-openbot-setup",
            "hindsight-setup",
            "hindsight-memory",
            "hindsight-value-check",
            "fleet-sync",
            "comfyui-server-access",
            "openbot-linked-servers",
        ])
        self.assertEqual(
            {item["slug"]: item["order"] for item in catalog["skills"]},
            {
                "dokploy-panel-access": 10,
                "dokploy-openbot-setup": 15,
                "hindsight-setup": 20,
                "hindsight-memory": 30,
                "hindsight-value-check": 40,
                "fleet-sync": 50,
                "comfyui-server-access": 60,
                "openbot-linked-servers": 70,
            },
        )

        availability_workspace = self.tmp / "AgentWorkspace"
        lock_dir = availability_workspace / ".openbot"
        lock_dir.mkdir(parents=True)
        (lock_dir / "skills-lock.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "skills": {
                        "local-skill-old": {
                            "skillId": "local-skill-old",
                            "slug": "dokploy-panel-access",
                            "name": "dokploy-panel-access",
                            "version": 2,
                            "files": {"SKILL.md": "0" * 64},
                        },
                        "other-skill": {
                            "skillId": "other-skill",
                            "slug": "some-other-skill",
                            "name": "some-other-skill",
                            "version": 1,
                            "files": {"SKILL.md": "0" * 64},
                        },
                    },
                }
            ),
            encoding="utf-8",
        )
        proc = run("availability", "--workspace", str(availability_workspace), "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        availability = json.loads(proc.stdout)
        self.assertTrue(availability["ok"])
        self.assertEqual(availability["not_installed_slugs"], [
            "dokploy-openbot-setup",
            "hindsight-setup",
            "hindsight-memory",
            "hindsight-value-check",
            "fleet-sync",
            "comfyui-server-access",
            "openbot-linked-servers",
        ])
        self.assertEqual(availability["installed_different_slugs"], ["dokploy-panel-access"])
        self.assertEqual(availability["installed_matching_slugs"], [])
        self.assertEqual(availability["other_installed_slugs"], ["some-other-skill"])
        self.assertEqual(availability["recommended_install_order"], [
            "dokploy-panel-access",
            "dokploy-openbot-setup",
            "hindsight-setup",
            "hindsight-memory",
            "hindsight-value-check",
            "fleet-sync",
            "comfyui-server-access",
            "openbot-linked-servers",
        ])

        proc = run("availability", "--workspace", str(availability_workspace))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("| # | Skill | Version | Install state | Description |", proc.stdout)
        self.assertIn("| 1 | dokploy-panel-access | 2.0.1 | installed, behind/differs from repo (refresh to update)", proc.stdout)
        self.assertIn("| 2 | dokploy-openbot-setup | 1.3.0 | not installed |", proc.stdout)
        self.assertIn("| 3 | hindsight-setup | 1.0.1 | not installed |", proc.stdout)
        self.assertIn("| 4 | hindsight-memory | 1.1.2 | not installed |", proc.stdout)
        self.assertIn("| 5 | hindsight-value-check | 1.0.1 | not installed |", proc.stdout)
        self.assertIn("| 6 | fleet-sync | 2.4.0 | not installed |", proc.stdout)
        self.assertIn("| 7 | comfyui-server-access | 1.1.0 | not installed |", proc.stdout)
        self.assertIn("| 8 | openbot-linked-servers | 1.0.0 | not installed |", proc.stdout)
        self.assertIn("other installed skills outside this repo:", proc.stdout)
        self.assertIn("| some-other-skill | 1 |", proc.stdout)
        self.assertNotIn("dokploy-panel-access, hindsight", proc.stdout)

        proc = run("availability", "--workspace", str(self.tmp / "missing-workspace"), "--json")
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["status"], "lock_missing")

        bad_workspace = self.tmp / "BadWorkspace"
        (bad_workspace / ".openbot").mkdir(parents=True)
        (bad_workspace / ".openbot" / "skills-lock.json").write_text("{bad", encoding="utf-8")
        proc = run("availability", "--workspace", str(bad_workspace), "--json")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["status"], "invalid_lock")

        proc = run("install-guide", "dokploy-panel-access", "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        guide = json.loads(proc.stdout)
        self.assertEqual(guide["method"], "openbot-local-skill-tools")
        self.assertFalse(guide["automatic"])
        self.assertEqual(guide["slug"], "dokploy-panel-access")
        self.assertEqual(guide["skills"][0]["slug"], "dokploy-panel-access")
        self.assertIn("source_path", guide)
        self.assertTrue(any("openbot.list_local_skills" in step for step in guide["skills"][0]["steps"]))
        self.assertTrue(any("openbot.create_skill" in step for step in guide["skills"][0]["steps"]))
        self.assertTrue(any("openbot.revise_skill" in step for step in guide["skills"][0]["steps"]))
        self.assertTrue(any("openbot.install_local_skill" in step for step in guide["skills"][0]["steps"]))
        self.assertTrue(any(".agents/skills" in item for item in guide["never"]))
        self.assertIn("never copy", guide["next"])

        proc = run("status", "--shared-root", shared)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("skill install method: OpenBot local skill tools only", proc.stdout)
        self.assertIn("| # | Skill | Version | Description |", proc.stdout)
        self.assertIn("| 1 | dokploy-panel-access | 2.0.1 |", proc.stdout)
        self.assertIn("| 2 | dokploy-openbot-setup | 1.3.0 |", proc.stdout)
        self.assertIn("| 3 | hindsight-setup | 1.0.1 |", proc.stdout)
        self.assertIn("| 4 | hindsight-memory | 1.1.2 |", proc.stdout)
        self.assertIn("| 5 | hindsight-value-check | 1.0.1 |", proc.stdout)
        self.assertIn("| 6 | fleet-sync | 2.4.0 |", proc.stdout)
        self.assertIn("| 7 | comfyui-server-access | 1.1.0 |", proc.stdout)
        self.assertIn("| 8 | openbot-linked-servers | 1.0.0 |", proc.stdout)
        self.assertIn("install-guide <slug>", proc.stdout)
        self.assertIn("refresh-guide <slug>", proc.stdout)
        self.assertIn("repo url:", proc.stdout)
        self.assertIn("repo path: developer/openbot-generic-skills", proc.stdout)
        self.assertIn("never copy", proc.stdout)

        proc = run("install-guide", "missing-skill", "--json")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["status"], "error")

        fake_repo_url = "https://git.example.test/team/openbot-generic-skills.git"
        proc = run(
            "setup",
            "--shared-root",
            shared,
            "--repo-url",
            fake_repo_url,
            "--repo-path",
            "developer/openbot-generic-skills",
            "--json",
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        setup_payload = json.loads(proc.stdout)
        self.assertEqual(setup_payload["repo_config"]["repo_url"], fake_repo_url)
        self.assertEqual(setup_payload["repo_config"]["repo_path"], "developer/openbot-generic-skills")
        saved = json.loads(config_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["repo_url"], fake_repo_url)
        self.assertEqual(saved["repo_path"], "developer/openbot-generic-skills")

        proc = run("doctor", "--shared-root", shared, "--json")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        leak_payload = json.loads(proc.stdout)
        self.assertFalse(leak_payload["ok"])
        self.assertEqual(leak_payload["status"], "failed")
        self.assertTrue(leak_payload["host_config_checked"])
        self.assertIn(
            "host_config_leak",
            {item["rule"] for item in leak_payload["findings"]},
        )

        proc = run(
            "setup",
            "--shared-root",
            shared,
            "--repo-url",
            "https://user:secret@example.test/repo.git",
            "--json",
        )
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        invalid = json.loads(proc.stdout)
        self.assertEqual(invalid["status"], "invalid_value")
        self.assertIn("credentials", invalid["error"])
        self.assertEqual(
            json.loads(config_file.read_text(encoding="utf-8"))["repo_url"], fake_repo_url
        )

        proc = run("refresh-guide", "dokploy-panel-access", "--shared-root", shared, "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        refresh = json.loads(proc.stdout)
        self.assertEqual(refresh["method"], "openbot-local-skill-tools")
        self.assertFalse(refresh["automatic"])
        self.assertEqual(refresh["slug"], "dokploy-panel-access")
        self.assertEqual(refresh["skill_version"], refresh["skills"][0]["version"])
        self.assertEqual(refresh["source_path"], refresh["skills"][0]["workspace_relative_path"])
        self.assertEqual(refresh["repo"]["url"], fake_repo_url)
        self.assertEqual(refresh["repo"]["path"], "developer/openbot-generic-skills")
        self.assertTrue(refresh["repo"]["configured"])
        self.assertEqual(refresh["guidance"]["repo_url"], fake_repo_url)
        self.assertTrue(
            any(f"git clone -- {fake_repo_url} developer/openbot-generic-skills" in step for step in refresh["repo"]["steps"])
        )
        self.assertTrue(any("git pull --ff-only" in step for step in refresh["repo"]["steps"]))
        self.assertTrue(any("python3 bootstrap.py" in step for step in refresh["repo"]["steps"]))
        self.assertTrue(any("openbot.list_local_skills" in step for step in refresh["skills"][0]["steps"]))
        self.assertTrue(any("openbot.create_skill" in step for step in refresh["skills"][0]["steps"]))
        self.assertTrue(any("openbot.revise_skill" in step for step in refresh["skills"][0]["steps"]))
        self.assertTrue(any("openbot.install_local_skill" in step for step in refresh["skills"][0]["steps"]))
        self.assertTrue(
            any("without discarding local changes" in step for step in refresh["repo"]["steps"])
        )
        self.assertTrue(any(".agents/skills" in item for item in refresh["never"]))
        self.assertIn("never copy", refresh["next"])

        proc = run("refresh-guide", "dokploy-panel-access", "--shared-root", shared)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn(fake_repo_url, proc.stdout)
        self.assertIn("git pull --ff-only", proc.stdout)
        self.assertIn("openbot.revise_skill", proc.stdout)
        self.assertIn("never copy", proc.stdout)

        proc = run("refresh-guide", "missing-skill", "--shared-root", shared, "--json")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["status"], "error")

        proc = run("verify", "--shared-root", shared, "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["status"], "verified")

        proc = run("gate", "--shared-root", shared)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(
            json.loads(proc.stdout.strip().splitlines()[-1]),
            {"wakeAgent": True, "reason": "first_run"},
        )
        proc = run("gate", "--shared-root", shared)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(
            json.loads(proc.stdout.strip().splitlines()[-1]),
            {"wakeAgent": False, "reason": "unchanged"},
        )
        gate_file = self.shared / "openbot-config" / "skills" / "openbot-generic-skills" / "state" / "gate.json"
        gate_before = gate_file.read_text(encoding="utf-8")
        proc = run("gate", "--shared-root", shared, "--dry-run", "--force")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(
            json.loads(proc.stdout.strip().splitlines()[-1]),
            {"wakeAgent": True, "reason": "forced"},
        )
        self.assertEqual(gate_file.read_text(encoding="utf-8"), gate_before)

        installed_file = self.shared / "openbot-skillkit" / "lib" / "openbot_skillkit" / "files.py"
        installed_file.write_bytes(installed_file.read_bytes() + b"\n# tampered\n")
        proc = run("verify", "--shared-root", shared, "--json")
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["status"], "not_verified")
        proc = run("gate", "--shared-root", shared)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        decision = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(decision["wakeAgent"])
        self.assertEqual(decision["reason"], "skillkit_invalid")
        proc = run("setup", "--shared-root", shared, "--dry-run", "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        dry_setup = json.loads(proc.stdout)
        self.assertTrue(dry_setup["dry_run"])
        self.assertEqual(dry_setup["status"], "would_update")
        self.assertIn("# tampered", installed_file.read_text(encoding="utf-8"))
        proc = run("setup", "--shared-root", shared, "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["skillkit"]["status"], "updated")
        proc = run("verify", "--shared-root", shared, "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

        proc = run("uninstall", "--shared-root", shared)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue(config_file.is_file())
        self.assertIn("dry run", proc.stdout)
        proc = run("uninstall", "--shared-root", shared, "--yes")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertFalse(config_file.exists())
        self.assertTrue((self.shared / "openbot-skillkit" / "install.json").is_file())
        self.assertTrue(installed_file.is_file())
        proc = run("status", "--shared-root", shared, "--json")
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["status"], "setup_required")

        proc = run("--json")
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["status"], "shared_root_needed")
        self.assertIn("bootstrap.py --shared-root", payload["ask"])

        proc = run("gate")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(
            json.loads(proc.stdout.strip().splitlines()[-1]),
            {"wakeAgent": True, "reason": "shared_root_needed"},
        )

    def test_bootstrap_repo_lib_missing_or_unusable_offers_options(self) -> None:
        env_vars = self._isolated_env(self.tmp / "home")
        (self.tmp / "home").mkdir()
        mini = self.tmp / "mini-repo"
        mini.mkdir()
        shutil.copy2(REPO_ROOT / "bootstrap.py", mini / "bootstrap.py")
        work = self.tmp / "work-repo-lib"
        work.mkdir()

        def run(*args: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [sys.executable, str(mini / "bootstrap.py"), *args],
                env=env_vars,
                cwd=str(work),
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=60,
            )

        proc = run("--json")
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["status"], "repo_lib_missing")
        self.assertFalse(payload["recovery"]["automatic"])
        options = payload["recovery"]["options"]
        self.assertGreaterEqual(len(options), 3)
        self.assertTrue(any("git checkout -- lib" in item for item in options))
        self.assertTrue(
            any(
                "clone the repository again" in item
                and "developer/openbot-generic-skills" in item
                for item in options
            )
        )
        self.assertTrue(any("bootstrap.py --shared-root" in item for item in options))
        self.assertIn("no automatic repair was attempted", payload["ask"])
        self.assertFalse((mini / "Shared").exists())

        proc = run()
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertIn("ASK:", proc.stdout)
        self.assertIn("clone the repository again", proc.stdout)
        self.assertIn("no automatic repair was attempted", proc.stdout)

        package_dir = mini / "lib" / "openbot_skillkit"
        package_dir.mkdir(parents=True)
        (package_dir / "__init__.py").write_text("this is not valid python !!!\n", encoding="utf-8")
        proc = run("--json")
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["status"], "repo_lib_unusable")
        self.assertFalse(payload["recovery"]["automatic"])
        self.assertIn("could not be imported", payload["ask"])
        self.assertTrue(any("git checkout -- lib" in item for item in payload["recovery"]["options"]))

    def test_workspace_root_ignores_home_dot_dirs(self) -> None:
        home = self.tmp / "home-with-claude"
        (home / ".claude").mkdir(parents=True)
        (home / ".agents").mkdir()
        repo = home / "Developer" / "personal" / "openbot" / "openbot-generic-skills"
        repo.mkdir(parents=True)
        env = {"HOME": str(home), "USERPROFILE": str(home)}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertIsNone(repo_bootstrap._workspace_root(repo))
            self.assertEqual(
                repo_bootstrap._repo_checkout_path(repo),
                repo_bootstrap.REPO_WORKSPACE_PATH,
            )
        workspace = home / "AgentWorkspace"
        (workspace / ".agents").mkdir(parents=True)
        developer = workspace / "developer" / "openbot-generic-skills"
        developer.mkdir(parents=True)
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(repo_bootstrap._workspace_root(developer), workspace.resolve())
            self.assertEqual(
                repo_bootstrap._workspace_relative_path(developer, developer),
                "developer/openbot-generic-skills",
            )
        dot_openbot = home / "OpenBotWorkspace"
        (dot_openbot / ".openbot").mkdir(parents=True)
        checkout = dot_openbot / "checkouts" / "openbot-generic-skills"
        checkout.mkdir(parents=True)
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(repo_bootstrap._workspace_root(checkout), dot_openbot.resolve())

    def test_workspace_root_ignores_account_home_when_home_env_is_isolated(self) -> None:
        account_home = self.tmp / "real-home"
        (account_home / ".claude").mkdir(parents=True)
        (account_home / ".agents").mkdir()
        repo = account_home / "Developer" / "personal" / "openbot" / "openbot-generic-skills"
        repo.mkdir(parents=True)
        isolated_home = self.tmp / "isolated-home"
        isolated_home.mkdir()
        env = {"HOME": str(isolated_home), "USERPROFILE": str(isolated_home)}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertIsNone(repo_bootstrap._workspace_root(repo))
            self.assertEqual(
                repo_bootstrap._repo_checkout_path(repo),
                repo_bootstrap.REPO_WORKSPACE_PATH,
            )

    def test_workspace_root_accepts_agents_layout_weak_markers(self) -> None:
        workspace = self.tmp / "OpenBot" / "Agents" / "agent-2"
        (workspace / ".agents").mkdir(parents=True)
        checkout = workspace / "checkouts" / "openbot-generic-skills"
        checkout.mkdir(parents=True)
        self.assertEqual(repo_bootstrap._workspace_root(checkout), workspace.resolve())

    def test_home_directories_include_account_home(self) -> None:
        isolated = self.tmp / "isolated-home"
        isolated.mkdir()
        env = {"HOME": str(isolated), "USERPROFILE": str(isolated)}
        with mock.patch.dict(os.environ, env, clear=False):
            homes = repo_bootstrap._home_directories()
        self.assertIn(isolated.resolve(), homes)
        if os.name == "posix":
            import pwd

            self.assertIn(
                pathlib.Path(pwd.getpwuid(os.getuid()).pw_dir).resolve(), homes
            )
        elif os.name == "nt":
            drive = os.environ.get("HOMEDRIVE")
            path = os.environ.get("HOMEPATH")
            if drive and path:
                self.assertIn(pathlib.Path(drive + path).resolve(), homes)

    def test_catalog_order_and_fallback_summaries(self) -> None:
        workspace = self.tmp / "AgentWorkspace"
        (workspace / ".agents").mkdir(parents=True)
        mini = workspace / "developer" / "mini-repo"
        skills = mini / "skills"
        (skills / "b-skill").mkdir(parents=True)
        (skills / "a-skill").mkdir(parents=True)
        (skills / "c-skill").mkdir(parents=True)
        (skills / "ignored").mkdir(parents=True)
        (skills / "b-skill" / "SKILL.md").write_text(
            "---\nname: beta\norder: 20\ndescription: \"Second skill. More detail.\"\n---\n# Beta\n",
            encoding="utf-8",
        )
        (skills / "a-skill" / "SKILL.md").write_text(
            "---\nname: alpha\norder: 10\ndescription: First skill. More detail.\n---\n# Alpha\n",
            encoding="utf-8",
        )
        (skills / "c-skill" / "SKILL.md").write_text(
            "---\nname: gamma\norder: 10\ndescription: Also first.\n---\n# Gamma\n",
            encoding="utf-8",
        )
        (skills / "ignored" / "README.md").write_text("no skill file\n", encoding="utf-8")
        catalog = repo_bootstrap.build_catalog(mini)
        self.assertEqual([item["slug"] for item in catalog], ["a-skill", "c-skill", "b-skill"])
        self.assertEqual(catalog[0]["summary"], "First skill.")
        self.assertEqual(catalog[2]["summary"], "Second skill.")
        self.assertEqual(catalog[0]["path"], "skills/a-skill")
        self.assertEqual(catalog[0]["absolute_path"], str((skills / "a-skill").resolve()))
        self.assertEqual(
            catalog[0]["workspace_relative_path"],
            "developer/mini-repo/skills/a-skill",
        )
        self.assertTrue(any("openbot.create_skill" in step for step in catalog[0]["install_steps"]))
        lines = repo_bootstrap._catalog_lines(catalog)
        self.assertEqual(lines[0], "skills in this repo (recommended install order):")
        self.assertEqual(
            lines[1:6],
            [
                "| # | Skill | Version | Description |",
                "| --- | --- | --- | --- |",
                "| 1 | a-skill | - | First skill. |",
                "| 2 | c-skill | - | Also first. |",
                "| 3 | b-skill | - | Second skill. |",
            ],
        )
        self.assertTrue(lines[6].startswith("install/refresh:"))
        self.assertEqual(repo_bootstrap._table_cell("a | b\nc"), "a \\| b c")
        short = repo_bootstrap._table_cell("word " * 40, 20)
        self.assertLessEqual(len(short), 20)
        self.assertTrue(short.endswith("..."))

        fallback_workspace = self.tmp / "AgentNoMarker"
        fallback_repo = fallback_workspace / "developer" / "mini-two"
        (fallback_repo / "skills" / "x-skill").mkdir(parents=True)
        (fallback_repo / "skills" / "x-skill" / "SKILL.md").write_text(
            "---\nname: xskill\ndescription: X skill.\n---\n",
            encoding="utf-8",
        )
        fallback_catalog = repo_bootstrap.build_catalog(fallback_repo)
        self.assertEqual(
            fallback_catalog[0]["workspace_relative_path"],
            "developer/mini-two/skills/x-skill",
        )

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


class DirectivesTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="skillkit-directives-")
        self.tmp = pathlib.Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_frontmatter_and_template_rendering(self) -> None:
        self.assertEqual(directives.parse_fragment("# Plain\n"), (True, {}, "# Plain"))
        enabled, meta, body = directives.parse_fragment(
            '---\nenabled: false\nreason: "paused"\nsource_skill: demo\n---\n\n# Body\n'
        )
        self.assertFalse(enabled)
        self.assertEqual(meta["reason"], "paused")
        self.assertEqual(meta["source_skill"], "demo")
        self.assertEqual(body, "# Body")
        with self.assertRaises(directives.DirectiveError):
            directives.parse_fragment("---\nreason: missing enabled\n---\n\n# Body\n")

        rendered = directives.render_template(
            "Bank: {{agent_slug}}@{{host}} ({{agent_name}} / {{agent_id}})",
            {"agent_slug": "alice", "host": "home-server", "agent_name": "Alice", "agent_id": "agent-1"},
        )
        self.assertEqual(rendered, "Bank: alice@home-server (Alice / agent-1)")
        with self.assertRaises(directives.DirectiveError):
            directives.render_template("Bad: {{unknown_var}}", {"agent_slug": "alice"})

        updated = directives.update_frontmatter_fields(
            '---\nenabled: true\nmanaged_by: fleet-sync\n---\n\n# Kept\n',
            {"enabled": False, "reason": "skill removed"},
        )
        en, m2, b2 = directives.parse_fragment(updated)
        self.assertFalse(en)
        self.assertEqual(m2["reason"], "skill removed")
        self.assertEqual(m2["managed_by"], "fleet-sync")
        self.assertEqual(b2, "# Kept")

    def test_read_active_workspace_skills(self) -> None:
        ws = self.tmp / "agent-ws"
        (ws / ".openbot").mkdir(parents=True)
        enabled_dir = ws / ".agents" / "skills" / "demo-mem" / "directives"
        enabled_dir.mkdir(parents=True)
        (ws / ".agents" / "skills" / "demo-mem" / "SKILL.md").write_text(
            "---\nname: demo-mem\norder: 30\n---\n\n# Demo\n", encoding="utf-8"
        )
        (enabled_dir / "30-demo.md").write_text("# Demo rule\n", encoding="utf-8")
        disabled_dir = ws / ".agents" / "skills" / "off-skill" / "directives"
        disabled_dir.mkdir(parents=True)
        (disabled_dir / "10-off.md").write_text("# Off\n", encoding="utf-8")
        (ws / ".openbot" / "skills-lock.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "skills": {
                        "local-skill-1": {"slug": "demo-mem", "name": "demo-mem", "version": 2},
                        "local-skill-2": {"slug": "off-skill", "name": "off-skill", "version": 1, "enabled": False},
                    },
                }
            ),
            encoding="utf-8",
        )
        found = directives.read_active_workspace_skills(ws)
        self.assertEqual([item["slug"] for item in found], ["demo-mem"])
        self.assertEqual(found[0]["order"], 30)
        self.assertEqual(found[0]["version"], "2")
        self.assertEqual(len(found[0]["templates"]), 1)

    def test_list_fragment_files_uses_alphabetical_order(self) -> None:
        folder = self.tmp / "alpha-order"
        folder.mkdir()
        for name in ("2-after-ten.md", "10-ten.md", "02-early.md"):
            (folder / name).write_text(f"# {name}\n", encoding="utf-8")
        ordered = [p.name for p in directives.list_fragment_files(folder)]
        self.assertEqual(ordered, ["02-early.md", "10-ten.md", "2-after-ten.md"])


class SkillkitBootstrapDriftTests(unittest.TestCase):
    def test_skillkit_bootstrap_copies_are_identical(self) -> None:
        copies = sorted((REPO_ROOT / "skills").glob("*/scripts/skillkit_bootstrap.py"))
        self.assertGreaterEqual(len(copies), 1)
        digests = {
            str(path.relative_to(REPO_ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in copies
        }
        self.assertEqual(len(set(digests.values())), 1, msg=f"drifted bootstrap copies: {digests}")


class SecurityTests(unittest.TestCase):
    def test_secret_detection_and_redaction(self) -> None:
        fake_token = "gh" + "p_" + "A" * 24
        self.assertTrue(security.secret_matches(f"token={fake_token}"))
        self.assertEqual(security.secret_matches("plain harmless line"), [])
        self.assertEqual(
            security.redact_line(f"+api_key={fake_token}"),
            "+[REDACTED: possible credential]",
        )
        pem_begin = "-----BEGIN " + "PKCS8 PRIVATE KEY-----"
        pem_end = "-----END " + "PKCS8 PRIVATE KEY-----"
        self.assertTrue(security.secret_matches(pem_begin))
        self.assertEqual(security.redact_line(pem_begin), "[REDACTED: possible credential]")
        redacted = security.redact_lines(
            [
                " keep this",
                f"+{pem_begin}",
                "+body-line-hidden",
                f"+{pem_end}",
                " after",
            ]
        )
        self.assertEqual(
            redacted,
            [
                " keep this",
                "+[REDACTED: possible credential]",
                "+[REDACTED: possible credential]",
                "+[REDACTED: possible credential]",
                " after",
            ],
        )


class GitOpsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="skillkit-gitops-")
        self.repo = pathlib.Path(self._tmp.name) / "repo"
        self.repo.mkdir()
        self._git("init")
        (self.repo / "a.txt").write_text("one\n", encoding="utf-8")
        (self.repo / "b.txt").write_text("two\n", encoding="utf-8")
        self._git("add", "a.txt", "b.txt")
        self._git(
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.test",
            "commit",
            "-m",
            "init",
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _git(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "-C", str(self.repo), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )

    def test_pull_refuses_dirty_tree(self) -> None:
        (self.repo / "a.txt").write_text("dirty\n", encoding="utf-8")
        with self.assertRaises(git_ops.GitError):
            git_ops.git_pull_ff(self.repo)

    def test_staged_index_check_and_scoped_commit(self) -> None:
        (self.repo / "b.txt").write_text("two-changed\n", encoding="utf-8")
        self._git("add", "b.txt")
        with self.assertRaises(git_ops.GitError):
            git_ops.check_clean_staged_index(self.repo, ["a.txt"])
        self._git("reset", "HEAD", "b.txt")
        (self.repo / "a.txt").write_text("one-changed\n", encoding="utf-8")
        result = git_ops.git_commit_paths(
            self.repo,
            ["a.txt"],
            "update a",
            git_name="Test",
            git_email="test@example.test",
            trailers=["Co-authored-by: Helper <helper@example.test>"],
        )
        self.assertTrue(result)
        changed = self._git("show", "--name-only", "--pretty=format:", "HEAD").stdout.splitlines()
        self.assertEqual(changed, ["a.txt"])
        body = self._git("log", "-1", "--format=%B").stdout
        self.assertIn("Co-authored-by: Helper <helper@example.test>", body)

    def test_git_remote_url_and_credential_redaction(self) -> None:
        self.assertIsNone(git_ops.git_remote_url(self.repo))
        self._git("remote", "add", "origin", "https://user:secret@example.test/org/repo.git")
        self.assertEqual(git_ops.git_remote_url(self.repo), "https://example.test/org/repo.git")
        self.assertIsNone(git_ops.git_remote_url(self.repo, "--bad"))

    def test_check_clean_staged_index_handles_non_ascii_paths(self) -> None:
        target = self.repo / "notlar-çğş.md"
        target.write_text("merhaba\n", encoding="utf-8")
        self._git("add", "notlar-çğş.md")
        git_ops.check_clean_staged_index(self.repo, ["notlar-çğş.md"])
        with self.assertRaises(git_ops.GitError):
            git_ops.check_clean_staged_index(self.repo, ["other.md"])


class SharedHelpersTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="skillkit-shared-")
        self.tmp = pathlib.Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_slugify_and_host_probes(self) -> None:
        self.assertEqual(paths.slugify("Türkçe Başlık 1"), "turkce-baslik-1")
        long_value = "a" * 80
        self.assertEqual(len(paths.slugify(long_value)), 63)
        self.assertEqual(len(paths.slugify(long_value, max_len=None)), 80)
        self.assertIn(paths.default_os_name(), ("linux", "macos", "windows"))
        self.assertTrue(paths.detect_runtime())
        shared = self.tmp / "OpenBot" / "Shared"
        agents = self.tmp / "OpenBot" / "Agents"
        shared.mkdir(parents=True)
        agents.mkdir(parents=True)
        self.assertEqual(pathlib.Path(paths.probe_agents_root(shared)).resolve(), agents.resolve())

    def test_console_shared_args_and_ask(self) -> None:
        import argparse

        parser = argparse.ArgumentParser()
        console.add_shared_args(parser)
        parsed = parser.parse_args(["--shared-root", str(self.tmp), "--json"])
        self.assertEqual(parsed.shared_root, str(self.tmp))
        self.assertTrue(parsed.json)
        code, out = capture_stdout(console.emit_shared_root_ask, True, "setup", paths.PathError("missing"))
        self.assertEqual(code, console.EXIT_NEEDS_INPUT)
        payload = json.loads(out)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["status"], "shared_root_needed")
        self.assertIn("ask", payload)

    def test_dokploy_api_from_config(self) -> None:
        cfg = {"panel_url": "http://127.0.0.1:3000", "api_key_env": "FAKE_DOKPLOY_KEY"}
        with mock.patch.dict(os.environ, {"FAKE_DOKPLOY_KEY": "fake-key-for-test"}, clear=False):
            api, source = api_from_config(cfg, timeout=15)
        self.assertIsInstance(api, Api)
        self.assertEqual(api.timeout, 15)
        self.assertTrue(source)


class OpenBotIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="skillkit-openbot-")
        self.tmp = pathlib.Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_loopback_validation_and_instruction_file(self) -> None:
        self.assertTrue(openbot_api.is_loopback_host("127.0.0.1"))
        self.assertTrue(openbot_api.is_loopback_host("localhost"))
        self.assertFalse(openbot_api.is_loopback_host("example.test"))
        openbot_api.validate_profile_fields(title="Lead", description="Helper")
        with self.assertRaises(openbot_api.OpenBotError):
            openbot_api.validate_profile_fields(title="x" * (openbot_api.MAX_TITLE_CHARS + 1))
        ws = self.tmp / "ws"
        ws.mkdir()
        self.assertEqual(openbot_api.resolve_instruction_file(ws), ws / "AGENTS.md")
        (ws / "CLAUDE.md").write_text("# Claude\n", encoding="utf-8")
        self.assertEqual(openbot_api.resolve_instruction_file(ws), ws / "CLAUDE.md")
        agents_root = self.tmp / "agents"
        agents_root.mkdir()
        outside = self.tmp / "outside-ws"
        outside.mkdir()
        with self.assertRaises(openbot_api.OpenBotError):
            openbot_api.resolve_workspace(agents_root, "agent-1", {"workspacePath": str(outside)})

    def test_readiness_marks_listener_inactive_on_openbot_error(self) -> None:
        cfg = self.tmp / "openbot-cfg-bad"
        auto = cfg / "automation"
        auto.mkdir(parents=True)
        (auto / "url").write_text("https://example.test:4321/\n", encoding="utf-8")
        (auto / "token").write_text("fake-local-token\n", encoding="utf-8")
        status = openbot_api.check_local_scripts_readiness(cfg, environ={})
        self.assertFalse(status["listener_active"])
        self.assertFalse(status["reachable"])

    def test_read_automation_connection(self) -> None:
        cfg = self.tmp / "openbot-cfg"
        auto = cfg / "automation"
        auto.mkdir(parents=True)
        (auto / "url").write_text("http://127.0.0.1:4321/\n", encoding="utf-8")
        (auto / "token").write_text("fake-local-token\n", encoding="utf-8")
        conn = openbot_api.read_automation_connection(cfg, environ={})
        self.assertEqual(conn, ("http://127.0.0.1:4321", "fake-local-token"))
        (auto / "url").write_text("https://example.test:4321/\n", encoding="utf-8")
        with self.assertRaises(openbot_api.OpenBotError):
            openbot_api.read_automation_connection(cfg, environ={})


class AuditTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="skillkit-audit-")
        self.tmp = pathlib.Path(self._tmp.name)
        self.shared = self.tmp / "Shared"
        self.shared.mkdir(parents=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_redact_argv_masks_flags_urls_and_values(self) -> None:
        fake_key = "sk-" + "1234567890abcdefghijklmnop"
        raw = [
            "setup",
            "--token", "my-secret-value",
            "--api-key=super-secret-key",
            "--header", "Authorization: Bearer abcdefghijklmnop",
            "--claim-stdin",
            "--name", "demo-host",
            "--api-key-env", "MY_API_KEY_ENV",
            "--pass", "shortpw",
            "payload=https://user:pass@example.test/api?token=short123",
            fake_key,
            "--json",
        ]
        redacted = audit.redact_argv(raw)
        joined = " ".join(redacted)
        for leak in ("my-secret-value", "super-secret-key", "abcdefghijklmnop", "shortpw", "user:pass", "short123", fake_key):
            self.assertNotIn(leak, joined)
        self.assertIn("--token [REDACTED]", joined)
        self.assertIn("--api-key=[REDACTED]", joined)
        self.assertIn("--claim-stdin --name demo-host", joined)
        self.assertIn("--api-key-env MY_API_KEY_ENV", joined)
        self.assertIn("--pass [REDACTED]", joined)
        self.assertIn("https://example.test/api?token=[REDACTED]", joined)
        self.assertIn("--json", redacted)

    def test_detect_agent_id_from_workspace(self) -> None:
        ws = self.tmp / "Agents" / "agent-sample" / "developer"
        ws.mkdir(parents=True)
        self.assertEqual(audit.detect_agent_id(ws), "agent-sample")
        self.assertEqual(audit.detect_agent_id(self.tmp), "")

    def test_append_rotate_filter_and_disable(self) -> None:
        ok = audit.append_record(
            {
                "ts": "2026-12-19T00:00:00.000Z",
                "skill": "fleet-sync",
                "command": "register",
                "argv": ["register", "--commit"],
                "agent": "agent-sample",
                "dry_run": False,
                "exit_code": 0,
                "status": "ok",
                "duration_ms": 12,
            },
            shared_root=self.shared,
            max_bytes=200,
            backups=2,
        )
        self.assertTrue(ok)
        ok2 = audit.append_record(
            {
                "ts": "2026-12-19T00:01:00.000Z",
                "skill": "fleet-sync",
                "command": "status",
                "argv": ["status"],
                "agent": "agent-sample",
                "dry_run": False,
                "exit_code": 0,
                "status": "ok",
                "duration_ms": 5,
            },
            shared_root=self.shared,
            max_bytes=200,
            backups=2,
        )
        self.assertTrue(ok2)
        ok3 = audit.append_record(
            {
                "ts": "2026-12-19T00:02:00.000Z",
                "skill": "dokploy-openbot-setup",
                "command": "create",
                "argv": ["create", "--name", "demo"],
                "agent": "agent-sample",
                "dry_run": False,
                "exit_code": 1,
                "status": "error",
                "duration_ms": 40,
            },
            shared_root=self.shared,
            max_bytes=200,
            backups=2,
        )
        self.assertTrue(ok3)

        log_path, all_entries = audit.read_records(shared_root=self.shared)
        self.assertEqual(log_path, self.shared / "openbot-config" / "logs" / "audit.jsonl")
        self.assertTrue((log_path.parent / "audit.jsonl.1").is_file())
        self.assertFalse((log_path.parent / "audit.jsonl.3").exists())
        self.assertEqual(len(all_entries), 3)
        self.assertEqual(all_entries[0]["command"], "create")

        # Corrupt non-numeric exit_code must not crash failed_only filtering
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": "2026-12-19T00:03:00.000Z", "skill": "x", "command": "bad", "exit_code": "oops"}) + "\n")

        _, failed = audit.read_records(shared_root=self.shared, failed_only=True)
        self.assertEqual([e["command"] for e in failed], ["bad", "create"])

        _, filtered = audit.read_records(shared_root=self.shared, skill="fleet-sync", command="register")
        self.assertEqual(len(filtered), 1)

        # Disabled via env skips writes cleanly
        with mock.patch.dict(os.environ, {audit.ENV_AUDIT_LOG: "0"}):
            self.assertFalse(audit.append_record({"command": "noop"}, shared_root=self.shared))

        # Invalid --since raises ValueError
        with self.assertRaises(ValueError):
            audit.parse_since("not-a-duration")

    def test_run_audited_skips_meta_and_records_errors(self) -> None:
        import argparse

        def ok_fn(_args: argparse.Namespace) -> int:
            return 0

        def meta_fn(args: argparse.Namespace) -> int:
            audit.set_meta(
                args,
                {
                    "config_scope": "host-shared",
                    "headers_from_keys": {"X-Test": "MY_TEST_KEY"},
                    "url": "https://user:pass@example.test/api?token=short123",
                },
            )
            return 0

        def boom_fn(_args: argparse.Namespace) -> int:
            raise RuntimeError("failed token=my-hidden-token-value")

        ns_meta = argparse.Namespace(command="describe", shared_root=str(self.shared), dry_run=False, func=ok_fn)
        self.assertEqual(audit.run_audited("demo", ns_meta, ["describe"]), 0)
        _, entries = audit.read_records(shared_root=self.shared)
        self.assertEqual(entries, [])

        ns_ok = argparse.Namespace(command="setup", shared_root=str(self.shared), dry_run=False, func=meta_fn)
        self.assertEqual(audit.run_audited("demo", ns_ok, ["setup", "--header", "X-Test=MY_TEST_KEY"]), 0)
        _, ok_entries = audit.read_records(shared_root=self.shared)
        self.assertEqual(len(ok_entries), 1)
        self.assertNotIn("MY_TEST_KEY", " ".join(ok_entries[0]["argv"]))
        self.assertEqual(ok_entries[0]["meta"]["config_scope"], "host-shared")
        self.assertEqual(ok_entries[0]["meta"]["headers_from_keys"], {"X-Test": "MY_TEST_KEY"})
        self.assertNotIn("user:pass", ok_entries[0]["meta"]["url"])
        self.assertNotIn("short123", ok_entries[0]["meta"]["url"])

        ns_err = argparse.Namespace(command="apply", shared_root=str(self.shared), dry_run=True, func=boom_fn)
        with self.assertRaises(RuntimeError):
            audit.run_audited("demo", ns_err, ["apply", "--dry-run", "--token", "secret123"])
        _, entries = audit.read_records(shared_root=self.shared)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["status"], "error")
        self.assertTrue(entries[0]["dry_run"])
        self.assertNotIn("secret123", json.dumps(entries[0]))
        self.assertNotIn("my-hidden-token-value", json.dumps(entries[0]))

    def test_bootstrap_audit_command(self) -> None:
        env_map = {**os.environ, "OPENBOT_SHARED_DIR": str(self.shared)}
        subprocess.run(
            [sys.executable, str(REPO_ROOT / "bootstrap.py"), "status", "--shared-root", str(self.shared), "--json"],
            env=env_map,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "bootstrap.py"), "audit", "--shared-root", str(self.shared), "--json"],
            env=env_map,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["entries"][0]["command"], "status")

    def test_skillkit_bootstrap_checks_required_modules(self) -> None:
        boot_path = REPO_ROOT / "skills" / "fleet-sync" / "scripts" / "skillkit_bootstrap.py"
        fake_lib = self.tmp / "fake-lib"
        pkg = fake_lib / "openbot_skillkit"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text("SKILLKIT_API = 1\n__version__ = '1.0.0'\n", encoding="utf-8")
        # Run in subprocess so sys.modules isn't polluted
        script = "\n".join(
            [
                "import importlib.util, json, os",
                "spec = importlib.util.spec_from_file_location('b', os.environ['BOOT_PATH'])",
                "mod = importlib.util.module_from_spec(spec)",
                "spec.loader.exec_module(mod)",
                "try:",
                "    mod.load_skillkit(os.environ['TARGET_SCRIPT'], [], required_api=1, required_modules=('audit',))",
                "except mod.SkillkitUnavailable as exc:",
                "    print(json.dumps(exc.payload))",
            ]
        )
        env_map = {
            **os.environ,
            "BOOT_PATH": str(boot_path),
            "TARGET_SCRIPT": str(self.tmp / "x.py"),
            "OPENBOT_SKILLKIT_PATH": str(fake_lib),
        }
        proc = subprocess.run([sys.executable, "-c", script], env=env_map, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["status"], "skillkit_incompatible")
        self.assertEqual(payload["reason"], "missing_module")
        self.assertEqual(payload["missing_modules"], ["audit"])


class OpenBotSettingsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="skillkit-settings-")
        self.tmp = pathlib.Path(self._tmp.name)
        self.fleet = self.tmp / "fleet"
        self.fleet.mkdir()
        self.cfg = self.tmp / "openbot-config"
        self.cfg.mkdir()

    def tearDown(self) -> None:
        files.remove_tree(self.tmp)

    def _write_md(self, rel: str, text: str) -> pathlib.Path:
        target = self.fleet / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        return target

    def _write_json(self, path: pathlib.Path, data: object) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    def test_layered_directives_override_empty_and_disabled_semantics(self) -> None:
        self._write_md("directives/10-comm/10-lang.md", "Fleet lang.\n")
        self._write_md("directives/20-keep.md", "Fleet keep.\n")
        self._write_md("directives/30-clear.md", "Fleet clear.\n")
        self._write_md("directives/40-off.md", "---\nenabled: false\n---\nFleet off.\n")
        self._write_md("hosts/alpha/directives/10-comm/10-lang.md", "Host lang.\n")
        self._write_md("hosts/alpha/directives/20-keep.md", "---\nenabled: false\nreason: keep fleet\n---\nHost ignored.\n")
        self._write_md("hosts/alpha/directives/30-clear.md", "---\nenabled: true\n---\n\n")
        self._write_md("hosts/alpha/directives/40-off.md", "Host re-enabled.\n")
        self._write_md("hosts/alpha/directives/50-new.md", "Host new.\n")

        text, entries = directives.compose_layered_directives(
            [("fleet", self.fleet / "directives"), ("host", self.fleet / "hosts/alpha/directives")]
        )
        self.assertEqual(
            text,
            "Host lang.\n\nFleet keep.\n\nHost re-enabled.\n\nHost new.",
        )
        by_key = {(e["layer"], e["relpath"]): e["status"] for e in entries}
        self.assertEqual(by_key[("host", "10-comm/10-lang.md")], "override")
        self.assertEqual(by_key[("host", "20-keep.md")], "disabled_ignored")
        self.assertEqual(by_key[("host", "30-clear.md")], "override_clear")
        self.assertEqual(by_key[("host", "40-off.md")], "active")
        self.assertEqual(by_key[("host", "50-new.md")], "active")

    def test_layered_directives_rejects_casefold_collision(self) -> None:
        self._write_md("directives/80-security.md", "Fleet.\n")
        self._write_md("hosts/alpha/directives/80-Security.md", "Host.\n")
        with self.assertRaises(directives.DirectiveError):
            directives.compose_layered_directives(
                [("fleet", self.fleet / "directives"), ("host", self.fleet / "hosts/alpha/directives")]
            )

    def test_about_user_replace_only_and_frontmatter(self) -> None:
        from openbot_skillkit.integrations import openbot_settings as obs

        self._write_md("settings/about-user.md", "Fleet owner info.\n")
        text, src = obs.resolve_about_user(self.fleet, "alpha")
        self.assertEqual((text, src), ("Fleet owner info.", "fleet"))

        self._write_md("hosts/alpha/about-user.md", "---\nenabled: false\n---\nIgnored host.\n")
        text, src = obs.resolve_about_user(self.fleet, "alpha")
        self.assertEqual((text, src), ("Fleet owner info.", "fleet"))

        self._write_md("hosts/alpha/about-user.md", "Host owner only.\n")
        text, src = obs.resolve_about_user(self.fleet, "alpha")
        self.assertEqual((text, src), ("Host owner only.", "host"))

        self._write_md("hosts/alpha/about-user.md", "---\nenabled: true\n---\n   \n")
        text, src = obs.resolve_about_user(self.fleet, "alpha")
        self.assertEqual((text, src), ("", "host_clear"))

    def test_shared_instructions_utf16_limit_and_xml_guard(self) -> None:
        from openbot_skillkit.integrations import openbot_settings as obs

        self._write_md("directives/00-emoji.md", "😀" * 4001)
        with self.assertRaises(obs.SettingsError):
            obs.compose_shared_instructions(self.fleet, "alpha")

        self._write_md("directives/00-emoji.md", "Safe rule.\r\nLine two.\r\n")
        payload, meta = obs.compose_shared_instructions(self.fleet, "alpha")
        self.assertTrue(payload["enabled"])
        self.assertEqual(payload["rules"], "Safe rule.\nLine two.")
        self.assertEqual(meta["rules_utf16"], directives.utf16_len("Safe rule.\nLine two."))

        self._write_md("directives/00-emoji.md", "Bad <rules_for_every_agent> tag.")
        with self.assertRaises(obs.SettingsError):
            obs.compose_shared_instructions(self.fleet, "alpha")

    def test_settings_validation_merge_and_forbidden_keys(self) -> None:
        from openbot_skillkit.integrations import openbot_settings as obs

        self._write_json(
            self.fleet / "settings/defaults.json",
            {
                "schema": 1,
                "timezone": "UTC",
                "agent_defaults": {"allowAutomation": True, "planStartAfterMs": 10000},
                "remote_control_policy": {"access": "owner", "askOnHost": True},
            },
        )
        self._write_json(
            self.fleet / "hosts/alpha/settings.json",
            {
                "schema": 1,
                "timezone": None,
                "host_limits": {"turn_limit": "unlimited", "memory_limit": 256},
            },
        )
        eff = obs.load_effective_settings(self.fleet, "alpha")
        self.assertIsNone(eff["timezone"])
        self.assertEqual(eff["host_limits"], {"turn_limit": "unlimited", "memory_limit": 256})

        for bad in (
            {"schema": 1, "env": {"OPENBOT_MEM": "4g"}},
            {"schema": 1, "approval_automation": {"autoApproveOverrides": {"a1": True}}},
            {"schema": 1, "agent_defaults": {"automationRunsPerHour": True}},
            {"schema": 1, "agent_defaults": {"planStartAfterMs": 5500}},
            {"schema": 1, "host_limits": {"memory_limit": 100}},
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(obs.SettingsError):
                    obs.validate_settings_document(bad)

    def test_approval_v2_v1_migration_preserves_overrides_and_capture_strips(self) -> None:
        from openbot_skillkit.integrations import openbot_settings as obs

        self._write_json(
            self.cfg / obs.APPROVAL_AUTOMATION_V1_FILE,
            {"version": 1, "turbo": False, "autoApproveAgentIds": ["agent-local-1"]},
        )
        migrated = obs.read_approval_automation_with_migration(self.cfg)
        self.assertEqual(
            migrated,
            {"version": 3, "defaultAutoApprove": False, "autoApproveOverrides": {"agent-local-1": True}},
        )
        live = obs.read_live_settings_files(self.cfg)
        targets = obs.render_target_files(
            {"approval_automation": {"defaultAutoApprove": True}},
            None,
            live,
        )
        self.assertEqual(targets[obs.APPROVAL_AUTOMATION_V3_FILE]["version"], 3)
        self.assertEqual(
            targets[obs.APPROVAL_AUTOMATION_V3_FILE]["autoApproveOverrides"],
            {"agent-local-1": True},
        )
        applied = obs.apply_settings_files(self.cfg, targets)
        self.assertTrue(applied["changed"])
        self.assertTrue(applied["changes"][0]["security_sensitive"])
        captured = obs.extract_capturable_settings(self.cfg)
        self.assertEqual(captured, {"schema": 1, "approval_automation": {"defaultAutoApprove": True}})
        self.assertNotIn("autoApproveOverrides", json.dumps(captured))

    def test_stage_apply_staged_backup_rollback_and_corrupt_bundle(self) -> None:
        from openbot_skillkit.integrations import openbot_settings as obs

        self._write_md("directives/10-rule.md", "Fleet rule.\n")
        shared_payload, shared_meta = obs.compose_shared_instructions(self.fleet, "alpha")
        self._write_json(
            self.cfg / "openbot-busy-message-mode-v1.json",
            {"version": 1, "mode": "queue"},
        )
        targets = obs.render_target_files(
            {"busy_message_mode": "steer"},
            shared_payload,
            obs.read_live_settings_files(self.cfg),
        )
        stage_dir = self.tmp / "staged-root" / "staged-settings"
        obs.stage_settings(stage_dir, targets, shared_meta=shared_meta)

        result = obs.apply_staged_settings(stage_dir, self.cfg)
        self.assertEqual(result["status"], "applied")
        self.assertTrue(result["applied"])
        self.assertIsNotNone(result["backup_dir"])
        self.assertTrue(obs.is_shared_instructions_applied(self.cfg, str(shared_meta["sha256"])))
        mode_file = self.cfg / "openbot-busy-message-mode-v1.json"
        self.assertEqual(json.loads(mode_file.read_text(encoding="utf-8"))["mode"], "steer")
        if os.name == "posix":
            self.assertEqual(mode_file.stat().st_mode & 0o777, 0o600)

        rb = obs.rollback_settings(self.cfg)
        self.assertEqual(rb["files"], ["openbot-busy-message-mode-v1.json"])
        self.assertEqual(json.loads(mode_file.read_text(encoding="utf-8"))["mode"], "queue")

        # Tampered staged bundle is quarantined under failed/ instead of crashing or partially applying.
        obs.stage_settings(stage_dir, targets, shared_meta=shared_meta)
        (stage_dir / "openbot-busy-message-mode-v1.json").write_text('{"version":1,"mode":"queue"}\n', encoding="utf-8")
        failed = obs.apply_staged_settings(stage_dir, self.cfg)
        self.assertEqual(failed["status"], "failed")
        self.assertFalse(failed["applied"])
        self.assertIn("failed", str(failed["moved_to"]))
        self.assertFalse(stage_dir.exists())

    def test_symlink_parent_rejected(self) -> None:
        from openbot_skillkit.integrations import openbot_settings as obs

        real_dir = self.tmp / "real-settings"
        real_dir.mkdir()
        self._write_json(real_dir / "defaults.json", {"schema": 1})
        link = self.fleet / "settings"
        try:
            link.symlink_to(real_dir, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("directory symlinks unavailable")
        with self.assertRaises(obs.SettingsError):
            obs.load_effective_settings(self.fleet, "alpha")

    def test_dokploy_apply_staged_parity_and_execution(self) -> None:
        import importlib.util
        from openbot_skillkit.integrations import openbot_settings as obs

        runner_path = (
            REPO_ROOT / "skills" / "dokploy-openbot-setup" / "templates" / "docker" / "apply_staged.py"
        )
        spec = importlib.util.spec_from_file_location("apply_staged_runner", runner_path)
        assert spec is not None and spec.loader is not None
        runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(runner)

        self.assertEqual(runner.ALLOWED_FILE_VERSIONS, obs.ALLOWED_FILE_VERSIONS)
        self.assertEqual(runner.SHARED_INSTRUCTIONS_MAX_UTF16, obs.SHARED_INSTRUCTIONS_MAX_UTF16)

        self._write_md("directives/10-rule.md", "Container rule.\n")
        shared_payload, shared_meta = obs.compose_shared_instructions(self.fleet, "alpha")
        targets = obs.render_target_files({"timezone": "UTC"}, shared_payload, {})
        stage_dir = self.tmp / "shared-stage" / "staged-settings"
        obs.stage_settings(stage_dir, targets, shared_meta=shared_meta)
        rc = runner.apply_staged(stage_dir, self.cfg)
        self.assertEqual(rc, 0)
        self.assertTrue(obs.is_shared_instructions_applied(self.cfg, str(shared_meta["sha256"])))
        self.assertEqual(json.loads((self.cfg / "openbot-server-timezone-v1.json").read_text("utf-8"))["timezone"], "UTC")

        # Tampered bundle returns non-zero and quarantines under failed/.
        obs.stage_settings(stage_dir, targets, shared_meta=shared_meta)
        (stage_dir / "openbot-server-timezone-v1.json").write_text('{"version":1,"timezone":"Bad/Zone"}\n', encoding="utf-8")
        rc_bad = runner.apply_staged(stage_dir, self.cfg)
        self.assertEqual(rc_bad, 1)
        self.assertFalse(stage_dir.exists())
        self.assertTrue((self.tmp / "shared-stage" / "failed").is_dir())


if __name__ == "__main__":
    unittest.main(verbosity=2)
