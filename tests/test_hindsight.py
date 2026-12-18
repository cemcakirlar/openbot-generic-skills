"""Tests for the shared Hindsight integration client and bank helpers."""

from __future__ import annotations

import json
import os
import pathlib
import socket
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from unittest import mock
from urllib.parse import parse_qs, urlsplit

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
LIB_DIR = REPO_ROOT / "lib"
for _path in (LIB_DIR, REPO_ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from openbot_skillkit import env, net  # noqa: E402
from openbot_skillkit.integrations import hindsight  # noqa: E402
from openbot_skillkit.integrations.hindsight import Api  # noqa: E402


class _Handler(BaseHTTPRequestHandler):
    requests: list[dict[str, Any]] = []
    token: str | None = None
    memory_pages: list[list[dict[str, Any]]] = []

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send(self, code: int, payload: Any) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle(self, method: str) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        body = json.loads(raw.decode("utf-8")) if raw else None
        parts = urlsplit(self.path)
        query = parse_qs(parts.query)
        self.requests.append(
            {
                "method": method,
                "path": parts.path,
                "query": query,
                "body": body,
                "authorization": self.headers.get("Authorization"),
                "user_agent": self.headers.get("User-Agent"),
            }
        )
        if self.token and self.headers.get("Authorization") != f"Bearer {self.token}":
            self._send(401, {"detail": "unauthorized"})
            return
        if method == "GET" and parts.path == "/health":
            self._send(200, {"status": "ok"})
        elif method == "GET" and parts.path == "/v1/default/banks":
            self._send(200, {"banks": [{"bank_id": "b@host", "name": "B"}, {"bank_id": "a@host", "name": "A"}]})
        elif method == "PUT" and parts.path == "/v1/default/banks/agent@host":
            self._send(200, {"bank_id": "agent@host", "name": (body or {}).get("name")})
        elif method == "POST" and parts.path == "/v1/default/banks/agent@host/import":
            self._send(200, {"ok": True, "dry_run": "dry_run" in query, "sections": len(body or {})})
        elif method == "GET" and parts.path == "/v1/default/banks/agent@host/stats":
            self._send(200, {"total_nodes": 1})
        elif method == "GET" and parts.path == "/v1/default/banks/agent@host/llm-requests/stats":
            self._send(200, {"period": (query.get("period") or [""])[0]})
        elif method == "GET" and parts.path == "/v1/default/banks/agent@host/mental-models":
            self._send(200, {"items": [{"id": "mm 1"}]})
        elif method == "GET" and parts.path == "/v1/default/banks/agent@host/mental-models/mm%201":
            self._send(200, {"id": "mm 1"})
        elif method == "GET" and parts.path == "/v1/default/banks/agent@host/directives":
            self._send(200, {"directives": []})
        elif method == "GET" and parts.path == "/v1/default/banks/agent@host/memories/list":
            offset = int((query.get("offset") or ["0"])[0])
            limit = int((query.get("limit") or ["500"])[0])
            page = self.memory_pages[0] if not offset else [{"id": "m2", "text": "two"}]
            if offset:
                total = len(self.memory_pages[0]) + 1
            else:
                total = len(page) + 1 if len(page) >= limit else len(page)
            self._send(200, {"items": page, "total": total})
        elif method == "POST" and parts.path == "/v1/default/banks/agent@host/memories/recall":
            self._send(200, {"results": [{"id": "m1", "text": "one"}]})
        else:
            self._send(404, {"detail": "not found"})

    def do_GET(self) -> None:  # noqa: N802
        self._handle("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._handle("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._handle("PUT")


class _Server(ThreadingHTTPServer):
    allow_reuse_address = True


class HindsightIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = _Server(("127.0.0.1", 0), _Handler)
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
        _Handler.requests = []
        _Handler.token = None
        _Handler.memory_pages = [[{"id": "m1", "text": "one"}]]
        self._tmp = tempfile.TemporaryDirectory(prefix="hindsight-integration-")
        self.tmp = pathlib.Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_endpoint_normalisation_allows_service_names(self) -> None:
        self.assertEqual(hindsight.normalise_endpoint(" http://hindsight:8888/ "), "http://hindsight:8888")
        self.assertEqual(hindsight.normalise_endpoint("https://hindsight.example.test"), "https://hindsight.example.test")
        self.assertTrue(hindsight.valid_endpoint("http://localhost:8888"))
        credential_url = "https://" + "user:pass@" + "host"
        for bad in ("", "hindsight:8888", "ftp://hindsight:8888", credential_url, "https://host?x=1", "https://host#frag", "https://a b", 123, None):
            with self.subTest(bad=bad):
                self.assertEqual(hindsight.normalise_endpoint(bad), "")
                self.assertFalse(hindsight.valid_endpoint(bad))

    def test_bank_id_validation(self) -> None:
        for good in ("agent@host", "agent-1@some-host", "agent.one@host-two", "fleet"):
            with self.subTest(good=good):
                self.assertTrue(hindsight.valid_bank_id(good))
                self.assertIsNone(hindsight.bank_id_problem(good))
        for bad in ("", "default", "Agent@Host", "agent", "agent/other@host", "agent@host/x", "a@@b"):
            with self.subTest(bad=bad):
                self.assertFalse(hindsight.valid_bank_id(bad))
                self.assertIsNotNone(hindsight.bank_id_problem(bad))
                with self.assertRaises(ValueError):
                    hindsight.require_bank_id(bad)

    def test_optional_api_key_uses_env_and_reports_without_value(self) -> None:
        with mock.patch.dict(os.environ, {"HINDSIGHT_TEST_KEY": "fake-auth-value"}, clear=True):
            token, status = hindsight.optional_api_key("HINDSIGHT_TEST_KEY")
        self.assertEqual(token, "fake-auth-value")
        self.assertEqual(status["source"], "env")
        self.assertNotIn("fake-auth-value", json.dumps(status))
        with mock.patch.dict(os.environ, {}, clear=True):
            token, status = hindsight.optional_api_key("HINDSIGHT_MISSING_KEY")
        self.assertIsNone(token)
        self.assertFalse(status["present"])
        with mock.patch.dict(os.environ, {"HINDSIGHT_TEST_KEY": "x"}, clear=True):
            with self.assertRaises(env.KeyMissing):
                hindsight.optional_api_key("bad name")

    def test_optional_api_key_ambiguity_and_vault_lookup(self) -> None:
        vault = self.tmp / "vault"
        for folder in ("a", "b"):
            (vault / folder).mkdir(parents=True)
            (vault / folder / "HINDSIGHT_TEST_KEY").write_text("fake-vault-value\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"OPENBOT_VAULT_DIR": str(vault)}, clear=True):
            with self.assertRaises(env.KeyMissing) as caught:
                hindsight.optional_api_key("HINDSIGHT_TEST_KEY")
        self.assertEqual(caught.exception.status.get("source"), "ambiguous")
        (vault / "b" / "HINDSIGHT_TEST_KEY").unlink()
        with mock.patch.dict(os.environ, {"OPENBOT_VAULT_DIR": str(vault)}, clear=True):
            token, status = hindsight.optional_api_key("HINDSIGHT_TEST_KEY")
        self.assertEqual(token, "fake-vault-value")
        self.assertEqual(status["source"], "vault")
        self.assertNotIn("fake-vault-value", json.dumps(status))

    def test_client_requests_headers_and_payloads(self) -> None:
        _Handler.token = "fake-auth-value"
        api = Api(self.base, token="fake-auth-value")
        self.assertNotIn("fake-auth-value", repr(api))
        self.assertEqual(api.health()["status"], "ok")
        self.assertEqual(api.bank_ids(), ["a@host", "b@host"])
        self.assertEqual([item["bank_id"] for item in api.list_banks()], ["a@host", "b@host"])
        self.assertEqual(api.bank_stats("agent@host")["total_nodes"], 1)
        self.assertEqual(api.llm_stats("agent@host", period="30d")["period"], "30d")
        self.assertEqual(api.mental_models("agent@host")["items"][0]["id"], "mm 1")
        self.assertEqual(api.mental_model("agent@host", "mm 1")["id"], "mm 1")
        self.assertEqual(api.directives("agent@host")["directives"], [])
        self.assertEqual(api.create_bank("agent@host", "Agent @ host")["bank_id"], "agent@host")
        dry = api.import_template("agent@host", {"version": "1"}, dry_run=True)
        self.assertTrue(dry["dry_run"])
        applied = api.import_template("agent@host", {"version": "1"}, dry_run=False)
        self.assertFalse(applied["dry_run"])
        self.assertEqual(api.recall("agent@host", "query", budget="low", max_tokens=800)[0]["id"], "m1")
        self.assertTrue(all(item["authorization"] == "Bearer fake-auth-value" for item in _Handler.requests if item["path"] != "/health" or True))
        self.assertTrue(all(item["user_agent"] == hindsight.USER_AGENT for item in _Handler.requests))
        import_requests = [item for item in _Handler.requests if item["path"].endswith("/import")]
        self.assertEqual(import_requests[0]["query"], {"dry_run": ["true"]})
        self.assertEqual(import_requests[1]["query"], {})
        self.assertEqual(import_requests[0]["method"], "POST")
        put_requests = [item for item in _Handler.requests if item["method"] == "PUT"]
        self.assertEqual(put_requests[0]["body"], {"name": "Agent @ host"})

    def test_fetch_memories_paginates_and_rejects_bad_inputs(self) -> None:
        _Handler.memory_pages = [[{"id": "m1", "text": "one"}, {"id": "m2", "text": "two"}]]
        api = Api(self.base)
        items = api.fetch_memories("agent@host", limit=2)
        self.assertEqual([item["id"] for item in items], ["m1", "m2", "m2"])
        self.assertEqual(len([r for r in _Handler.requests if r["path"].endswith("/memories/list")]), 2)
        with self.assertRaises(ValueError):
            Api("ftp://wrong")
        with self.assertRaises(ValueError):
            Api(self.base, token="bad\nvalue")
        with self.assertRaises(ValueError):
            api.create_bank("Bad/ID", "name")
        with self.assertRaises(ValueError):
            api.create_bank("agent@host", "")
        with self.assertRaises(ValueError):
            api.import_template("agent@host", ["not", "a", "dict"])  # type: ignore[arg-type]

    def test_http_error_does_not_leak_token_and_probe_returns_error(self) -> None:
        _Handler.token = "expected-token-value"
        api = Api(self.base, token="wrong-token-value")
        with self.assertRaises(net.HttpError) as caught:
            api.health()
        self.assertEqual(caught.exception.status, 401)
        self.assertNotIn("wrong-token-value", str(caught.exception))
        with self.assertRaises(ValueError):
            api.request("GET", "health")
        banks, error = api.probe()
        self.assertIsNone(banks)
        self.assertTrue(error.startswith("health check failed: GET /health: HTTP 401"))
        self.assertNotIn("wrong-token-value", error)

    def test_probe_reports_banks_and_malformed_bank_list(self) -> None:
        api = Api(self.base)
        self.assertEqual(api.probe(), (["a@host", "b@host"], ""))
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        closed = Api(f"http://127.0.0.1:{port}")
        banks, error = closed.probe(timeout=1)
        self.assertIsNone(banks)
        self.assertTrue(error.startswith("health check failed:"))


class HindsightDocsTests(unittest.TestCase):
    def test_hindsight_skills_are_documented_as_separate_skills(self) -> None:
        expected = {
            "hindsight-setup": "order: 20",
            "hindsight-memory": "order: 30",
            "hindsight-value-check": "order: 40",
        }
        for slug, order_line in expected.items():
            folder = REPO_ROOT / "skills" / slug
            text = (folder / "SKILL.md").read_text(encoding="utf-8")
            self.assertIn(f"name: {slug}", text)
            self.assertIn(order_line, text)
            self.assertIn("Runtime library", text)
            self.assertTrue((folder / "scripts" / "skill.py").is_file())
            self.assertTrue((folder / "scripts" / "selftest.py").is_file())
            self.assertTrue((folder / "scripts" / "skillkit_bootstrap.py").is_file())

    def test_owner_catalog_and_install_state_phrases_are_documented(self) -> None:
        agents = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
        for needle in (
            "yeni ne skill var",
            "kurulu olmayan ne skill var",
            "bootstrap.py catalog --json",
            "bootstrap.py availability --json",
            "not_installed_slugs",
            "installed_different_slugs",
            "installed_matching_slugs",
            "other_installed_slugs",
        ):
            self.assertIn(needle, agents)
        skill_doc = (REPO_ROOT / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("availability [--workspace PATH]", skill_doc)
        self.assertIn("kurulu olmayan ne skill var", skill_doc)
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("availability --json", readme)
        self.assertIn("Hindsight skills", readme)

    def test_setup_docs_do_not_assume_docker_only(self) -> None:
        setup_doc = " ".join(
            (REPO_ROOT / "skills" / "hindsight-setup" / "SKILL.md")
            .read_text(encoding="utf-8")
            .split()
        )
        self.assertIn("Do not assume Hindsight runs in Docker", setup_doc)
        self.assertIn("Ask the owner for the address", setup_doc)
        checklist = " ".join(
            (
                REPO_ROOT
                / "skills"
                / "hindsight-setup"
                / "references"
                / "host-checklist.md"
            )
            .read_text(encoding="utf-8")
            .split()
        )
        self.assertIn("Do not assume Docker", checklist)
        self.assertIn("Ask the owner", checklist)
        value_doc = " ".join(
            (REPO_ROOT / "skills" / "hindsight-value-check" / "SKILL.md")
            .read_text(encoding="utf-8")
            .split()
        )
        self.assertIn("ask the owner for a URL reachable from this host", value_doc)
        self.assertIn("api_key_env", value_doc)


class ValueConfigTests(unittest.TestCase):
    def _load_value_config(self):
        scripts_dir = str(REPO_ROOT / "skills" / "hindsight-value-check" / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import value_config

        return value_config

    def test_default_openbot_dir_and_db_across_platforms(self) -> None:
        vc = self._load_value_config()
        with tempfile.TemporaryDirectory(prefix="hindsight-vc-") as raw_tmp:
            base = pathlib.Path(raw_tmp)
            fake_home = base / "fake-home"
            appdata = base / "appdata"
            xdg = base / "xdg"
            self.assertEqual(
                vc.default_openbot_dir("Darwin", environ={}, home=fake_home),
                fake_home / "Library" / "Application Support" / "OpenBot",
            )
            self.assertEqual(
                vc.default_openbot_dir("Windows", environ={"APPDATA": str(appdata)}, home=fake_home),
                appdata / "OpenBot",
            )
            self.assertEqual(
                vc.default_openbot_dir("Windows", environ={}, home=fake_home),
                fake_home / "AppData" / "Roaming" / "OpenBot",
            )
            self.assertEqual(
                vc.default_openbot_dir("Linux", environ={"XDG_CONFIG_HOME": str(xdg)}, home=fake_home),
                xdg / "OpenBot",
            )
            self.assertEqual(
                vc.default_openbot_dir("Linux", environ={}, home=fake_home),
                fake_home / ".config" / "OpenBot",
            )

    def test_openbot_db_path_precedence_and_defaults(self) -> None:
        vc = self._load_value_config()
        with tempfile.TemporaryDirectory(prefix="hindsight-db-") as raw_tmp:
            base = pathlib.Path(raw_tmp)
            os_default = str(base / "os-default" / "openbot.db")
            custom_db = str(base / "custom" / "openbot.db")
            env_cfg = base / "env-cfg"
            env_direct = str(base / "env-direct" / "openbot.db")
            with mock.patch.dict(os.environ, {}, clear=True):
                with mock.patch.object(vc, "default_openbot_db", return_value=os_default):
                    self.assertEqual(vc.openbot_db_path({"openbot_db": ""}), os_default)
                    self.assertEqual(vc.openbot_db_path({"openbot_db": custom_db}), custom_db)
                    self.assertEqual(
                        vc.effective_values({"openbot_db": ""})["openbot_db"],
                        os_default,
                    )
            with mock.patch.dict(os.environ, {"OPENBOT_CONFIG_DIR": str(env_cfg)}, clear=True):
                self.assertEqual(
                    vc.openbot_db_path({"openbot_db": custom_db}),
                    str(env_cfg / "openbot.db"),
                )
            with mock.patch.dict(os.environ, {"OPENBOT_DB": env_direct}, clear=True):
                self.assertEqual(
                    vc.effective_values({"openbot_db": custom_db})["openbot_db"],
                    env_direct,
                )


if __name__ == "__main__":
    unittest.main(verbosity=2)
