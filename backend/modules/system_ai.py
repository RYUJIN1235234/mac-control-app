"""Module 2: system_ai — macOS system resource monitor & local AI (lms) controller.

Completely independent from Module 1 (game_storage): zero cross-module imports.
"""

from __future__ import annotations

import copy
import ctypes
import ctypes.util
import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import unquote

from ..cache import TTLSingleFlightCache
from ..config import ConfigStore
from ..module_registry import BackendModule
from ..security import APIError, ConflictError, NotFoundError, SecurityError, ValidationError

MIN_CONTEXT_LENGTH = 2048
MAX_CONTEXT_LENGTH = 131072
DEFAULT_OPENCODE_CONFIG = "~/.config/opencode/opencode.json"
DEFAULT_LMS_BINARY_FALLBACK = "~/.lmstudio/bin/lms"

ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
MODEL_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/@:+-]{0,199}$")

ALLOWED_SERVER_ACTIONS = frozenset({"start", "stop"})
ALLOWED_MODEL_ACTIONS = frozenset({"load", "unload"})

# --- Performance tuning (see docs: benchmark-memory-report B1/B2/B6) ---
# GET /overview result cache shared by all pollers (menubar + web dashboard).
OVERVIEW_DEFAULT_CACHE_TTL_SEC = 5.0
# LM Studio local REST API probing (no Node `lms` spawn, ~1 ms on localhost).
DEFAULT_LMS_API_PORTS = (1234, 1235)
LMS_API_HOST = "127.0.0.1"
LMS_API_TIMEOUT_SEC = 0.75
LMS_API_MAX_BYTES = 4 * 1024 * 1024
LMS_API_PROBE_TTL_SEC = 1.0
# Fallback `lms` CLI result caches (each spawn is a ~68 MB Node process).
LMS_STATUS_CLI_TTL_SEC = 30.0
LMS_PS_CLI_TTL_SEC = 30.0
LMS_LS_TTL_SEC = 60.0

_API_TYPE_MAP = {"vlm": "llm", "embeddings": "embedding"}


# ----------------------------------------------------------------------
# In-process macOS metrics via ctypes (no fork/exec). Every helper returns
# None on any failure so callers can fall back to the `sysctl`/`vm_stat` CLIs.
# ----------------------------------------------------------------------
_LIBC: Any = None
_LIBC_LOADED = False
_MACH_HOST: Optional[int] = None
_LIBC_LOCK = threading.Lock()


def _libc() -> Any:
    global _LIBC, _LIBC_LOADED
    if _LIBC_LOADED:
        return _LIBC
    with _LIBC_LOCK:
        if not _LIBC_LOADED:
            lib = None
            if sys.platform == "darwin":
                try:
                    lib = ctypes.CDLL(ctypes.util.find_library("c") or "libc.dylib", use_errno=True)
                    lib.sysctlbyname.argtypes = [
                        ctypes.c_char_p,
                        ctypes.c_void_p,
                        ctypes.POINTER(ctypes.c_size_t),
                        ctypes.c_void_p,
                        ctypes.c_size_t,
                    ]
                    lib.sysctlbyname.restype = ctypes.c_int
                except (OSError, AttributeError):
                    lib = None
            _LIBC = lib
            _LIBC_LOADED = True
    return _LIBC


def sysctl_raw(name: str) -> Optional[bytes]:
    lib = _libc()
    if lib is None:
        return None
    try:
        size = ctypes.c_size_t(0)
        if lib.sysctlbyname(name.encode(), None, ctypes.byref(size), None, 0) != 0 or size.value == 0:
            return None
        buf = ctypes.create_string_buffer(size.value)
        if lib.sysctlbyname(name.encode(), buf, ctypes.byref(size), None, 0) != 0:
            return None
        return buf.raw[: size.value]
    except (OSError, ValueError, TypeError, ctypes.ArgumentError):
        return None


def sysctl_int(name: str) -> Optional[int]:
    raw = sysctl_raw(name)
    if raw is None or len(raw) not in (4, 8):
        return None
    return int.from_bytes(raw, sys.byteorder, signed=(len(raw) == 4))


def sysctl_str(name: str) -> Optional[str]:
    raw = sysctl_raw(name)
    if raw is None:
        return None
    text = raw.split(b"\x00", 1)[0].decode("utf-8", "replace").strip()
    return text or None


def sysctl_boottime_sec() -> Optional[int]:
    """kern.boottime is a `struct timeval` (tv_sec int64 first on 64-bit macOS)."""
    raw = sysctl_raw("kern.boottime")
    if raw is None or len(raw) < 8:
        return None
    sec = int.from_bytes(raw[:8], sys.byteorder, signed=True)
    return sec if sec > 0 else None


class _VMStatistics64(ctypes.Structure):
    # <mach/vm_statistics.h> struct vm_statistics64
    _fields_ = [
        ("free_count", ctypes.c_uint32),
        ("active_count", ctypes.c_uint32),
        ("inactive_count", ctypes.c_uint32),
        ("wire_count", ctypes.c_uint32),
        ("zero_fill_count", ctypes.c_uint64),
        ("reactivations", ctypes.c_uint64),
        ("pageins", ctypes.c_uint64),
        ("pageouts", ctypes.c_uint64),
        ("faults", ctypes.c_uint64),
        ("cow_faults", ctypes.c_uint64),
        ("lookups", ctypes.c_uint64),
        ("hits", ctypes.c_uint64),
        ("purges", ctypes.c_uint64),
        ("purgeable_count", ctypes.c_uint32),
        ("speculative_count", ctypes.c_uint32),
        ("decompressions", ctypes.c_uint64),
        ("compressions", ctypes.c_uint64),
        ("swapins", ctypes.c_uint64),
        ("swapouts", ctypes.c_uint64),
        ("compressor_page_count", ctypes.c_uint32),
        ("throttled_count", ctypes.c_uint32),
        ("external_page_count", ctypes.c_uint32),
        ("internal_page_count", ctypes.c_uint32),
        ("total_uncompressed_pages_in_compressor", ctypes.c_uint64),
    ]


_HOST_VM_INFO64 = 4


