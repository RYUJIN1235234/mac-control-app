"""HTTP server, API router, CSRF/Host/IP security middleware, IPv6/multi-host support, and static UI slot."""

from __future__ import annotations

import ipaddress
import json
import mimetypes
import os
import socket
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import parse_qs, urlsplit

from . import VERSION
from .config import ConfigStore
from .env import get_env
from .module_registry import BackendModule, ModuleRegistry
from .modules.game_storage import GameStorageModule
from .modules.system_ai import SystemAIModule, SystemAIOps
from .security import (
    APIError,
    NotFoundError,
    SecurityError,
    ValidationError,
    detect_tailscale_ips,
    is_allowed_ip,
    resolve_static_path,
    validate_bind_host,
    validate_host_header,
    validate_origin_header,
    validate_sec_fetch_site,
)
from .system_ops import SystemOps

MAX_REQUEST_BODY_BYTES = 1024 * 1024  # 1 MiB
REQUEST_SOCKET_TIMEOUT_SEC = 15
REPO_ROOT = Path(__file__).resolve().parent.parent
MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def default_web_dir() -> Path:
    env_dir = get_env("WEB_DIR")
    if env_dir:
        return Path(env_dir).expanduser()
    return REPO_ROOT / "web"


class MacControlApp:
    """Core application container wiring config, isolated modules, and static UI slot."""

    def __init__(
        self,
        config_store: Optional[ConfigStore] = None,
        system_ops: Optional[SystemOps] = None,
        web_dir: Optional[Path] = None,
        *,
        system_ai_ops: Optional[SystemAIOps] = None,
        enforce_client_ip: bool = True,
        allowed_hostnames: Optional[Sequence[str]] = None,
        allowed_app_roots: Optional[Sequence[str]] = None,
        allowed_data_roots: Optional[Sequence[str]] = None,
        allowed_volume_roots: Optional[Sequence[str]] = None,
        allowed_cleanup_roots: Optional[Sequence[str]] = None,
        size_cache_ttl_sec: float = 60.0,
        overview_cache_ttl_sec: Optional[float] = None,
        extra_module_factories: Optional[
            Dict[str, Tuple[str, Optional[Callable[[], BackendModule]]]]
        ] = None,
    ) -> None:
        self.config_store = config_store or ConfigStore()
        self.system_ops = system_ops or SystemOps()
        self.system_ai_ops = system_ai_ops
        self.web_dir = web_dir if web_dir is not None else default_web_dir()
        self.enforce_client_ip = enforce_client_ip
        self.allowed_hostnames = tuple(allowed_hostnames) if allowed_hostnames else ()

        self.registry = ModuleRegistry()
        self.registry.register(
            "game_storage",
            "/api/modules/game-storage",
            lambda: GameStorageModule(
                self.config_store,
                self.system_ops,
                allowed_app_roots=allowed_app_roots,
                allowed_data_roots=allowed_data_roots,
                allowed_volume_roots=allowed_volume_roots,
                allowed_cleanup_roots=allowed_cleanup_roots,
                size_cache_ttl_sec=size_cache_ttl_sec,
                **(
                    {"overview_cache_ttl_sec": overview_cache_ttl_sec}
                    if overview_cache_ttl_sec is not None
                    else {}
                ),
            ),
        )
        # Module 2: system_ai — completely decoupled from game_storage.
        self.registry.register(
            "system_ai",
            "/api/modules/system-ai",
            lambda: SystemAIModule(
                self.config_store,
                ai_ops=self.system_ai_ops,
                **(
                    {"overview_cache_ttl_sec": overview_cache_ttl_sec}
                    if overview_cache_ttl_sec is not None
                    else {}
                ),
            ),
        )

        if extra_module_factories:
            for mod_name, (prefix, factory) in extra_module_factories.items():
                self.registry.register(mod_name, prefix, factory)

        self.registry.load_all(self.config_store)

    def reload_modules(self) -> None:
        self.registry.load_all(self.config_store)

    def handle_api_request(
        self,
        method: str,
        path: str,
        query: Dict[str, List[str]],
        body: Optional[Dict[str, Any]],
    ) -> Tuple[int, Dict[str, Any]]:
        clean_path = "/" + path.strip("/") if path.strip("/") else "/"

        if clean_path == "/api/health":
            if method != "GET":
                raise APIError(405, "method_not_allowed", f"Method {method} not allowed.")
            return 200, {
                "ok": True,
                "service": "mac-control",
                "version": VERSION,
                "status": "healthy",
                "enabled_modules": self.registry.enabled_module_names(),
                "available_modules": self.registry.available_modules_summary(),
                "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            }

        resolved = self.registry.resolve(clean_path)
        if resolved is not None:
            module, subpath = resolved
            return module.handle_request(method, subpath, query, body)

        raise NotFoundError(f"Unknown API endpoint: {clean_path}")


class MacControlHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: Tuple[str, int],
        request_handler_class: type,
        app: MacControlApp,
        quiet: bool = False,
    ) -> None:
        self.app = app
        self.quiet = quiet
        super().__init__(server_address, request_handler_class)


