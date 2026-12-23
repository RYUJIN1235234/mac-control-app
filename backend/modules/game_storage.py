"""Module 1: game_storage — dynamic apps/volumes, disk & process monitor, launcher, safe eject, cleanup."""

from __future__ import annotations

import os
import posixpath
import re
import threading
import unicodedata
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple
from urllib.parse import unquote

from ..cache import BoundedTTLCache, TTLSingleFlightCache
from ..config import ConfigStore
from ..module_registry import BackendModule
from ..security import (
    APIError,
    ConflictError,
    NotFoundError,
    SecurityError,
    ValidationError,
    check_raw_path_safety,
    require_strict_confirm,
    slugify_id,
    validate_app_path,
    validate_cleanup_target_path,
    validate_data_path,
    validate_resource_id,
    validate_volume_path,
)
from ..system_ops import SystemOps

WINE_EXEC_PATTERN = re.compile(
    r"(?:^|[/._\-\s])("
    r"wine|wine64|wineserver|wine-preloader|wine64-preloader|"
    r"crossover|whisky|gptk|d3dmetal|finewine"
    r")(?:$|[/._\-\s])",
    re.IGNORECASE,
)

WINE_BUNDLE_SUBSTRINGS = (
    "finewine",
    "crossover",
    "whisky",
    "d3dmetal",
)

OVERVIEW_DEFAULT_SCAN_MAX_ENTRIES = 200_000
OVERVIEW_DEFAULT_SCAN_MAX_SECONDS = 3.0
# Short TTL for GET /overview so concurrent pollers (menubar + web dashboard) share one scan.
OVERVIEW_DEFAULT_CACHE_TTL_SEC = 3.0
# Directory size cache: hard cap on entries; stale entries kept (for include_sizes=false) this long.
SIZE_CACHE_MAX_ENTRIES = 64
SIZE_CACHE_RETAIN_SEC = 600.0


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def _path_is_on_volume(path: Optional[str], volume_path: str) -> bool:
    if not path:
        return False
    p = _nfc(posixpath.normpath(path))
    v = _nfc(posixpath.normpath(volume_path))
    if v == "/":
        return p.startswith("/")
    return p == v or p.startswith(v.rstrip("/") + "/")


def _extract_executable_from_command(command: str) -> str:
    """Best-effort extraction of executable path from a command line (supporting .app spaces)."""
    stripped = command.strip()
    if not stripped:
        return ""
    app_match = re.match(r"^([^\x00]+?\.app/Contents/MacOS/[^\s]+)", stripped)
    if app_match:
        return app_match.group(1)
    return stripped.split(None, 1)[0]


def _is_wine_process(name: str, executable: str, command: str) -> bool:
    """Determine if a process is a Wine/translation runtime based strictly on its executable."""
    exe_path = executable.strip() if executable else _extract_executable_from_command(command)
    candidates = [_nfc(name).lower(), _nfc(exe_path).lower()]
    if exe_path:
        candidates.append(_nfc(posixpath.basename(exe_path.rstrip("/"))).lower())

    for cand in candidates:
        if not cand:
            continue
        if WINE_EXEC_PATTERN.search(cand):
            return True
        if any(sub in cand for sub in WINE_BUNDLE_SUBSTRINGS):
            return True
    return False


def _command_references_volume(command: str, volume_path: str) -> bool:
    """Boundary-aware volume path match so /Volumes/게임 does not match /Volumes/게임디스크."""
    if not command or not volume_path or volume_path == "/":
        return False
    cmd_norm = _nfc(command).lower()
    vol_norm = _nfc(posixpath.normpath(volume_path)).lower()
    pattern = re.compile(
        r"(?:^|[\s\"'=:,;(])" + re.escape(vol_norm) + r"(?:$|/|[\s\"':,;)])"
    )
    return pattern.search(cmd_norm) is not None


def _matches_registered_app(
    app: Dict[str, Any],
    name: str,
    executable: str,
    command: str,
) -> bool:
    """Strictly match a process against a registered macOS app without short-substring false positives."""
    app_path = _nfc(str(app.get("app_path", ""))).lower().rstrip("/")
    app_name = _nfc(str(app.get("name", ""))).strip().lower()
    bundle_stem = posixpath.basename(app_path)
    if bundle_stem.endswith(".app"):
        bundle_stem = bundle_stem[:-4]

    exe_path = executable.strip() if executable else _extract_executable_from_command(command)
    exe_norm = _nfc(exe_path).lower()
    cmd_norm = _nfc(command).lower()
    proc_name_norm = _nfc(name).strip().lower()
    exe_base_norm = _nfc(posixpath.basename(exe_path.rstrip("/"))).lower() if exe_path else ""

    if app_path:
        app_boundary = re.compile(
            r"(?:^|[\s\"'=:])" + re.escape(app_path) + r"(?:$|/|[\s\"':])"
        )
        if app_boundary.search(exe_norm) or app_boundary.search(cmd_norm):
            return True

    if bundle_stem and proc_name_norm == bundle_stem:
        return True
    if bundle_stem and exe_base_norm == bundle_stem:
        return True
    if app_name and proc_name_norm == app_name:
        return True
    if app_name and exe_base_norm == app_name:
        return True
    return False


