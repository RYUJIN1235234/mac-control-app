"""Integration tests verifying backend static serving of the real web/ dashboard."""

from __future__ import annotations

import http.client
import json
import os
import re
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Dict, Optional, Tuple
from unittest import mock

from backend.config import ConfigStore
from tests.fixtures import seed_sample_storage
from backend.server import REPO_ROOT, MacControlApp, create_server
from tests.test_backend import FakeSystemOps
from tests.test_system_ai import FakeSystemAIOps

WEB_DIR = REPO_ROOT / "web"


class WebServingTestCase(unittest.TestCase):
    """Serve the real web/ directory through MacControlHTTPServer with mocked OS ops."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp_dir.name)
        self.config_file = self.root / "config.json"

        self.cleanup_root = self.root / "cleanup_sandbox"
        self.cache_dir = self.cleanup_root / "sample-cache"
        self.cache_dir.mkdir(parents=True)
        (self.cache_dir / "temp.dat").write_bytes(b"x" * 512)

        self.env_patcher = mock.patch.dict(
            os.environ,
            {"MAC_CONTROL_CONFIG": str(self.config_file)},
            clear=False,
        )
        self.env_patcher.start()

        self.config_store = ConfigStore()
        seed_sample_storage(self.config_store)

        def _set_safe_cleanup(section: dict) -> None:
            section["cleanup_targets"] = [
                {
                    "id": "sandbox-cache",
                    "name": "테스트 캐시",
                    "path": str(self.cache_dir),
                    "description": "테스트용 임시 캐시 폴더",
                    "mode": "contents",
                }
            ]

        self.config_store.mutate_section("game_storage", _set_safe_cleanup)

        self.fake_ops = FakeSystemOps()
        self.opencode_cfg = self.root / "opencode.json"
        self.opencode_cfg.write_text('{"provider": "lmstudio"}', encoding="utf-8")
        self.fake_ai_ops = FakeSystemAIOps(opencode_config_path=str(self.opencode_cfg))
        # Use default web_dir (REPO_ROOT / "web") to verify real static integration.
        self.app = MacControlApp(
            config_store=self.config_store,
            system_ops=self.fake_ops,
            system_ai_ops=self.fake_ai_ops,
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
        headers: Optional[Dict[str, str]] = None,
    ) -> Tuple[int, Dict[str, str], bytes]:
        conn = http.client.HTTPConnection(self.host, self.port, timeout=5)
        try:
            conn.request(method, path, headers=headers or {})
            resp = conn.getresponse()
            raw = resp.read()
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, resp_headers, raw
        finally:
            conn.close()

    def test_root_and_static_assets_served_with_correct_content_types(self) -> None:
        # GET / -> index.html
        status, headers, raw = self.request_raw("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers.get("content-type", ""))
        self.assertIn("charset=utf-8", headers.get("content-type", "").lower())
        self.assertEqual(headers.get("x-content-type-options"), "nosniff")
        html = raw.decode("utf-8")
        self.assertIn("Mac Control", html)
        self.assertIn("/styles.css", html)
        self.assertIn("/app.js", html)

        # HEAD / -> 200 with empty body
        head_status, head_headers, head_raw = self.request_raw("HEAD", "/")
        self.assertEqual(head_status, 200)
        self.assertIn("text/html", head_headers.get("content-type", ""))
        self.assertEqual(head_raw, b"")

        # GET /index.html
        idx_status, idx_headers, idx_raw = self.request_raw("GET", "/index.html")
        self.assertEqual(idx_status, 200)
        self.assertIn("text/html", idx_headers.get("content-type", ""))
        self.assertEqual(idx_raw, raw)

        # GET /styles.css
        css_status, css_headers, css_raw = self.request_raw("GET", "/styles.css")
        self.assertEqual(css_status, 200)
        self.assertIn("text/css", css_headers.get("content-type", ""))
        self.assertIn("charset=utf-8", css_headers.get("content-type", "").lower())
        self.assertIn(b"--bg-base", css_raw)

        # GET /app.js
        js_status, js_headers, js_raw = self.request_raw("GET", "/app.js")
        self.assertEqual(js_status, 200)
        self.assertIn("javascript", js_headers.get("content-type", ""))
        self.assertIn("charset=utf-8", js_headers.get("content-type", "").lower())
        self.assertIn(b"/api/health", js_raw)

        # GET /favicon.svg
        svg_status, svg_headers, svg_raw = self.request_raw("GET", "/favicon.svg")
        self.assertEqual(svg_status, 200)
        self.assertIn("image/svg+xml", svg_headers.get("content-type", ""))
        self.assertIn(b"<svg", svg_raw)

    def test_missing_asset_returns_404_and_traversal_returns_403(self) -> None:
        st_404, _, raw_404 = self.request_raw("GET", "/does-not-exist.js")
        self.assertEqual(st_404, 404)
        self.assertEqual(json.loads(raw_404.decode("utf-8"))["error"]["code"], "not_found")

        for bad_path in ("/../backend/server.py", "/%2e%2e/backend/server.py"):
            st_403, _, raw_403 = self.request_raw("GET", bad_path)
            self.assertEqual(st_403, 403, f"Expected 403 for {bad_path}")
            self.assertEqual(json.loads(raw_403.decode("utf-8"))["error"]["code"], "path_traversal")

    def test_api_endpoints_coexist_with_static_dashboard(self) -> None:
        for endpoint in (
            "/api/health",
            "/api/modules/game-storage/overview",
            "/api/modules/game-storage/cleanup/preview",
            "/api/modules/system-ai/overview",
        ):
            st, headers, raw = self.request_raw("GET", endpoint)
            self.assertEqual(st, 200, f"Expected 200 for {endpoint}")
            self.assertIn("application/json", headers.get("content-type", ""))
            payload = json.loads(raw.decode("utf-8"))
            self.assertTrue(payload["ok"])

    def test_web_assets_have_no_external_cdn_or_unsafe_dom_sinks(self) -> None:
        html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
        css = (WEB_DIR / "styles.css").read_text(encoding="utf-8")
        js = (WEB_DIR / "app.js").read_text(encoding="utf-8")

        # No external CDN URLs in HTML/CSS/JS
        for filename, content in (("index.html", html), ("styles.css", css), ("app.js", js)):
            self.assertNotRegex(
                content,
                r"https?://",
                f"{filename} must not reference external CDN/HTTP URLs.",
            )

        # No unsafe HTML sinks in JS (XSS prevention)
        for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
            self.assertNotIn(
                forbidden,
                js,
                f"web/app.js must not use unsafe sink '{forbidden}'.",
            )

        # Verify safe eject uses dry_run before confirm, and cleanup uses preview + confirm + target_ids
        self.assertRegex(js, r"dry_run:\s*true")
        self.assertRegex(js, r"confirm:\s*true")
        self.assertIn("/cleanup/preview", js)
        self.assertIn("/cleanup/run", js)
        self.assertIn("target_ids", js)

        # Verify Module 2 (system_ai) API endpoints & UI containers are wired
        self.assertIn("/api/modules/system-ai", js)
        self.assertIn("/lms/server", js)
        self.assertIn("/lms/model", js)
        self.assertIn("system-status-container", html)
        self.assertIn("lms-control-container", html)
        self.assertIn("loaded-models-container", html)
        self.assertIn("installed-models-container", html)

        # Verify QA P2 fixes: modalLocked safe closeModal, other_blocking_processes, target.error
        self.assertNotRegex(js, r'addEventListener\(\s*"click"\s*,\s*closeModal\s*\)')
        self.assertNotRegex(js, r"onClick:\s*closeModal\b")
        self.assertIn("other_blocking_processes", js)
        self.assertIn("target.error", js)

        # Ensure inline event handler attributes are not used in index.html
        self.assertNotRegex(html, re.compile(r"\son[a-z]+\s*=", re.IGNORECASE))


if __name__ == "__main__":
    unittest.main()
