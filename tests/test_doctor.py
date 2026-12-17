"""Tests for the doctor.py genericness and portability gate."""

from __future__ import annotations

import json
import pathlib
import shutil
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import doctor  # noqa: E402


class DoctorTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="doctor-tests-")
        self.tmp = pathlib.Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _make_repo(
        self,
        files: dict[str, str] | None = None,
        fixture_text: str | None = None,
    ) -> pathlib.Path:
        root = self.tmp / "repo"
        if root.exists():
            shutil.rmtree(root)
        tests = root / "tests"
        tests.mkdir(parents=True)
        if fixture_text is None:
            shutil.copy2(
                REPO_ROOT / "tests" / "doctor.fixtures",
                tests / "doctor.fixtures",
            )
        else:
            (tests / "doctor.fixtures").write_text(fixture_text, encoding="utf-8")
        for rel, content in (files or {}).items():
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        return root

    def test_repository_is_clean(self) -> None:
        payload = doctor.check_repository(REPO_ROOT)
        self.assertTrue(payload["ok"], payload)
        self.assertEqual(payload["status"], "clean")
        self.assertEqual(payload["findings"], [])
        self.assertEqual(payload["fixture_failures"], [])
        self.assertGreater(payload["files_checked"], 0)
        self.assertGreater(payload["fixtures_checked"], 20)
        self.assertFalse(payload["host_config_checked"])
        lines = doctor.render_text(payload)
        self.assertIn("clean:", lines)
        self.assertIn("host config leak check: skipped", lines)

    def test_rules_flag_violations_and_allow_placeholders(self) -> None:
        code_host_url = "https://" + "github.com" + "/org/repo"
        clone_url = "git clone https://" + "203.0.113.10" + "/team/repo.git"
        credentials_url = "https://" + "user:pass@" + "code.example-corp.com" + "/panel"
        scp_remote = "git@" + "github.com" + ":team/repo.git"
        bad_email = "alice" + "@" + "not-example.com"
        home_path = "/" + "home/user/project"
        win_path = "C:" + "\\Users\\user\\project"
        unc_path = "\\\\" + "server\\share\\folder"
        temp_path = "/" + "tmp/cache/file.txt"
        legacy_path = "$HOME/.config/" + "openbot-skills/state"
        token = "gh" + "p_" + "A" * 24
        api_key = "sk-" + "B" * 24
        quote = '"'
        inline = "api_key" + " = " + quote + "AbCdEfGhIjKlMnOpQrSt" + quote
        private_ip = "192." + "168.1.20"
        uuid = "12345678" + "-1234-1234-1234-" + "123456789abc"
        os_cmd = "chmod" + " 600 file.txt"
        cases = [
            ("repo_url", code_host_url),
            ("repo_url", clone_url),
            ("repo_url", scp_remote),
            ("url_credentials", credentials_url),
            ("email", bad_email),
            ("absolute_path", home_path),
            ("absolute_path", win_path),
            ("absolute_path", unc_path),
            ("temp_path", temp_path),
            ("legacy_path", legacy_path),
            ("os_only_command", os_cmd),
            ("secret", token),
            ("secret", api_key),
            ("secret", inline),
            ("private_address", private_ip),
            ("openbot_identifier", uuid),
        ]
        for rule, text in cases:
            with self.subTest(rule=rule):
                rules = {item[0] for item in doctor.line_findings(text)}
                self.assertIn(rule, rules)
        shebang = "#!" + "/" + "usr" + "/" + "bin" + "/" + "env python3"
        allowed = [
            "git clone <repo-url> developer/openbot-generic-skills",
            "python3 bootstrap.py --shared-root <Shared path>",
            "https://dokploy.example.com",
            "user@example.test",
            "http://127.0.0.1:8080",
            "~/project/file.txt",
            shebang,
        ]
        for text in allowed:
            with self.subTest(text=text):
                self.assertEqual([], doctor.line_findings(text))

    def test_host_config_values_are_flagged(self) -> None:
        repo_url = (
            "https://"
            + "203.0.113.10"
            + "/acme-team/"
            + "openbot-generic-skills.git"
        )
        root = self._make_repo(
            {"notes.txt": "clone source: " + "acme-team/" + "openbot-generic-skills\n"}
        )
        config = {
            "repo_url": repo_url,
            "repo_path": "developer/openbot-generic-skills",
        }
        payload = doctor.check_repository(root, repo_config=config)
        self.assertFalse(payload["ok"])
        self.assertTrue(payload["host_config_checked"])
        rules = {finding["rule"] for finding in payload["findings"]}
        self.assertIn("host_config_leak", rules)

        clean_root = self._make_repo(
            {"README.md": "checkout path: developer/openbot-generic-skills\n"}
        )
        clean_payload = doctor.check_repository(
            clean_root,
            repo_config={
                "repo_url": "",
                "repo_path": "developer/openbot-generic-skills",
            },
        )
        self.assertTrue(clean_payload["ok"], clean_payload)

        custom_path = "work/" + "custom-checkout"
        custom_root = self._make_repo({"notes.txt": "path: " + custom_path + "\n"})
        custom_payload = doctor.check_repository(
            custom_root,
            repo_config={"repo_url": "", "repo_path": custom_path},
        )
        self.assertFalse(custom_payload["ok"])
        self.assertIn(
            "host_config_leak",
            {finding["rule"] for finding in custom_payload["findings"]},
        )

    def test_fixture_suite_proves_both_directions(self) -> None:
        root = self._make_repo({}, fixture_text="expect  v  git clone <repo-url>\n")
        payload = doctor.check_repository(root)
        self.assertFalse(payload["ok"])
        self.assertTrue(
            any(
                "at least one v case and one x case" in item["message"]
                for item in payload["fixture_failures"]
            )
        )

        root = self._make_repo({}, fixture_text="expect  x  git clone <repo-url>\n")
        payload = doctor.check_repository(root)
        self.assertFalse(payload["ok"])
        self.assertTrue(
            any(
                "must fail but passed" in item["message"]
                for item in payload["fixture_failures"]
            )
        )

        root = self._make_repo({})
        (root / "tests" / "doctor.fixtures").unlink()
        payload = doctor.check_repository(root)
        self.assertFalse(payload["ok"])
        self.assertTrue(
            any(
                "fixture file is missing" in item["message"]
                for item in payload["fixture_failures"]
            )
        )

    def test_secret_values_are_not_echoed_in_report(self) -> None:
        secret_value = "Z" * 24
        line = "secret = " + '"' + secret_value + '"' + "\n"
        root = self._make_repo({"notes.txt": line})
        payload = doctor.check_repository(root)
        self.assertFalse(payload["ok"])
        self.assertIn("secret", {finding["rule"] for finding in payload["findings"]})
        self.assertNotIn(secret_value, json.dumps(payload))
        self.assertNotIn(secret_value, doctor.render_text(payload))


if __name__ == "__main__":
    unittest.main(verbosity=2)