def host_vm_stat_text(page_size: int) -> Optional[str]:
    """Read host_statistics64(HOST_VM_INFO64) in-process and render it in `vm_stat` text format."""
    global _MACH_HOST
    lib = _libc()
    if lib is None or page_size <= 0:
        return None
    try:
        if _MACH_HOST is None:
            with _LIBC_LOCK:
                if _MACH_HOST is None:
                    lib.mach_host_self.restype = ctypes.c_uint32
                    lib.mach_host_self.argtypes = []
                    # Send right reused for the process lifetime (acquired exactly once).
                    _MACH_HOST = int(lib.mach_host_self())
        stats = _VMStatistics64()
        count = ctypes.c_uint32(ctypes.sizeof(stats) // ctypes.sizeof(ctypes.c_int32))
        lib.host_statistics64.restype = ctypes.c_int
        lib.host_statistics64.argtypes = [
            ctypes.c_uint32,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        kr = lib.host_statistics64(_MACH_HOST, _HOST_VM_INFO64, ctypes.byref(stats), ctypes.byref(count))
        if kr != 0:
            return None
    except (OSError, AttributeError, ValueError, TypeError, ctypes.ArgumentError):
        return None
    free_pages = max(0, int(stats.free_count) - int(stats.speculative_count))
    return (
        f"Mach Virtual Memory Statistics: (page size of {page_size} bytes)\n"
        f"Pages free: {free_pages}.\n"
        f"Pages active: {stats.active_count}.\n"
        f"Pages inactive: {stats.inactive_count}.\n"
        f"Pages speculative: {stats.speculative_count}.\n"
        f"Pages throttled: {stats.throttled_count}.\n"
        f"Pages wired down: {stats.wire_count}.\n"
        f"Pages purgeable: {stats.purgeable_count}.\n"
        f"File-backed pages: {stats.external_page_count}.\n"
        f"Anonymous pages: {stats.internal_page_count}.\n"
        f"Pages stored in compressor: {stats.total_uncompressed_pages_in_compressor}.\n"
        f"Pages occupied by compressor: {stats.compressor_page_count}.\n"
    )


def strip_ansi(text: str) -> str:
    return ANSI_ESCAPE_RE.sub("", text)


def validate_model_key(raw_key: Any, field_name: str = "model_key") -> str:
    """Strictly validate an lms model key, blocking CLI flag injection and control/whitespace chars."""
    if not isinstance(raw_key, str) or not raw_key:
        raise ValidationError(
            "invalid_model_key",
            f"'{field_name}' must be a non-empty string.",
        )
    if raw_key.startswith("-"):
        raise SecurityError(
            "invalid_model_key",
            f"'{field_name}' must not start with '-' (CLI flag injection blocked).",
        )
    if any(ch.isspace() or ord(ch) < 32 or ch == "\x7f" for ch in raw_key):
        raise SecurityError(
            "invalid_model_key",
            f"'{field_name}' must not contain whitespace or control characters.",
        )
    if ".." in raw_key or "\\" in raw_key:
        raise SecurityError(
            "invalid_model_key",
            f"'{field_name}' contains forbidden path characters.",
        )
    if not MODEL_KEY_RE.match(raw_key):
        raise ValidationError(
            "invalid_model_key",
            f"'{field_name}' contains unsupported characters or exceeds maximum length.",
        )
    return raw_key


def validate_context_length(raw_value: Any) -> Optional[int]:
    """Validate optional context_length integer within safe bounds [2048, 131072]."""
    if raw_value is None:
        return None
    if isinstance(raw_value, bool) or not isinstance(raw_value, int):
        raise ValidationError(
            "invalid_context_length",
            "'context_length' must be an integer.",
        )
    if raw_value < MIN_CONTEXT_LENGTH or raw_value > MAX_CONTEXT_LENGTH:
        raise ValidationError(
            "invalid_context_length",
            f"'context_length' must be between {MIN_CONTEXT_LENGTH} and {MAX_CONTEXT_LENGTH}.",
        )
    return raw_value


def format_uptime_human(uptime_seconds: int) -> str:
    secs = max(0, int(uptime_seconds))
    days, rem = divmod(secs, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, seconds = divmod(rem, 60)
    if days > 0:
        return f"{days}d {hours}h {minutes}m"
    if hours > 0:
        return f"{hours}h {minutes}m"
    if minutes > 0:
        return f"{minutes}m {seconds}s"
    return f"{seconds}s"


def parse_boottime_uptime(raw_boottime: str, now_ts: Optional[float] = None) -> int:
    """Parse macOS `sysctl -n kern.boottime` output like `{ sec = 1797811726, usec = 494801 }`."""
    match = re.search(r"sec\s*=\s*(\d+)", raw_boottime)
    if not match:
        return 0
    boot_sec = int(match.group(1))
    current = time.time() if now_ts is None else now_ts
    return max(0, int(current - boot_sec))


def parse_loadavg(raw_loadavg: str) -> Optional[Dict[str, float]]:
    """Parse macOS `sysctl -n vm.loadavg` output like `{ 1.83 2.18 2.40 }`."""
    nums = re.findall(r"\d+(?:\.\d+)?", raw_loadavg)
    if len(nums) < 3:
        return None
    return {
        "1m": round(float(nums[0]), 2),
        "5m": round(float(nums[1]), 2),
        "15m": round(float(nums[2]), 2),
    }


def map_memory_pressure_level(raw_level: Optional[str], used_percent: float) -> str:
    """Map macOS `kern.memorystatus_vm_pressure_level` (1=normal, 2=warn, 4=critical) with fallback."""
    if raw_level is not None:
        cleaned = raw_level.strip()
        if cleaned == "1":
            return "normal"
        if cleaned == "2":
            return "warn"
        if cleaned == "4":
            return "critical"
    if used_percent >= 90.0:
        return "critical"
    if used_percent >= 75.0:
        return "warn"
    return "normal"


def parse_vm_stat(raw_vm_stat: str, total_bytes: int, raw_pressure_level: Optional[str] = None) -> Dict[str, Any]:
    """Parse macOS `vm_stat` output into memory usage bytes, percent, breakdown, and pressure."""
    page_size = 16384
    ps_match = re.search(r"page size of\s+(\d+)\s+bytes", raw_vm_stat, re.IGNORECASE)
    if ps_match:
        page_size = int(ps_match.group(1))

    pages: Dict[str, int] = {}
    for line in raw_vm_stat.splitlines():
        if ":" not in line:
            continue
        key, val = line.split(":", 1)
        clean_key = key.strip().strip('"').lower()
        num_match = re.search(r"(\d+)", val)
        if num_match:
            pages[clean_key] = int(num_match.group(1))

    free_pages = pages.get("pages free", 0)
    active_pages = pages.get("pages active", 0)
    inactive_pages = pages.get("pages inactive", 0)
    wired_pages = pages.get("pages wired down", 0)
    purgeable_pages = pages.get("pages purgeable", 0)
    compressed_pages = pages.get("pages occupied by compressor", 0)

    if "anonymous pages" in pages:
        app_pages = max(0, pages["anonymous pages"] - purgeable_pages)
        used_pages = app_pages + wired_pages + compressed_pages
    else:
        used_pages = active_pages + wired_pages + compressed_pages

    used_bytes = used_pages * page_size
    if total_bytes > 0:
        used_bytes = min(total_bytes, max(0, used_bytes))
        free_bytes = max(0, total_bytes - used_bytes)
        used_percent = round((used_bytes / total_bytes) * 100.0, 1)
    else:
        free_bytes = free_pages * page_size
        used_percent = 0.0

    pressure_level = map_memory_pressure_level(raw_pressure_level, used_percent)
    return {
        "total_bytes": int(total_bytes),
        "used_bytes": int(used_bytes),
        "free_bytes": int(free_bytes),
        "used_percent": used_percent,
        "pressure_level": pressure_level,
        "page_size_bytes": page_size,
        "breakdown_bytes": {
            "active": active_pages * page_size,
            "inactive": inactive_pages * page_size,
            "wired": wired_pages * page_size,
            "compressed": compressed_pages * page_size,
            "free": free_pages * page_size,
        },
    }


def extract_json_from_cli_output(raw_output: str) -> Any:
    """Parse JSON from CLI stdout/stderr even when preceded by status lines (e.g. 'Starting local model service...')."""
    cleaned = strip_ansi(raw_output).strip()
    if not cleaned:
        raise ValueError("Empty JSON output.")
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass

    decoder = json.JSONDecoder()
    for idx, ch in enumerate(cleaned):
        if ch in ("[", "{"):
            try:
                parsed, _ = decoder.raw_decode(cleaned, idx)
                return parsed
            except json.JSONDecodeError:
                continue
    raise ValueError("No valid JSON payload found in CLI output.")


def parse_lms_status(raw_output: str) -> Dict[str, Any]:
    """Parse `lms status` / `lms server status` output into running bool and optional port."""
    cleaned = strip_ansi(raw_output)
    running: Optional[bool] = None

    if re.search(r"Server:\s*ON\b", cleaned, re.IGNORECASE) or re.search(
        r"server\s+is\s+running", cleaned, re.IGNORECASE
    ):
        running = True
    elif re.search(r"Server:\s*OFF\b", cleaned, re.IGNORECASE) or re.search(
        r"server\s+is\s+not\s+running", cleaned, re.IGNORECASE
    ):
        running = False

    port: Optional[int] = None
    port_match = re.search(r"(?:port[:\s]+)(\d{2,5})\b", cleaned, re.IGNORECASE)
    if port_match:
        cand = int(port_match.group(1))
        if 1 <= cand <= 65535:
            port = cand

    if running is True:
        return {"running": True, "port": port, "status_text": "running", "error": None}
    if running is False:
        return {"running": False, "port": None, "status_text": "stopped", "error": None}
    return {
        "running": False,
        "port": None,
        "status_text": "unknown",
        "error": None,
    }


def normalize_installed_model(raw: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    model_key = raw.get("modelKey") or raw.get("model_key") or raw.get("indexedModelIdentifier")
    if not isinstance(model_key, str) or not model_key.strip():
        return None

    quant_raw = raw.get("quantization")
    quant_name: Optional[str] = None
    if isinstance(quant_raw, dict):
        q = quant_raw.get("name")
        quant_name = str(q) if q is not None else None
    elif isinstance(quant_raw, str):
        quant_name = quant_raw

    variants_raw = raw.get("variants")
    variants = (
        [str(v) for v in variants_raw if isinstance(v, str)]
        if isinstance(variants_raw, list)
        else []
    )
    size_raw = raw.get("sizeBytes", raw.get("size_bytes"))
    max_ctx_raw = raw.get("maxContextLength", raw.get("max_context_length"))

    return {
        "model_key": model_key,
        "display_name": str(raw.get("displayName") or raw.get("display_name") or model_key),
        "type": str(raw.get("type") or "llm"),
        "format": str(raw.get("format") or "") or None,
        "publisher": str(raw.get("publisher") or "") or None,
        "params_string": str(raw.get("paramsString") or raw.get("params_string") or "") or None,
        "architecture": str(raw.get("architecture") or "") or None,
        "quantization": quant_name,
        "size_bytes": int(size_raw) if isinstance(size_raw, (int, float)) else None,
        "max_context_length": int(max_ctx_raw) if isinstance(max_ctx_raw, (int, float)) else None,
        "vision": bool(raw.get("vision", False)),
        "trained_for_tool_use": bool(
            raw.get("trainedForToolUse", raw.get("trained_for_tool_use", False))
        ),
        "variants": variants,
        "selected_variant": (
            str(raw["selectedVariant"])
            if isinstance(raw.get("selectedVariant"), str)
            else None
        ),
    }


def normalize_loaded_model(raw: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    identifier = raw.get("identifier") or raw.get("modelKey") or raw.get("model_key")
    model_key = raw.get("modelKey") or raw.get("model_key") or identifier
    if not isinstance(identifier, str) or not identifier.strip():
        return None
    ctx_raw = raw.get("contextLength", raw.get("context_length", raw.get("maxContextLength")))
    size_raw = raw.get("sizeBytes", raw.get("size_bytes"))
    ttl_raw = raw.get("ttl", raw.get("ttlSeconds", raw.get("ttl_seconds")))
    return {
        "identifier": identifier,
        "model_key": str(model_key),
        "display_name": str(raw.get("displayName") or raw.get("display_name") or identifier),
        "type": str(raw.get("type") or "llm"),
        "status": str(raw.get("status") or "loaded"),
        "context_length": int(ctx_raw) if isinstance(ctx_raw, (int, float)) else None,
        "size_bytes": int(size_raw) if isinstance(size_raw, (int, float)) else None,
        "ttl_seconds": int(ttl_raw) if isinstance(ttl_raw, (int, float)) else None,
    }


def validate_lms_api_models_payload(data: Any) -> Optional[List[Dict[str, Any]]]:
    """Strictly validate an LM Studio `/api/v0/models` body; return its model list or None.

    Guards against mistaking another local HTTP service (e.g. an OpenAI-compatible server on
    port 1234) for LM Studio: the envelope must be {"object": "list", "data": [...]} and every
    entry must be an object with a string `id`, `object == "model"`, and the LM Studio-specific
    string `state` and `type` fields. Any malformed entry rejects the whole payload.
    """
    if not isinstance(data, dict) or data.get("object") != "list":
        return None
    items = data.get("data")
    if not isinstance(items, list):
        return None
    for item in items:
        if not isinstance(item, dict):
            return None
        if not isinstance(item.get("id"), str) or not item["id"].strip():
            return None
        if item.get("object") != "model":
            return None
        if not isinstance(item.get("state"), str) or not item["state"].strip():
            return None
        if not isinstance(item.get("type"), str):
            return None
    return items


def normalize_api_installed_model(
    raw: Dict[str, Any],
    enrich_index: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    """Map an LM Studio `/api/v0/models` entry (any state) to the `lms ls --json` schema.

    When a previous `lms ls` snapshot knows this key, its richer fields (size, variants, ...) are
    reused; otherwise fields the REST API does not expose are null/empty.
    """
    model_key = raw.get("id")
    if not isinstance(model_key, str) or not MODEL_KEY_RE.match(model_key):
        return None
    known = (enrich_index or {}).get(model_key)
    if known is not None and known.get("model_key") == model_key:
        return copy.deepcopy(known)
    raw_type = str(raw.get("type") or "llm")
    max_ctx = raw.get("max_context_length")
    capabilities = raw.get("capabilities")
    quant = raw.get("quantization")
    return {
        "model_key": model_key,
        "display_name": model_key,
        "type": _API_TYPE_MAP.get(raw_type, raw_type),
        "format": str(raw.get("compatibility_type") or "") or None,
        "publisher": str(raw.get("publisher") or "") or None,
        "params_string": None,
        "architecture": str(raw.get("arch") or "") or None,
        "quantization": str(quant) if isinstance(quant, (str, int, float)) and quant != "" else None,
        "size_bytes": None,
        "max_context_length": int(max_ctx) if isinstance(max_ctx, (int, float)) and not isinstance(max_ctx, bool) else None,
        "vision": raw_type == "vlm",
        "trained_for_tool_use": isinstance(capabilities, list) and "tool_use" in capabilities,
        "variants": [],
        "selected_variant": None,
    }


def normalize_api_loaded_model(
    raw: Dict[str, Any],
    installed_index: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    """Map an LM Studio REST `/api/v0/models` entry (state=loaded) to the `lms ps` schema."""
    if str(raw.get("state") or "").lower() != "loaded":
        return None
    identifier = raw.get("id")
    if not isinstance(identifier, str) or not identifier.strip() or not MODEL_KEY_RE.match(identifier):
        return None
    info = (installed_index or {}).get(identifier) or {}
    ctx_raw = raw.get("loaded_context_length", raw.get("context_length"))
    size_raw = info.get("size_bytes")
    raw_type = str(raw.get("type") or info.get("type") or "llm")
    return {
        "identifier": identifier,
        "model_key": str(info.get("model_key") or identifier),
        "display_name": str(info.get("display_name") or identifier),
        "type": _API_TYPE_MAP.get(raw_type, raw_type),
        "status": "loaded",
        "context_length": int(ctx_raw) if isinstance(ctx_raw, (int, float)) and not isinstance(ctx_raw, bool) else None,
        "size_bytes": int(size_raw) if isinstance(size_raw, (int, float)) else None,
        "ttl_seconds": None,
    }


def parse_lms_ps_text(raw_output: str) -> List[Dict[str, Any]]:
    """Fallback text parser for `lms ps` when `lms ps --json` is unsupported."""
    cleaned = strip_ansi(raw_output)
    if not cleaned.strip() or re.search(r"no models are currently loaded", cleaned, re.IGNORECASE):
        return []

    models: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    for raw_line in cleaned.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        lower = line.lower()
        # Support both key-value blocks ("Identifier: qwen/qwen3.5-9b") and tabular rows.
        id_kv = re.match(r"^(?:identifier|model(?:\s+key)?)\s*:\s*(\S+)", line, re.IGNORECASE)
        if id_kv:
            ident = id_kv.group(1).strip()
        else:
            if (
                lower.startswith("starting ")
                or re.match(r"^identifier(?:\s|$)", lower)
                or lower.startswith("loaded models")
                or set(line) <= set("-=─═ ")
            ):
                continue
            parts = re.split(r"\s{2,}|\t", line)
            ident = parts[0].strip() if parts else ""

        if not ident or ident in seen:
            continue
        if not MODEL_KEY_RE.match(ident):
            continue
        seen.add(ident)
        models.append(
            {
                "identifier": ident,
                "model_key": ident,
                "display_name": ident,
                "type": "llm",
                "status": "loaded",
                "context_length": None,
                "size_bytes": None,
                "ttl_seconds": None,
            }
        )
    return models


class SystemAIOps:
    """Encapsulates all macOS sysctl/vm_stat and `lms` CLI calls (shell=False, mockable in tests)."""

    def __init__(
        self,
        lms_binary: Optional[str] = None,
        opencode_config_path: Optional[str] = None,
        lms_api_port: Optional[int] = None,
        *,
        use_lms_api: bool = True,
        use_native_metrics: bool = True,
    ) -> None:
        self._configured_lms_binary = lms_binary
        self._opencode_config_path = opencode_config_path or DEFAULT_OPENCODE_CONFIG
        self._configured_api_port = (
            lms_api_port
            if isinstance(lms_api_port, int) and not isinstance(lms_api_port, bool) and 1 <= lms_api_port <= 65535
            else None
        )
        self.use_lms_api = use_lms_api
        self.use_native_metrics = use_native_metrics
        self._last_api_port: Optional[int] = None
        # Last successful `lms ls` result, kept (not TTL-cleared) only to enrich REST API entries.
        self._cli_ls_snapshot: List[Dict[str, Any]] = []
        self._static_info: Optional[Dict[str, Any]] = None
        self._lock = threading.RLock()
        # key -> (monotonic_ts, value)
        self._ttl_cache: Dict[str, Tuple[float, Any]] = {}
        self.spawn_count = 0  # number of subprocesses launched (diagnostics/tests)

    # ------------------------------------------------------------------
    # Small internal TTL cache (CLI results / API probe)
    # ------------------------------------------------------------------
    def _cache_get(self, key: str, ttl: float) -> Any:
        with self._lock:
            entry = self._ttl_cache.get(key)
            if entry is None or (time.monotonic() - entry[0]) >= ttl:
                return None
            return copy.deepcopy(entry[1])

    def _cache_put(self, key: str, value: Any) -> None:
        with self._lock:
            self._ttl_cache[key] = (time.monotonic(), copy.deepcopy(value))

    def invalidate_caches(self) -> None:
        """Drop all dynamic lms caches (called after any lms state-changing action)."""
        with self._lock:
            self._ttl_cache.clear()

    def _run_cmd(self, argv: List[str], timeout: float = 10.0) -> Dict[str, Any]:
        with self._lock:
            self.spawn_count += 1
        try:
            proc = subprocess.run(
                argv,
                shell=False,
                check=False,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            return {
                "success": proc.returncode == 0,
                "returncode": proc.returncode,
                "stdout": proc.stdout,
                "stderr": proc.stderr,
                "timed_out": False,
            }
        except subprocess.TimeoutExpired as exc:
            return {
                "success": False,
                "returncode": -1,
                "stdout": (exc.stdout or "") if isinstance(exc.stdout, str) else "",
                "stderr": f"Command timed out after {timeout}s",
                "timed_out": True,
            }
        except OSError as exc:
            return {
                "success": False,
                "returncode": -1,
                "stdout": "",
                "stderr": str(exc),
                "timed_out": False,
            }

    def get_hostname(self) -> str:
        try:
            return socket.gethostname()
        except OSError:
            return "unknown"

    def read_sysctl(self, key: str) -> Optional[str]:
        res = self._run_cmd(["sysctl", "-n", key], timeout=3.0)
        if not res["success"]:
            return None
        return res["stdout"].strip()

    def read_vm_stat(self) -> Optional[str]:
        res = self._run_cmd(["vm_stat"], timeout=3.0)
        if not res["success"]:
            return None
        return res["stdout"]

    def get_static_system_info(self) -> Dict[str, Any]:
        """Immutable host facts (RAM, cores, chip, boot time, page size), resolved once per process."""
        with self._lock:
            if self._static_info is not None:
                return dict(self._static_info)

        native = self.use_native_metrics
        total_bytes = sysctl_int("hw.memsize") if native else None
        if not total_bytes:
            memsize_raw = self.read_sysctl("hw.memsize")
            total_bytes = int(memsize_raw) if (memsize_raw and memsize_raw.isdigit()) else 0

        cores = sysctl_int("hw.ncpu") if native else None
        if not cores:
            ncpu_raw = self.read_sysctl("hw.ncpu")
            cores = int(ncpu_raw) if (ncpu_raw and ncpu_raw.isdigit()) else (os.cpu_count() or 0)

        chip = sysctl_str("machdep.cpu.brand_string") if native else None
        if not chip:
            chip = self.read_sysctl("machdep.cpu.brand_string") or "Unknown"

        boot_sec = sysctl_boottime_sec() if native else None
        if not boot_sec:
            match = re.search(r"sec\s*=\s*(\d+)", self.read_sysctl("kern.boottime") or "")
            boot_sec = int(match.group(1)) if match else None

        page_size = (sysctl_int("hw.pagesize") if native else None) or 0

        info = {
            "total_bytes": int(total_bytes),
            "cores": int(cores),
            "chip": chip,
            "boot_sec": boot_sec,
            "page_size": int(page_size),
        }
        # Only memoize when the essential lookups succeeded so a transient failure can recover.
        if total_bytes and boot_sec:
            with self._lock:
                self._static_info = dict(info)
        return info

    def get_system_resources(self) -> Dict[str, Any]:
        static = self.get_static_system_info()
        total_bytes = static["total_bytes"]
        cores = static["cores"]
        chip = static["chip"]
        boot_sec = static["boot_sec"]
        uptime_seconds = max(0, int(time.time() - boot_sec)) if boot_sec else 0

        load_avg: Optional[Dict[str, float]] = None
        try:
            l1, l5, l15 = os.getloadavg()
            load_avg = {"1m": round(l1, 2), "5m": round(l5, 2), "15m": round(l15, 2)}
        except OSError:
            load_avg = parse_loadavg(self.read_sysctl("vm.loadavg") or "")
        if load_avg is None:
            load_avg = {"1m": 0.0, "5m": 0.0, "15m": 0.0}

        pressure_raw: Optional[str] = None
        vm_stat_raw: Optional[str] = None
        if self.use_native_metrics:
            pressure_int = sysctl_int("kern.memorystatus_vm_pressure_level")
            pressure_raw = str(pressure_int) if pressure_int is not None else None
            vm_stat_raw = host_vm_stat_text(static["page_size"])
        if pressure_raw is None:
            pressure_raw = self.read_sysctl("kern.memorystatus_vm_pressure_level")
        if vm_stat_raw is None:
            vm_stat_raw = self.read_vm_stat() or ""
        memory = parse_vm_stat(vm_stat_raw, total_bytes, raw_pressure_level=pressure_raw)

        return {
            "hostname": self.get_hostname(),
            "uptime_seconds": uptime_seconds,
            "uptime_human": format_uptime_human(uptime_seconds),
            "cpu": {
                "chip": chip,
                "cores": cores,
                "load_avg": load_avg,
            },
            "memory": memory,
        }

    def resolve_lms_binary(self) -> Optional[str]:
        if self._configured_lms_binary:
            cand = os.path.expanduser(self._configured_lms_binary)
            return cand if (os.path.isfile(cand) and os.access(cand, os.X_OK)) else None

        in_path = shutil.which("lms")
        if in_path:
            return in_path

        fallback = os.path.expanduser(DEFAULT_LMS_BINARY_FALLBACK)
        if os.path.isfile(fallback) and os.access(fallback, os.X_OK):
            return fallback
        return None

    # ------------------------------------------------------------------
    # LM Studio local REST API (preferred: no Node process spawn)
    # ------------------------------------------------------------------
    def _api_candidate_ports(self) -> List[int]:
        ports: List[int] = []
        for cand in (self._last_api_port, self._configured_api_port, *DEFAULT_LMS_API_PORTS):
            if isinstance(cand, int) and cand not in ports:
                ports.append(cand)
        return ports

    def _http_get_json(self, port: int, path: str) -> Tuple[Optional[int], Any]:
        """GET http://127.0.0.1:<port><path>. Returns (status, json|None); status None = unreachable."""
        conn = http.client.HTTPConnection(LMS_API_HOST, port, timeout=LMS_API_TIMEOUT_SEC)
        try:
            conn.request("GET", path, headers={"Accept": "application/json"})
            resp = conn.getresponse()
            body = resp.read(LMS_API_MAX_BYTES + 1)
            if resp.status != 200 or len(body) > LMS_API_MAX_BYTES:
                return resp.status, None
            try:
                return resp.status, json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                return resp.status, None
        except (OSError, http.client.HTTPException, ValueError):
            return None, None
        finally:
            conn.close()

    def probe_lms_api(self) -> Optional[Dict[str, Any]]:
        """Detect a running LM Studio server via its REST API.

        Returns {"port": int, "models": list} (validated `/api/v0/models` data incl. load state)
        or None when no LM Studio API answers on the candidate ports.
        """
        if not self.use_lms_api:
            return None
        with self._lock:
            entry = self._ttl_cache.get("api_probe")
            if entry is not None and (time.monotonic() - entry[0]) < LMS_API_PROBE_TTL_SEC:
                return copy.deepcopy(entry[1])

        result: Optional[Dict[str, Any]] = None
        for port in self._api_candidate_ports():
            # Only the LM Studio-specific `/api/v0/models` (strictly validated) counts as
            # "LM Studio running"; generic OpenAI-compatible `/v1/models` servers are ignored.
            status, data = self._http_get_json(port, "/api/v0/models")
            if status != 200:
                continue
            models = validate_lms_api_models_payload(data)
            if models is not None:
                result = {"port": port, "models": models}
                break

        with self._lock:
            if result is not None:
                self._last_api_port = result["port"]
            self._ttl_cache["api_probe"] = (time.monotonic(), copy.deepcopy(result))
        return result

    def get_lms_status(self, lms_bin: str) -> Dict[str, Any]:
        api = self.probe_lms_api()
        if api is not None:
            return {"running": True, "port": api["port"], "status_text": "running", "error": None}
        cached = self._cache_get("status_cli", LMS_STATUS_CLI_TTL_SEC)
        if cached is not None:
            return cached
        parsed = self._get_lms_status_cli(lms_bin)
        if parsed.get("running") and isinstance(parsed.get("port"), int):
            with self._lock:
                self._last_api_port = parsed["port"]
        self._cache_put("status_cli", parsed)
        return parsed

    def _get_lms_status_cli(self, lms_bin: str) -> Dict[str, Any]:
        res = self._run_cmd([lms_bin, "status"], timeout=10.0)
        combined = f"{res['stdout']}\n{res['stderr']}".strip()
        if res["timed_out"]:
            return {
                "running": False,
                "port": None,
                "status_text": "error",
                "error": res["stderr"],
            }
        parsed = parse_lms_status(combined)
        if parsed["status_text"] == "unknown":
            # Fallback to `lms server status`
            res2 = self._run_cmd([lms_bin, "server", "status"], timeout=10.0)
            combined2 = f"{res2['stdout']}\n{res2['stderr']}".strip()
            if res2["timed_out"]:
                return {
                    "running": False,
                    "port": None,
                    "status_text": "error",
                    "error": res2["stderr"],
                }
            parsed = parse_lms_status(combined2)
            if not res2["success"] and parsed["status_text"] == "unknown":
                parsed["status_text"] = "error"
                parsed["error"] = strip_ansi(combined2 or combined) or "Failed to query lms status."
        return parsed

    def list_installed_models(self, lms_bin: str) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        # 1) LM Studio REST API (lists every downloaded model with its load state): no spawn.
        api = self.probe_lms_api()
        if api is not None and api.get("models") is not None:
            return self._installed_from_api(api["models"]), None
        # 2) Fallback: `lms ls --json` with a short TTL cache.
        cached = self._cache_get("ls", LMS_LS_TTL_SEC)
        if cached is not None:
            return cached[0], cached[1]
        models, err = self._list_installed_models_cli(lms_bin)
        if err is None:
            self._cache_put("ls", (models, None))
            with self._lock:
                self._cli_ls_snapshot = copy.deepcopy(models)
        return models, err

    def _installed_from_api(self, api_models: List[Any]) -> List[Dict[str, Any]]:
        with self._lock:
            snapshot = list(self._cli_ls_snapshot)
        enrich = self._build_installed_index(snapshot)
        installed: List[Dict[str, Any]] = []
        seen: Set[str] = set()
        for item in api_models:
            if isinstance(item, dict):
                norm = normalize_api_installed_model(item, enrich)
                if norm is not None and norm["model_key"] not in seen:
                    seen.add(norm["model_key"])
                    installed.append(norm)
        return installed

    def _installed_index(self, api_models: Optional[List[Any]] = None) -> Dict[str, Dict[str, Any]]:
        """Lookup of installed entries by model key / variant (never spawns)."""
        if api_models is not None:
            return self._build_installed_index(self._installed_from_api(api_models))
        with self._lock:
            entry = self._ttl_cache.get("ls")
            models = list(entry[1][0]) if entry is not None else []
        return self._build_installed_index(models)

    @staticmethod
    def _build_installed_index(models: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
        index: Dict[str, Dict[str, Any]] = {}
        for item in models:
            keys = [item.get("model_key"), item.get("selected_variant"), *item.get("variants", [])]
            for key in keys:
                if isinstance(key, str) and key not in index:
                    index[key] = item
        return index

    def _list_installed_models_cli(self, lms_bin: str) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        res = self._run_cmd([lms_bin, "ls", "--json"], timeout=15.0)
        if res["timed_out"]:
            return [], f"lms ls --json timed out: {res['stderr']}"
        if not res["success"]:
            msg = strip_ansi(res["stderr"] or res["stdout"]).strip() or "lms ls --json failed."
            return [], msg

        try:
            raw_list = extract_json_from_cli_output(res["stdout"])
        except ValueError:
            try:
                raw_list = extract_json_from_cli_output(f"{res['stdout']}\n{res['stderr']}")
            except ValueError as exc:
                return [], f"Failed to parse lms ls --json output: {exc}"

        if not isinstance(raw_list, list):
            return [], "Unexpected non-list JSON from lms ls --json."

        models: List[Dict[str, Any]] = []
        for item in raw_list:
            if isinstance(item, dict):
                norm = normalize_installed_model(item)
                if norm is not None:
                    models.append(norm)
        return models, None

    def list_loaded_models(self, lms_bin: str) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        api = self.probe_lms_api()
        if api is not None and api.get("models") is not None:
            index = self._installed_index(api["models"])
            loaded: List[Dict[str, Any]] = []
            for item in api["models"]:
                if isinstance(item, dict):
                    norm = normalize_api_loaded_model(item, index)
                    if norm is not None:
                        loaded.append(norm)
            return loaded, None
        cached = self._cache_get("ps_cli", LMS_PS_CLI_TTL_SEC)
        if cached is not None:
            return cached[0], cached[1]
        models, err = self._list_loaded_models_cli(lms_bin)
        if err is None:
            self._cache_put("ps_cli", (models, None))
        return models, err

    def _list_loaded_models_cli(self, lms_bin: str) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        res = self._run_cmd([lms_bin, "ps", "--json"], timeout=15.0)
        if res["timed_out"]:
            return [], f"lms ps --json timed out: {res['stderr']}"

        if res["success"]:
            try:
                raw_list = extract_json_from_cli_output(res["stdout"])
                if isinstance(raw_list, list):
                    models: List[Dict[str, Any]] = []
                    for item in raw_list:
                        if isinstance(item, dict):
                            norm = normalize_loaded_model(item)
                            if norm is not None:
                                models.append(norm)
                    return models, None
            except ValueError:
                pass

        # Fallback to plain-text `lms ps`
        res_text = self._run_cmd([lms_bin, "ps"], timeout=15.0)
        if res_text["timed_out"]:
            return [], f"lms ps timed out: {res_text['stderr']}"
        if not res_text["success"]:
            msg = strip_ansi(res_text["stderr"] or res_text["stdout"]).strip() or "lms ps failed."
            return [], msg
        return parse_lms_ps_text(res_text["stdout"]), None

    def run_lms_server_action(self, lms_bin: str, action: str) -> Dict[str, Any]:
        return self._run_cmd([lms_bin, "server", action], timeout=30.0)

    def run_lms_load_model(
        self,
        lms_bin: str,
        model_key: str,
        context_length: Optional[int] = None,
    ) -> Dict[str, Any]:
        argv = [lms_bin, "load", model_key, "--yes"]
        if context_length is not None:
            argv.extend(["--context-length", str(context_length)])
        return self._run_cmd(argv, timeout=120.0)

    def run_lms_unload_model(
        self,
        lms_bin: str,
        model_key: Optional[str] = None,
        unload_all: bool = False,
    ) -> Dict[str, Any]:
        if unload_all:
            argv = [lms_bin, "unload", "--all"]
        else:
            argv = [lms_bin, "unload", str(model_key)]
        return self._run_cmd(argv, timeout=30.0)

    def inspect_opencode_config(self) -> Dict[str, Any]:
        """Read-only existence and JSON-validity check for OpenCode config. Never returns keys or secrets."""
        cfg_path = Path(os.path.expanduser(self._opencode_config_path))
        exists = cfg_path.is_file()
        if not exists:
            return {
                "config_path": str(cfg_path),
                "exists": False,
                "readable": False,
                "valid_json": None,
            }

        try:
            raw_text = cfg_path.read_text(encoding="utf-8")
        except OSError:
            return {
                "config_path": str(cfg_path),
                "exists": True,
                "readable": False,
                "valid_json": None,
            }

        try:
            parsed = json.loads(raw_text)
            valid_json = isinstance(parsed, dict)
        except json.JSONDecodeError:
            valid_json = False

        # Deliberately omit ALL config contents, keys, tokens, and provider details.
        return {
            "config_path": str(cfg_path),
            "exists": True,
            "readable": True,
            "valid_json": valid_json,
        }


class SystemAIModule(BackendModule):
    """Independent Module 2 for macOS system resource monitoring and LM Studio (`lms`) control."""

    name = "system_ai"
    api_prefix = "/api/modules/system-ai"

    def __init__(
        self,
        config_store: ConfigStore,
        ai_ops: Optional[SystemAIOps] = None,
        *,
        overview_cache_ttl_sec: float = OVERVIEW_DEFAULT_CACHE_TTL_SEC,
    ) -> None:
        self.config_store = config_store
        self._overview_cache = TTLSingleFlightCache(overview_cache_ttl_sec)
        if ai_ops is not None:
            self.ai_ops = ai_ops
        else:
            cfg = self._section()
            lms_bin = cfg.get("lms_binary") if isinstance(cfg.get("lms_binary"), str) else None
            oc_path = (
                cfg.get("opencode_config_path")
                if isinstance(cfg.get("opencode_config_path"), str)
                else None
            )
            api_port = cfg.get("lms_api_port")
            self.ai_ops = SystemAIOps(
                lms_binary=lms_bin,
                opencode_config_path=oc_path,
                lms_api_port=api_port if isinstance(api_port, int) else None,
            )

    def _section(self) -> Dict[str, Any]:
        return self.config_store.get_section("system_ai")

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
            return 200, self.get_cached_overview()

        if method in ("GET", "HEAD", "OPTIONS"):
            return self._route(method, segments, payload, clean_path)
        # Mutating requests can change lms state: always drop overview + lms caches afterwards.
        try:
            return self._route(method, segments, payload, clean_path)
        finally:
            self.invalidate_caches()

    def _route(
        self,
        method: str,
        segments: List[str],
        payload: Dict[str, Any],
        clean_path: str,
    ) -> Tuple[int, Dict[str, Any]]:
        # POST /lms/server
        if segments == ["lms", "server"]:
            if method != "POST":
                raise APIError(405, "method_not_allowed", f"Method {method} not allowed.")
            return 200, self.control_lms_server(payload)

        # POST /lms/model
        if segments == ["lms", "model"]:
            if method != "POST":
                raise APIError(405, "method_not_allowed", f"Method {method} not allowed.")
            return 200, self.control_lms_model(payload)

        raise NotFoundError(f"Unknown system_ai endpoint: {clean_path}")

    # ------------------------------------------------------------------
    # Overview
    # ------------------------------------------------------------------
    def invalidate_caches(self) -> None:
        self._overview_cache.invalidate()
        invalidate = getattr(self.ai_ops, "invalidate_caches", None)
        if callable(invalidate):
            invalidate()

    def get_cached_overview(self) -> Dict[str, Any]:
        """Short-TTL + single-flight overview shared by concurrent pollers."""
        return self._overview_cache.get_or_compute("overview", self.get_overview)

    def get_overview(self) -> Dict[str, Any]:
        system_info = self.ai_ops.get_system_resources()
        opencode_info = self.ai_ops.inspect_opencode_config()

        lms_bin = self.ai_ops.resolve_lms_binary()
        errors: List[str] = []

        if lms_bin is None:
            lms_info: Dict[str, Any] = {
                "installed": False,
                "binary_path": None,
                "server": {
                    "running": False,
                    "port": None,
                    "status_text": "unavailable",
                    "error": "lms CLI binary not found in PATH or ~/.lmstudio/bin/lms.",
                },
                "installed_models": [],
                "loaded_models": [],
                "errors": ["lms CLI is not installed."],
            }
        else:
            server_status = self.ai_ops.get_lms_status(lms_bin)
            if server_status.get("error"):
                errors.append(str(server_status["error"]))

            installed_models, ls_err = self.ai_ops.list_installed_models(lms_bin)
            if ls_err:
                errors.append(ls_err)

            loaded_models, ps_err = self.ai_ops.list_loaded_models(lms_bin)
            if ps_err:
                errors.append(ps_err)

            lms_info = {
                "installed": True,
                "binary_path": lms_bin,
                "server": server_status,
                "installed_models": installed_models,
                "loaded_models": loaded_models,
                "errors": errors,
            }

        return {
            "ok": True,
            "system": system_info,
            "lms": lms_info,
            "opencode": opencode_info,
            "summary": {
                "memory_used_percent": system_info["memory"]["used_percent"],
                "memory_pressure": system_info["memory"]["pressure_level"],
                "lms_installed": lms_info["installed"],
                "lms_server_running": lms_info["server"]["running"],
                "installed_models_count": len(lms_info["installed_models"]),
                "loaded_models_count": len(lms_info["loaded_models"]),
            },
        }

    # ------------------------------------------------------------------
    # LMS Server Control
    # ------------------------------------------------------------------
    def _require_lms_binary(self) -> str:
        lms_bin = self.ai_ops.resolve_lms_binary()
        if lms_bin is None:
            raise APIError(
                503,
                "lms_not_installed",
                "lms CLI binary is not installed or not executable.",
            )
        return lms_bin

    def control_lms_server(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        action = payload.get("action")
        if not isinstance(action, str) or action not in ALLOWED_SERVER_ACTIONS:
            raise ValidationError(
                "invalid_action",
                "'action' must be one of: 'start', 'stop'.",
            )

        lms_bin = self._require_lms_binary()
        res = self.ai_ops.run_lms_server_action(lms_bin, action)
        if res.get("timed_out"):
            raise APIError(
                504,
                "lms_timeout",
                f"lms server {action} timed out.",
                details={"stderr": res.get("stderr", "")},
            )
        if not res.get("success"):
            raise APIError(
                500,
                "lms_command_failed",
                f"lms server {action} failed.",
                details={
                    "returncode": res.get("returncode"),
                    "stderr": strip_ansi(str(res.get("stderr", ""))).strip(),
                    "stdout": strip_ansi(str(res.get("stdout", ""))).strip(),
                },
            )

        self.invalidate_caches()
        updated_status = self.ai_ops.get_lms_status(lms_bin)
        return {
            "ok": True,
            "action": action,
            "executed": True,
            "server": updated_status,
            "output": strip_ansi(str(res.get("stdout", ""))).strip(),
        }

    # ------------------------------------------------------------------
    # LMS Model Control (Load / Unload)
    # ------------------------------------------------------------------
    def control_lms_model(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        action = payload.get("action")
        if not isinstance(action, str) or action not in ALLOWED_MODEL_ACTIONS:
            raise ValidationError(
                "invalid_action",
                "'action' must be one of: 'load', 'unload'.",
            )

        if action == "load":
            return self._load_model(payload)
        return self._unload_model(payload)

    def _load_model(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        model_key = validate_model_key(payload.get("model_key"))
        context_length = validate_context_length(payload.get("context_length"))

        lms_bin = self._require_lms_binary()
        # Allowlist must reflect the live install state, never a cached listing.
        self.invalidate_caches()
        installed_models, ls_err = self.ai_ops.list_installed_models(lms_bin)
        if ls_err:
            status_code = 504 if "timed out" in ls_err.lower() else 500
            err_code = "lms_timeout" if status_code == 504 else "lms_command_failed"
            raise APIError(
                status_code,
                err_code,
                f"Failed to verify installed models allowlist: {ls_err}",
            )

        allowed_keys: Set[str] = set()
        for item in installed_models:
            allowed_keys.add(item["model_key"])
            if item.get("selected_variant"):
                allowed_keys.add(str(item["selected_variant"]))
            for variant in item.get("variants", []):
                allowed_keys.add(str(variant))

        if model_key not in allowed_keys:
            raise SecurityError(
                "model_not_installed",
                f"Model key '{model_key}' is not in the installed lms models allowlist.",
                status_code=400,
                details={"model_key": model_key, "installed_keys": sorted(allowed_keys)},
            )

        res = self.ai_ops.run_lms_load_model(lms_bin, model_key, context_length=context_length)
        if res.get("timed_out"):
            raise APIError(
                504,
                "lms_timeout",
                f"Loading model '{model_key}' timed out.",
                details={"stderr": res.get("stderr", "")},
            )
        if not res.get("success"):
            raise APIError(
                500,
                "lms_command_failed",
                f"Failed to load model '{model_key}'.",
                details={
                    "returncode": res.get("returncode"),
                    "stderr": strip_ansi(str(res.get("stderr", ""))).strip(),
                    "stdout": strip_ansi(str(res.get("stdout", ""))).strip(),
                },
            )

        self.invalidate_caches()
        loaded_models, _ = self.ai_ops.list_loaded_models(lms_bin)
        return {
            "ok": True,
            "action": "load",
            "executed": True,
            "model_key": model_key,
            "context_length": context_length,
            "all": False,
            "loaded_models": loaded_models,
            "output": strip_ansi(str(res.get("stdout", ""))).strip(),
        }

    def _unload_model(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        unload_all = payload.get("all", False)
        if not isinstance(unload_all, bool):
            raise ValidationError("invalid_input", "'all' must be a boolean.")

        raw_key = payload.get("model_key")
        if unload_all:
            if raw_key is not None and raw_key != "":
                # Still validate if provided to prevent injection, or reject ambiguous payload.
                raise ValidationError(
                    "invalid_input",
                    "Specify either 'all': true OR 'model_key', not both.",
                )
            lms_bin = self._require_lms_binary()
            res = self.ai_ops.run_lms_unload_model(lms_bin, unload_all=True)
            resolved_key: Optional[str] = None
        else:
            model_key = validate_model_key(raw_key)
            lms_bin = self._require_lms_binary()
            self.invalidate_caches()
            loaded_models, ps_err = self.ai_ops.list_loaded_models(lms_bin)
            if ps_err:
                status_code = 504 if "timed out" in ps_err.lower() else 500
                err_code = "lms_timeout" if status_code == 504 else "lms_command_failed"
                raise APIError(
                    status_code,
                    err_code,
                    f"Failed to verify loaded models allowlist: {ps_err}",
                )

            matched_identifier: Optional[str] = None
            for item in loaded_models:
                if model_key in (item.get("identifier"), item.get("model_key")):
                    matched_identifier = str(item["identifier"])
                    break

            if matched_identifier is None:
                raise ConflictError(
                    "model_not_loaded",
                    f"Model '{model_key}' is not currently loaded in memory.",
                    details={
                        "model_key": model_key,
                        "loaded_identifiers": [m["identifier"] for m in loaded_models],
                    },
                )

            safe_identifier = validate_model_key(matched_identifier, "identifier")
            res = self.ai_ops.run_lms_unload_model(
                lms_bin,
                model_key=safe_identifier,
                unload_all=False,
            )
            resolved_key = safe_identifier

        if res.get("timed_out"):
            raise APIError(
                504,
                "lms_timeout",
                "Unloading model timed out.",
                details={"stderr": res.get("stderr", "")},
            )
        if not res.get("success"):
            raise APIError(
                500,
                "lms_command_failed",
                "Failed to unload model.",
                details={
                    "returncode": res.get("returncode"),
                    "stderr": strip_ansi(str(res.get("stderr", ""))).strip(),
                    "stdout": strip_ansi(str(res.get("stdout", ""))).strip(),
                },
            )

        self.invalidate_caches()
        updated_loaded, _ = self.ai_ops.list_loaded_models(lms_bin)
        return {
            "ok": True,
            "action": "unload",
            "executed": True,
            "model_key": resolved_key,
            "context_length": None,
            "all": unload_all,
            "loaded_models": updated_loaded,
            "output": strip_ansi(str(res.get("stdout", ""))).strip(),
        }