class MacControlHTTPServerV6(MacControlHTTPServer):
    address_family = socket.AF_INET6


class MultiHostServer:
    """Hosts multiple MacControlHTTPServer listeners simultaneously (e.g. 127.0.0.1 + Tailscale IP)."""

    def __init__(self, servers: Sequence[MacControlHTTPServer]) -> None:
        if not servers:
            raise ValueError("MultiHostServer requires at least one HTTP server.")
        self.servers: List[MacControlHTTPServer] = list(servers)
        self._threads: List[threading.Thread] = []

    @property
    def addresses(self) -> List[Tuple[str, int]]:
        return [(str(s.server_address[0]), int(s.server_address[1])) for s in self.servers]

    def start_background(self, poll_interval: float = 0.2) -> None:
        self._threads = []
        for srv in self.servers:
            thread = threading.Thread(
                target=srv.serve_forever,
                kwargs={"poll_interval": poll_interval},
                daemon=True,
            )
            thread.start()
            self._threads.append(thread)

    def serve_forever(self, poll_interval: float = 0.5) -> None:
        if len(self.servers) == 1:
            self.servers[0].serve_forever(poll_interval=poll_interval)
            return
        self._threads = []
        for srv in self.servers[1:]:
            thread = threading.Thread(
                target=srv.serve_forever,
                kwargs={"poll_interval": poll_interval},
                daemon=True,
            )
            thread.start()
            self._threads.append(thread)
        try:
            self.servers[0].serve_forever(poll_interval=poll_interval)
        finally:
            self.shutdown()

    def shutdown(self) -> None:
        for srv in self.servers:
            try:
                srv.shutdown()
            except Exception:  # noqa: BLE001
                pass
        for thread in self._threads:
            thread.join(timeout=2)
        self._threads = []

    def server_close(self) -> None:
        for srv in self.servers:
            try:
                srv.server_close()
            except Exception:  # noqa: BLE001
                pass


