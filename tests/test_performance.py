"""Regression tests for backend performance/memory optimizations.

Covers: TTL + single-flight overview caches and their invalidation on mutations, bounded
directory size cache eviction, LM Studio REST-API-first lookups with `lms` CLI fallback and
CLI result caching, and once-per-process static system info / in-process metrics fallback.

No real `lms start/stop/load/unload` or `diskutil eject` is ever executed: every subprocess
call is mocked and the HTTP API is either mocked or served by a local stub server.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock

from backend.cache import BoundedTTLCache, TTLSingleFlightCache
from backend.config import ConfigStore
from tests.fixtures import seed_sample_storage
from backend.modules import system_ai as system_ai_mod
from backend.modules.game_storage import GameStorageModule
from backend.modules.system_ai import (
    SystemAIModule,
    SystemAIOps,
    normalize_api_installed_model,
    normalize_api_loaded_model,
    validate_lms_api_models_payload,
)
from backend.server import MacControlApp
from tests.test_backend import FakeSystemOps
from tests.test_system_ai import FakeSystemAIOps


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _completed(stdout: str = "", returncode: int = 0, stderr: str = "") -> Any:
    return mock.Mock(returncode=returncode, stdout=stdout, stderr=stderr)


LMS_LS_JSON = json.dumps(
    [
        {
            "type": "llm",
            "modelKey": "qwen/qwen3.5-9b",
            "displayName": "Qwen3.5 9B",
            "sizeBytes": 5977257833,
            "variants": ["qwen/qwen3.5-9b@4bit"],
            "selectedVariant": "qwen/qwen3.5-9b@4bit",
            "maxContextLength": 262144,
        }
    ]
)

API_V0_MODELS = {
    "object": "list",
    "data": [
        {
            "id": "qwen/qwen3.5-9b",
            "object": "model",
            "type": "vlm",
            "publisher": "qwen",
            "arch": "qwen3_5",
            "quantization": "4bit",
            "state": "loaded",
            "max_context_length": 262144,
            "loaded_context_length": 32768,
        },
        {
            "id": "text-embedding-nomic-embed-text-v1.5",
            "object": "model",
            "type": "embeddings",
            "state": "not-loaded",
            "max_context_length": 2048,
        },
    ],
}


# ----------------------------------------------------------------------
# Cache primitives
# ----------------------------------------------------------------------
class CachePrimitivesTestCase(unittest.TestCase):
    def test_ttl_cache_hit_expiry_and_invalidate(self) -> None:
        clock = FakeClock()
        cache = TTLSingleFlightCache(5.0, clock=clock)
        calls: List[int] = []

        def compute() -> Dict[str, Any]:
            calls.append(1)
            return {"n": len(calls), "nested": {"x": 1}}

        first = cache.get_or_compute("k", compute)
        self.assertEqual(first["n"], 1)
        clock.now += 4.9
        second = cache.get_or_compute("k", compute)
        self.assertEqual(second["n"], 1)
        self.assertEqual(len(calls), 1)
        # Returned values are copies: mutating them must not poison the cache.
        second["nested"]["x"] = 999
        self.assertEqual(cache.get_or_compute("k", compute)["nested"]["x"], 1)

        clock.now += 0.2  # past TTL
        self.assertEqual(cache.get_or_compute("k", compute)["n"], 2)
        cache.invalidate()
        self.assertEqual(cache.get_or_compute("k", compute)["n"], 3)
        self.assertEqual(cache.hits, 2)
        self.assertEqual(cache.misses, 3)

    def test_ttl_zero_disables_caching(self) -> None:
        cache = TTLSingleFlightCache(0.0)
        calls: List[int] = []
        for _ in range(3):
            cache.get_or_compute("k", lambda: calls.append(1) or len(calls))
        self.assertEqual(len(calls), 3)

    def test_single_flight_coalesces_concurrent_misses(self) -> None:
        cache = TTLSingleFlightCache(10.0)
        calls: List[int] = []
        gate = threading.Event()
        results: List[Any] = []

        def slow_compute() -> Dict[str, int]:
            calls.append(1)
            gate.wait(2)
            return {"value": 42}

        threads = [
            threading.Thread(target=lambda: results.append(cache.get_or_compute("k", slow_compute)))
            for _ in range(8)
        ]
        for t in threads:
            t.start()
        time.sleep(0.1)
        gate.set()
        for t in threads:
            t.join(3)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(results), 8)
        self.assertTrue(all(r == {"value": 42} for r in results))

    def test_invalidate_during_compute_does_not_store_stale_value(self) -> None:
        cache = TTLSingleFlightCache(10.0)
        state = {"v": "old"}

        def compute() -> str:
            value = state["v"]
            # A mutation + invalidation lands while this (stale) computation is in flight.
            state["v"] = "new"
            cache.invalidate()
            return value

        self.assertEqual(cache.get_or_compute("k", compute), "old")
        self.assertEqual(len(cache), 0)
        self.assertEqual(cache.get_or_compute("k", lambda: state["v"]), "new")

    def test_exceptions_are_not_cached(self) -> None:
        cache = TTLSingleFlightCache(10.0)

        def boom() -> Any:
            raise RuntimeError("fail")

        with self.assertRaises(RuntimeError):
            cache.get_or_compute("k", boom)
        self.assertEqual(cache.get_or_compute("k", lambda: 7), 7)

    def test_bounded_cache_lru_eviction_and_expiry_purge(self) -> None:
        clock = FakeClock()
        cache = BoundedTTLCache(60.0, max_entries=3, retain_sec=120.0, clock=clock)
        for i in range(5):
            cache.set(f"/p{i}", {"i": i})
        self.assertEqual(len(cache), 3)
        self.assertEqual(sorted(cache.keys()), ["/p2", "/p3", "/p4"])

        cache.get_entry("/p2")  # touch -> most recently used
        cache.set("/p5", {"i": 5})
        self.assertIn("/p2", cache)
        self.assertNotIn("/p3", cache)

        clock.now += 61  # expired but still retained as stale fallback
        entry = cache.get_entry("/p2")
        self.assertIsNotNone(entry)
        self.assertFalse(cache.is_fresh(entry))
        clock.now += 60  # beyond retain window -> purged on next write
        cache.set("/fresh", {"i": 6})
        self.assertEqual(list(cache.keys()), ["/fresh"])


# ----------------------------------------------------------------------
# Module-level caching behaviour
# ----------------------------------------------------------------------
class _TempConfigMixin:
    def _setup_config(self) -> ConfigStore:
        self.tmp_dir = tempfile.TemporaryDirectory()
        cfg_path = Path(self.tmp_dir.name) / "config.json"
        self.env_patcher = mock.patch.dict(os.environ, {"MAC_CONTROL_CONFIG": str(cfg_path)}, clear=False)
        self.env_patcher.start()
        store = ConfigStore()
        seed_sample_storage(store)
        return store

    def _teardown_config(self) -> None:
        self.env_patcher.stop()
        self.tmp_dir.cleanup()


class GameStorageCachingTestCase(_TempConfigMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.config_store = self._setup_config()
        self.fake_ops = FakeSystemOps()
        self.ps_calls = 0
        original = self.fake_ops.list_running_processes

        def counting() -> List[Dict[str, Any]]:
            self.ps_calls += 1
            return original()

        self.fake_ops.list_running_processes = counting  # type: ignore[assignment]
        self.app = MacControlApp(
            config_store=self.config_store,
            system_ops=self.fake_ops,
            web_dir=Path(self.tmp_dir.name) / "web_missing",
            overview_cache_ttl_sec=30.0,
        )

    def tearDown(self) -> None:
        self._teardown_config()

    def _overview(self, query: Optional[Dict[str, List[str]]] = None) -> Dict[str, Any]:
        st, data = self.app.handle_api_request("GET", "/api/modules/game-storage/overview", query or {}, None)
        self.assertEqual(st, 200)
        return data

    def test_overview_cache_hit_and_refresh_bypass(self) -> None:
        first = self._overview()
        second = self._overview()
        self.assertEqual(first, second)
        self.assertEqual(self.ps_calls, 1)

        self._overview({"refresh_sizes": ["true"]})
        self.assertEqual(self.ps_calls, 2)
        # include_sizes variants are cached under separate keys.
        self._overview({"include_sizes": ["false"]})
        self.assertEqual(self.ps_calls, 3)

    def test_mutations_invalidate_overview_cache(self) -> None:
        before = self._overview()
        app_ids = [a["id"] for a in before["apps"]]
        self.assertIn("sample-wine-game", app_ids)

        st, _ = self.app.handle_api_request(
            "DELETE", "/api/modules/game-storage/apps/sample-wine-game", {}, None
        )
        self.assertEqual(st, 200)
        after = self._overview()
        self.assertNotIn("sample-wine-game", [a["id"] for a in after["apps"]])
        self.assertEqual(self.ps_calls, 2)

        # Failed mutations also invalidate (state may have partially changed).
        with self.assertRaises(Exception):
            self.app.handle_api_request("DELETE", "/api/modules/game-storage/apps/does-not-exist", {}, None)
        self._overview()
        self.assertEqual(self.ps_calls, 3)

    def test_size_cache_bounded_with_eviction(self) -> None:
        module = GameStorageModule(
            self.config_store,
            self.fake_ops,
            size_cache_ttl_sec=60.0,
            size_cache_max_entries=4,
        )
        for i in range(10):
            module._get_cached_dir_stats(f"/Volumes/test/dir{i}")
        self.assertEqual(len(module._dir_size_cache), 4)
        self.assertEqual(
            sorted(module._dir_size_cache.keys()),
            [f"/Volumes/test/dir{i}" for i in range(6, 10)],
        )
        # Fresh hit does not rescan; invalidation drops the entry.
        calls_before = len(self.fake_ops.dir_stats_calls)
        module._get_cached_dir_stats("/Volumes/test/dir9")
        self.assertEqual(len(self.fake_ops.dir_stats_calls), calls_before)
        module._invalidate_size_cache("/Volumes/test/dir9")
        self.assertNotIn("/Volumes/test/dir9", module._dir_size_cache)


class SystemAICachingTestCase(_TempConfigMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.config_store = self._setup_config()
        self.fake_ai = FakeSystemAIOps(opencode_config_path=str(Path(self.tmp_dir.name) / "oc.json"))
        self.resource_calls = 0
        original = self.fake_ai.get_system_resources

        def counting() -> Dict[str, Any]:
            self.resource_calls += 1
            time.sleep(0.05)  # widen the race window for the single-flight test
            return original()

        self.fake_ai.get_system_resources = counting  # type: ignore[assignment]
        self.module = SystemAIModule(self.config_store, ai_ops=self.fake_ai, overview_cache_ttl_sec=30.0)

    def tearDown(self) -> None:
        self._teardown_config()

    def _overview(self) -> Dict[str, Any]:
        st, data = self.module.handle_request("GET", "overview", {}, None)
        self.assertEqual(st, 200)
        return data

    def test_overview_ttl_cache_hit(self) -> None:
        a = self._overview()
        b = self._overview()
        self.assertEqual(a, b)
        self.assertEqual(self.resource_calls, 1)

    def test_overview_single_flight_under_concurrency(self) -> None:
        results: List[Dict[str, Any]] = []
        threads = [threading.Thread(target=lambda: results.append(self._overview())) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(3)
        self.assertEqual(len(results), 6)
        self.assertEqual(self.resource_calls, 1)

    def test_post_actions_invalidate_overview_cache(self) -> None:
        self.assertFalse(self._overview()["lms"]["server"]["running"])
        st, res = self.module.handle_request("POST", "lms/server", {}, {"action": "start"})
        self.assertEqual(st, 200)
        self.assertTrue(res["server"]["running"])
        self.assertTrue(self._overview()["lms"]["server"]["running"])
        self.assertEqual(self.resource_calls, 2)

        st, _ = self.module.handle_request(
            "POST", "lms/model", {}, {"action": "load", "model_key": "qwen/qwen3.5-9b"}
        )
        self.assertEqual(st, 200)
        self.assertEqual(self._overview()["summary"]["loaded_models_count"], 1)

        st, _ = self.module.handle_request("POST", "lms/model", {}, {"action": "unload", "all": True})
        self.assertEqual(st, 200)
        self.assertEqual(self._overview()["summary"]["loaded_models_count"], 0)

        # Rejected (validation error) mutation still invalidates.
        before = self.resource_calls
        with self.assertRaises(Exception):
            self.module.handle_request("POST", "lms/server", {}, {"action": "restart"})
        self._overview()
        self.assertEqual(self.resource_calls, before + 1)


# ----------------------------------------------------------------------
# SystemAIOps: HTTP API first, CLI fallback, CLI caching, static info
# ----------------------------------------------------------------------
class _StubLMStudioHandler(BaseHTTPRequestHandler):
    payload: Dict[str, Any] = API_V0_MODELS
    hits: List[str] = []

    def do_GET(self) -> None:  # noqa: N802
        type(self).hits.append(self.path)
        if self.path == "/api/v0/models":
            body = json.dumps(type(self).payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args: Any) -> None:
        pass


class _OpenAICompatHandler(BaseHTTPRequestHandler):
    """A non-LM Studio OpenAI-compatible server: `/v1/models` works, `/api/v0/models` is 404."""

    hits: List[str] = []

    def do_GET(self) -> None:  # noqa: N802
        type(self).hits.append(self.path)
        if self.path == "/v1/models":
            body = json.dumps({"object": "list", "data": [{"id": "gpt-oss", "object": "model"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args: Any) -> None:
        pass


class _LookalikeV0Handler(BaseHTTPRequestHandler):
    """Answers `/api/v0/models` with an OpenAI-style list lacking LM Studio's `state`/`type` fields."""

    def do_GET(self) -> None:  # noqa: N802
        body = json.dumps({"object": "list", "data": [{"id": "some-model", "object": "model"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:
        pass


class _NotLMStudioHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        body = b"<html>hello</html>"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:
        pass


def _fail_subprocess(argv: List[str], **kwargs: Any) -> Any:
    raise AssertionError(f"Unexpected subprocess spawn: {argv}")


class SystemAIOpsLmsApiTestCase(unittest.TestCase):
    def _serve(self, handler: type) -> Tuple[HTTPServer, int]:
        srv = HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv, srv.server_address[1]

    def test_normalize_api_loaded_model_matches_cli_schema(self) -> None:
        index = {"qwen/qwen3.5-9b": {"model_key": "qwen/qwen3.5-9b", "display_name": "Qwen3.5 9B", "size_bytes": 5}}
        norm = normalize_api_loaded_model(API_V0_MODELS["data"][0], index)
        self.assertEqual(
            norm,
            {
                "identifier": "qwen/qwen3.5-9b",
                "model_key": "qwen/qwen3.5-9b",
                "display_name": "Qwen3.5 9B",
                "type": "llm",
                "status": "loaded",
                "context_length": 32768,
                "size_bytes": 5,
                "ttl_seconds": None,
            },
        )
        self.assertIsNone(normalize_api_loaded_model(API_V0_MODELS["data"][1], index))
        self.assertIsNone(normalize_api_loaded_model({"id": "-rf", "state": "loaded"}, index))

    def test_normalize_api_installed_model_matches_ls_schema(self) -> None:
        from backend.modules.system_ai import normalize_installed_model

        ref_keys = set(normalize_installed_model(json.loads(LMS_LS_JSON)[0]).keys())  # type: ignore[arg-type]
        bare = normalize_api_installed_model(API_V0_MODELS["data"][0])
        self.assertIsNotNone(bare)
        assert bare is not None
        self.assertEqual(set(bare.keys()), ref_keys)
        self.assertEqual(bare["model_key"], "qwen/qwen3.5-9b")
        self.assertEqual(bare["type"], "llm")
        self.assertTrue(bare["vision"])
        self.assertEqual(bare["max_context_length"], 262144)
        self.assertEqual(bare["variants"], [])
        emb = normalize_api_installed_model(API_V0_MODELS["data"][1])
        assert emb is not None
        self.assertEqual(emb["type"], "embedding")
        # A prior `lms ls` snapshot enriches the entry with CLI-only fields.
        snapshot = normalize_installed_model(json.loads(LMS_LS_JSON)[0])
        enriched = normalize_api_installed_model(API_V0_MODELS["data"][0], {"qwen/qwen3.5-9b": snapshot})  # type: ignore[dict-item]
        self.assertEqual(enriched, snapshot)
        self.assertIsNone(normalize_api_installed_model({"id": "--all", "state": "not-loaded"}))

    def test_validate_lms_api_payload_strict(self) -> None:
        self.assertEqual(validate_lms_api_models_payload(API_V0_MODELS), API_V0_MODELS["data"])
        self.assertEqual(validate_lms_api_models_payload({"object": "list", "data": []}), [])
        bad_payloads = [
            None,
            [],
            "html",
            {"data": API_V0_MODELS["data"]},  # missing object=list envelope
            {"object": "list", "data": {}},
            {"object": "list", "data": [{"id": "x", "object": "model"}]},  # OpenAI style: no state/type
            {"object": "list", "data": [{"id": "x", "object": "model", "type": "llm"}]},
            {"object": "list", "data": [{"id": "x", "object": "model", "state": "loaded"}]},
            {"object": "list", "data": [{"id": "", "object": "model", "state": "loaded", "type": "llm"}]},
            {"object": "list", "data": [{"id": "x", "object": "engine", "state": "loaded", "type": "llm"}]},
            {"object": "list", "data": [API_V0_MODELS["data"][0], "junk"]},
        ]
        for bad in bad_payloads:
            self.assertIsNone(validate_lms_api_models_payload(bad), msg=repr(bad))

    def test_rest_api_populates_installed_models_without_lms_ls(self) -> None:
        _StubLMStudioHandler.hits = []
        _, port = self._serve(_StubLMStudioHandler)
        ops = SystemAIOps(lms_binary="/mock/lms", lms_api_port=port)
        with mock.patch.object(ops, "_run_cmd", side_effect=_fail_subprocess), mock.patch(
            "backend.modules.system_ai.subprocess.run", side_effect=_fail_subprocess
        ):
            for _ in range(3):
                installed, ls_err = ops.list_installed_models("/mock/lms")
                loaded, ps_err = ops.list_loaded_models("/mock/lms")
                ops.invalidate_caches()
        self.assertIsNone(ls_err)
        self.assertIsNone(ps_err)
        self.assertEqual(
            [m["model_key"] for m in installed],
            ["qwen/qwen3.5-9b", "text-embedding-nomic-embed-text-v1.5"],
        )
        self.assertEqual([m["identifier"] for m in loaded], ["qwen/qwen3.5-9b"])
        self.assertEqual(ops.spawn_count, 0)

    def test_rest_api_installed_uses_cli_snapshot_for_enrichment(self) -> None:
        _, port = self._serve(_StubLMStudioHandler)
        ops = SystemAIOps(lms_binary="/mock/lms", lms_api_port=port)
        # Server was OFF earlier: one `lms ls` ran and left a snapshot.
        with mock.patch.object(ops, "probe_lms_api", return_value=None), mock.patch(
            "backend.modules.system_ai.subprocess.run", return_value=_completed(LMS_LS_JSON)
        ):
            cli_models, _ = ops.list_installed_models("/mock/lms")
        ops.invalidate_caches()
        with mock.patch("backend.modules.system_ai.subprocess.run", side_effect=_fail_subprocess):
            api_models, err = ops.list_installed_models("/mock/lms")
            loaded, _ = ops.list_loaded_models("/mock/lms")
        self.assertIsNone(err)
        self.assertEqual(api_models[0], cli_models[0])
        self.assertEqual(api_models[0]["variants"], ["qwen/qwen3.5-9b@4bit"])
        self.assertEqual(loaded[0]["display_name"], "Qwen3.5 9B")
        self.assertEqual(loaded[0]["size_bytes"], 5977257833)

    def test_rest_api_failure_falls_back_to_cached_lms_ls(self) -> None:
        ops = SystemAIOps(lms_binary="/mock/lms")
        with mock.patch.object(ops, "_http_get_json", return_value=(None, None)), mock.patch(
            "backend.modules.system_ai.subprocess.run", return_value=_completed(LMS_LS_JSON)
        ) as m_run:
            a, _ = ops.list_installed_models("/mock/lms")
            b, _ = ops.list_installed_models("/mock/lms")
        self.assertEqual(a, b)
        self.assertEqual(m_run.call_count, 1)
        self.assertEqual(m_run.call_args[0][0], ["/mock/lms", "ls", "--json"])

    def test_openai_compatible_server_not_mistaken_for_lmstudio(self) -> None:
        _OpenAICompatHandler.hits = []
        _, port = self._serve(_OpenAICompatHandler)
        ops = SystemAIOps(lms_binary="/mock/lms", lms_api_port=port)
        with mock.patch.object(ops, "_api_candidate_ports", return_value=[port]):
            self.assertIsNone(ops.probe_lms_api())
            with mock.patch(
                "backend.modules.system_ai.subprocess.run", return_value=_completed("Server:  OFF\n")
            ) as m_run:
                status = ops.get_lms_status("/mock/lms")
        self.assertFalse(status["running"])
        self.assertEqual(status["status_text"], "stopped")
        self.assertEqual(m_run.call_args[0][0], ["/mock/lms", "status"])
        self.assertNotIn("/v1/models", _OpenAICompatHandler.hits)

    def test_lookalike_v0_payload_not_mistaken_for_lmstudio(self) -> None:
        _, port = self._serve(_LookalikeV0Handler)
        ops = SystemAIOps(lms_binary="/mock/lms", lms_api_port=port)
        with mock.patch.object(ops, "_api_candidate_ports", return_value=[port]):
            self.assertIsNone(ops.probe_lms_api())

    def test_http_api_first_avoids_lms_spawns(self) -> None:
        _StubLMStudioHandler.hits = []
        _, port = self._serve(_StubLMStudioHandler)
        ops = SystemAIOps(lms_binary="/mock/lms", lms_api_port=port)
        with mock.patch.object(ops, "_run_cmd", side_effect=_fail_subprocess):
            status = ops.get_lms_status("/mock/lms")
            loaded, err = ops.list_loaded_models("/mock/lms")
        self.assertEqual(status, {"running": True, "port": port, "status_text": "running", "error": None})
        self.assertIsNone(err)
        self.assertEqual([m["identifier"] for m in loaded], ["qwen/qwen3.5-9b"])
        self.assertEqual(loaded[0]["context_length"], 32768)
        # Probe result is shared within a single overview (1 HTTP request for status + ps).
        self.assertEqual(_StubLMStudioHandler.hits, ["/api/v0/models"])
        self.assertEqual(ops.spawn_count, 0)

    def test_non_lmstudio_service_on_port_is_not_detected(self) -> None:
        _, port = self._serve(_NotLMStudioHandler)
        ops = SystemAIOps(lms_binary="/mock/lms", lms_api_port=port)
        with mock.patch.object(ops, "_api_candidate_ports", return_value=[port]):
            self.assertIsNone(ops.probe_lms_api())

    def test_cli_fallback_when_api_unreachable_and_cli_results_cached(self) -> None:
        ops = SystemAIOps(lms_binary="/mock/lms")
        calls: List[List[str]] = []

        def fake_run(argv: List[str], **kwargs: Any) -> Any:
            self.assertIs(kwargs.get("shell"), False)
            calls.append(list(argv))
            if argv[1:] == ["status"]:
                return _completed("Server:  OFF\n")
            if argv[1:] == ["ls", "--json"]:
                return _completed(LMS_LS_JSON)
            if argv[1:] == ["ps", "--json"]:
                return _completed("[]")
            raise AssertionError(f"Unexpected argv: {argv}")

        with mock.patch.object(ops, "_http_get_json", return_value=(None, None)) as m_http, mock.patch(
            "backend.modules.system_ai.subprocess.run", side_effect=fake_run
        ):
            for _ in range(3):
                status = ops.get_lms_status("/mock/lms")
                installed, ls_err = ops.list_installed_models("/mock/lms")
                loaded, ps_err = ops.list_loaded_models("/mock/lms")
            self.assertTrue(m_http.called)
            self.assertEqual(status["status_text"], "stopped")
            self.assertEqual(len(installed), 1)
            self.assertIsNone(ls_err)
            self.assertEqual(loaded, [])
            self.assertIsNone(ps_err)
            # Three polls -> one spawn per CLI command thanks to the TTL caches.
            self.assertEqual(len(calls), 3)

            ops.invalidate_caches()
            ops.get_lms_status("/mock/lms")
            ops.list_loaded_models("/mock/lms")
            self.assertEqual(len(calls), 5)

    def test_cli_detected_port_is_probed_first_next_time(self) -> None:
        ops = SystemAIOps(lms_binary="/mock/lms")
        with mock.patch.object(ops, "_http_get_json", return_value=(None, None)), mock.patch(
            "backend.modules.system_ai.subprocess.run",
            return_value=_completed("Server:  ON (port: 4321)\n"),
        ):
            status = ops.get_lms_status("/mock/lms")
        self.assertTrue(status["running"])
        self.assertEqual(status["port"], 4321)
        self.assertEqual(ops._api_candidate_ports()[0], 4321)

    def test_cli_errors_are_not_cached_for_ls(self) -> None:
        ops = SystemAIOps(lms_binary="/mock/lms", use_lms_api=False)
        with mock.patch(
            "backend.modules.system_ai.subprocess.run",
            return_value=_completed("", returncode=1, stderr="boom"),
        ) as m_run:
            ops.list_installed_models("/mock/lms")
            ops.list_installed_models("/mock/lms")
        self.assertEqual(m_run.call_count, 2)


class SystemAIOpsStaticInfoTestCase(unittest.TestCase):
    def test_static_info_resolved_once_and_native_metrics_spawn_free(self) -> None:
        ops = SystemAIOps()
        with mock.patch.object(system_ai_mod, "sysctl_int", wraps=system_ai_mod.sysctl_int) as m_int:
            first = ops.get_system_resources()
            calls_after_first = [c.args[0] for c in m_int.call_args_list]
            ops.get_system_resources()
            calls_after_second = [c.args[0] for c in m_int.call_args_list][len(calls_after_first):]
        self.assertGreater(first["memory"]["total_bytes"], 0)
        self.assertGreater(first["cpu"]["cores"], 0)
        self.assertIn("hw.memsize", calls_after_first)
        self.assertNotIn("hw.memsize", calls_after_second)
        self.assertNotIn("hw.ncpu", calls_after_second)
        if system_ai_mod._libc() is not None:
            self.assertEqual(ops.spawn_count, 0)

    def test_falls_back_to_cli_when_native_unavailable(self) -> None:
        ops = SystemAIOps()
        sysctl_out = {
            "hw.memsize": "17179869184",
            "hw.ncpu": "10",
            "machdep.cpu.brand_string": "Apple M4",
            "kern.boottime": "{ sec = 1700000000, usec = 0 } Thu Nov 14",
            "kern.memorystatus_vm_pressure_level": "2",
            "vm.loadavg": "{ 1.00 2.00 3.00 }",
        }
        vm_stat_out = (
            "Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
            "Pages free: 1000.\nPages active: 2000.\nPages inactive: 500.\n"
            "Pages wired down: 300.\nPages occupied by compressor: 100.\n"
        )

        def fake_run(argv: List[str], **kwargs: Any) -> Any:
            self.assertIs(kwargs.get("shell"), False)
            if argv[0] == "sysctl":
                return _completed(sysctl_out[argv[2]] + "\n")
            if argv[0] == "vm_stat":
                return _completed(vm_stat_out)
            raise AssertionError(argv)

        with mock.patch.object(system_ai_mod, "_libc", return_value=None), mock.patch(
            "backend.modules.system_ai.subprocess.run", side_effect=fake_run
        ), mock.patch("backend.modules.system_ai.os.getloadavg", side_effect=OSError):
            res = ops.get_system_resources()
        self.assertEqual(res["cpu"]["chip"], "Apple M4")
        self.assertEqual(res["cpu"]["cores"], 10)
        self.assertEqual(res["cpu"]["load_avg"], {"1m": 1.0, "5m": 2.0, "15m": 3.0})
        self.assertEqual(res["memory"]["total_bytes"], 17179869184)
        self.assertEqual(res["memory"]["pressure_level"], "warn")
        self.assertEqual(res["memory"]["breakdown_bytes"]["active"], 2000 * 16384)
        self.assertGreater(res["uptime_seconds"], 0)

    def test_native_vm_stat_matches_cli_schema(self) -> None:
        if system_ai_mod._libc() is None:
            self.skipTest("macOS libc not available")
        text = system_ai_mod.host_vm_stat_text(16384)
        self.assertIsNotNone(text)
        parsed = system_ai_mod.parse_vm_stat(text or "", 16 * 1024**3, raw_pressure_level="1")
        self.assertEqual(
            set(parsed["breakdown_bytes"].keys()),
            {"active", "inactive", "wired", "compressed", "free"},
        )
        self.assertGreater(parsed["used_bytes"], 0)


if __name__ == "__main__":
    unittest.main()
