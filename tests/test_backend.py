"""Comprehensive unit and HTTP integration tests for Mac Control backend.

All OS side effects (diskutil eject, open -a, process signals) are mocked, and
filesystem cleanup tests run strictly inside temporary directories.
"""

from __future__ import annotations

import http.client
import json
import os
import signal
import subprocess
import tempfile
import threading
import unicodedata
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from unittest import mock
from urllib.parse import quote

from backend import VERSION
from backend.config import ConfigStore, resolve_config_path
from tests.fixtures import seed_sample_storage
from backend.module_registry import BackendModule
from backend.security import (
    APIError,
    SecurityError,
    detect_tailscale_ips,
    is_allowed_ip,
    slugify_id,
    validate_app_path,
    validate_bind_host,
    validate_cleanup_target_path,
    validate_data_path,
    validate_volume_path,
)
from backend.server import MAX_REQUEST_BODY_BYTES, MacControlApp, create_multi_server, create_server
from backend.system_ops import SystemOps


class FakeSystemOps(SystemOps):
    """Test double that records all privileged calls without touching real OS/hardware."""

    def __init__(self) -> None:
        self.mounted_volumes: Set[str] = {"/", "/Volumes/게임디스크"}
        self.disk_usages: Dict[str, Dict[str, Any]] = {
            "/": {
                "total_bytes": 250_000_000_000,
                "used_bytes": 100_000_000_000,
                "free_bytes": 150_000_000_000,
                "used_percent": 40.0,
            },
            "/Volumes/게임디스크": {
                "total_bytes": 512_000_000_000,
                "used_bytes": 256_000_000_000,
                "free_bytes": 256_000_000_000,
                "used_percent": 50.0,
            },
        }
        self.installed_apps: Set[str] = {
            "/Applications/Sample Launcher.app",
            "/Applications/SampleWineGame.app",
        }
        self.dir_stats_overrides: Dict[str, Dict[str, Any]] = {
            "/Volumes/게임디스크/Sample Launcher": {
                "exists": True,
                "file_count": 200,
                "size_bytes": 10_000_000,
                "truncated": False,
            },
            "/Volumes/게임디스크/SampleWineGame": {
                "exists": True,
                "file_count": 150,
                "size_bytes": 25_000_000,
                "truncated": False,
            },
        }
        self.dir_stats_calls: List[str] = []
        self.running_processes: List[Dict[str, Any]] = [
            {
                "pid": 42001,
                "name": "wineserver",
                "executable": "/Applications/SampleWineGame.app/Contents/MacOS/wineserver",
                "command": "/Applications/SampleWineGame.app/Contents/MacOS/wineserver --prefix /Volumes/게임디스크/SampleWineGame",
            },
            {
                "pid": 42002,
                "name": "Sample Launcher",
                "executable": "/Applications/Sample Launcher.app/Contents/MacOS/Sample Launcher",
                "command": "/Applications/Sample Launcher.app/Contents/MacOS/Sample Launcher",
            },
            {
                "pid": 42003,
                "name": "Finder",
                "executable": "/System/Library/CoreServices/Finder.app/Contents/MacOS/Finder",
                "command": "/System/Library/CoreServices/Finder.app/Contents/MacOS/Finder",
            },
        ]
        self.pids_by_volume: Dict[str, Set[int]] = {
            "/Volumes/게임디스크": {42001},
        }
        self.launched_apps: List[str] = []
        self.terminated_calls: List[Tuple[List[int], float]] = []
        self.ejected_volumes: List[str] = []
        self.call_order: List[str] = []
        self.next_launch_result: Optional[Dict[str, Any]] = None
        self.next_eject_result: Optional[Dict[str, Any]] = None

    def is_mounted(self, volume_path: str) -> bool:
        return volume_path in self.mounted_volumes

    def list_mounted_volumes(self, volumes_root: str = "/Volumes") -> List[str]:
        return list(getattr(self, "discoverable_volumes", []))

    def get_disk_usage(self, volume_path: str) -> Optional[Dict[str, Any]]:
        if not self.is_mounted(volume_path):
            return None
        return self.disk_usages.get(
            volume_path,
            {
                "total_bytes": 100_000,
                "used_bytes": 25_000,
                "free_bytes": 75_000,
                "used_percent": 25.0,
            },
        )

    def is_app_installed(self, app_path: str) -> bool:
        return app_path in self.installed_apps

    def get_dir_stats(
        self,
        path: str,
        *,
        max_entries: Optional[int] = None,
        max_seconds: Optional[float] = None,
    ) -> Dict[str, Any]:
        self.dir_stats_calls.append(path)
        if path in self.dir_stats_overrides:
            return dict(self.dir_stats_overrides[path])
        return super().get_dir_stats(path, max_entries=max_entries, max_seconds=max_seconds)

    def list_running_processes(self) -> List[Dict[str, Any]]:
        return list(self.running_processes)

    def list_pids_using_volume(self, volume_path: str) -> Set[int]:
        return set(self.pids_by_volume.get(volume_path, set()))

    def launch_app(self, app_path: str) -> Dict[str, Any]:
        self.launched_apps.append(app_path)
        self.call_order.append(f"launch:{app_path}")
        if self.next_launch_result is not None:
            res = self.next_launch_result
            self.next_launch_result = None
            return res
        return {"success": True, "returncode": 0, "stdout": "", "stderr": ""}

    def terminate_processes(
        self,
        processes: List[Dict[str, Any]],
        timeout_sec: float = 5.0,
        reap_timeout_sec: float = 1.0,
    ) -> List[Dict[str, Any]]:
        pids = [int(p["pid"]) for p in processes]
        self.terminated_calls.append((pids, timeout_sec))
        self.call_order.append(f"terminate:{pids}")
        return [
            {
                "pid": int(p["pid"]),
                "name": str(p.get("name", "")),
                "signal": "SIGTERM",
                "terminated": True,
            }
            for p in processes
        ]

    def eject_volume(self, volume_path: str) -> Dict[str, Any]:
        self.ejected_volumes.append(volume_path)
        self.call_order.append(f"eject:{volume_path}")
        if self.next_eject_result is not None:
            res = self.next_eject_result
            self.next_eject_result = None
            return res
        self.mounted_volumes.discard(volume_path)
        return {
            "success": True,
            "returncode": 0,
            "stdout": f"Volume {os.path.basename(volume_path)} ejected",
            "stderr": "",
        }


class DummySystemAIModule(BackendModule):
    """Test-only stand-in for Module 2 to verify complete module independence."""

    name = "system_ai"
    api_prefix = "/api/modules/system-ai"

    def handle_request(
        self,
        method: str,
        subpath: str,
        query: Dict[str, List[str]],
        body: Optional[Dict[str, Any]],
    ) -> Tuple[int, Dict[str, Any]]:
        if method == "GET" and subpath == "/status":
            return 200, {"ok": True, "module": "system_ai", "model": "Qwen3.5-9B"}
        return 404, {"ok": False, "error": {"code": "not_found", "message": "not found", "details": {}}}