class MacControlRequestHandler(BaseHTTPRequestHandler):
    server: MacControlHTTPServer
    timeout = REQUEST_SOCKET_TIMEOUT_SEC

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        if not getattr(self.server, "quiet", False):
            super().log_message(format, *args)

    def _send_json(self, status_code: int, payload: Dict[str, Any]) -> None:
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if getattr(self, "command", None) != "HEAD":
            self.wfile.write(encoded)

    def _send_bytes(
        self,
        status_code: int,
        content: bytes,
        content_type: str,
    ) -> None:
        self.send_response(status_code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(content)

    def send_error(
        self,
        code: int,
        message: Optional[str] = None,
        explain: Optional[str] = None,
    ) -> None:
        """Enforce IP allowlist even on unimplemented methods (TRACE, etc.) and always return JSON."""
        try:
            self._check_client_ip()
        except APIError as err:
            self._send_json(err.status_code, err.to_dict())
            return

        error_code = "method_not_implemented" if code == 501 else f"http_{code}"
        self._send_json(
            code,
            {
                "ok": False,
                "error": {
                    "code": error_code,
                    "message": message or "Request error.",
                    "details": {},
                },
            },
        )

    def _check_client_ip(self) -> None:
        if not self.server.app.enforce_client_ip:
            return
        client_ip = self.client_address[0]
        if not is_allowed_ip(client_ip):
            raise SecurityError(
                "client_ip_forbidden",
                f"Client IP '{client_ip}' is not permitted (localhost or Tailscale only).",
                status_code=403,
            )

    def _check_request_security(self, method: str, is_api: bool) -> None:
        req_host = validate_host_header(
            self.headers.get("Host"),
            allowed_hostnames=self.server.app.allowed_hostnames,
        )
        server_port = int(self.server.server_address[1])

        # Validate Origin whenever present on API or mutating requests.
        if is_api or method in MUTATING_METHODS:
            validate_origin_header(
                self.headers.get("Origin"),
                req_host=req_host,
                server_port=server_port,
                allowed_hostnames=self.server.app.allowed_hostnames,
            )

        # Reject browser cross-site Fetch Metadata on mutating requests (and cross-site API requests).
        if method in MUTATING_METHODS or is_api:
            validate_sec_fetch_site(self.headers.get("Sec-Fetch-Site"))

    def _validate_json_content_type(self, has_body: bool) -> None:
        raw_ct = self.headers.get("Content-Type")
        if raw_ct is None:
            if has_body:
                raise APIError(
                    415,
                    "unsupported_media_type",
                    "Content-Type must be 'application/json' when sending a request body.",
                )
            return
        media_type = raw_ct.split(";", 1)[0].strip().lower()
        if media_type != "application/json":
            raise APIError(
                415,
                "unsupported_media_type",
                f"Unsupported Content-Type '{raw_ct}'. Expected 'application/json'.",
            )

    def _read_json_body(self) -> Optional[Dict[str, Any]]:
        if self.headers.get("Transfer-Encoding") is not None:
            raise APIError(
                411,
                "length_required",
                "Transfer-Encoding is not supported; provide an explicit Content-Length.",
            )

        content_length_raw = self.headers.get("Content-Length")
        if content_length_raw is None:
            self._validate_json_content_type(has_body=False)
            return {}
        try:
            content_length = int(content_length_raw)
        except ValueError as exc:
            raise ValidationError("invalid_content_length", "Invalid Content-Length header.") from exc

        if content_length < 0:
            raise ValidationError("invalid_content_length", "Negative Content-Length header.")
        if content_length > MAX_REQUEST_BODY_BYTES:
            self.close_connection = True
            raise APIError(
                413,
                "payload_too_large",
                f"Request body exceeds {MAX_REQUEST_BODY_BYTES} bytes limit.",
            )

        self._validate_json_content_type(has_body=content_length > 0)
        if content_length == 0:
            return {}

        raw = self.rfile.read(content_length)
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValidationError("invalid_json", f"Invalid JSON request body: {exc}") from exc

        if not isinstance(parsed, dict):
            raise ValidationError("invalid_json", "JSON request body must be an object.")
        return parsed

    def _handle_static(self, raw_path: str) -> None:
        web_dir = self.server.app.web_dir
        # Always run traversal check before inspecting filesystem.
        candidate = resolve_static_path(web_dir, raw_path)

        if not web_dir.is_dir():
            if raw_path in ("", "/"):
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "service": "mac-control",
                        "version": VERSION,
                        "web_ui": "not_installed",
                        "api_health": "/api/health",
                    },
                )
                return
            raise NotFoundError("Web UI is not installed yet.")

        if candidate.is_dir():
            candidate = candidate / "index.html"

        if not candidate.is_file():
            raise NotFoundError(f"Static file not found: {raw_path}")

        # Re-verify symlink containment on resolved file.
        try:
            candidate.resolve().relative_to(web_dir.resolve())
        except ValueError as exc:
            raise SecurityError(
                "path_traversal",
                "Access outside web root is forbidden.",
                status_code=403,
            ) from exc

        try:
            content = candidate.read_bytes()
        except PermissionError as exc:
            raise APIError(
                403,
                "forbidden",
                "Permission denied reading static file.",
            ) from exc
        except FileNotFoundError as exc:
            raise NotFoundError(f"Static file not found: {raw_path}") from exc
        except OSError as exc:
            raise APIError(
                500,
                "static_read_error",
                "Failed to read static file.",
            ) from exc

        content_type, _ = mimetypes.guess_type(str(candidate))
        if not content_type:
            content_type = "application/octet-stream"
        elif content_type.startswith("text/") or content_type in (
            "application/javascript",
            "application/json",
        ):
            content_type = f"{content_type}; charset=utf-8"

        self._send_bytes(200, content, content_type)

    def _dispatch(self, method: str) -> None:
        try:
            self._check_client_ip()
            parsed = urlsplit(self.path)
            raw_path = parsed.path or "/"
            query = parse_qs(parsed.query)
            is_api = raw_path == "/api" or raw_path.startswith("/api/")

            self._check_request_security(method, is_api=is_api)

            if is_api:
                if method == "OPTIONS":
                    raise APIError(405, "method_not_allowed", "Method OPTIONS not allowed.")
                body = self._read_json_body() if method in ("POST", "PUT", "PATCH") else None
                status, response = self.server.app.handle_api_request(
                    method,
                    raw_path,
                    query,
                    body,
                )
                self._send_json(status, response)
                return

            if method in ("GET", "HEAD"):
                self._handle_static(raw_path)
                return

            raise APIError(405, "method_not_allowed", f"Method {method} not allowed.")
        except APIError as err:
            self._send_json(err.status_code, err.to_dict())
        except Exception:  # noqa: BLE001 — avoid leaking tracebacks to HTTP clients
            self._send_json(
                500,
                {
                    "ok": False,
                    "error": {
                        "code": "internal_error",
                        "message": "An unexpected internal server error occurred.",
                        "details": {},
                    },
                },
            )

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_HEAD(self) -> None:  # noqa: N802
        self._dispatch("HEAD")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")

    def do_DELETE(self) -> None:  # noqa: N802
        self._dispatch("DELETE")

    def do_PUT(self) -> None:  # noqa: N802
        self._dispatch("PUT")

    def do_PATCH(self) -> None:  # noqa: N802
        self._dispatch("PATCH")

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._dispatch("OPTIONS")


