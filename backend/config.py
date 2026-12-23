"""Persistent JSON configuration store for Mac Control with atomic write and rollback."""

from __future__ import annotations

import copy
import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set

from .env import get_env
from .security import APIError

DEFAULT_CONFIG_PATH = "~/.config/mac-control/config.json"
# Pre-rebrand location; used only when it exists and the new default does not.
LEGACY_CONFIG_PATH = "~/.config/mini-control/config.json"
DEFAULT_LOG_DIR = "~/Library/Logs/MacControl"


def build_default_config() -> Dict[str, Any]:
    """Return the generic default configuration (no apps, internal disk only, safe cleanup target)."""
    return {
        "version": 1,
        "server": {
            "host": "127.0.0.1",
            "hosts": ["127.0.0.1"],
            "port": 8765,
            "bind_tailscale": False,
        },
        "modules": {
            "game_storage": {
                "enabled": True,
            },
            "system_ai": {
                "enabled": True,
            },
        },
        "game_storage": {
            # No apps are pre-registered: add your own via "+ 앱 추가" (menu bar app or web).
            "apps": [],
            # Only the internal disk is registered by default; external disks under
            # /Volumes can be discovered and added in one click (GET volumes/discover).
            "volumes": [
                {
                    "id": "internal-disk",
                    "name": "내장 디스크",
                    "path": "/",
                    "ejectable": False,
                },
            ],
            # Safe default: Mac Control's own log folder (used by the sample LaunchAgent).
            "cleanup_targets": [
                {
                    "id": "mac-control-logs",
                    "name": "Mac Control 로그",
                    "path": DEFAULT_LOG_DIR,
                    "description": "Mac Control 백엔드/메뉴바 LaunchAgent 로그 파일",
                    "mode": "contents",
                },
            ],
        },
        "system_ai": {
            "lms_binary": None,
            "opencode_config_path": "~/.config/opencode/opencode.json",
        },
    }


def resolve_config_path(config_path: Optional[str] = None) -> Path:
    """Resolve config path: explicit arg > MAC_CONTROL_CONFIG (or legacy env) > default.

    For upgrades from the pre-rebrand layout, an existing legacy config is reused when the
    new default file has not been created yet.
    """
    raw = config_path or get_env("CONFIG")
    if raw:
        return Path(raw).expanduser()
    default = Path(DEFAULT_CONFIG_PATH).expanduser()
    legacy = Path(LEGACY_CONFIG_PATH).expanduser()
    if not default.exists() and legacy.is_file():
        return legacy
    return default


