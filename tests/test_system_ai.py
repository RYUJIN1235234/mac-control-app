"""Unit and HTTP integration tests for Module 2 (system_ai).

All `lms`, `sysctl`, and `vm_stat` subprocess calls are mocked so real
`lms server start/stop` or `lms load/unload` are NEVER invoked during tests.
"""

from __future__ import annotations

import ast
import http.client
import json
import os
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock

from backend.config import ConfigStore
from tests.fixtures import seed_sample_storage
from backend.modules.system_ai import (
    SystemAIOps,
    extract_json_from_cli_output,
    format_uptime_human,
    parse_boottime_uptime,
    parse_lms_ps_text,
    parse_lms_status,
    parse_loadavg,
    parse_vm_stat,
    validate_context_length,
    validate_model_key,
)
from backend.security import SecurityError, ValidationError
from backend.server import REPO_ROOT, MacControlApp, create_server
from tests.test_backend import FakeSystemOps

SAMPLE_VM_STAT = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                                    34157.
Pages active:                                 419676.
Pages inactive:                               344611.
Pages speculative:                             74009.
Pages throttled:                                   0.
Pages wired down:                             112059.
Pages purgeable:                               20691.
File-backed pages:                            390126.
Anonymous pages:                              448170.
Pages stored in compressor:                    62540.
Pages occupied by compressor:                  30613.
"""

SAMPLE_LMS_LS_STDOUT = (
    "Starting local model service...\n"
    + json.dumps(
        [
            {
                "type": "llm",
                "modelKey": "qwen/qwen3.5-9b",
                "format": "safetensors",
                "displayName": "Qwen3.5 9B",
                "publisher": "qwen",
                "sizeBytes": 5977257833,
                "indexedModelIdentifier": "qwen/qwen3.5-9b",
                "paramsString": "9B",
                "architecture": "qwen3_5",
                "quantization": {"name": "4bit", "bits": 4},
                "variants": ["qwen/qwen3.5-9b@4bit"],
                "selectedVariant": "qwen/qwen3.5-9b@4bit",
                "vision": True,
                "trainedForToolUse": True,
                "maxContextLength": 262144,
            },
            {
                "type": "embedding",
                "modelKey": "text-embedding-nomic-embed-text-v1.5",
                "format": "gguf",
                "displayName": "Nomic Embed Text v1.5",
                "sizeBytes": 84106624,
                "architecture": "nomic-bert",
                "quantization": {"name": "Q4_K_M", "bits": 4},
                "maxContextLength": 2048,
            },
        ]
    )
)


class FakeSystemAIOps(SystemAIOps):
    """Test double for SystemAIOps — records commands without executing real lms actions."""

    def __init__(self, opencode_config_path: str) -> None:
        super().__init__(lms_binary="/mock/bin/lms", opencode_config_path=opencode_config_path)
        self.lms_installed: bool = True
        self.server_running: bool = False
        self.server_port: Optional[int] = None
        self.installed_models: List[Dict[str, Any]] = [
            {
                "model_key": "qwen/qwen3.5-9b",
                "display_name": "Qwen3.5 9B",
                "type": "llm",
                "format": "safetensors",
                "publisher": "qwen",
                "params_string": "9B",
                "architecture": "qwen3_5",
                "quantization": "4bit",
                "size_bytes": 5977257833,
                "max_context_length": 262144,
                "vision": True,
                "trained_for_tool_use": True,
                "variants": ["qwen/qwen3.5-9b@4bit"],
                "selected_variant": "qwen/qwen3.5-9b@4bit",
            }
        ]
        self.loaded_models: List[Dict[str, Any]] = []
        self.calls: List[Tuple[str, Any]] = []
        self.force_timeout_on: Optional[str] = None
        self.force_failure_on: Optional[str] = None

    def get_system_resources(self) -> Dict[str, Any]:
        mem = parse_vm_stat(SAMPLE_VM_STAT, total_bytes=17179869184, raw_pressure_level="1")
        return {
            "hostname": "test-mac-mini.local",
            "uptime_seconds": 90061,
            "uptime_human": format_uptime_human(90061),
            "cpu": {
                "chip": "Apple M4",
                "cores": 10,
                "load_avg": {"1m": 1.25, "5m": 1.5, "15m": 1.75},
            },
            "memory": mem,
        }

    def resolve_lms_binary(self) -> Optional[str]:
        return "/mock/bin/lms" if self.lms_installed else None

    def get_lms_status(self, lms_bin: str) -> Dict[str, Any]:
        if self.force_timeout_on == "status":
            return {
                "running": False,
                "port": None,
                "status_text": "error",
                "error": "Command timed out after 10.0s",
            }
        if self.server_running:
            return {
                "running": True,
                "port": self.server_port or 1234,
                "status_text": "running",
                "error": None,
            }
        return {"running": False, "port": None, "status_text": "stopped", "error": None}

    def list_installed_models(self, lms_bin: str) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        if self.force_timeout_on == "ls":
            return [], "lms ls --json timed out: Command timed out after 15.0s"
        return list(self.installed_models), None

    def list_loaded_models(self, lms_bin: str) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        if self.force_timeout_on == "ps":
            return [], "lms ps --json timed out: Command timed out after 15.0s"
        return list(self.loaded_models), None

    def run_lms_server_action(self, lms_bin: str, action: str) -> Dict[str, Any]:
        self.calls.append(("server", action))
        if self.force_timeout_on == "server":
            return {"success": False, "returncode": -1, "stdout": "", "stderr": "timed out", "timed_out": True}
        if self.force_failure_on == "server":
            return {"success": False, "returncode": 1, "stdout": "", "stderr": "port in use", "timed_out": False}
        if action == "start":
            self.server_running = True
            self.server_port = 1234
            return {"success": True, "returncode": 0, "stdout": "Server started on port 1234", "stderr": "", "timed_out": False}
        self.server_running = False
        self.server_port = None
        return {"success": True, "returncode": 0, "stdout": "Server stopped", "stderr": "", "timed_out": False}

    def run_lms_load_model(
        self,
        lms_bin: str,
        model_key: str,
        context_length: Optional[int] = None,
    ) -> Dict[str, Any]:
        self.calls.append(("load", model_key, context_length))
        if self.force_timeout_on == "load":
            return {"success": False, "returncode": -1, "stdout": "", "stderr": "timed out", "timed_out": True}
        if self.force_failure_on == "load":
            return {"success": False, "returncode": 1, "stdout": "", "stderr": "insufficient memory", "timed_out": False}
        self.loaded_models = [
            {
                "identifier": model_key,
                "model_key": model_key,
                "display_name": "Qwen3.5 9B",
                "type": "llm",
                "status": "loaded",
                "context_length": context_length,
                "size_bytes": 5977257833,
                "ttl_seconds": None,
            }
        ]
        return {"success": True, "returncode": 0, "stdout": f"Loaded {model_key}", "stderr": "", "timed_out": False}

    def run_lms_unload_model(
        self,
        lms_bin: str,
        model_key: Optional[str] = None,
        unload_all: bool = False,
    ) -> Dict[str, Any]:
        self.calls.append(("unload", model_key, unload_all))
        if self.force_timeout_on == "unload":
            return {"success": False, "returncode": -1, "stdout": "", "stderr": "timed out", "timed_out": True}
        if self.force_failure_on == "unload":
            return {"success": False, "returncode": 1, "stdout": "", "stderr": "unload failed", "timed_out": False}
        if unload_all:
            self.loaded_models = []
        else:
            self.loaded_models = [
                m for m in self.loaded_models if m["identifier"] != model_key
            ]
        return {"success": True, "returncode": 0, "stdout": "Unloaded", "stderr": "", "timed_out": False}


class SystemAIParserAndOpsUnitTestCase(unittest.TestCase):
    """Pure unit tests for parsers, validators, and subprocess shell=False CLI calls."""

    def test_vm_stat_and_sysctl_parsers(self) -> None:
        mem = parse_vm_stat(SAMPLE_VM_STAT, total_bytes=17179869184, raw_pressure_level="1")
        self.assertEqual(mem["total_bytes"], 17179869184)
        self.assertEqual(mem["page_size_bytes"], 16384)
        self.assertEqual(mem["pressure_level"], "normal")
        self.assertGreater(mem["used_bytes"], 0)
        self.assertEqual(mem["used_bytes"] + mem["free_bytes"], mem["total_bytes"])
        self.assertGreater(mem["used_percent"], 0.0)
        self.assertLess(mem["used_percent"], 100.0)

        mem_warn = parse_vm_stat(SAMPLE_VM_STAT, total_bytes=17179869184, raw_pressure_level="2")
        self.assertEqual(mem_warn["pressure_level"], "warn")
        mem_crit = parse_vm_stat(SAMPLE_VM_STAT, total_bytes=17179869184, raw_pressure_level="4")
        self.assertEqual(mem_crit["pressure_level"], "critical")

        self.assertEqual(parse_loadavg("{ 1.83 2.18 2.40 }"), {"1m": 1.83, "5m": 2.18, "15m": 2.4})
        self.assertEqual(
            parse_boottime_uptime("{ sec = 1000, usec = 500 }", now_ts=4665.2),
            3665,
        )
        self.assertEqual(format_uptime_human(90061), "1d 1h 1m")
        self.assertEqual(format_uptime_human(3665), "1h 1m")
        self.assertEqual(format_uptime_human(125), "2m 5s")

    def test_lms_status_json_and_ps_text_parsers(self) -> None:
        st_off = parse_lms_status("\x1b[33mServer:  OFF \x1b[0m\nTo start run lms server start")
        self.assertFalse(st_off["running"])
        self.assertIsNone(st_off["port"])
        self.assertEqual(st_off["status_text"], "stopped")

        st_on = parse_lms_status("Server:  ON  (Port: 1234)")
        self.assertTrue(st_on["running"])
        self.assertEqual(st_on["port"], 1234)
        self.assertEqual(st_on["status_text"], "running")

        st_on2 = parse_lms_status("The server is running on port 12345.")
        self.assertTrue(st_on2["running"])
        self.assertEqual(st_on2["port"], 12345)

        parsed_ls = extract_json_from_cli_output(SAMPLE_LMS_LS_STDOUT)
        self.assertEqual(len(parsed_ls), 2)
        self.assertEqual(parsed_ls[0]["modelKey"], "qwen/qwen3.5-9b")

        self.assertEqual(parse_lms_ps_text("No models are currently loaded."), [])
        ps_text = (
            "LOADED MODELS\n"
            "IDENTIFIER          TYPE    STATUS\n"
            "----------------------------------\n"
            "qwen/qwen3.5-9b     LLM     LOADED\n"
        )
        ps_parsed = parse_lms_ps_text(ps_text)
        self.assertEqual(len(ps_parsed), 1)
        self.assertEqual(ps_parsed[0]["identifier"], "qwen/qwen3.5-9b")

    def test_model_key_and_context_length_validators(self) -> None:
        self.assertEqual(validate_model_key("qwen/qwen3.5-9b"), "qwen/qwen3.5-9b")
        self.assertEqual(validate_model_key("qwen/qwen3.5-9b@4bit"), "qwen/qwen3.5-9b@4bit")

        for bad_key in (
            "",
            None,
            123,
            "--all",
            "-y",
            "--engine-config-file=/etc/passwd",
            "qwen/model --gpu=max",
            "qwen/model\n--evil",
            "qwen/model\x00",
            "../etc/passwd",
            "qwen\\evil",
            "model;rm -rf /",
        ):
            with self.assertRaises((ValidationError, SecurityError), msg=f"Should reject {bad_key!r}"):
                validate_model_key(bad_key)

        self.assertIsNone(validate_context_length(None))
        self.assertEqual(validate_context_length(2048), 2048)
        self.assertEqual(validate_context_length(32768), 32768)
        self.assertEqual(validate_context_length(131072), 131072)

        for bad_ctx in (1024, 0, -1, 262144, True, False, "32768", 32768.5):
            with self.assertRaises(ValidationError, msg=f"Should reject context_length={bad_ctx!r}"):
                validate_context_length(bad_ctx)

    def test_system_ai_ops_uses_shell_false_and_ps_fallback(self) -> None:
        ops = SystemAIOps(use_lms_api=False)
        with mock.patch(
            "backend.modules.system_ai.subprocess.run",
            return_value=mock.Mock(returncode=0, stdout="ok", stderr=""),
        ) as m_run:
            ops.run_lms_server_action("/mock/lms", "start")
            self.assertEqual(m_run.call_args[0][0], ["/mock/lms", "server", "start"])
            self.assertIs(m_run.call_args[1]["shell"], False)

            ops.run_lms_load_model("/mock/lms", "qwen/qwen3.5-9b", context_length=32768)
            self.assertEqual(
                m_run.call_args[0][0],
                ["/mock/lms", "load", "qwen/qwen3.5-9b", "--yes", "--context-length", "32768"],
            )
            self.assertIs(m_run.call_args[1]["shell"], False)

            ops.run_lms_unload_model("/mock/lms", unload_all=True)
            self.assertEqual(m_run.call_args[0][0], ["/mock/lms", "unload", "--all"])
            self.assertIs(m_run.call_args[1]["shell"], False)

            ops.run_lms_unload_model("/mock/lms", model_key="qwen/qwen3.5-9b", unload_all=False)
            self.assertEqual(m_run.call_args[0][0], ["/mock/lms", "unload", "qwen/qwen3.5-9b"])
            self.assertIs(m_run.call_args[1]["shell"], False)

        # Fallback to plain-text `lms ps` when `lms ps --json` fails
        def _fake_ps(argv: List[str], **kwargs: Any) -> Any:
            self.assertIs(kwargs.get("shell"), False)
            if argv == ["/mock/lms", "ps", "--json"]:
                return mock.Mock(returncode=1, stdout="", stderr="unknown option --json")
            if argv == ["/mock/lms", "ps"]:
                return mock.Mock(returncode=0, stdout="Identifier: qwen/qwen3.5-9b\n", stderr="")
            raise AssertionError(f"Unexpected argv: {argv}")

        with mock.patch("backend.modules.system_ai.subprocess.run", side_effect=_fake_ps):
            loaded, err = ops.list_loaded_models("/mock/lms")
            self.assertIsNone(err)
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0]["identifier"], "qwen/qwen3.5-9b")

        # Timeout handling in _run_cmd
        with mock.patch(
            "backend.modules.system_ai.subprocess.run",
            side_effect=subprocess.TimeoutExpired(cmd=["/mock/lms"], timeout=10),
        ):
            res = ops.run_lms_server_action("/mock/lms", "stop")
            self.assertFalse(res["success"])
            self.assertTrue(res["timed_out"])

    def test_module_source_isolation_no_cross_imports(self) -> None:
        def _imported_names(file_path: Path) -> List[str]:
            tree = ast.parse(file_path.read_text(encoding="utf-8"))
            names: List[str] = []
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names.extend(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom):
                    if node.module:
                        names.append(node.module)
                    names.extend(alias.name for alias in node.names)
            return names

        gs_imports = _imported_names(REPO_ROOT / "backend" / "modules" / "game_storage.py")
        ai_imports = _imported_names(REPO_ROOT / "backend" / "modules" / "system_ai.py")
        self.assertFalse(any("system_ai" in name for name in gs_imports))
        self.assertFalse(any("game_storage" in name for name in ai_imports))


class SystemAIHTTPTestCase(unittest.TestCase):
    """End-to-end HTTP tests for /api/modules/system-ai/* with mocked SystemAIOps."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp_dir.name)
        self.config_file = self.root / "config.json"
        self.opencode_file = self.root / "opencode.json"
        self.secret_token = "sk-super-secret-do-not-leak-987654"
        self.opencode_file.write_text(
            json.dumps(
                {
                    "provider": {
                        "lmstudio": {
                            "options": {
                                "apiKey": self.secret_token,
                                "baseURL": "http://127.0.0.1:1234/v1",
                            }
                        }
                    }
                }
            ),
            encoding="utf-8",
        )

        self.env_patcher = mock.patch.dict(
            os.environ,
            {"MAC_CONTROL_CONFIG": str(self.config_file)},
            clear=False,
        )
        self.env_patcher.start()

        self.config_store = ConfigStore()
        seed_sample_storage(self.config_store)
        self.fake_game_ops = FakeSystemOps()
        self.fake_ai_ops = FakeSystemAIOps(opencode_config_path=str(self.opencode_file))

        self.app = MacControlApp(
            config_store=self.config_store,
            system_ops=self.fake_game_ops,
            system_ai_ops=self.fake_ai_ops,
            web_dir=self.root / "web_missing",
            # Functional tests mutate fake state between GETs; caching is covered in test_performance.py.
            overview_cache_ttl_sec=0.0,
        )
        self.server = create_server(host="127.0.0.1", port=0, app=self.app, quiet=True)
        self.host, self.port = self.server.server_address[:2]
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.env_patcher.stop()
        self.tmp_dir.cleanup()

    def request_raw(
        self,
        method: str,
        path: str,
        body: Optional[bytes] = None,
        headers: Optional[Dict[str, str]] = None,
        auto_content_type: bool = True,
    ) -> Tuple[int, Dict[str, str], bytes]:
        conn = http.client.HTTPConnection(self.host, self.port, timeout=5)
        try:
            req_headers = dict(headers or {})
            if (
                auto_content_type
                and body is not None
                and not any(k.lower() == "content-type" for k in req_headers)
            ):
                req_headers["Content-Type"] = "application/json"
            conn.request(method, path, body=body, headers=req_headers)
            resp = conn.getresponse()
            raw = resp.read()
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, resp_headers, raw
        finally:
            conn.close()

    def request_json(
        self,
        method: str,
        path: str,
        payload: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> Tuple[int, Dict[str, Any]]:
        encoded = json.dumps(payload).encode("utf-8") if payload is not None else None
        status, _, raw = self.request_raw(method, path, body=encoded, headers=headers)
        return status, json.loads(raw.decode("utf-8"))

    # ------------------------------------------------------------------
    # 1. Overview & OpenCode secret non-leakage
    # ------------------------------------------------------------------
    def test_overview_returns_system_lms_and_opencode_without_leaking_secrets(self) -> None:
        st, _, raw = self.request_raw("GET", "/api/modules/system-ai/overview")
        self.assertEqual(st, 200)
        raw_text = raw.decode("utf-8")
        # Secret key inside opencode.json MUST NEVER appear in API response!
        self.assertNotIn(self.secret_token, raw_text)
        self.assertNotIn("apiKey", raw_text)

        data = json.loads(raw_text)
        self.assertTrue(data["ok"])
        self.assertEqual(data["system"]["hostname"], "test-mac-mini.local")
        self.assertEqual(data["system"]["cpu"]["chip"], "Apple M4")
        self.assertEqual(data["system"]["cpu"]["cores"], 10)
        self.assertEqual(data["system"]["cpu"]["load_avg"], {"1m": 1.25, "5m": 1.5, "15m": 1.75})
        self.assertEqual(data["system"]["memory"]["total_bytes"], 17179869184)
        self.assertEqual(data["system"]["memory"]["pressure_level"], "normal")
        self.assertEqual(data["system"]["uptime_human"], "1d 1h 1m")

        self.assertTrue(data["lms"]["installed"])
        self.assertFalse(data["lms"]["server"]["running"])
        self.assertEqual(len(data["lms"]["installed_models"]), 1)
        self.assertEqual(data["lms"]["installed_models"][0]["model_key"], "qwen/qwen3.5-9b")
        self.assertEqual(data["lms"]["loaded_models"], [])

        self.assertTrue(data["opencode"]["exists"])
        self.assertTrue(data["opencode"]["readable"])
        self.assertTrue(data["opencode"]["valid_json"])
        self.assertEqual(
            set(data["opencode"].keys()),
            {"config_path", "exists", "readable", "valid_json"},
        )

    def test_opencode_missing_and_invalid_json_handled_cleanly(self) -> None:
        self.opencode_file.unlink()
        st1, data1 = self.request_json("GET", "/api/modules/system-ai/overview")
        self.assertEqual(st1, 200)
        self.assertFalse(data1["opencode"]["exists"])
        self.assertIsNone(data1["opencode"]["valid_json"])

        self.opencode_file.write_text("{broken-json", encoding="utf-8")
        st2, data2 = self.request_json("GET", "/api/modules/system-ai/overview")
        self.assertEqual(st2, 200)
        self.assertTrue(data2["opencode"]["exists"])
        self.assertTrue(data2["opencode"]["readable"])
        self.assertFalse(data2["opencode"]["valid_json"])

    # ------------------------------------------------------------------
    # 2. LMS Server start / stop
    # ------------------------------------------------------------------
    def test_lms_server_start_stop_and_action_validation(self) -> None:
        st_start, data_start = self.request_json(
            "POST", "/api/modules/system-ai/lms/server", {"action": "start"}
        )
        self.assertEqual(st_start, 200)
        self.assertTrue(data_start["executed"])
        self.assertTrue(data_start["server"]["running"])
        self.assertEqual(data_start["server"]["port"], 1234)

        st_stop, data_stop = self.request_json(
            "POST", "/api/modules/system-ai/lms/server", {"action": "stop"}
        )
        self.assertEqual(st_stop, 200)
        self.assertFalse(data_stop["server"]["running"])
        self.assertEqual(self.fake_ai_ops.calls, [("server", "start"), ("server", "stop")])

        for bad_action in ("restart", "status", "--help", "", 123, None):
            st_bad, err_bad = self.request_json(
                "POST", "/api/modules/system-ai/lms/server", {"action": bad_action}
            )
            self.assertEqual(st_bad, 400, f"Expected 400 for action={bad_action!r}")
            self.assertEqual(err_bad["error"]["code"], "invalid_action")

    # ------------------------------------------------------------------
    # 3. LMS Model load / unload + Security Guards
    # ------------------------------------------------------------------
    def test_lms_model_load_unload_and_security_guards(self) -> None:
        # Valid load with context_length
        st_load, data_load = self.request_json(
            "POST",
            "/api/modules/system-ai/lms/model",
            {
                "action": "load",
                "model_key": "qwen/qwen3.5-9b",
                "context_length": 32768,
            },
        )
        self.assertEqual(st_load, 200)
        self.assertTrue(data_load["executed"])
        self.assertEqual(data_load["model_key"], "qwen/qwen3.5-9b")
        self.assertEqual(data_load["context_length"], 32768)
        self.assertEqual(len(data_load["loaded_models"]), 1)

        # Valid single unload of loaded model
        st_un, data_un = self.request_json(
            "POST",
            "/api/modules/system-ai/lms/model",
            {"action": "unload", "model_key": "qwen/qwen3.5-9b"},
        )
        self.assertEqual(st_un, 200)
        self.assertEqual(data_un["loaded_models"], [])

        # Unload model that is NOT currently loaded -> 409 model_not_loaded
        st_not_loaded, err_nl = self.request_json(
            "POST",
            "/api/modules/system-ai/lms/model",
            {"action": "unload", "model_key": "qwen/qwen3.5-9b"},
        )
        self.assertEqual(st_not_loaded, 409)
        self.assertEqual(err_nl["error"]["code"], "model_not_loaded")

        # Load installed variant key, then unload --all
        st_var, _ = self.request_json(
            "POST",
            "/api/modules/system-ai/lms/model",
            {"action": "load", "model_key": "qwen/qwen3.5-9b@4bit"},
        )
        self.assertEqual(st_var, 200)

        st_all, data_all = self.request_json(
            "POST",
            "/api/modules/system-ai/lms/model",
            {"action": "unload", "all": True},
        )
        self.assertEqual(st_all, 200)
        self.assertTrue(data_all["all"])
        self.assertEqual(data_all["loaded_models"], [])

        # Flag injection & whitespace/control chars blocked -> 400 invalid_model_key
        for bad_key in ("--all", "-y", "--gpu=max", "qwen/qwen3.5-9b --ttl 1", "qwen\x00bad"):
            st_inj, err_inj = self.request_json(
                "POST",
                "/api/modules/system-ai/lms/model",
                {"action": "load", "model_key": bad_key},
            )
            self.assertEqual(st_inj, 400, f"Expected 400 for model_key={bad_key!r}")
            self.assertEqual(err_inj["error"]["code"], "invalid_model_key")

        # Uninstalled model key rejected -> 400 model_not_installed
        st_uninst, err_uninst = self.request_json(
            "POST",
            "/api/modules/system-ai/lms/model",
            {"action": "load", "model_key": "evil/uninstalled-model"},
        )
        self.assertEqual(st_uninst, 400)
        self.assertEqual(err_uninst["error"]["code"], "model_not_installed")

        # Invalid context_length rejected -> 400 invalid_context_length
        for bad_ctx in (512, 2047, 131073, True, "32768"):
            st_ctx, err_ctx = self.request_json(
                "POST",
                "/api/modules/system-ai/lms/model",
                {
                    "action": "load",
                    "model_key": "qwen/qwen3.5-9b",
                    "context_length": bad_ctx,
                },
            )
            self.assertEqual(st_ctx, 400)
            self.assertEqual(err_ctx["error"]["code"], "invalid_context_length")

        # Ambiguous unload (both all=true and model_key) -> 400 invalid_input
        st_amb, err_amb = self.request_json(
            "POST",
            "/api/modules/system-ai/lms/model",
            {"action": "unload", "all": True, "model_key": "qwen/qwen3.5-9b"},
        )
        self.assertEqual(st_amb, 400)
        self.assertEqual(err_amb["error"]["code"], "invalid_input")

    # ------------------------------------------------------------------
    # 4. lms not installed, timeout, and failure modes
    # ------------------------------------------------------------------
    def test_lms_not_installed_and_timeout_handling(self) -> None:
        self.fake_ai_ops.lms_installed = False

        st_ov, data_ov = self.request_json("GET", "/api/modules/system-ai/overview")
        self.assertEqual(st_ov, 200)
        self.assertFalse(data_ov["lms"]["installed"])
        self.assertEqual(data_ov["lms"]["server"]["status_text"], "unavailable")
        self.assertEqual(data_ov["system"]["cpu"]["chip"], "Apple M4")

        st_srv, err_srv = self.request_json(
            "POST", "/api/modules/system-ai/lms/server", {"action": "start"}
        )
        self.assertEqual(st_srv, 503)
        self.assertEqual(err_srv["error"]["code"], "lms_not_installed")

        st_mod, err_mod = self.request_json(
            "POST",
            "/api/modules/system-ai/lms/model",
            {"action": "load", "model_key": "qwen/qwen3.5-9b"},
        )
        self.assertEqual(st_mod, 503)
        self.assertEqual(err_mod["error"]["code"], "lms_not_installed")

        # Re-enable lms and test timeouts -> overview 200 with errors, actions 504 lms_timeout
        self.fake_ai_ops.lms_installed = True
        self.fake_ai_ops.force_timeout_on = "ls"
        st_ov_to, data_ov_to = self.request_json("GET", "/api/modules/system-ai/overview")
        self.assertEqual(st_ov_to, 200)
        self.assertTrue(data_ov_to["lms"]["errors"])

        self.fake_ai_ops.force_timeout_on = "server"
        st_srv_to, err_srv_to = self.request_json(
            "POST", "/api/modules/system-ai/lms/server", {"action": "start"}
        )
        self.assertEqual(st_srv_to, 504)
        self.assertEqual(err_srv_to["error"]["code"], "lms_timeout")

        self.fake_ai_ops.force_timeout_on = "load"
        st_load_to, err_load_to = self.request_json(
            "POST",
            "/api/modules/system-ai/lms/model",
            {"action": "load", "model_key": "qwen/qwen3.5-9b"},
        )
        self.assertEqual(st_load_to, 504)
        self.assertEqual(err_load_to["error"]["code"], "lms_timeout")

        self.fake_ai_ops.force_timeout_on = None
        self.fake_ai_ops.force_failure_on = "server"
        st_srv_fail, err_srv_fail = self.request_json(
            "POST", "/api/modules/system-ai/lms/server", {"action": "start"}
        )
        self.assertEqual(st_srv_fail, 500)
        self.assertEqual(err_srv_fail["error"]["code"], "lms_command_failed")

    # ------------------------------------------------------------------
    # 5. Core HTTP Security Inheritance (CSRF / Host / Origin / IP)
    # ------------------------------------------------------------------
    def test_system_ai_inherits_csrf_host_origin_and_ip_guards(self) -> None:
        payload = json.dumps({"action": "start"}).encode("utf-8")

        # Cross-origin blocked -> 403
        st_o, _, raw_o = self.request_raw(
            "POST",
            "/api/modules/system-ai/lms/server",
            body=payload,
            headers={
                "Host": f"127.0.0.1:{self.port}",
                "Origin": "https://evil.attacker.example",
                "Content-Type": "application/json",
            },
        )
        self.assertEqual(st_o, 403)
        self.assertEqual(json.loads(raw_o.decode("utf-8"))["error"]["code"], "origin_forbidden")

        # DNS rebinding Host blocked -> 403
        st_h, _, raw_h = self.request_raw(
            "GET",
            "/api/modules/system-ai/overview",
            headers={"Host": f"evil.attacker.example:{self.port}"},
        )
        self.assertEqual(st_h, 403)
        self.assertEqual(json.loads(raw_h.decode("utf-8"))["error"]["code"], "host_forbidden")

        # Simple-request text/plain blocked -> 415
        st_ct, _, raw_ct = self.request_raw(
            "POST",
            "/api/modules/system-ai/lms/server",
            body=payload,
            headers={"Content-Type": "text/plain"},
            auto_content_type=False,
        )
        self.assertEqual(st_ct, 415)
        self.assertEqual(
            json.loads(raw_ct.decode("utf-8"))["error"]["code"],
            "unsupported_media_type",
        )

        # Forbidden client IP blocked -> 403
        with mock.patch("backend.server.is_allowed_ip", return_value=False):
            st_ip, data_ip = self.request_json("GET", "/api/modules/system-ai/overview")
            self.assertEqual(st_ip, 403)
            self.assertEqual(data_ip["error"]["code"], "client_ip_forbidden")

    # ------------------------------------------------------------------
    # 6. Bidirectional Module 1 / Module 2 Isolation
    # ------------------------------------------------------------------
    def test_module_1_and_2_disable_independently(self) -> None:
        # Disable Module 1 (game_storage) -> Module 2 (system_ai) stays 100% operational
        self.config_store.set_module_enabled("game_storage", False)
        self.app.reload_modules()

        st_gs, err_gs = self.request_json("GET", "/api/modules/game-storage/overview")
        self.assertEqual(st_gs, 503)
        self.assertEqual(err_gs["error"]["code"], "module_disabled")

        st_ai, data_ai = self.request_json("GET", "/api/modules/system-ai/overview")
        self.assertEqual(st_ai, 200)
        self.assertTrue(data_ai["ok"])

        # Re-enable Module 1, disable Module 2 -> Module 1 stays 100% operational
        self.config_store.set_module_enabled("game_storage", True)
        self.config_store.set_module_enabled("system_ai", False)
        self.app.reload_modules()

        st_ai2, err_ai2 = self.request_json("GET", "/api/modules/system-ai/overview")
        self.assertEqual(st_ai2, 503)
        self.assertEqual(err_ai2["error"]["code"], "module_disabled")

        st_gs2, data_gs2 = self.request_json("GET", "/api/modules/game-storage/overview")
        self.assertEqual(st_gs2, 200)
        self.assertTrue(data_gs2["ok"])


if __name__ == "__main__":
    unittest.main()