def create_server(
    host: Optional[str] = None,
    port: Optional[int] = None,
    app: Optional[MacControlApp] = None,
    *,
    quiet: bool = False,
) -> MacControlHTTPServer:
    """Create a validated IPv4 or IPv6 MacControlHTTPServer bound only to localhost or Tailscale."""
    application = app or MacControlApp()
    server_cfg = application.config_store.get_section("server")
    raw_host = host if host is not None else str(server_cfg.get("host", "127.0.0.1"))
    resolved_port = int(port if port is not None else server_cfg.get("port", 8765))
    validated_host = validate_bind_host(raw_host)

    server_cls = (
        MacControlHTTPServerV6
        if ipaddress.ip_address(validated_host).version == 6
        else MacControlHTTPServer
    )
    return server_cls(
        (validated_host, resolved_port),
        MacControlRequestHandler,
        app=application,
        quiet=quiet,
    )


def create_multi_server(
    hosts: Optional[Sequence[str]] = None,
    port: Optional[int] = None,
    app: Optional[MacControlApp] = None,
    *,
    bind_tailscale: Optional[bool] = None,
    quiet: bool = False,
) -> MultiHostServer:
    """Bind localhost and/or Tailscale interfaces simultaneously without ever binding 0.0.0.0."""
    application = app or MacControlApp()
    server_cfg = application.config_store.get_section("server")
    resolved_port = int(port if port is not None else server_cfg.get("port", 8765))

    if hosts is not None:
        raw_hosts = list(hosts)
    elif isinstance(server_cfg.get("hosts"), list) and server_cfg["hosts"]:
        raw_hosts = [str(h) for h in server_cfg["hosts"]]
    else:
        raw_hosts = [str(server_cfg.get("host", "127.0.0.1"))]

    use_tailscale = (
        bool(bind_tailscale)
        if bind_tailscale is not None
        else bool(server_cfg.get("bind_tailscale", False))
    )
    if use_tailscale:
        raw_hosts.extend(detect_tailscale_ips())

    validated_hosts: List[str] = []
    seen = set()
    for raw_host in raw_hosts:
        validated = validate_bind_host(raw_host)
        if validated not in seen:
            seen.add(validated)
            validated_hosts.append(validated)

    bound: List[MacControlHTTPServer] = []
    try:
        for h in validated_hosts:
            srv = create_server(host=h, port=resolved_port, app=application, quiet=quiet)
            bound.append(srv)
    except Exception:
        for srv in bound:
            try:
                srv.server_close()
            except Exception:  # noqa: BLE001
                pass
        raise

    return MultiHostServer(bound)