class BackendServerTestCase(unittest.TestCase):
    """End-to-end HTTP tests against a live localhost ThreadingHTTPServer with mocked OS ops."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp_dir.name)
        self.config_file = self.root / "config.json"
        self.web_dir = self.root / "web_missing"

        # Temporary cleanup sandbox directories (never touches real user/SD card files).
        self.cleanup_root = self.root / "cleanup_sandbox"
        self.cache_dir = self.cleanup_root / "sample-cache"
        self.cache_dir.mkdir(parents=True)
        (self.cache_dir / "temp1.bin").write_bytes(b"a" * 128)
        sub = self.cache_dir / "nested"
        sub.mkdir()
        (sub / "temp2.bin").write_bytes(b"b" * 256)

        self.canary_file = self.root / "outside_canary.txt"
        self.canary_file.write_text("DO_NOT_DELETE", encoding="utf-8")
        # Symlink inside cache dir pointing outside to verify symlinks are never followed.
        os.symlink(str(self.canary_file), str(self.cache_dir / "symlink_to_canary.txt"))

        self.env_patcher = mock.patch.dict(
            os.environ,
            {"MAC_CONTROL_CONFIG": str(self.config_file)},
            clear=False,
        )
        self.env_patcher.start()

        self.config_store = ConfigStore()
        seed_sample_storage(self.config_store)

        def _set_test_cleanup_targets(section: Dict[str, Any]) -> None:
            section["cleanup_targets"] = [
                {
                    "id": "sandbox-cache",
                    "name": "Sandbox Cache",
                    "path": str(self.cache_dir),
                    "description": "Temporary test cache directory",
                    "mode": "contents",
                },
                {
                    "id": "sandbox-missing",
                    "name": "Missing Sandbox Cache",
                    "path": str(self.cleanup_root / "does-not-exist"),
                    "description": "Non-existent temp cache directory",
                    "mode": "contents",
                },
            ]

        self.config_store.mutate_section("game_storage", _set_test_cleanup_targets)

        self.fake_ops = FakeSystemOps()
        self.app = MacControlApp(
            config_store=self.config_store,
            system_ops=self.fake_ops,
            web_dir=self.web_dir,
            allowed_cleanup_roots=[str(self.cleanup_root)],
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
    # 1. Config defaults & health
    # ------------------------------------------------------------------
    def test_default_config_is_generic_and_personal_data_free(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "fresh_config.json"
            store = ConfigStore(config_path=str(cfg_path))
            self.assertTrue(cfg_path.is_file())

            gs = store.get_section("game_storage")
            # No apps pre-registered: users add their own via "+ 앱 추가".
            self.assertEqual(gs["apps"], [])

            # Only the internal disk is registered by default.
            self.assertEqual(len(gs["volumes"]), 1)
            self.assertEqual(gs["volumes"][0]["path"], "/")
            self.assertFalse(gs["volumes"][0]["ejectable"])

            # Default cleanup target is Mac Control's own log folder, within allowed roots.
            self.assertEqual(
                [t["path"] for t in gs["cleanup_targets"]], ["~/Library/Logs/MacControl"]
            )
            self.assertEqual(
                validate_cleanup_target_path(gs["cleanup_targets"][0]["path"]),
                os.path.expanduser("~/Library/Logs/MacControl"),
            )

            # Nothing in the seeded file points at /Volumes or a specific user home.
            raw = cfg_path.read_text(encoding="utf-8")
            self.assertNotIn("/Volumes/", raw)
            self.assertNotIn("/Users/", raw)

    def test_config_path_env_and_legacy_fallbacks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            new_path = str(Path(td) / "new.json")
            legacy_path = str(Path(td) / "legacy.json")
            with mock.patch.dict(
                os.environ,
                {"MAC_CONTROL_CONFIG": new_path, "MINI_CONTROL_CONFIG": legacy_path},
            ):
                self.assertEqual(str(resolve_config_path()), new_path)
            env = {k: v for k, v in os.environ.items() if k not in ("MAC_CONTROL_CONFIG",)}
            env["MINI_CONTROL_CONFIG"] = legacy_path
            with mock.patch.dict(os.environ, env, clear=True):
                self.assertEqual(str(resolve_config_path()), legacy_path)

            fake_home = Path(td) / "home"
            legacy_file = fake_home / ".config" / "mini-control" / "config.json"
            legacy_file.parent.mkdir(parents=True)
            legacy_file.write_text("{}", encoding="utf-8")
            env = {
                k: v
                for k, v in os.environ.items()
                if k not in ("MAC_CONTROL_CONFIG", "MINI_CONTROL_CONFIG")
            }
            env["HOME"] = str(fake_home)
            with mock.patch.dict(os.environ, env, clear=True):
                # Legacy file reused until the new default exists.
                self.assertEqual(resolve_config_path(), legacy_file)
                new_file = fake_home / ".config" / "mac-control" / "config.json"
                new_file.parent.mkdir(parents=True)
                new_file.write_text("{}", encoding="utf-8")
                self.assertEqual(resolve_config_path(), new_file)

    def test_discover_volumes_lists_unregistered_mounted_disks(self) -> None:
        self.fake_ops.discoverable_volumes = [
            "/Volumes/게임디스크",  # already registered -> excluded
            "/Volumes/Backup SSD",
            "/Volumes/.hidden-bad/../etc",  # rejected by path validation
        ]
        status, data = self.request_json("GET", "/api/modules/game-storage/volumes/discover")
        self.assertEqual(status, 200)
        self.assertEqual([c["path"] for c in data["candidates"]], ["/Volumes/Backup SSD"])
        self.assertEqual(data["candidates"][0]["name"], "Backup SSD")
        self.assertTrue(data["candidates"][0]["ejectable"])

        status, _ = self.request_json(
            "POST", "/api/modules/game-storage/volumes/discover", {}
        )
        self.assertEqual(status, 405)

    def test_system_ops_list_mounted_volumes_skips_symlinks_hidden_and_plain_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "Ext Disk").mkdir()
            (root / "stale-folder").mkdir()
            (root / ".hidden").mkdir()
            (root / "Recovery").mkdir()
            os.symlink("/", str(root / "Macintosh HD"))
            mounts = {
                str(root / "Ext Disk"),
                str(root / ".hidden"),
                str(root / "Macintosh HD"),
                str(root / "Recovery"),
            }
            with mock.patch("backend.system_ops.os.path.ismount", side_effect=lambda p: p in mounts):
                self.assertEqual(SystemOps().list_mounted_volumes(str(root)), [str(root / "Ext Disk")])
            self.assertEqual(SystemOps().list_mounted_volumes(str(root / "missing")), [])

    def test_health_endpoint(self) -> None:
        status, data = self.request_json("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["version"], VERSION)
        self.assertEqual(data["enabled_modules"], ["game_storage", "system_ai"])
        self.assertEqual(data["available_modules"]["game_storage"]["status"], "active")
        self.assertEqual(data["available_modules"]["system_ai"]["status"], "active")

    def test_module_isolation_disable_one_keeps_other_healthy(self) -> None:
        # Disable system_ai -> game_storage stays healthy
        self.config_store.set_module_enabled("system_ai", False)
        self.app.reload_modules()

        status, data = self.request_json("GET", "/api/modules/system-ai/overview")
        self.assertEqual(status, 503)
        self.assertEqual(data["error"]["code"], "module_disabled")

        ov_ok, ov_data = self.request_json("GET", "/api/modules/game-storage/overview")
        self.assertEqual(ov_ok, 200)
        self.assertTrue(ov_data["ok"])

        # Re-enable system_ai (dummy) and disable game_storage -> system_ai stays healthy
        self.config_store.set_module_enabled("game_storage", False)
        self.config_store.set_module_enabled("system_ai", True)
        self.app.registry.register("system_ai", "/api/modules/system-ai", DummySystemAIModule)
        self.app.reload_modules()

        h_status, h_data = self.request_json("GET", "/api/health")
        self.assertEqual(h_status, 200)
        self.assertEqual(h_data["enabled_modules"], ["system_ai"])

        gs_status, gs_data = self.request_json("GET", "/api/modules/game-storage/overview")
        self.assertEqual(gs_status, 503)
        self.assertEqual(gs_data["error"]["code"], "module_disabled")

        ai_status, ai_data = self.request_json("GET", "/api/modules/system-ai/status")
        self.assertEqual(ai_status, 200)
        self.assertEqual(ai_data["model"], "Qwen3.5-9B")

    def test_crashing_module_is_isolated(self) -> None:
        def _broken_factory() -> BackendModule:
            raise RuntimeError("boom during init")

        self.config_store.set_module_enabled("system_ai", True)
        self.app.registry.register("system_ai", "/api/modules/system-ai", _broken_factory)
        self.app.reload_modules()

        status, data = self.request_json("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(data["enabled_modules"], ["game_storage"])
        self.assertEqual(data["available_modules"]["system_ai"]["status"], "error")

        ov_status, ov_data = self.request_json("GET", "/api/modules/game-storage/overview")
        self.assertEqual(ov_status, 200)
        self.assertTrue(ov_data["ok"])

        ai_status, ai_data = self.request_json("GET", "/api/modules/system-ai/status")
        self.assertEqual(ai_status, 503)
        self.assertEqual(ai_data["error"]["code"], "module_unavailable")

    # ------------------------------------------------------------------
    # 2. Overview, unmounted volumes, and TTL size cache (P1-9)
    # ------------------------------------------------------------------
    def test_overview_reports_volumes_apps_and_processes(self) -> None:
        status, data = self.request_json("GET", "/api/modules/game-storage/overview")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(len(data["volumes"]), 2)
        self.assertEqual(len(data["apps"]), 2)

        apps_by_id = {a["id"]: a for a in data["apps"]}
        self.assertTrue(apps_by_id["sample-launcher"]["installed"])
        self.assertEqual(apps_by_id["sample-launcher"]["data_size_bytes"], 10_000_000)
        self.assertTrue(apps_by_id["sample-launcher"]["running"])
        self.assertTrue(apps_by_id["sample-wine-game"]["running"])

        proc_names = {p["name"] for p in data["processes"]}
        self.assertIn("wineserver", proc_names)
        self.assertIn("Sample Launcher", proc_names)
        self.assertNotIn("Finder", proc_names)

        wine_proc = next(p for p in data["processes"] if p["pid"] == 42001)
        self.assertEqual(wine_proc["kind"], "wine")
        self.assertIn("game-disk", wine_proc["using_volumes"])
        self.assertEqual(data["summary"]["total_game_data_bytes"], 35_000_000)

    def test_overview_size_cache_and_refresh_query_and_unmounted_volume(self) -> None:
        # First call populates cache (2 apps with data_path)
        st1, _ = self.request_json("GET", "/api/modules/game-storage/overview")
        self.assertEqual(st1, 200)
        self.assertEqual(len(self.fake_ops.dir_stats_calls), 2)

        # Second call hits TTL cache -> no additional scans
        st2, _ = self.request_json("GET", "/api/modules/game-storage/overview")
        self.assertEqual(st2, 200)
        self.assertEqual(len(self.fake_ops.dir_stats_calls), 2)

        # refresh_sizes=true forces rescan
        st3, _ = self.request_json("GET", "/api/modules/game-storage/overview?refresh_sizes=true")
        self.assertEqual(st3, 200)
        self.assertEqual(len(self.fake_ops.dir_stats_calls), 4)

        # include_sizes=false never scans even after invalidating cache
        self.fake_ops.mounted_volumes.discard("/Volumes/게임디스크")
        st4, data4 = self.request_json("GET", "/api/modules/game-storage/overview?include_sizes=false")
        self.assertEqual(st4, 200)
        self.assertEqual(len(self.fake_ops.dir_stats_calls), 4)
        sd_vol = next(v for v in data4["volumes"] if v["id"] == "game-disk")
        self.assertFalse(sd_vol["mounted"])
        self.assertIsNone(sd_vol["total_bytes"])
        self.assertEqual(data4["summary"]["mounted_volumes"], 1)

    # ------------------------------------------------------------------
    # 3. Dynamic Apps CRUD + path validation
    # ------------------------------------------------------------------
    def test_add_and_delete_app_dynamically(self) -> None:
        status, created = self.request_json(
            "POST",
            "/api/modules/game-storage/apps",
            {
                "name": "Sample Game",
                "app_path": "/Applications/Sample Game.app",
                "data_path": "/Volumes/게임디스크/Sample Game",
            },
        )
        self.assertEqual(status, 201)
        app_entry = created["app"]
        self.assertEqual(app_entry["id"], "sample-game")
        self.assertEqual(app_entry["volume_id"], "game-disk")

        dup_status, dup_data = self.request_json(
            "POST",
            "/api/modules/game-storage/apps",
            {
                "id": "sample-game",
                "name": "Duplicate",
                "app_path": "/Applications/Duplicate.app",
            },
        )
        self.assertEqual(dup_status, 409)
        self.assertEqual(dup_data["error"]["code"], "duplicate_id")

        reloaded = ConfigStore(config_path=str(self.config_file))
        app_ids = [a["id"] for a in reloaded.get_section("game_storage")["apps"]]
        self.assertIn("sample-game", app_ids)

        del_status, del_data = self.request_json(
            "DELETE", "/api/modules/game-storage/apps/sample-game"
        )
        self.assertEqual(del_status, 200)
        self.assertEqual(del_data["deleted_id"], "sample-game")

        del2_status, _ = self.request_json(
            "DELETE", "/api/modules/game-storage/apps/sample-game"
        )
        self.assertEqual(del2_status, 404)

    def test_add_app_rejects_invalid_and_traversal_paths(self) -> None:
        bad_payloads = [
            {"name": "NotApp", "app_path": "/Applications/NotAnApp"},
            {"name": "TmpApp", "app_path": "/tmp/Evil.app"},
            {"name": "EtcApp", "app_path": "/etc/Evil.app"},
            {"name": "Trav", "app_path": "/Applications/../etc/passwd.app"},
            {"name": "Trav2", "app_path": "/Applications/foo/../../etc/evil.app"},
            {"name": "Null", "app_path": "/Applications/Good.app\x00.txt"},
            {"name": "Rel", "app_path": "Applications/Good.app"},
            {
                "name": "BadData",
                "app_path": "/Applications/Good.app",
                "data_path": "/Volumes/게임디스크/../../etc",
            },
            {
                "name": "RootData",
                "app_path": "/Applications/Good.app",
                "data_path": "/",
            },
        ]
        for payload in bad_payloads:
            status, data = self.request_json("POST", "/api/modules/game-storage/apps", payload)
            self.assertEqual(status, 400, f"Expected 400 for {payload}, got {status}: {data}")
            self.assertFalse(data["ok"])

    # ------------------------------------------------------------------
    # 4. Dynamic Volumes CRUD + NFD/NFC + orphan cleanup (P1-6, P2-4)
    # ------------------------------------------------------------------
    def test_add_and_delete_volume_dynamically_and_nfd_duplicate(self) -> None:
        status, created = self.request_json(
            "POST",
            "/api/modules/game-storage/volumes",
            {
                "name": "External SSD",
                "path": "/Volumes/ExternalSSD",
                "ejectable": True,
            },
        )
        self.assertEqual(status, 201)
        self.assertEqual(created["volume"]["id"], "external-ssd")

        # Duplicate path rejected
        dup_status, dup_data = self.request_json(
            "POST",
            "/api/modules/game-storage/volumes",
            {"name": "Other Name", "path": "/Volumes/ExternalSSD", "ejectable": True},
        )
        self.assertEqual(dup_status, 409)
        self.assertEqual(dup_data["error"]["code"], "duplicate_path")

        # NFD duplicate of existing NFC "/Volumes/게임디스크" -> 409 duplicate_path
        nfd_game_disk = unicodedata.normalize("NFD", "/Volumes/게임디스크")
        nfd_dup_st, nfd_dup_data = self.request_json(
            "POST",
            "/api/modules/game-storage/volumes",
            {"name": "NFD Dup", "path": nfd_game_disk, "ejectable": True},
        )
        self.assertEqual(nfd_dup_st, 409)
        self.assertEqual(nfd_dup_data["error"]["code"], "duplicate_path")

        # Root '/' marked ejectable -> rejected
        root_status, _ = self.request_json(
            "POST",
            "/api/modules/game-storage/volumes",
            {"name": "Bad Root", "path": "/", "ejectable": True},
        )
        self.assertEqual(root_status, 400)

        # '//' without explicit ejectable normalizes to '/' (duplicate of existing '/')
        slash_st, slash_data = self.request_json(
            "POST",
            "/api/modules/game-storage/volumes",
            {"name": "Double Slash Root", "path": "//"},
        )
        self.assertEqual(slash_st, 409)
        self.assertEqual(slash_data["error"]["code"], "duplicate_path")

        for bad_path in ("/Volumes/../etc", "/Volumes/A/B", "/tmp/disk", "/Volumes"):
            st, _ = self.request_json(
                "POST",
                "/api/modules/game-storage/volumes",
                {"name": "Bad", "path": bad_path, "ejectable": True},
            )
            self.assertEqual(st, 400, f"Expected 400 for volume path {bad_path}")

        # Delete volume clears dangling volume_id on referencing apps
        self.request_json(
            "POST",
            "/api/modules/game-storage/apps",
            {
                "id": "ext-game",
                "name": "Ext Game",
                "app_path": "/Applications/Ext Game.app",
                "data_path": "/Volumes/ExternalSSD/ExtGame",
            },
        )
        del_status, del_data = self.request_json(
            "DELETE", "/api/modules/game-storage/volumes/external-ssd"
        )
        self.assertEqual(del_status, 200)
        self.assertEqual(del_data["deleted_id"], "external-ssd")

        _, apps_resp = self.request_json("GET", "/api/modules/game-storage/apps")
        ext_app = next(a for a in apps_resp["apps"] if a["id"] == "ext-game")
        self.assertIsNone(ext_app["volume_id"])

    # ------------------------------------------------------------------
    # 5. Launch registered app & failure propagation
    # ------------------------------------------------------------------
    def test_launch_registered_app_only(self) -> None:
        status, data = self.request_json(
            "POST", "/api/modules/game-storage/apps/sample-launcher/launch", {}
        )
        self.assertEqual(status, 200)
        self.assertTrue(data["launched"])
        self.assertEqual(
            self.fake_ops.launched_apps,
            ["/Applications/Sample Launcher.app"],
        )

        # Unregistered app -> 404
        st404, _ = self.request_json(
            "POST", "/api/modules/game-storage/apps/nonexistent-app/launch", {}
        )
        self.assertEqual(st404, 404)

        # Registered but missing on disk -> 409
        self.fake_ops.installed_apps.discard("/Applications/SampleWineGame.app")
        st409, data409 = self.request_json(
            "POST", "/api/modules/game-storage/apps/sample-wine-game/launch", {}
        )
        self.assertEqual(st409, 409)
        self.assertEqual(data409["error"]["code"], "app_not_installed")

        # Subprocess timeout/failure surfaces structured 500 launch_failed
        self.fake_ops.next_launch_result = {
            "success": False,
            "returncode": -1,
            "stdout": "",
            "stderr": "Command timed out after 15 seconds",
        }
        st500, data500 = self.request_json(
            "POST", "/api/modules/game-storage/apps/sample-launcher/launch", {}
        )
        self.assertEqual(st500, 500)
        self.assertEqual(data500["error"]["code"], "launch_failed")
        self.assertIn("timed out", data500["error"]["details"]["stderr"])

    # ------------------------------------------------------------------
    # 6. Safe Volume Eject + Process Matching Precision (P1-5, P1-8, P2-2)
    # ------------------------------------------------------------------
    def test_eject_dry_run_and_confirm_guards(self) -> None:
        status, dry = self.request_json(
            "POST",
            "/api/modules/game-storage/volumes/game-disk/eject",
            {"dry_run": True},
        )
        self.assertEqual(status, 200)
        self.assertTrue(dry["dry_run"])
        self.assertFalse(dry["executed"])
        self.assertEqual(len(dry["wine_processes_to_stop"]), 1)
        self.assertEqual(dry["wine_processes_to_stop"][0]["pid"], 42001)
        self.assertEqual(self.fake_ops.terminated_calls, [])
        self.assertEqual(self.fake_ops.ejected_volumes, [])

        for bad_body in ({}, {"confirm": False}, {"confirm": "true"}, {"confirm": 1}):
            st, err = self.request_json(
                "POST",
                "/api/modules/game-storage/volumes/game-disk/eject",
                bad_body,
            )
            self.assertEqual(st, 400, f"Expected 400 for eject body {bad_body}")
            self.assertEqual(err["error"]["code"], "confirm_required")
        self.assertEqual(self.fake_ops.ejected_volumes, [])

        st_root, err_root = self.request_json(
            "POST",
            "/api/modules/game-storage/volumes/internal-disk/eject",
            {"confirm": True},
        )
        self.assertEqual(st_root, 400)
        self.assertEqual(err_root["error"]["code"], "volume_not_ejectable")

        # Simulate eject failure (e.g., timeout) -> preserves stopped_processes in 409 details
        self.fake_ops.next_eject_result = {
            "success": False,
            "returncode": -1,
            "stdout": "",
            "stderr": "Command timed out after 30 seconds",
        }
        st_fail, fail_data = self.request_json(
            "POST",
            "/api/modules/game-storage/volumes/game-disk/eject",
            {"confirm": True, "stop_wine": True},
        )
        self.assertEqual(st_fail, 409)
        self.assertEqual(fail_data["error"]["code"], "eject_failed")
        self.assertEqual(len(fail_data["error"]["details"]["stopped_processes"]), 1)
        self.fake_ops.call_order.clear()

        # Succeeding eject stops Wine FIRST, THEN ejects
        st_ok, ok_data = self.request_json(
            "POST",
            "/api/modules/game-storage/volumes/game-disk/eject",
            {"confirm": True, "stop_wine": True, "force_kill_timeout_sec": 3},
        )
        self.assertEqual(st_ok, 200)
        self.assertTrue(ok_data["executed"])
        self.assertEqual(self.fake_ops.call_order, ["terminate:[42001]", "eject:/Volumes/게임디스크"])
        self.assertEqual(len(ok_data["stopped_processes"]), 1)
        self.assertTrue(ok_data["eject_result"]["success"])

        st_unm, err_unm = self.request_json(
            "POST",
            "/api/modules/game-storage/volumes/game-disk/eject",
            {"confirm": True},
        )
        self.assertEqual(st_unm, 409)
        self.assertEqual(err_unm["error"]["code"], "volume_not_mounted")

    def test_process_matching_precision_no_prefix_collision_or_false_wine(self) -> None:
        # Register a shorter prefix volume '/Volumes/게임' and short-named games 'ARK', 'EVE'
        st_v, _ = self.request_json(
            "POST",
            "/api/modules/game-storage/volumes",
            {"id": "sd-short", "name": "게임 짧은볼륨", "path": "/Volumes/게임", "ejectable": True},
        )
        self.assertEqual(st_v, 201)
        self.fake_ops.mounted_volumes.add("/Volumes/게임")

        st_a1, _ = self.request_json(
            "POST",
            "/api/modules/game-storage/apps",
            {"id": "ark-game", "name": "ARK", "app_path": "/Applications/ARK.app"},
        )
        self.assertEqual(st_a1, 201)
        st_a2, _ = self.request_json(
            "POST",
            "/api/modules/game-storage/apps",
            {"id": "eve-game", "name": "EVE", "app_path": "/Applications/EVE.app"},
        )
        self.assertEqual(st_a2, 201)

        nfd_game_disk_cmd = unicodedata.normalize(
            "NFD",
            "/Applications/SampleWineGame.app/Contents/MacOS/wineserver --prefix /Volumes/게임디스크/SampleWineGame",
        )
        self.fake_ops.running_processes = [
            {
                "pid": 51001,
                "name": "wineserver",
                "executable": "/Applications/SampleWineGame.app/Contents/MacOS/wineserver",
                "command": nfd_game_disk_cmd,
            },
            {
                "pid": 51002,
                "name": "vim",
                "executable": "/usr/bin/vim",
                "command": "/usr/bin/vim /Volumes/게임디스크/SampleWineGame/readme.txt",
            },
            {
                "pid": 51003,
                "name": "twine",
                "executable": "/usr/local/bin/twine",
                "command": "/usr/local/bin/twine upload dist/*",
            },
            {
                "pid": 51004,
                "name": "benchmark",
                "executable": "/usr/local/bin/benchmark",
                "command": "/usr/local/bin/benchmark --event-loop",
            },
        ]
        self.fake_ops.pids_by_volume = {"/Volumes/게임디스크": {51001, 51002}, "/Volumes/게임": set()}

        st_ov, ov = self.request_json("GET", "/api/modules/game-storage/overview")
        self.assertEqual(st_ov, 200)
        pids = {p["pid"]: p for p in ov["processes"]}

        # NFD wineserver on /Volumes/게임디스크 matches game-disk, NOT sd-short (/Volumes/게임)
        self.assertIn(51001, pids)
        self.assertEqual(pids[51001]["kind"], "wine")
        self.assertIn("game-disk", pids[51001]["using_volumes"])
        self.assertNotIn("sd-short", pids[51001]["using_volumes"])

        # vim, twine, benchmark must NOT be misclassified as wine or ARK/EVE!
        self.assertNotIn(51002, pids)
        self.assertNotIn(51003, pids)
        self.assertNotIn(51004, pids)

        # Dry-run ejecting /Volumes/게임 must NOT target wineserver on /Volumes/게임디스크
        st_dry, dry = self.request_json(
            "POST",
            "/api/modules/game-storage/volumes/sd-short/eject",
            {"dry_run": True},
        )
        self.assertEqual(st_dry, 200)
        self.assertEqual(dry["wine_processes_to_stop"], [])

        # Dry-run ejecting /Volumes/게임디스크 reports non-Wine open PID (vim 51002) in other_blocking_processes
        st_dry2, dry2 = self.request_json(
            "POST",
            "/api/modules/game-storage/volumes/game-disk/eject",
            {"dry_run": True},
        )
        self.assertEqual(st_dry2, 200)
        self.assertEqual([p["pid"] for p in dry2["wine_processes_to_stop"]], [51001])
        self.assertIn(51002, [p["pid"] for p in dry2["other_blocking_processes"]])

    # ------------------------------------------------------------------
    # 7. Safe Cleanup (preview + dry_run + confirm + allowlist + error isolation)
    # ------------------------------------------------------------------
    def test_cleanup_preview_dry_run_and_allowlisted_run(self) -> None:
        st, prev = self.request_json("GET", "/api/modules/game-storage/cleanup/preview")
        self.assertEqual(st, 200)
        self.assertTrue(prev["ok"])
        self.assertEqual(len(prev["targets"]), 2)
        sandbox_item = next(t for t in prev["targets"] if t["id"] == "sandbox-cache")
        self.assertTrue(sandbox_item["exists"])
        self.assertEqual(sandbox_item["file_count"], 3)
        self.assertGreaterEqual(sandbox_item["size_bytes"], 384)
        self.assertTrue((self.cache_dir / "temp1.bin").exists())

        # P1-7: POST /cleanup/run with dry_run=true MUST NOT delete even with confirm=true!
        st_dry, dry_data = self.request_json(
            "POST",
            "/api/modules/game-storage/cleanup/run",
            {"confirm": True, "dry_run": True, "target_ids": ["sandbox-cache"]},
        )
        self.assertEqual(st_dry, 200)
        self.assertTrue(dry_data["dry_run"])
        self.assertFalse(dry_data["executed"])
        self.assertEqual(dry_data["total_files"], 3)
        self.assertTrue((self.cache_dir / "temp1.bin").exists())

        # Missing confirm -> 400
        for bad_body in (
            {"target_ids": ["sandbox-cache"]},
            {"confirm": False, "target_ids": ["sandbox-cache"]},
            {"confirm": "true", "target_ids": ["sandbox-cache"]},
            {"confirm": 1, "target_ids": ["sandbox-cache"]},
        ):
            st_c, err_c = self.request_json(
                "POST", "/api/modules/game-storage/cleanup/run", bad_body
            )
            self.assertEqual(st_c, 400)
            self.assertEqual(err_c["error"]["code"], "confirm_required")

        # Arbitrary path injection -> 400 arbitrary_path_forbidden
        st_arb, err_arb = self.request_json(
            "POST",
            "/api/modules/game-storage/cleanup/run",
            {"confirm": True, "path": str(self.canary_file), "target_ids": ["sandbox-cache"]},
        )
        self.assertEqual(st_arb, 400)
        self.assertEqual(err_arb["error"]["code"], "arbitrary_path_forbidden")
        self.assertTrue(self.canary_file.exists())

        # Unlisted target_id -> 400 target_not_allowed (and nothing deleted)
        st_unlisted, err_unlisted = self.request_json(
            "POST",
            "/api/modules/game-storage/cleanup/run",
            {"confirm": True, "target_ids": ["sandbox-cache", "not-in-allowlist"]},
        )
        self.assertEqual(st_unlisted, 400)
        self.assertEqual(err_unlisted["error"]["code"], "target_not_allowed")
        self.assertTrue((self.cache_dir / "temp1.bin").exists())

        # Valid confirm=true + allowlisted ID -> cleans contents ONLY, keeps dir & canary!
        st_run, run_data = self.request_json(
            "POST",
            "/api/modules/game-storage/cleanup/run",
            {"confirm": True, "target_ids": ["sandbox-cache"]},
        )
        self.assertEqual(st_run, 200)
        self.assertTrue(run_data["executed"])
        self.assertEqual(run_data["total_deleted_files"], 3)
        self.assertGreaterEqual(run_data["total_freed_bytes"], 384)
        self.assertTrue(self.cache_dir.is_dir())
        self.assertEqual(list(self.cache_dir.iterdir()), [])
        self.assertTrue(self.canary_file.exists())
        self.assertEqual(self.canary_file.read_text(encoding="utf-8"), "DO_NOT_DELETE")

    def test_cleanup_preview_isolates_invalid_target_error(self) -> None:
        def _add_bad_target(section: Dict[str, Any]) -> None:
            section["cleanup_targets"].append(
                {
                    "id": "bad-root-target",
                    "name": "Corrupted Target",
                    "path": "/System",
                    "description": "Invalid protected path",
                    "mode": "contents",
                }
            )

        self.config_store.mutate_section("game_storage", _add_bad_target)
        st, prev = self.request_json("GET", "/api/modules/game-storage/cleanup/preview")
        self.assertEqual(st, 200)
        by_id = {t["id"]: t for t in prev["targets"]}
        self.assertIn("error", by_id["bad-root-target"])
        self.assertNotIn("error", by_id["sandbox-cache"])
        self.assertTrue(by_id["sandbox-cache"]["exists"])

    # ------------------------------------------------------------------
    # 8. CSRF / Origin / Host / Content-Type / Method Security (P0-1, P1-3, P2-5)
    # ------------------------------------------------------------------
    def test_csrf_origin_host_content_type_and_sec_fetch_guards(self) -> None:
        payload_bytes = json.dumps(
            {"name": "Valid Game", "app_path": "/Applications/Valid Game.app"}
        ).encode("utf-8")

        # 1) Same-origin browser requests (127.0.0.1, localhost, Tailscale IP) MUST be allowed
        for host_val in (f"127.0.0.1:{self.port}", f"localhost:{self.port}", f"100.64.10.20:{self.port}"):
            st, _, raw = self.request_raw(
                "GET",
                "/api/health",
                headers={
                    "Host": host_val,
                    "Origin": f"http://{host_val}",
                    "Sec-Fetch-Site": "same-origin",
                },
            )
            self.assertEqual(st, 200, f"Same-origin GET failed for Host={host_val}: {raw!r}")

        # Same-origin POST with application/json succeeds
        st_post, _, raw_post = self.request_raw(
            "POST",
            "/api/modules/game-storage/apps",
            body=payload_bytes,
            headers={
                "Host": f"localhost:{self.port}",
                "Origin": f"http://localhost:{self.port}",
                "Sec-Fetch-Site": "same-origin",
                "Content-Type": "application/json; charset=utf-8",
            },
        )
        self.assertEqual(st_post, 201, f"Same-origin POST failed: {raw_post!r}")

        # 2) DNS Rebinding: arbitrary Host header blocked on GET and POST -> 403 host_forbidden
        st_dns_get, _, raw_dns_get = self.request_raw(
            "GET",
            "/api/health",
            headers={"Host": f"evil.attacker.example:{self.port}"},
        )
        self.assertEqual(st_dns_get, 403)
        self.assertEqual(json.loads(raw_dns_get.decode("utf-8"))["error"]["code"], "host_forbidden")

        st_dns_post, _, raw_dns_post = self.request_raw(
            "POST",
            "/api/modules/game-storage/apps",
            body=payload_bytes,
            headers={"Host": f"evil.attacker.example:{self.port}"},
        )
        self.assertEqual(st_dns_post, 403)
        self.assertEqual(json.loads(raw_dns_post.decode("utf-8"))["error"]["code"], "host_forbidden")

        # 3) Cross-origin Origin / null Origin / mismatched port -> 403 origin_forbidden
        for bad_origin in (
            "https://evil.attacker.example",
            "null",
            "http://127.0.0.1:9999",
            f"http://localhost:{self.port}",  # mismatched against Host: 127.0.0.1:<port>
        ):
            st_o, _, raw_o = self.request_raw(
                "POST",
                "/api/modules/game-storage/apps",
                body=payload_bytes,
                headers={
                    "Host": f"127.0.0.1:{self.port}",
                    "Origin": bad_origin,
                    "Content-Type": "application/json",
                },
            )
            self.assertEqual(st_o, 403, f"Expected 403 for Origin={bad_origin}")
            self.assertEqual(json.loads(raw_o.decode("utf-8"))["error"]["code"], "origin_forbidden")

        # 4) Sec-Fetch-Site: cross-site -> 403 cross_site_forbidden
        st_sfs, _, raw_sfs = self.request_raw(
            "POST",
            "/api/modules/game-storage/apps",
            body=payload_bytes,
            headers={
                "Host": f"127.0.0.1:{self.port}",
                "Sec-Fetch-Site": "cross-site",
                "Content-Type": "application/json",
            },
        )
        self.assertEqual(st_sfs, 403)
        self.assertEqual(json.loads(raw_sfs.decode("utf-8"))["error"]["code"], "cross_site_forbidden")

        # 5) Simple-request CSRF Content-Type: text/plain -> 415 unsupported_media_type
        for bad_ct in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data"):
            st_ct, _, raw_ct = self.request_raw(
                "POST",
                "/api/modules/game-storage/apps",
                body=payload_bytes,
                headers={"Content-Type": bad_ct},
                auto_content_type=False,
            )
            self.assertEqual(st_ct, 415, f"Expected 415 for Content-Type={bad_ct}")
            self.assertEqual(
                json.loads(raw_ct.decode("utf-8"))["error"]["code"],
                "unsupported_media_type",
            )

        # Missing Content-Type with non-empty body -> 415
        st_no_ct, _, raw_no_ct = self.request_raw(
            "POST",
            "/api/modules/game-storage/apps",
            body=payload_bytes,
            auto_content_type=False,
        )
        self.assertEqual(st_no_ct, 415)
        self.assertEqual(
            json.loads(raw_no_ct.decode("utf-8"))["error"]["code"],
            "unsupported_media_type",
        )

        # Transfer-Encoding: chunked -> 411 length_required
        st_te, _, raw_te = self.request_raw(
            "POST",
            "/api/modules/game-storage/apps",
            body=None,
            headers={
                "Transfer-Encoding": "chunked",
                "Content-Type": "application/json",
            },
            auto_content_type=False,
        )
        self.assertEqual(st_te, 411)
        self.assertEqual(json.loads(raw_te.decode("utf-8"))["error"]["code"], "length_required")

    def test_options_and_trace_enforce_ip_allowlist_and_return_json(self) -> None:
        # Allowed IP: OPTIONS -> 405 JSON, TRACE -> 501 JSON (never HTML!)
        st_opt, hdr_opt, raw_opt = self.request_raw("OPTIONS", "/api/health")
        self.assertEqual(st_opt, 405)
        self.assertIn("application/json", hdr_opt["content-type"])
        self.assertEqual(json.loads(raw_opt.decode("utf-8"))["error"]["code"], "method_not_allowed")

        st_tr, hdr_tr, raw_tr = self.request_raw("TRACE", "/api/health")
        self.assertEqual(st_tr, 501)
        self.assertIn("application/json", hdr_tr["content-type"])
        self.assertEqual(json.loads(raw_tr.decode("utf-8"))["error"]["code"], "method_not_implemented")

        # Forbidden IP: BOTH OPTIONS and TRACE MUST return 403 JSON (cannot bypass IP check!)
        with mock.patch("backend.server.is_allowed_ip", return_value=False):
            for meth in ("OPTIONS", "TRACE"):
                st_f, hdr_f, raw_f = self.request_raw(meth, "/api/health")
                self.assertEqual(st_f, 403, f"{meth} bypassed IP allowlist!")
                self.assertIn("application/json", hdr_f["content-type"])
                self.assertEqual(
                    json.loads(raw_f.decode("utf-8"))["error"]["code"],
                    "client_ip_forbidden",
                )

    # ------------------------------------------------------------------
    # 9. Static file serving slot, NFD/NFC, permission errors, and payload limits
    # ------------------------------------------------------------------
    def test_static_web_slot_traversal_nfd_and_permission_error(self) -> None:
        st, body = self.request_json("GET", "/")
        self.assertEqual(st, 200)
        self.assertEqual(body["web_ui"], "not_installed")

        for bad_url in ("/../../etc/passwd", "/%2e%2e/%2e%2e/etc/passwd"):
            st_t, _, raw_t = self.request_raw("GET", bad_url)
            self.assertEqual(st_t, 403, f"Expected 403 for {bad_url}")
            err = json.loads(raw_t.decode("utf-8"))
            self.assertEqual(err["error"]["code"], "path_traversal")

        self.web_dir.mkdir(parents=True)
        (self.web_dir / "index.html").write_text("<h1>Mac Control UI</h1>", encoding="utf-8")
        (self.web_dir / "app.js").write_text("console.log('ok');", encoding="utf-8")
        korean_file = self.web_dir / unicodedata.normalize("NFC", "한글안내.txt")
        korean_file.write_text("안녕하세요", encoding="utf-8")
        os.symlink(str(self.canary_file), str(self.web_dir / "escape.txt"))

        st_idx, hdr_idx, raw_idx = self.request_raw("GET", "/")
        self.assertEqual(st_idx, 200)
        self.assertIn("text/html", hdr_idx["content-type"])
        self.assertIn(b"Mac Control UI", raw_idx)

        st_js, hdr_js, raw_js = self.request_raw("GET", "/app.js")
        self.assertEqual(st_js, 200)
        self.assertIn("javascript", hdr_js["content-type"])
        self.assertEqual(raw_js, b"console.log('ok');")

        # NFD URL-encoded Korean filename resolves cleanly
        nfd_url = "/" + quote(unicodedata.normalize("NFD", "한글안내.txt"))
        st_ko, _, raw_ko = self.request_raw("GET", nfd_url)
        self.assertEqual(st_ko, 200)
        self.assertEqual(raw_ko.decode("utf-8"), "안녕하세요")

        # Symlink escape inside web/ -> 403
        st_esc, _, raw_esc = self.request_raw("GET", "/escape.txt")
        self.assertEqual(st_esc, 403)
        self.assertEqual(json.loads(raw_esc.decode("utf-8"))["error"]["code"], "path_traversal")

        # Unreadable static file -> 403 forbidden JSON (not 500)
        secret_file = self.web_dir / "no_read.txt"
        secret_file.write_text("secret", encoding="utf-8")
        os.chmod(secret_file, 0o000)
        try:
            st_perm, hdr_perm, raw_perm = self.request_raw("GET", "/no_read.txt")
            self.assertEqual(st_perm, 403)
            self.assertIn("application/json", hdr_perm["content-type"])
            self.assertEqual(json.loads(raw_perm.decode("utf-8"))["error"]["code"], "forbidden")
        finally:
            os.chmod(secret_file, 0o644)

    def test_invalid_non_object_and_oversized_json_bodies(self) -> None:
        st, _, raw = self.request_raw("POST", "/api/modules/game-storage/apps", body=b"{not-json")
        self.assertEqual(st, 400)
        self.assertEqual(json.loads(raw.decode("utf-8"))["error"]["code"], "invalid_json")

        # Non-object JSON array [] -> 400 invalid_json
        st_arr, _, raw_arr = self.request_raw("POST", "/api/modules/game-storage/apps", body=b"[]")
        self.assertEqual(st_arr, 400)
        self.assertEqual(json.loads(raw_arr.decode("utf-8"))["error"]["code"], "invalid_json")

        # Oversized body (> 1 MiB) -> 413 payload_too_large
        conn = http.client.HTTPConnection(self.host, self.port, timeout=5)
        try:
            conn.putrequest("POST", "/api/modules/game-storage/apps")
            conn.putheader("Host", f"{self.host}:{self.port}")
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Content-Length", str(MAX_REQUEST_BODY_BYTES + 16))
            conn.endheaders()
            resp = conn.getresponse()
            raw_big = resp.read()
            self.assertEqual(resp.status, 413)
            self.assertEqual(
                json.loads(raw_big.decode("utf-8"))["error"]["code"],
                "payload_too_large",
            )
        finally:
            conn.close()

    def test_disabled_modules_env_override(self) -> None:
        with mock.patch.dict(os.environ, {"MAC_CONTROL_DISABLED_MODULES": "game_storage"}):
            self.app.reload_modules()
            h_status, h_data = self.request_json("GET", "/api/health")
            self.assertEqual(h_status, 200)
            self.assertEqual(h_data["enabled_modules"], ["system_ai"])

            ov_status, ov_data = self.request_json("GET", "/api/modules/game-storage/overview")
            self.assertEqual(ov_status, 503)
            self.assertEqual(ov_data["error"]["code"], "module_disabled")

        self.app.reload_modules()
        h_status2, h_data2 = self.request_json("GET", "/api/health")
        self.assertEqual(h_status2, 200)
        self.assertEqual(h_data2["enabled_modules"], ["game_storage", "system_ai"])

    def test_non_allowed_client_ip_rejected_with_403(self) -> None:
        with mock.patch("backend.server.is_allowed_ip", return_value=False):
            st, data = self.request_json("GET", "/api/health")
            self.assertEqual(st, 403)
            self.assertEqual(data["error"]["code"], "client_ip_forbidden")

    def test_config_store_write_failure_rolls_back_memory_state(self) -> None:
        before_apps = list(self.config_store.get_section("game_storage")["apps"])
        with mock.patch("backend.config.os.replace", side_effect=PermissionError("read-only fs")):
            st, data = self.request_json(
                "POST",
                "/api/modules/game-storage/apps",
                {"id": "failed-persist", "name": "Fail", "app_path": "/Applications/Fail.app"},
            )
            self.assertEqual(st, 500)
            self.assertEqual(data["error"]["code"], "config_write_failed")

        # In-memory state MUST remain unchanged (rolled back)
        after_apps = self.config_store.get_section("game_storage")["apps"]
        self.assertEqual(after_apps, before_apps)
        self.assertFalse(any(a["id"] == "failed-persist" for a in after_apps))


class IPv6AndMultiHostTestCase(unittest.TestCase):
    """Integration tests for IPv6 (::1) and simultaneous multi-host binding (P1-1, P1-2)."""

    def test_ipv6_loopback_server_binds_and_serves(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = ConfigStore(config_path=str(Path(td) / "config.json"))
            app = MacControlApp(config_store=cfg, system_ops=FakeSystemOps(), web_dir=Path(td) / "w")
            srv = create_server(host="::1", port=0, app=app, quiet=True)
            port = srv.server_address[1]
            thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            thread.start()
            try:
                conn = http.client.HTTPConnection("::1", port, timeout=5)
                try:
                    conn.request(
                        "GET",
                        "/api/health",
                        headers={
                            "Host": f"[::1]:{port}",
                            "Origin": f"http://[::1]:{port}",
                        },
                    )
                    resp = conn.getresponse()
                    body = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(resp.status, 200)
                    self.assertTrue(body["ok"])
                finally:
                    conn.close()
            finally:
                srv.shutdown()
                srv.server_close()
                thread.join(timeout=2)

    def test_multi_host_server_binds_ipv4_and_ipv6_simultaneously(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = ConfigStore(config_path=str(Path(td) / "config.json"))
            app = MacControlApp(config_store=cfg, system_ops=FakeSystemOps(), web_dir=Path(td) / "w")
            multi = create_multi_server(hosts=["127.0.0.1", "::1"], port=0, app=app, quiet=True)
            multi.start_background(poll_interval=0.05)
            try:
                self.assertEqual(len(multi.addresses), 2)
                for host, port in multi.addresses:
                    host_hdr = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
                    conn = http.client.HTTPConnection(host, port, timeout=5)
                    try:
                        conn.request("GET", "/api/health", headers={"Host": host_hdr})
                        resp = conn.getresponse()
                        data = json.loads(resp.read().decode("utf-8"))
                        self.assertEqual(resp.status, 200)
                        self.assertTrue(data["ok"])
                    finally:
                        conn.close()
            finally:
                multi.shutdown()
                multi.server_close()

    def test_detect_tailscale_ips_from_ifconfig(self) -> None:
        sample_ifconfig = (
            "lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST>\n"
            "\tinet 127.0.0.1 netmask 0xff000000\n"
            "en0: flags=8863<UP,BROADCAST,SMART,RUNNING>\n"
            "\tinet 192.168.1.42 netmask 0xffffff00 broadcast 192.168.1.255\n"
            "utun4: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST>\n"
            "\tinet 100.88.12.34 --> 100.88.12.34 netmask 0xffffffff\n"
            "\tinet6 fd7a:115c:a1e0::ab12 prefixlen 128\n"
            "\tinet6 fe80::1%utun4 prefixlen 64 scopeid 0x10\n"
        )
        fake_proc = mock.Mock(returncode=0, stdout=sample_ifconfig, stderr="")
        with mock.patch("backend.security.subprocess.run", return_value=fake_proc) as m_run:
            ips = detect_tailscale_ips()
            self.assertEqual(ips, ["100.88.12.34", "fd7a:115c:a1e0::ab12"])
            self.assertIs(m_run.call_args[1].get("shell"), False)


class SecurityUnitTestCase(unittest.TestCase):
    """Focused unit tests for network, ancestor symlinks, NFD/NFC, macOS ps parsing, and OS errors."""

    def test_bind_host_and_client_ip_allowlist(self) -> None:
        self.assertEqual(validate_bind_host("localhost"), "127.0.0.1")
        self.assertEqual(validate_bind_host("127.0.0.1"), "127.0.0.1")
        self.assertEqual(validate_bind_host("::1"), "::1")
        self.assertEqual(validate_bind_host("100.64.10.20"), "100.64.10.20")
        self.assertEqual(validate_bind_host("100.127.255.254"), "100.127.255.254")
        self.assertEqual(validate_bind_host("fd7a:115c:a1e0::1234"), "fd7a:115c:a1e0::1234")

        for forbidden in ("0.0.0.0", "::", "192.168.1.5", "10.0.0.1", "8.8.8.8", "example.com"):
            with self.assertRaises(SecurityError, msg=f"Should reject bind host {forbidden}"):
                validate_bind_host(forbidden)
            self.assertFalse(is_allowed_ip(forbidden))

        self.assertTrue(is_allowed_ip("::ffff:127.0.0.1"))
        self.assertTrue(is_allowed_ip("::ffff:100.100.100.100"))

    def test_cleanup_ancestor_symlink_volume_root_bypass_blocked(self) -> None:
        """P0-2: Ancestor symlink pointing back to Volumes root cannot bypass volume-root guard."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            volumes_dir = root / "Volumes"
            vol = volumes_dir / "게임디스크"
            vol.mkdir(parents=True)
            # Create loop symlink: <root>/Volumes/게임디스크/loop -> <root>/Volumes
            os.symlink(str(volumes_dir), str(vol / "loop"))

            bypass_path = str(vol / "loop" / "게임디스크")
            with self.assertRaises(SecurityError):
                validate_cleanup_target_path(bypass_path, allowed_roots=[str(volumes_dir)])

    def test_nonexistent_leaf_under_ancestor_symlink_escape_blocked(self) -> None:
        """P0-3: Non-existent leaf under an ancestor symlink escaping allowed roots MUST be rejected."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            outside = root / "outside_root"
            (outside / "etc").mkdir(parents=True)
            (outside / "tmp").mkdir(parents=True)

            volumes_dir = root / "Volumes"
            volumes_dir.mkdir()
            # Simulates macOS default /Volumes/Macintosh HD -> /
            os.symlink(str(outside), str(volumes_dir / "Macintosh HD"))

            with self.assertRaises(SecurityError):
                validate_data_path(
                    str(volumes_dir / "Macintosh HD" / "etc" / "nonexistent"),
                    allowed_roots=[str(volumes_dir)],
                )

            with self.assertRaises(SecurityError):
                validate_app_path(
                    str(volumes_dir / "Macintosh HD" / "tmp" / "Fake.app"),
                    allowed_roots=[str(volumes_dir)],
                )

            with self.assertRaises(SecurityError):
                validate_cleanup_target_path(
                    str(volumes_dir / "Macintosh HD" / "etc" / "nonexistent"),
                    allowed_roots=[str(volumes_dir)],
                )

    def test_cleanup_path_defense_in_depth(self) -> None:
        for dangerous in (
            "/",
            "/System",
            "/Applications",
            "/Volumes",
            "/Volumes/게임디스크",
            "~",
            "/Volumes/게임디스크/../etc",
            "/tmp/random",
        ):
            with self.assertRaises(SecurityError, msg=f"Should reject cleanup path {dangerous}"):
                validate_cleanup_target_path(dangerous)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            outside = root / "outside"
            outside.mkdir()
            allowed = root / "allowed"
            allowed.mkdir()
            link_target = allowed / "sneaky_link"
            os.symlink(str(outside), str(link_target))

            with self.assertRaises(SecurityError):
                validate_cleanup_target_path(str(link_target), allowed_roots=[str(allowed)])

    def test_app_symlink_escape_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            apps_root = root / "Apps"
            apps_root.mkdir()
            outside_app = root / "Outside.app"
            outside_app.mkdir()
            escape_link = apps_root / "Escape.app"
            os.symlink(str(outside_app), str(escape_link))

            with self.assertRaises(SecurityError):
                validate_app_path(str(escape_link), allowed_roots=[str(apps_root)])

    def test_volume_path_nfd_vs_nfc_and_slugify_nfc(self) -> None:
        """P1-6 & P2-4: NFD volume path under NFC root (and vice versa) validates cleanly."""
        self.assertEqual(validate_volume_path("/", ejectable=False), "/")
        self.assertEqual(validate_volume_path("/Volumes/게임디스크", ejectable=True), "/Volumes/게임디스크")

        with tempfile.TemporaryDirectory() as td:
            nfc_root = str(Path(td) / unicodedata.normalize("NFC", "볼륨루트"))
            nfd_vol = unicodedata.normalize("NFD", f"{nfc_root}/게임디스크")
            validated = validate_volume_path(
                nfd_vol,
                ejectable=True,
                allowed_volume_roots=[nfc_root],
            )
            self.assertEqual(validated, nfd_vol)

        nfc_id = slugify_id(unicodedata.normalize("NFC", "외장 SD카드"), [])
        nfd_id = slugify_id(unicodedata.normalize("NFD", "외장 SD카드"), [])
        self.assertEqual(nfc_id, nfd_id)

    def test_macos_ps_space_paths_parsed_without_16char_truncation(self) -> None:
        """P1-4: Verify two-pass ps -axo pid=,comm= and pid=,args= handles spaces cleanly."""
        ops = SystemOps()
        comm_stdout = (
            "  101 /Applications/Sample Launcher.app/Contents/MacOS/Sample Launcher\n"
            "  202 /Applications/SampleWineGame.app/Contents/MacOS/wineserver\n"
            "  303 /System/Library/CoreServices/Finder.app/Contents/MacOS/Finder\n"
        )
        args_stdout = (
            "  101 /Applications/Sample Launcher.app/Contents/MacOS/Sample Launcher --lang ko\n"
            "  202 /Applications/SampleWineGame.app/Contents/MacOS/wineserver -p /Volumes/게임디스크/SampleWineGame\n"
            "  303 /System/Library/CoreServices/Finder.app/Contents/MacOS/Finder\n"
        )

        def _fake_ps(cmd: List[str], **kwargs: Any) -> Any:
            self.assertIs(kwargs.get("shell"), False)
            if cmd == ["ps", "-axo", "pid=,comm="]:
                return mock.Mock(returncode=0, stdout=comm_stdout, stderr="")
            if cmd == ["ps", "-axo", "pid=,args="]:
                return mock.Mock(returncode=0, stdout=args_stdout, stderr="")
            raise AssertionError(f"Unexpected command: {cmd}")

        with mock.patch("backend.system_ops.subprocess.run", side_effect=_fake_ps):
            procs = ops.list_running_processes()

        by_pid = {p["pid"]: p for p in procs}
        self.assertEqual(by_pid[101]["name"], "Sample Launcher")
        self.assertEqual(
            by_pid[101]["executable"],
            "/Applications/Sample Launcher.app/Contents/MacOS/Sample Launcher",
        )
        self.assertIn("--lang ko", by_pid[101]["command"])
        self.assertEqual(by_pid[202]["name"], "wineserver")
        self.assertEqual(by_pid[303]["name"], "Finder")

    def test_system_ops_shell_false_and_timeout_handling(self) -> None:
        ops = SystemOps()
        fake_completed = mock.Mock(returncode=0, stdout="ok", stderr="")

        with mock.patch("backend.system_ops.subprocess.run", return_value=fake_completed) as m_run:
            res_launch = ops.launch_app("/Applications/Sample Launcher.app")
            self.assertTrue(res_launch["success"])
            args, kwargs = m_run.call_args
            self.assertEqual(args[0], ["open", "-a", "/Applications/Sample Launcher.app"])
            self.assertIs(kwargs.get("shell"), False)

        with mock.patch("backend.system_ops.subprocess.run", return_value=fake_completed) as m_run:
            res_eject = ops.eject_volume("/Volumes/게임디스크")
            self.assertTrue(res_eject["success"])
            args, kwargs = m_run.call_args
            self.assertEqual(args[0], ["diskutil", "eject", "/Volumes/게임디스크"])
            self.assertIs(kwargs.get("shell"), False)

        # P1-8: TimeoutExpired / OSError caught cleanly instead of raising unhandled exception
        with mock.patch(
            "backend.system_ops.subprocess.run",
            side_effect=subprocess.TimeoutExpired(cmd=["open"], timeout=15),
        ):
            res_to = ops.launch_app("/Applications/Sample Launcher.app")
            self.assertFalse(res_to["success"])
            self.assertEqual(res_to["returncode"], -1)

        with mock.patch(
            "backend.system_ops.subprocess.run",
            side_effect=OSError("diskutil missing"),
        ):
            res_err = ops.eject_volume("/Volumes/게임디스크")
            self.assertFalse(res_err["success"])
            self.assertEqual(res_err["returncode"], -1)
            self.assertIn("diskutil missing", res_err["stderr"])

    def test_terminate_processes_guards_protected_pids_and_escalates_sigkill(self) -> None:
        """P2-1: Refuses PID <= 1 or self PID; escalates stubborn PID from SIGTERM to SIGKILL."""
        ops = SystemOps()
        self_pid = os.getpid()
        sent_signals: List[Tuple[int, int]] = []
        killed_99999 = {"killed": False}

        def _fake_kill(pid: int, sig: int) -> None:
            sent_signals.append((pid, sig))
            if pid == 99999:
                if sig == signal.SIGKILL:
                    killed_99999["killed"] = True
                    return
                if sig == 0 and killed_99999["killed"]:
                    raise ProcessLookupError()
                return  # Still alive after SIGTERM until SIGKILL
            raise AssertionError(f"Should never signal protected PID {pid}!")

        with mock.patch("backend.system_ops.os.kill", side_effect=_fake_kill), mock.patch(
            "backend.system_ops.time.sleep"
        ):
            outcomes = ops.terminate_processes(
                [
                    {"pid": -1, "name": "pgroup"},
                    {"pid": 0, "name": "pgroup0"},
                    {"pid": 1, "name": "launchd"},
                    {"pid": self_pid, "name": "self"},
                    {"pid": 99999, "name": "stubborn_wine"},
                ],
                timeout_sec=0.0,
                reap_timeout_sec=0.1,
            )

        by_pid = {o["pid"]: o for o in outcomes}
        for bad_pid in (-1, 0, 1, self_pid):
            self.assertEqual(by_pid[bad_pid]["signal"], "SKIPPED")
            self.assertFalse(by_pid[bad_pid]["terminated"])

        self.assertEqual(by_pid[99999]["signal"], "SIGKILL")
        self.assertTrue(by_pid[99999]["terminated"])
        self.assertIn((99999, signal.SIGTERM), sent_signals)
        self.assertIn((99999, signal.SIGKILL), sent_signals)

    def test_clean_directory_contents_refuses_regular_file_target(self) -> None:
        ops = SystemOps()
        with tempfile.TemporaryDirectory() as td:
            regular = Path(td) / "important.dat"
            regular.write_bytes(b"keep-me")
            res = ops.clean_directory_contents(str(regular))
            self.assertEqual(res["deleted_files"], 0)
            self.assertTrue(res["errors"])
            self.assertTrue(regular.exists())


if __name__ == "__main__":
    unittest.main()