def _sanitize_list_entries(
    items: Any,
    required_str_keys: List[str],
    fallback: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    if not isinstance(items, list):
        return copy.deepcopy(fallback)
    cleaned: List[Dict[str, Any]] = []
    for entry in items:
        if not isinstance(entry, dict):
            continue
        if all(isinstance(entry.get(k), str) and entry.get(k).strip() for k in required_str_keys):
            cleaned.append(entry)
    return cleaned


class ConfigStore:
    """Thread-safe JSON config persistence with atomic writes and rollback on disk error."""

    def __init__(self, config_path: Optional[str] = None) -> None:
        self.path = resolve_config_path(config_path)
        self._lock = threading.RLock()
        self._data: Dict[str, Any] = {}
        self.load()

    def load(self) -> Dict[str, Any]:
        with self._lock:
            if not self.path.exists():
                initial = build_default_config()
                self._save_unlocked(initial)
                self._data = initial
                return copy.deepcopy(self._data)

            with self.path.open("r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if not isinstance(loaded, dict):
                raise ValueError("Configuration file root must be a JSON object.")

            merged = self._ensure_defaults(loaded)
            self._data = merged
            return copy.deepcopy(self._data)

    def _ensure_defaults(self, loaded: Dict[str, Any]) -> Dict[str, Any]:
        defaults = build_default_config()
        merged = copy.deepcopy(loaded)
        merged.setdefault("version", defaults["version"])

        if not isinstance(merged.get("server"), dict):
            merged["server"] = copy.deepcopy(defaults["server"])
        else:
            server_cfg = merged["server"]
            server_cfg.setdefault("host", defaults["server"]["host"])
            server_cfg.setdefault("port", defaults["server"]["port"])
            server_cfg.setdefault("bind_tailscale", defaults["server"]["bind_tailscale"])
            if not isinstance(server_cfg.get("hosts"), list):
                server_cfg["hosts"] = [server_cfg["host"]]

        if not isinstance(merged.get("modules"), dict):
            merged["modules"] = copy.deepcopy(defaults["modules"])
        else:
            modules_cfg = merged["modules"]
            for mod_name, mod_default in defaults["modules"].items():
                if not isinstance(modules_cfg.get(mod_name), dict):
                    modules_cfg[mod_name] = copy.deepcopy(mod_default)

        if not isinstance(merged.get("game_storage"), dict):
            merged["game_storage"] = copy.deepcopy(defaults["game_storage"])
        else:
            gs_cfg = merged["game_storage"]
            if "apps" not in gs_cfg:
                gs_cfg["apps"] = copy.deepcopy(defaults["game_storage"]["apps"])
            else:
                gs_cfg["apps"] = _sanitize_list_entries(
                    gs_cfg["apps"],
                    ["id", "name", "app_path"],
                    defaults["game_storage"]["apps"],
                )

            if "volumes" not in gs_cfg:
                gs_cfg["volumes"] = copy.deepcopy(defaults["game_storage"]["volumes"])
            else:
                gs_cfg["volumes"] = _sanitize_list_entries(
                    gs_cfg["volumes"],
                    ["id", "name", "path"],
                    defaults["game_storage"]["volumes"],
                )

            if "cleanup_targets" not in gs_cfg:
                gs_cfg["cleanup_targets"] = copy.deepcopy(
                    defaults["game_storage"]["cleanup_targets"]
                )
            else:
                gs_cfg["cleanup_targets"] = _sanitize_list_entries(
                    gs_cfg["cleanup_targets"],
                    ["id", "name", "path"],
                    defaults["game_storage"]["cleanup_targets"],
                )

        if not isinstance(merged.get("system_ai"), dict):
            merged["system_ai"] = copy.deepcopy(defaults["system_ai"])
        else:
            merged["system_ai"].setdefault("lms_binary", None)
            merged["system_ai"].setdefault(
                "opencode_config_path",
                defaults["system_ai"]["opencode_config_path"],
            )
        return merged

    def _save_unlocked(self, data: Dict[str, Any]) -> None:
        tmp_name: Optional[str] = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(
                prefix=".config-",
                suffix=".tmp",
                dir=str(self.path.parent),
            )
            with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
                json.dump(data, tmp_file, ensure_ascii=False, indent=2)
                tmp_file.write("\n")
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
            os.replace(tmp_name, self.path)
        except OSError as exc:
            if tmp_name and os.path.exists(tmp_name):
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
            raise APIError(
                500,
                "config_write_failed",
                f"Failed to persist configuration to disk: {exc}",
            ) from exc

    def get_all(self) -> Dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._data)

    def get_section(self, section: str) -> Dict[str, Any]:
        with self._lock:
            val = self._data.get(section, {})
            return copy.deepcopy(val) if isinstance(val, dict) else {}

    def mutate_section(
        self,
        section: str,
        mutator: Callable[[Dict[str, Any]], Any],
    ) -> Any:
        """Atomically mutate a module's config section; rollback memory if disk write fails."""
        with self._lock:
            candidate = copy.deepcopy(self._data)
            section_data = candidate.get(section)
            if not isinstance(section_data, dict):
                section_data = {}
                candidate[section] = section_data
            result = mutator(section_data)
            self._save_unlocked(candidate)
            self._data = candidate
            return result

    def set_module_enabled(self, module_name: str, enabled: bool) -> None:
        with self._lock:
            candidate = copy.deepcopy(self._data)
            modules = candidate.setdefault("modules", {})
            modules[module_name] = {"enabled": bool(enabled)}
            self._save_unlocked(candidate)
            self._data = candidate

    def is_module_enabled(self, module_name: str) -> bool:
        disabled_env = _parse_disabled_modules_env()
        if module_name in disabled_env:
            return False
        with self._lock:
            modules = self._data.get("modules", {})
            entry = modules.get(module_name)
            if isinstance(entry, dict) and "enabled" in entry:
                return bool(entry["enabled"])
            return False


def _parse_disabled_modules_env() -> Set[str]:
    raw = get_env("DISABLED_MODULES", "") or ""
    return {item.strip() for item in raw.split(",") if item.strip()}
