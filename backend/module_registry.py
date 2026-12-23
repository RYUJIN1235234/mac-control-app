"""Thread-safe module registry enforcing strict isolation between backend feature modules."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from .config import ConfigStore
from .security import APIError


class BackendModule:
    """Base contract for independent Mac Control modules (e.g. game_storage, system_ai)."""

    name: str = ""
    api_prefix: str = ""

    def handle_request(
        self,
        method: str,
        subpath: str,
        query: Dict[str, List[str]],
        body: Optional[Dict[str, Any]],
    ) -> Tuple[int, Dict[str, Any]]:
        raise NotImplementedError


@dataclass
class ModuleSlot:
    name: str
    api_prefix: str
    factory: Optional[Callable[[], BackendModule]]
    enabled: bool = False
    status: str = "disabled"  # "active" | "disabled" | "error"
    instance: Optional[BackendModule] = None
    error: Optional[str] = None


class ModuleRegistry:
    """Manages independent lifecycle and routing for backend modules.

    Disabling or encountering an initialization error in one module never affects
    the core server or other registered modules.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._slots: Dict[str, ModuleSlot] = {}

    def register(
        self,
        name: str,
        api_prefix: str,
        factory: Optional[Callable[[], BackendModule]] = None,
    ) -> None:
        normalized_prefix = "/" + api_prefix.strip("/")
        with self._lock:
            self._slots[name] = ModuleSlot(
                name=name,
                api_prefix=normalized_prefix,
                factory=factory,
            )

    def load_all(self, config_store: ConfigStore) -> None:
        with self._lock:
            for slot in self._slots.values():
                enabled = config_store.is_module_enabled(slot.name)
                slot.enabled = enabled
                slot.instance = None
                slot.error = None

                if not enabled:
                    slot.status = "disabled"
                    continue

                if slot.factory is None:
                    slot.status = "disabled"
                    slot.enabled = False
                    slot.error = "Module implementation is not installed."
                    continue

                try:
                    slot.instance = slot.factory()
                    slot.status = "active"
                except Exception as exc:  # noqa: BLE001 — isolate module init failure
                    slot.instance = None
                    slot.status = "error"
                    slot.error = str(exc)

    def resolve(self, path: str) -> Optional[Tuple[BackendModule, str]]:
        """Find the module responsible for `path` and return `(module, subpath)`."""
        with self._lock:
            for slot in self._slots.values():
                prefix = slot.api_prefix
                if path == prefix or path.startswith(prefix + "/"):
                    if slot.status == "disabled":
                        raise APIError(
                            503,
                            "module_disabled",
                            f"Module '{slot.name}' is currently disabled.",
                            details={"module": slot.name},
                        )
                    if slot.status != "active" or slot.instance is None:
                        raise APIError(
                            503,
                            "module_unavailable",
                            f"Module '{slot.name}' is unavailable.",
                            details={"module": slot.name, "error": slot.error},
                        )
                    subpath = path[len(prefix) :] or "/"
                    return slot.instance, subpath
        return None

    def enabled_module_names(self) -> List[str]:
        with self._lock:
            return [
                slot.name
                for slot in self._slots.values()
                if slot.status == "active" and slot.instance is not None
            ]

    def available_modules_summary(self) -> Dict[str, Dict[str, Any]]:
        with self._lock:
            return {
                slot.name: {
                    "enabled": slot.status == "active",
                    "api_prefix": slot.api_prefix,
                    "status": slot.status,
                    "error": slot.error,
                }
                for slot in self._slots.values()
            }
