"""Offline end-to-end selftest for comfyui-server-access with a fake HTTP/WS server."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

HERE = pathlib.Path(__file__).resolve()
SCRIPTS_DIR = HERE.parent
SKILL_SCRIPT = SCRIPTS_DIR / "skill.py"
REPO_ROOT = HERE.parents[3]
if str(REPO_ROOT / "lib") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "lib"))

from openbot_skillkit.integrations import comfyui  # noqa: E402

WS_GUID = "-".join(("258EAFA5", "E914", "47DA", "959C", "C5AB0DC85B11"))


def _ws_frame_text(text: str) -> bytes:
    payload = text.encode("utf-8")
    length = len(payload)
    if length < 126:
        return bytes([0x81, length]) + payload
    return bytes([0x81, 126]) + length.to_bytes(2, "big") + payload


class FakeComfyState:
    def __init__(self) -> None:
        self.version = "0.46.4"
        self.required_header: tuple[str, str] | None = None
        self.queue_running: list[list[Any]] = []
        self.queue_pending: list[list[Any]] = []
        self.history: dict[str, dict[str, Any]] = {}
        self.files: dict[tuple[str, str, str], bytes] = {
            ("output", "sub", "out.png"): b"FAKEPNG",
        }
        self.uploads: list[bytes] = []
        self.actions: list[tuple[str, Any]] = []
        self.next_prompt_error: tuple[int, dict[str, Any]] | None = None
        self.last_prompt: dict[str, Any] | None = None
        self.ws_enabled = True
        self.ws_mode = "success"


def _make_handler(state: FakeComfyState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _auth_ok(self) -> bool:
            if state.required_header is None:
                return True
            key, expected = state.required_header
            return self.headers.get(key) == expected

        def _send_json(self, code: int, payload: Any) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            parsed = urlsplit(self.path)
            path = parsed.path
            params = parse_qs(parsed.query)
            if path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1:1/leak")
                self.end_headers()
                return
            if not self._auth_ok():
                self._send_json(401, {"error": "unauthorized"})
                return
            if path == "/ws":
                if not state.ws_enabled:
                    self._send_json(404, {"error": "no ws"})
                    return
                key = self.headers.get("Sec-WebSocket-Key", "")
                accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode("ascii")).digest()).decode("ascii")
                self.wfile.write(
                    (
                        "HTTP/1.1 101 Switching Protocols\r\n"
                        "Upgrade: websocket\r\n"
                        "Connection: Upgrade\r\n"
                        f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                    ).encode("latin-1")
                )
                self.wfile.flush()
                # Wait briefly until /prompt sets last_prompt, then emit events
                for _ in range(50):
                    if state.last_prompt is not None:
                        break
                    threading.Event().wait(0.02)
                pid = str((state.last_prompt or {}).get("prompt_id") or "")
                try:
                    self.wfile.write(_ws_frame_text(json.dumps({"type": "execution_start", "data": {"prompt_id": pid}})))
                    self.wfile.write(_ws_frame_text(json.dumps({"type": "executing", "data": {"prompt_id": pid, "node": "1"}})))
                    self.wfile.write(_ws_frame_text(json.dumps({"type": "progress", "data": {"prompt_id": pid, "value": 1, "max": 2}})))
                    if state.ws_mode == "error":
                        self.wfile.write(
                            _ws_frame_text(
                                json.dumps(
                                    {
                                        "type": "execution_error",
                                        "data": {
                                            "prompt_id": pid,
                                            "node_id": "1",
                                            "node_type": "FakeNode",
                                            "exception_type": "ValueError",
                                            "exception_message": "boom",
                                            "traceback": ["trace line", "raise ValueError('boom')"],
                                        },
                                    }
                                )
                            )
                        )
                    else:
                        self.wfile.write(_ws_frame_text(json.dumps({"type": "execution_success", "data": {"prompt_id": pid}})))
                    self.wfile.flush()
                except OSError:
                    pass
                return
            if path == "/system_stats":
                self._send_json(
                    200,
                    {
                        "system": {
                            "comfyui_version": state.version,
                            "pytorch_version": "2.6.0",
                            "os": "linux",
                            "ram_free": 8 * 1024**3,
                            "ram_total": 16 * 1024**3,
                        },
                        "devices": [
                            {
                                "name": "cuda:0 FakeGPU",
                                "type": "cuda",
                                "vram_free": 10 * 1024**3,
                                "vram_total": 12 * 1024**3,
                            }
                        ],
                    },
                )
                return
            if path == "/prompt":
                self._send_json(200, {"exec_info": {"queue_remaining": len(state.queue_running) + len(state.queue_pending)}})
                return
            if path == "/queue":
                self._send_json(200, {"queue_running": state.queue_running, "queue_pending": state.queue_pending})
                return
            if path.startswith("/history/"):
                pid = path.split("/", 2)[2]
                if pid in state.history:
                    self._send_json(200, {pid: state.history[pid]})
                else:
                    self._send_json(200, {})
                return
            if path == "/view":
                filename = (params.get("filename") or [""])[0]
                subfolder = (params.get("subfolder") or [""])[0]
                mtype = (params.get("type") or ["output"])[0]
                blob = state.files.get((mtype, subfolder, filename))
                if blob is None:
                    self._send_json(404, {"error": "not found"})
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(blob)))
                self.end_headers()
                self.wfile.write(blob)
                return
            if path == "/models":
                self._send_json(200, ["checkpoints", "loras"])
                return
            if path.startswith("/models/"):
                folder = path.split("/", 2)[2]
                items = ["model-a.safetensors", "other.ckpt"] if folder == "checkpoints" else ["lora-1.safetensors"]
                self._send_json(200, items)
                return
            if path == "/embeddings":
                self._send_json(200, ["emb-one", "emb-two"])
                return
            if path == "/object_info":
                self._send_json(200, {"KSampler": {}, "SaveImage": {}})
                return
            if path.startswith("/object_info/"):
                node = path.split("/", 2)[2]
                if node == "KSampler":
                    self._send_json(
                        200,
                        {
                            "KSampler": {
                                "category": "sampling",
                                "output": ["LATENT"],
                                "input": {"required": {"steps": ["INT", {"default": 20}]}},
                            }
                        },
                    )
                else:
                    self._send_json(200, {})
                return
            self._send_json(404, {"error": f"unknown GET {path}"})

        def do_POST(self) -> None:
            if not self._auth_ok():
                self._send_json(401, {"error": "unauthorized"})
                return
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            path = urlsplit(self.path).path
            if path == "/prompt":
                if state.next_prompt_error is not None:
                    code, err_payload = state.next_prompt_error
                    state.next_prompt_error = None
                    self._send_json(code, err_payload)
                    return
                body = json.loads(raw.decode("utf-8"))
                pid = f"pid-{len(state.history) + 1}"
                state.last_prompt = {"prompt_id": pid, "body": body}
                status_str = "error" if state.ws_mode == "error" else "success"
                state.history[pid] = {
                    "status": {"status_str": status_str, "messages": []},
                    "outputs": {
                        "9": {
                            "images": [{"filename": "out.png", "subfolder": "sub", "type": "output"}]
                        }
                    },
                }
                self._send_json(200, {"prompt_id": pid, "number": 1, "node_errors": {}})
                return
            if path == "/interrupt":
                state.actions.append(("interrupt", json.loads(raw.decode("utf-8") or "{}")))
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if path == "/queue":
                body = json.loads(raw.decode("utf-8") or "{}")
                state.actions.append(("queue", body))
                if body.get("clear"):
                    state.queue_pending.clear()
                if body.get("delete"):
                    drop = set(body["delete"])
                    state.queue_pending = [x for x in state.queue_pending if x[1] not in drop]
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if path == "/free":
                state.actions.append(("free", json.loads(raw.decode("utf-8") or "{}")))
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if path == "/upload/image":
                state.uploads.append(raw)
                self._send_json(200, {"name": "uploaded.png", "subfolder": "refs", "type": "input"})
                return
            if path == "/raw-echo":
                self._send_json(200, {"echo": raw.decode("utf-8", errors="replace")})
                return
            self._send_json(400, {"error": f"bad POST {path}"})

    return Handler


class SkillSelftest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="comfyui-selftest-")
        self.root = pathlib.Path(self._tmp.name)
        self.shared = self.root / "Shared"
        self.shared.mkdir()
        self.vault = self.root / "vault"
        self.vault.mkdir()
        self.state = FakeComfyState()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(self.state))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._tmp.cleanup()

    def _run(self, *args: str, extra_env: dict[str, str] | None = None, stdin_text: str | None = None) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        for key in list(env):
            if key.startswith("COMFYUI_"):
                env.pop(key, None)
        env["OPENBOT_SKILLKIT_PATH"] = str(REPO_ROOT / "lib")
        env["OPENBOT_VAULT_DIR"] = str(self.vault)
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [sys.executable, str(SKILL_SCRIPT), *args],
            env=env,
            cwd=str(self.root),
            input=stdin_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )

    def _setup_default(self, *extra: str) -> None:
        proc = self._run("setup", "--shared-root", str(self.shared), "--url", self.base, "--json", *extra)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_describe_setup_status_verify_gate_and_uninstall(self) -> None:
        desc = self._run("describe")
        self.assertEqual(desc.returncode, 0)
        desc_data = json.loads(desc.stdout)
        self.assertEqual(desc_data["name"], "comfyui-server-access")
        self.assertEqual(desc_data["config_scope"], "host-shared")
        self.assertEqual(desc_data["defaults"]["out_dir"], "")
        self.assertIn("out_dir_behavior", desc_data)
        self.assertIn("config_policy", desc_data)

        # setup without --url and without --probe-local asks instead of probing
        no_url = self._run("setup", "--shared-root", str(self.shared), "--json")
        self.assertEqual(no_url.returncode, 2)
        self.assertEqual(json.loads(no_url.stdout)["status"], "url_needed")

        # Unconfigured status exits 2, verify exits 3, gate wakes
        st_missing = self._run("status", "--shared-root", str(self.shared), "--json")
        self.assertEqual(st_missing.returncode, 2)
        vf_missing = self._run("verify", "--shared-root", str(self.shared), "--json")
        self.assertEqual(vf_missing.returncode, 3)
        gt = self._run("gate", "--shared-root", str(self.shared), "--dry-run")
        self.assertEqual(gt.returncode, 0)
        self.assertTrue(json.loads(gt.stdout.strip().splitlines()[-1])["wakeAgent"])

        # Dry-run setup writes nothing
        dry = self._run("setup", "--shared-root", str(self.shared), "--url", self.base, "--dry-run", "--json")
        self.assertEqual(dry.returncode, 0)
        self.assertFalse((self.shared / "openbot-config" / "skills" / "comfyui-server-access" / "config.json").exists())

        # Real setup + status + verify + gate
        setup_verify = self._run(
            "setup",
            "--shared-root",
            str(self.shared),
            "--url",
            self.base,
            "--name",
            "gpu",
            "--note",
            "fake gpu",
            "--verify",
            "--json",
        )
        self.assertEqual(setup_verify.returncode, 0, setup_verify.stdout + setup_verify.stderr)
        sv_data = json.loads(setup_verify.stdout)
        self.assertTrue(sv_data["verified"])
        self.assertEqual(sv_data["config_scope"], "host-shared")
        self.assertEqual(sv_data["out_dir"], "")

        # Agent-private out_dir paths are rejected in host-shared config
        private_out = self.root / "Agents" / "agent-sample" / "outputs"
        bad_out = self._run(
            "setup",
            "--shared-root",
            str(self.shared),
            "--out-dir",
            str(private_out),
            "--json",
        )
        self.assertEqual(bad_out.returncode, 1)
        self.assertEqual(json.loads(bad_out.stdout)["field"], "out_dir")

        # Shared out_dir update + dry-run clear + real clear
        shared_out = self.root / "shared-out"
        set_out = self._run("setup", "--shared-root", str(self.shared), "--out-dir", str(shared_out), "--json")
        self.assertEqual(set_out.returncode, 0, set_out.stdout + set_out.stderr)
        set_out_data = json.loads(set_out.stdout)
        self.assertEqual(set_out_data["status"], "updated")
        self.assertEqual(set_out_data["out_dir"], str(shared_out))
        self.assertIn("out_dir", set_out_data["changed"])

        dry_clear = self._run("setup", "--shared-root", str(self.shared), "--out-dir", "", "--dry-run", "--json")
        self.assertEqual(dry_clear.returncode, 0, dry_clear.stdout + dry_clear.stderr)
        dry_clear_data = json.loads(dry_clear.stdout)
        self.assertEqual(dry_clear_data["status"], "would_write")
        self.assertEqual(dry_clear_data["out_dir"], "")
        self.assertIn("out_dir", dry_clear_data["changed"])
        cfg_file = self.shared / "openbot-config" / "skills" / "comfyui-server-access" / "config.json"
        self.assertEqual(json.loads(cfg_file.read_text(encoding="utf-8"))["out_dir"], str(shared_out))

        cleared = self._run("setup", "--shared-root", str(self.shared), "--out-dir", "", "--json")
        self.assertEqual(cleared.returncode, 0, cleared.stdout + cleared.stderr)
        self.assertEqual(json.loads(cfg_file.read_text(encoding="utf-8"))["out_dir"], "")

        st = self._run("status", "--shared-root", str(self.shared), "--json")
        self.assertEqual(st.returncode, 0, st.stdout + st.stderr)
        self.assertEqual(json.loads(st.stdout)["results"][0]["comfyui_version"], "0.46.4")
        vf = self._run("verify", "--shared-root", str(self.shared), "--json")
        self.assertEqual(vf.returncode, 0, vf.stdout + vf.stderr)
        self.assertTrue(json.loads(vf.stdout)["verified"])

        # Add & remove second target
        self._setup_default("--name", "temp")
        rm_proc = self._run("setup", "--shared-root", str(self.shared), "--remove-target", "temp", "--json")
        self.assertEqual(rm_proc.returncode, 0)
        self.assertEqual(json.loads(rm_proc.stdout)["targets"], ["gpu"])

        # Uninstall dry-run then --yes
        udry = self._run("uninstall", "--shared-root", str(self.shared), "--dry-run", "--json")
        self.assertEqual(udry.returncode, 0)
        self.assertFalse(json.loads(udry.stdout)["removed"])
        uyes = self._run("uninstall", "--shared-root", str(self.shared), "--yes", "--json")
        self.assertEqual(uyes.returncode, 0)
        self.assertTrue(json.loads(uyes.stdout)["removed"])

    def test_run_ws_poll_error_and_dry_run(self) -> None:
        self._setup_default()
        wf_path = self.root / "wf.json"
        wf_path.write_text(json.dumps({"1": {"class_type": "FakeNode", "inputs": {}}}), encoding="utf-8")
        out_dir = self.root / "out"

        dry = self._run("run", "--shared-root", str(self.shared), str(wf_path), "--dry-run", "--json")
        self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
        self.assertTrue(json.loads(dry.stdout)["dry_run"])

        # WS success path + download
        res = self._run("run", "--shared-root", str(self.shared), str(wf_path), "--out-dir", str(out_dir), "--json")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        data = json.loads(res.stdout)
        self.assertEqual(data["status"], "success")
        self.assertEqual(data["wait_mode"], "ws")
        self.assertEqual((out_dir / "sub" / "out.png").read_bytes(), b"FAKEPNG")

        # Fallback to /history polling when WS fails
        self.state.ws_enabled = False
        self.state.last_prompt = None
        poll_res = self._run("run", "--shared-root", str(self.shared), "-", "--json", stdin_text=wf_path.read_text(encoding="utf-8"))
        self.assertEqual(poll_res.returncode, 0, poll_res.stdout + poll_res.stderr)
        self.assertEqual(json.loads(poll_res.stdout)["wait_mode"], "poll")

        # Execution error via WS
        self.state.ws_enabled = True
        self.state.ws_mode = "error"
        self.state.last_prompt = None
        err_res = self._run("run", "--shared-root", str(self.shared), str(wf_path), "--json")
        self.assertEqual(err_res.returncode, 1)
        self.assertEqual(json.loads(err_res.stdout)["status"], "error")

    def test_queue_fetch_upload_discover_request_and_vault_auth(self) -> None:
        self.state.required_header = ("X-Test-Token", "secret-val-123")
        # Multiple missing keys are reported together; audit keeps --header redacted in argv
        setup_multi = self._run(
            "setup",
            "--shared-root",
            str(self.shared),
            "--url",
            self.base,
            "--header",
            "X-Test-Token=TEST_COMFY_TOKEN",
            "--header",
            "X-Test-Extra=TEST_COMFY_EXTRA",
            "--verify",
            "--json",
        )
        self.assertEqual(setup_multi.returncode, 2, setup_multi.stdout + setup_multi.stderr)
        sm_data = json.loads(setup_multi.stdout)
        self.assertEqual([item["key"] for item in sm_data["missing_keys"]], ["TEST_COMFY_TOKEN", "TEST_COMFY_EXTRA"])
        self.assertTrue(any("openbot.request_api_key" in step for step in sm_data["next"]))

        # Audit log redacts --header argv while storing non-secret key mapping in meta
        audit_path = self.shared / "openbot-config" / "logs" / "audit.jsonl"
        audit_lines = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        setup_audit = next(rec for rec in reversed(audit_lines) if rec.get("skill") == "comfyui-server-access" and rec.get("command") == "setup")
        self.assertNotIn("TEST_COMFY_TOKEN", " ".join(setup_audit.get("argv") or []))
        self.assertEqual(
            setup_audit["meta"]["headers_from_keys"],
            {"X-Test-Token": "TEST_COMFY_TOKEN", "X-Test-Extra": "TEST_COMFY_EXTRA"},
        )
        self.assertEqual(setup_audit["meta"]["config_scope"], "host-shared")

        # Missing secret exits 2 on health as well
        missing = self._run("health", "--shared-root", str(self.shared), "--json")
        self.assertEqual(missing.returncode, 2)
        self.assertEqual([item["key"] for item in json.loads(missing.stdout)["missing_keys"]], ["TEST_COMFY_TOKEN", "TEST_COMFY_EXTRA"])

        # Provide secrets through vault folder (never leaked in output)
        sub_vault = self.vault / "srv"
        sub_vault.mkdir()
        (sub_vault / "TEST_COMFY_TOKEN").write_text("secret-val-123\n", encoding="utf-8")
        (sub_vault / "TEST_COMFY_EXTRA").write_text("extra-val-456\n", encoding="utf-8")

        self.state.queue_pending = [[1, "q-1"], [2, "q-2"]]
        qdry = self._run("queue", "--shared-root", str(self.shared), "--clear", "--dry-run", "--json")
        self.assertEqual(qdry.returncode, 0)
        self.assertEqual(len(self.state.queue_pending), 2)

        qact = self._run(
            "queue",
            "--shared-root",
            str(self.shared),
            "--cancel",
            "q-1",
            "--interrupt",
            "--free",
            "--json",
        )
        self.assertEqual(qact.returncode, 0, qact.stdout + qact.stderr)
        self.assertEqual([x["prompt_id"] for x in json.loads(qact.stdout)["pending"]], ["q-2"])
        self.assertNotIn("secret-val-123", qact.stdout + qact.stderr)

        # Upload dry-run + live
        img = self.root / "sample.png"
        img.write_bytes(b"PNGDATA")
        udry = self._run("upload", "--shared-root", str(self.shared), str(img), "--subfolder", "refs", "--dry-run", "--json")
        self.assertEqual(udry.returncode, 0)
        self.assertEqual(len(self.state.uploads), 0)
        up = self._run("upload", "--shared-root", str(self.shared), str(img), "--subfolder", "refs", "--json")
        self.assertEqual(up.returncode, 0, up.stdout + up.stderr)
        self.assertEqual(json.loads(up.stdout)["ref"], "refs/uploaded.png")

        # Discover
        disc = self._run("discover", "--shared-root", str(self.shared), "--folder", "checkpoints", "--filter", "model", "--json")
        self.assertEqual(disc.returncode, 0)
        self.assertEqual(json.loads(disc.stdout)["items"], ["model-a.safetensors"])
        schema = self._run("discover", "--shared-root", str(self.shared), "--schema", "KSampler", "--json")
        self.assertEqual(schema.returncode, 0)
        self.assertEqual(json.loads(schema.stdout)["node_class"], "KSampler")

        # Fetch by file spec & traversal refusal
        out_dir = self.root / "fetched"
        fetched = self._run("fetch", "--shared-root", str(self.shared), "--file", "output/sub/out.png", "--out-dir", str(out_dir), "--json")
        self.assertEqual(fetched.returncode, 0, fetched.stdout + fetched.stderr)
        self.assertEqual((out_dir / "sub" / "out.png").read_bytes(), b"FAKEPNG")
        bad_spec = self._run("fetch", "--shared-root", str(self.shared), "--file", "output/../escape.png", "--json")
        self.assertEqual(bad_spec.returncode, 1)

        # Request dry-run, live POST, and redirect refusal
        rdry = self._run("request", "--shared-root", str(self.shared), "POST", "/raw-echo", "--body", '{"a":1}', "--dry-run", "--json")
        self.assertEqual(rdry.returncode, 0)
        self.assertTrue(json.loads(rdry.stdout)["dry_run"])
        rlive = self._run("request", "--shared-root", str(self.shared), "POST", "/raw-echo", "--body", '{"a":1}', "--json")
        self.assertEqual(rlive.returncode, 0)
        self.assertEqual(json.loads(rlive.stdout)["body"]["echo"], '{"a":1}')
        redir = self._run("request", "--shared-root", str(self.shared), "GET", "/redirect", "--json")
        self.assertEqual(redir.returncode, 0)
        self.assertEqual(json.loads(redir.stdout)["status"], 302)
        with self.assertRaises(comfyui.ComfyError):
            comfyui.request_json(comfyui.TargetConfig("local", self.base, {}), "/redirect")


if __name__ == "__main__":
    unittest.main(verbosity=2)