def _parse_bool_query(query: Dict[str, List[str]], key: str, default: bool) -> bool:
    values = query.get(key)
    if not values:
        return default
    raw = values[-1].strip().lower()
    if raw in ("1", "true", "yes"):
        return True
    if raw in ("0", "false", "no"):
        return False
    return default


class GameStorageModule(BackendModule):
    """Independent Module 1 for game storage, launchers, external SD card eject, and safe cleanup."""

    name = "game_storage"
    api_prefix = "/api/modules/game-storage"

    def __init__(
        self,
        config_store: ConfigStore,
        system_ops: SystemOps,
        *,
        allowed_app_roots: Optional[Sequence[str]] = None,
        allowed_data_roots: Optional[Sequence[str]] = None,
        allowed_volume_roots: Optional[Sequence[str]] = None,
        allowed_cleanup_roots: Optional[Sequence[str]] = None,
        size_cache_ttl_sec: float = 60.0,
        overview_scan_max_entries: Optional[int] = OVERVIEW_DEFAULT_SCAN_MAX_ENTRIES,
        overview_scan_max_seconds: Optional[float] = OVERVIEW_DEFAULT_SCAN_MAX_SECONDS,
        overview_cache_ttl_sec: float = OVERVIEW_DEFAULT_CACHE_TTL_SEC,
        size_cache_max_entries: int = SIZE_CACHE_MAX_ENTRIES,
    ) -> None:
        self.config_store = config_store
        self.system_ops = system_ops
        self.allowed_app_roots = allowed_app_roots
        self.allowed_data_roots = allowed_data_roots
        self.allowed_volume_roots = allowed_volume_roots
        self.allowed_cleanup_roots = allowed_cleanup_roots
        self.size_cache_ttl_sec = max(0.0, float(size_cache_ttl_sec))
        self.overview_scan_max_entries = overview_scan_max_entries
        self.overview_scan_max_seconds = overview_scan_max_seconds
        self._size_cache_lock = threading.RLock()
        self._dir_size_cache = BoundedTTLCache(
            self.size_cache_ttl_sec,
            max_entries=size_cache_max_entries,
            retain_sec=max(self.size_cache_ttl_sec, SIZE_CACHE_RETAIN_SEC),
        )
        self._overview_cache = TTLSingleFlightCache(overview_cache_ttl_sec)

    def handle_request(
        self,
        method: str,
        subpath: str,
        query: Dict[str, List[str]],
        body: Optional[Dict[str, Any]],
    ) -> Tuple[int, Dict[str, Any]]:
        clean_path = "/" + subpath.strip("/") if subpath.strip("/") else "/"
        segments = [unquote(seg) for seg in clean_path.strip("/").split("/") if seg]
        payload = body if isinstance(body, dict) else {}

        # GET /overview
        if segments == ["overview"]:
            if method != "GET":
                raise APIError(405, "method_not_allowed", f"Method {method} not allowed.")
            return 200, self.get_cached_overview(query=query)

        if method in ("GET", "HEAD", "OPTIONS"):
            return self._route(method, segments, payload, clean_path)
        # Any mutating request (POST/DELETE/...) may change state shown in /overview:
        # drop the overview cache regardless of outcome so the next poll is never stale.
        try:
            return self._route(method, segments, payload, clean_path)
        finally:
            self._overview_cache.invalidate()

    def _route(
        self,
        method: str,
        segments: List[str],
        payload: Dict[str, Any],
        clean_path: str,
    ) -> Tuple[int, Dict[str, Any]]:

        # /apps
        if segments == ["apps"]:
            if method == "GET":
                return 200, {"ok": True, "apps": self._get_apps()}
            if method == "POST":
                created = self.add_app(payload)
                return 201, {"ok": True, "app": created}
            raise APIError(405, "method_not_allowed", f"Method {method} not allowed.")

        # /apps/<id>
        if len(segments) == 2 and segments[0] == "apps":
            if method == "DELETE":
                removed = self.delete_app(segments[1])
                return 200, {"ok": True, "deleted_id": removed["id"], "app": removed}
            raise APIError(405, "method_not_allowed", f"Method {method} not allowed.")

        # /apps/<id>/launch
        if len(segments) == 3 and segments[0] == "apps" and segments[2] == "launch":
            if method == "POST":
                return 200, self.launch_app(segments[1])
            raise APIError(405, "method_not_allowed", f"Method {method} not allowed.")

        # /volumes
        if segments == ["volumes"]:
            if method == "GET":
                return 200, {"ok": True, "volumes": self._get_volumes()}
            if method == "POST":
                created = self.add_volume(payload)
                return 201, {"ok": True, "volume": created}
            raise APIError(405, "method_not_allowed", f"Method {method} not allowed.")

        # /volumes/discover (mounted external disks not registered yet)
        if segments == ["volumes", "discover"]:
            if method != "GET":
                raise APIError(405, "method_not_allowed", f"Method {method} not allowed.")
            return 200, self.discover_volumes()

        # /volumes/<id>
        if len(segments) == 2 and segments[0] == "volumes":
            if method == "DELETE":
                removed = self.delete_volume(segments[1])
                return 200, {"ok": True, "deleted_id": removed["id"], "volume": removed}
            raise APIError(405, "method_not_allowed", f"Method {method} not allowed.")

        # /volumes/<id>/eject
        if len(segments) == 3 and segments[0] == "volumes" and segments[2] == "eject":
            if method == "POST":
                return 200, self.eject_volume(segments[1], payload)
            raise APIError(405, "method_not_allowed", f"Method {method} not allowed.")

        # /cleanup/preview
        if segments == ["cleanup", "preview"]:
            if method != "GET":
                raise APIError(405, "method_not_allowed", f"Method {method} not allowed.")
            return 200, self.cleanup_preview()

        # /cleanup/run
        if segments == ["cleanup", "run"]:
            if method != "POST":
                raise APIError(405, "method_not_allowed", f"Method {method} not allowed.")
            return 200, self.cleanup_run(payload)

        raise NotFoundError(f"Unknown game_storage endpoint: {clean_path}")

    # ------------------------------------------------------------------
    # Config & cache helpers
    # ------------------------------------------------------------------
    def _section(self) -> Dict[str, Any]:
        return self.config_store.get_section("game_storage")

    def _get_apps(self) -> List[Dict[str, Any]]:
        apps = self._section().get("apps", [])
        if not isinstance(apps, list):
            return []
        return [
            a
            for a in apps
            if isinstance(a, dict)
            and isinstance(a.get("id"), str)
            and isinstance(a.get("name"), str)
            and isinstance(a.get("app_path"), str)
        ]

    def _get_volumes(self) -> List[Dict[str, Any]]:
        volumes = self._section().get("volumes", [])
        if not isinstance(volumes, list):
            return []
        return [
            v
            for v in volumes
            if isinstance(v, dict)
            and isinstance(v.get("id"), str)
            and isinstance(v.get("name"), str)
            and isinstance(v.get("path"), str)
        ]

    def _get_cleanup_targets(self) -> List[Dict[str, Any]]:
        targets = self._section().get("cleanup_targets", [])
        if not isinstance(targets, list):
            return []
        return [
            t
            for t in targets
            if isinstance(t, dict)
            and isinstance(t.get("id"), str)
            and isinstance(t.get("name"), str)
            and isinstance(t.get("path"), str)
        ]

    def _invalidate_size_cache(self, path: Optional[str] = None) -> None:
        with self._size_cache_lock:
            if path is None:
                self._dir_size_cache.clear()
                return
            norm = _nfc(posixpath.normpath(path))
            for key in self._dir_size_cache.keys():
                if key == norm or norm.startswith(key.rstrip("/") + "/") or key.startswith(norm.rstrip("/") + "/"):
                    self._dir_size_cache.pop(key, None)

    def _get_cached_dir_stats(
        self,
        data_path: str,
        *,
        refresh: bool = False,
        include_sizes: bool = True,
    ) -> Optional[Dict[str, Any]]:
        cache_key = _nfc(posixpath.normpath(data_path))

        with self._size_cache_lock:
            cached = self._dir_size_cache.get_entry(cache_key)
            if not include_sizes:
                return dict(cached[1]) if cached is not None else None
            if not refresh and self._dir_size_cache.is_fresh(cached):
                return dict(cached[1])

        stats = self.system_ops.get_dir_stats(
            data_path,
            max_entries=self.overview_scan_max_entries,
            max_seconds=self.overview_scan_max_seconds,
        )
        with self._size_cache_lock:
            self._dir_size_cache.set(cache_key, dict(stats))
        return stats

    # ------------------------------------------------------------------
    # Overview & process inspection
    # ------------------------------------------------------------------
    def _detect_game_and_wine_processes(
        self,
        apps: List[Dict[str, Any]],
        volumes: List[Dict[str, Any]],
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Set[int]]]:
        all_procs = self.system_ops.list_running_processes()
        self_pid = os.getpid()

        volume_open_pids: Dict[str, Set[int]] = {}
        for vol in volumes:
            vol_path = vol.get("path", "")
            if vol_path and vol_path != "/":
                volume_open_pids[vol["id"]] = self.system_ops.list_pids_using_volume(vol_path)

        matched: List[Dict[str, Any]] = []
        for proc in all_procs:
            try:
                pid = int(proc.get("pid", 0))
            except (TypeError, ValueError):
                continue
            if pid <= 0 or pid == self_pid:
                continue

            name = str(proc.get("name", ""))
            executable = str(proc.get("executable", ""))
            command = str(proc.get("command", ""))

            is_wine = _is_wine_process(name, executable, command)

            matched_app_id: Optional[str] = None
            matched_app: Optional[Dict[str, Any]] = None
            for app in apps:
                if _matches_registered_app(app, name, executable, command):
                    matched_app_id = app["id"]
                    matched_app = app
                    break

            if not is_wine and matched_app_id is None:
                continue

            using_volumes: List[str] = []
            for vol in volumes:
                vol_id = vol["id"]
                vol_path = vol.get("path", "")
                if not vol_path or vol_path == "/":
                    continue
                uses_vol = (
                    pid in volume_open_pids.get(vol_id, set())
                    or _command_references_volume(command, vol_path)
                    or (
                        matched_app is not None
                        and (
                            matched_app.get("volume_id") == vol_id
                            or _path_is_on_volume(matched_app.get("data_path"), vol_path)
                        )
                    )
                )
                if uses_vol:
                    using_volumes.append(vol_id)

            matched.append(
                {
                    "pid": pid,
                    "name": name,
                    "command": command,
                    "kind": "wine" if is_wine else "game",
                    "app_id": matched_app_id,
                    "using_volumes": using_volumes,
                }
            )

        return matched, volume_open_pids

    def get_cached_overview(self, query: Optional[Dict[str, List[str]]] = None) -> Dict[str, Any]:
        """TTL + single-flight wrapper around get_overview(); refresh_sizes=true always bypasses it."""
        q = query or {}
        refresh_sizes = _parse_bool_query(q, "refresh_sizes", default=False)
        include_sizes = _parse_bool_query(q, "include_sizes", default=True)
        if refresh_sizes:
            self._overview_cache.invalidate()
            return self.get_overview(query=query)
        return self._overview_cache.get_or_compute(
            ("overview", include_sizes),
            lambda: self.get_overview(query=query),
        )

    def invalidate_overview_cache(self) -> None:
        self._overview_cache.invalidate()

    def get_overview(self, query: Optional[Dict[str, List[str]]] = None) -> Dict[str, Any]:
        q = query or {}
        refresh_sizes = _parse_bool_query(q, "refresh_sizes", default=False)
        include_sizes = _parse_bool_query(q, "include_sizes", default=True)

        volumes_cfg = self._get_volumes()
        apps_cfg = self._get_apps()
        processes, _ = self._detect_game_and_wine_processes(apps_cfg, volumes_cfg)

        running_app_ids = {p["app_id"] for p in processes if p.get("app_id")}

        volume_items: List[Dict[str, Any]] = []
        mounted_volumes = 0
        for vol in volumes_cfg:
            vol_path = vol["path"]
            mounted = self.system_ops.is_mounted(vol_path)
            usage = self.system_ops.get_disk_usage(vol_path) if mounted else None
            if mounted:
                mounted_volumes += 1
            volume_items.append(
                {
                    "id": vol["id"],
                    "name": vol["name"],
                    "path": vol_path,
                    "ejectable": bool(vol.get("ejectable", False)),
                    "mounted": mounted,
                    "total_bytes": usage["total_bytes"] if usage else None,
                    "used_bytes": usage["used_bytes"] if usage else None,
                    "free_bytes": usage["free_bytes"] if usage else None,
                    "used_percent": usage["used_percent"] if usage else None,
                }
            )

        app_items: List[Dict[str, Any]] = []
        installed_apps = 0
        total_game_data_bytes = 0
        for app in apps_cfg:
            app_path = app["app_path"]
            data_path = app.get("data_path")
            installed = self.system_ops.is_app_installed(app_path)
            if installed:
                installed_apps += 1

            data_exists = False
            data_size_bytes: Optional[int] = None
            if data_path:
                stats = self._get_cached_dir_stats(
                    data_path,
                    refresh=refresh_sizes,
                    include_sizes=include_sizes,
                )
                if stats is not None:
                    data_exists = bool(stats["exists"])
                    if data_exists:
                        data_size_bytes = int(stats["size_bytes"])
                        total_game_data_bytes += data_size_bytes

            app_items.append(
                {
                    "id": app["id"],
                    "name": app["name"],
                    "app_path": app_path,
                    "data_path": data_path,
                    "volume_id": app.get("volume_id"),
                    "category": app.get("category", "game"),
                    "installed": installed,
                    "data_exists": data_exists,
                    "data_size_bytes": data_size_bytes,
                    "running": app["id"] in running_app_ids,
                }
            )

        return {
            "ok": True,
            "volumes": volume_items,
            "apps": app_items,
            "processes": processes,
            "summary": {
                "total_volumes": len(volume_items),
                "mounted_volumes": mounted_volumes,
                "total_apps": len(app_items),
                "installed_apps": installed_apps,
                "running_processes": len(processes),
                "total_game_data_bytes": total_game_data_bytes,
            },
        }

    # ------------------------------------------------------------------
    # Dynamic Apps CRUD
    # ------------------------------------------------------------------
    def add_app(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        raw_name = payload.get("name")
        if not isinstance(raw_name, str) or not raw_name.strip():
            raise ValidationError("invalid_input", "'name' must be a non-empty string.")
        name = raw_name.strip()
        if len(name) > 120 or any(ord(ch) < 32 for ch in name):
            raise ValidationError("invalid_input", "'name' is invalid or too long.")

        app_path = validate_app_path(
            payload.get("app_path"),
            allowed_roots=self.allowed_app_roots,
        )

        raw_data_path = payload.get("data_path")
        data_path: Optional[str] = None
        if raw_data_path is not None and raw_data_path != "":
            data_path = validate_data_path(
                raw_data_path,
                allowed_roots=self.allowed_data_roots,
            )

        raw_category = payload.get("category", "game")
        if not isinstance(raw_category, str) or not raw_category.strip() or len(raw_category) > 40:
            raise ValidationError("invalid_input", "'category' must be a short string.")
        category = raw_category.strip()

        raw_id = payload.get("id")
        raw_volume_id = payload.get("volume_id")

        def _mutator(section: Dict[str, Any]) -> Dict[str, Any]:
            apps = section.setdefault("apps", [])
            volumes = section.get("volumes", [])
            existing_ids = {item["id"] for item in apps if isinstance(item, dict) and "id" in item}

            if raw_id is not None and raw_id != "":
                app_id = validate_resource_id(raw_id, "id")
                if app_id in existing_ids:
                    raise ConflictError("duplicate_id", f"App ID '{app_id}' already exists.")
            else:
                app_id = slugify_id(name, existing_ids)

            volume_id: Optional[str] = None
            if raw_volume_id is not None and raw_volume_id != "":
                volume_id = validate_resource_id(raw_volume_id, "volume_id")
                if not any(v.get("id") == volume_id for v in volumes if isinstance(v, dict)):
                    raise ValidationError(
                        "invalid_volume_id",
                        f"Referenced volume_id '{volume_id}' does not exist.",
                    )
            elif data_path is not None:
                for vol in volumes:
                    if (
                        isinstance(vol, dict)
                        and vol.get("path") not in (None, "/")
                        and _path_is_on_volume(data_path, str(vol["path"]))
                    ):
                        volume_id = vol["id"]
                        break

            entry = {
                "id": app_id,
                "name": name,
                "app_path": app_path,
                "data_path": data_path,
                "volume_id": volume_id,
                "category": category,
            }
            apps.append(entry)
            return entry

        created = self.config_store.mutate_section("game_storage", _mutator)
        if data_path:
            self._invalidate_size_cache(data_path)
        return created

    def delete_app(self, app_id: str) -> Dict[str, Any]:
        validated_id = validate_resource_id(app_id, "id")

        def _mutator(section: Dict[str, Any]) -> Dict[str, Any]:
            apps = section.setdefault("apps", [])
            for idx, item in enumerate(apps):
                if isinstance(item, dict) and item.get("id") == validated_id:
                    return apps.pop(idx)
            raise NotFoundError(f"App '{validated_id}' not found.")

        removed = self.config_store.mutate_section("game_storage", _mutator)
        if removed.get("data_path"):
            self._invalidate_size_cache(str(removed["data_path"]))
        return removed

    # ------------------------------------------------------------------
    # Dynamic Volumes CRUD
    # ------------------------------------------------------------------
    def discover_volumes(self) -> Dict[str, Any]:
        """List mounted external volumes under /Volumes that are not registered yet."""
        registered = {_nfc(str(v.get("path", ""))) for v in self._get_volumes()}
        lister = getattr(self.system_ops, "list_mounted_volumes", None)
        mounted = lister() if callable(lister) else []
        candidates: List[Dict[str, Any]] = []
        for raw_path in mounted:
            try:
                vol_path = validate_volume_path(
                    raw_path,
                    ejectable=True,
                    allowed_volume_roots=self.allowed_volume_roots,
                )
            except APIError:
                continue
            if _nfc(vol_path) in registered:
                continue
            name = _nfc(os.path.basename(vol_path.rstrip("/"))) or vol_path
            candidates.append(
                {
                    "name": name,
                    "path": vol_path,
                    "ejectable": True,
                    "disk_usage": self.system_ops.get_disk_usage(vol_path),
                }
            )
        return {"ok": True, "candidates": candidates}

    def add_volume(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        raw_name = payload.get("name")
        if not isinstance(raw_name, str) or not raw_name.strip():
            raise ValidationError("invalid_input", "'name' must be a non-empty string.")
        name = raw_name.strip()
        if len(name) > 120 or any(ord(ch) < 32 for ch in name):
            raise ValidationError("invalid_input", "'name' is invalid or too long.")

        # Normalize path before inferring default ejectable flag (handles '//' -> '/').
        normalized_preview = check_raw_path_safety(payload.get("path"), field_name="path")
        raw_ejectable = payload.get("ejectable")
        if raw_ejectable is None:
            ejectable = normalized_preview != "/"
        elif isinstance(raw_ejectable, bool):
            ejectable = raw_ejectable
        else:
            raise ValidationError("invalid_input", "'ejectable' must be a boolean.")

        vol_path = validate_volume_path(
            payload.get("path"),
            ejectable=ejectable,
            allowed_volume_roots=self.allowed_volume_roots,
        )
        raw_id = payload.get("id")

        def _mutator(section: Dict[str, Any]) -> Dict[str, Any]:
            volumes = section.setdefault("volumes", [])
            existing_ids = {item["id"] for item in volumes if isinstance(item, dict) and "id" in item}

            if raw_id is not None and raw_id != "":
                vol_id = validate_resource_id(raw_id, "id")
                if vol_id in existing_ids:
                    raise ConflictError("duplicate_id", f"Volume ID '{vol_id}' already exists.")
            else:
                vol_id = slugify_id(name, existing_ids)

            if any(
                isinstance(item, dict) and _nfc(str(item.get("path", ""))) == _nfc(vol_path)
                for item in volumes
            ):
                raise ConflictError(
                    "duplicate_path",
                    f"Volume path '{vol_path}' is already registered.",
                )

            entry = {
                "id": vol_id,
                "name": name,
                "path": vol_path,
                "ejectable": ejectable,
            }
            volumes.append(entry)
            return entry

        return self.config_store.mutate_section("game_storage", _mutator)

    def delete_volume(self, volume_id: str) -> Dict[str, Any]:
        validated_id = validate_resource_id(volume_id, "id")

        def _mutator(section: Dict[str, Any]) -> Dict[str, Any]:
            volumes = section.setdefault("volumes", [])
            removed: Optional[Dict[str, Any]] = None
            for idx, item in enumerate(volumes):
                if isinstance(item, dict) and item.get("id") == validated_id:
                    removed = volumes.pop(idx)
                    break
            if removed is None:
                raise NotFoundError(f"Volume '{validated_id}' not found.")

            # Clean up dangling volume_id references on registered apps.
            for app in section.get("apps", []):
                if isinstance(app, dict) and app.get("volume_id") == validated_id:
                    app["volume_id"] = None
            return removed

        return self.config_store.mutate_section("game_storage", _mutator)

    # ------------------------------------------------------------------
    # Launch registered app
    # ------------------------------------------------------------------
    def launch_app(self, app_id: str) -> Dict[str, Any]:
        validated_id = validate_resource_id(app_id, "id")
        apps = self._get_apps()
        target = next((a for a in apps if a.get("id") == validated_id), None)
        if target is None:
            raise NotFoundError(f"App '{validated_id}' is not registered.")

        # Re-validate registered app path (defense in depth against tampered config).
        app_path = validate_app_path(
            target.get("app_path"),
            allowed_roots=self.allowed_app_roots,
        )
        if not self.system_ops.is_app_installed(app_path):
            raise ConflictError(
                "app_not_installed",
                f"Application bundle does not exist on disk: {app_path}",
                details={"app_id": validated_id, "app_path": app_path},
            )

        result = self.system_ops.launch_app(app_path)
        if not result.get("success"):
            raise APIError(
                500,
                "launch_failed",
                f"Failed to launch '{target['name']}'.",
                details={
                    "returncode": result.get("returncode"),
                    "stderr": result.get("stderr", ""),
                },
            )

        return {
            "ok": True,
            "app_id": validated_id,
            "name": target["name"],
            "app_path": app_path,
            "launched": True,
        }

    # ------------------------------------------------------------------
    # Safe Volume Eject
    # ------------------------------------------------------------------
    def eject_volume(self, volume_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        validated_id = validate_resource_id(volume_id, "id")
        volumes = self._get_volumes()
        target = next((v for v in volumes if v.get("id") == validated_id), None)
        if target is None:
            raise NotFoundError(f"Volume '{validated_id}' is not registered.")

        if not target.get("ejectable") or target.get("path") == "/":
            raise ValidationError(
                "volume_not_ejectable",
                f"Volume '{validated_id}' ({target.get('path')}) is not ejectable.",
            )

        vol_path = validate_volume_path(
            target.get("path"),
            ejectable=True,
            allowed_volume_roots=self.allowed_volume_roots,
        )

        dry_run = payload.get("dry_run", False)
        if not isinstance(dry_run, bool):
            raise ValidationError("invalid_input", "'dry_run' must be a boolean.")

        stop_wine = payload.get("stop_wine", True)
        if not isinstance(stop_wine, bool):
            raise ValidationError("invalid_input", "'stop_wine' must be a boolean.")

        raw_timeout = payload.get("force_kill_timeout_sec", 5)
        if isinstance(raw_timeout, bool) or not isinstance(raw_timeout, (int, float)):
            raise ValidationError("invalid_input", "'force_kill_timeout_sec' must be a number.")
        if raw_timeout < 0 or raw_timeout > 30:
            raise ValidationError(
                "invalid_input",
                "'force_kill_timeout_sec' must be between 0 and 30 seconds.",
            )

        mounted = self.system_ops.is_mounted(vol_path)
        all_game_procs, volume_open_pids = self._detect_game_and_wine_processes(
            self._get_apps(), volumes
        )
        wine_procs = [
            p
            for p in all_game_procs
            if p.get("kind") == "wine" and validated_id in p.get("using_volumes", [])
        ]
        wine_pids = {int(p["pid"]) for p in wine_procs}

        # Collect non-Wine processes also referencing/holding open files on this volume for visibility.
        other_blocking: List[Dict[str, Any]] = [
            p
            for p in all_game_procs
            if p.get("kind") != "wine" and validated_id in p.get("using_volumes", [])
        ]
        known_other_pids = {int(p["pid"]) for p in other_blocking} | wine_pids
        for open_pid in sorted(volume_open_pids.get(validated_id, set())):
            if open_pid not in known_other_pids:
                other_blocking.append(
                    {
                        "pid": open_pid,
                        "name": "unknown",
                        "command": "",
                        "kind": "other",
                        "app_id": None,
                        "using_volumes": [validated_id],
                    }
                )

        planned_actions: List[str] = []
        if stop_wine:
            for proc in wine_procs:
                planned_actions.append(
                    f"SIGTERM wine process {proc['pid']} ({proc['name']})"
                )
        planned_actions.append(f"diskutil eject {vol_path}")

        preview_data = {
            "volume": target,
            "mounted": mounted,
            "wine_processes_to_stop": wine_procs if stop_wine else [],
            "other_blocking_processes": other_blocking,
            "planned_actions": planned_actions,
        }

        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "executed": False,
                **preview_data,
            }

        # Live execution strictly requires boolean confirm=true.
        require_strict_confirm(payload, f"ejecting volume '{validated_id}'", details=preview_data)

        if not mounted:
            raise ConflictError(
                "volume_not_mounted",
                f"Volume '{validated_id}' ({vol_path}) is not currently mounted.",
                details={"volume_id": validated_id, "volume_path": vol_path},
            )

        stopped_processes: List[Dict[str, Any]] = []
        if stop_wine and wine_procs:
            stopped_processes = self.system_ops.terminate_processes(
                wine_procs,
                timeout_sec=float(raw_timeout),
            )

        eject_result = self.system_ops.eject_volume(vol_path)
        if not eject_result.get("success"):
            raise ConflictError(
                "eject_failed",
                f"Failed to eject volume '{vol_path}'.",
                details={
                    "volume_id": validated_id,
                    "volume_path": vol_path,
                    "stopped_processes": stopped_processes,
                    "other_blocking_processes": other_blocking,
                    "eject_result": eject_result,
                },
            )

        self._invalidate_size_cache(vol_path)
        return {
            "ok": True,
            "dry_run": False,
            "executed": True,
            "volume_id": validated_id,
            "volume_path": vol_path,
            "stopped_processes": stopped_processes,
            "eject_result": eject_result,
        }

    # ------------------------------------------------------------------
    # Safe Cleanup (Preview + Allowlisted Run)
    # ------------------------------------------------------------------
    def cleanup_preview(self) -> Dict[str, Any]:
        targets = self._get_cleanup_targets()
        preview_items: List[Dict[str, Any]] = []
        total_files = 0
        total_size_bytes = 0

        for target in targets:
            try:
                safe_path = validate_cleanup_target_path(
                    target.get("path"),
                    allowed_roots=self.allowed_cleanup_roots,
                )
            except APIError as err:
                preview_items.append(
                    {
                        "id": target["id"],
                        "name": target["name"],
                        "path": str(target.get("path", "")),
                        "description": target.get("description", ""),
                        "exists": False,
                        "file_count": 0,
                        "size_bytes": 0,
                        "error": err.message,
                    }
                )
                continue

            stats = self.system_ops.get_dir_stats(safe_path)
            exists = bool(stats["exists"])
            file_count = int(stats["file_count"])
            size_bytes = int(stats["size_bytes"])
            total_files += file_count
            total_size_bytes += size_bytes
            preview_items.append(
                {
                    "id": target["id"],
                    "name": target["name"],
                    "path": safe_path,
                    "description": target.get("description", ""),
                    "exists": exists,
                    "file_count": file_count,
                    "size_bytes": size_bytes,
                }
            )

        return {
            "ok": True,
            "targets": preview_items,
            "total_files": total_files,
            "total_size_bytes": total_size_bytes,
        }

    def cleanup_run(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        # Explicitly block any attempt to pass arbitrary filesystem paths.
        if "path" in payload or "paths" in payload:
            raise SecurityError(
                "arbitrary_path_forbidden",
                "Arbitrary path deletion is forbidden. Specify registered allowlist 'target_ids' only.",
            )

        dry_run = payload.get("dry_run", False)
        if not isinstance(dry_run, bool):
            raise ValidationError("invalid_input", "'dry_run' must be a boolean.")

        if not dry_run:
            require_strict_confirm(payload, "cleanup execution")

        raw_target_ids = payload.get("target_ids")
        if (
            not isinstance(raw_target_ids, list)
            or not raw_target_ids
            or not all(isinstance(item, str) for item in raw_target_ids)
        ):
            raise ValidationError(
                "invalid_input",
                "'target_ids' must be a non-empty list of allowlisted cleanup target IDs.",
            )

        registered = {item["id"]: item for item in self._get_cleanup_targets()}

        # Validate every requested ID and target path BEFORE previewing/deleting anything.
        validated_targets: List[Tuple[str, Dict[str, Any], str]] = []
        seen_ids: Set[str] = set()
        for raw_id in raw_target_ids:
            tid = validate_resource_id(raw_id, "target_ids[]")
            if tid not in registered:
                raise SecurityError(
                    "target_not_allowed",
                    f"Cleanup target ID '{tid}' is not in the registered allowlist.",
                    details={"target_id": tid, "allowed_ids": sorted(registered.keys())},
                )
            if tid in seen_ids:
                continue
            seen_ids.add(tid)
            safe_path = validate_cleanup_target_path(
                registered[tid].get("path"),
                allowed_roots=self.allowed_cleanup_roots,
            )
            validated_targets.append((tid, registered[tid], safe_path))

        # Never delete when dry_run=true — return preview stats for selected allowlisted targets.
        if dry_run:
            preview_items: List[Dict[str, Any]] = []
            total_files = 0
            total_size_bytes = 0
            for tid, meta, safe_path in validated_targets:
                stats = self.system_ops.get_dir_stats(safe_path)
                file_count = int(stats["file_count"])
                size_bytes = int(stats["size_bytes"])
                total_files += file_count
                total_size_bytes += size_bytes
                preview_items.append(
                    {
                        "id": tid,
                        "name": meta["name"],
                        "path": safe_path,
                        "exists": bool(stats["exists"]),
                        "file_count": file_count,
                        "size_bytes": size_bytes,
                    }
                )
            return {
                "ok": True,
                "dry_run": True,
                "executed": False,
                "targets": preview_items,
                "total_files": total_files,
                "total_size_bytes": total_size_bytes,
            }

        results: List[Dict[str, Any]] = []
        total_deleted_files = 0
        total_freed_bytes = 0

        for tid, _, safe_path in validated_targets:
            outcome = self.system_ops.clean_directory_contents(safe_path)
            self._invalidate_size_cache(safe_path)
            total_deleted_files += int(outcome["deleted_files"])
            total_freed_bytes += int(outcome["freed_bytes"])
            results.append(
                {
                    "id": tid,
                    "path": safe_path,
                    "existed": bool(outcome["existed"]),
                    "deleted_files": int(outcome["deleted_files"]),
                    "freed_bytes": int(outcome["freed_bytes"]),
                    "errors": list(outcome.get("errors", [])),
                }
            )

        return {
            "ok": True,
            "dry_run": False,
            "executed": True,
            "results": results,
            "total_deleted_files": total_deleted_files,
            "total_freed_bytes": total_freed_bytes,
        }
