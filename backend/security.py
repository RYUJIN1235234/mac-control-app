"""Security validation, path guards, CSRF/Host/IP allowlists, and API error types."""

from __future__ import annotations

import hashlib
import ipaddress
import os
import posixpath
import re
import subprocess
import unicodedata
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import unquote, urlsplit

from .env import get_env

TAILSCALE_IPV4_NET = ipaddress.ip_network("100.64.0.0/10")
TAILSCALE_IPV6_NET = ipaddress.ip_network("fd7a:115c:a1e0::/48")

ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")

PROTECTED_CLEANUP_PATHS = frozenset(
    {
        "/",
        "/System",
        "/Applications",
        "/Users",
        "/Volumes",
        "/Library",
        "/bin",
        "/sbin",
        "/usr",
        "/etc",
        "/var",
        "/private",
        "/private/var",
        "/private/etc",
        "/tmp",
        "/private/tmp",
    }
)


class APIError(Exception):
    """Structured HTTP API error returned as JSON."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or {}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": False,
            "error": {
                "code": self.code,
                "message": self.message,
                "details": self.details,
            },
        }


class ValidationError(APIError):
    def __init__(
        self,
        code: str,
        message: str,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(400, code, message, details)


class SecurityError(APIError):
    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = 400,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(status_code, code, message, details)


class NotFoundError(APIError):
    def __init__(self, message: str, details: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(404, "not_found", message, details)


class ConflictError(APIError):
    def __init__(
        self,
        code: str,
        message: str,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(409, code, message, details)


def _strip_ipv6_zone(ip_str: str) -> str:
    return ip_str.split("%", 1)[0]


def is_allowed_ip(ip_str: str) -> bool:
    """Allow only loopback (localhost) and Tailscale CGNAT/ULA addresses."""
    if not isinstance(ip_str, str) or not ip_str.strip():
        return False
    try:
        addr = ipaddress.ip_address(_strip_ipv6_zone(ip_str.strip()))
    except ValueError:
        return False

    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped

    if addr.is_loopback:
        return True
    if isinstance(addr, ipaddress.IPv4Address):
        return addr in TAILSCALE_IPV4_NET
    return addr in TAILSCALE_IPV6_NET


def is_tailscale_ip(ip_str: str) -> bool:
    """Return True if ip_str belongs to Tailscale IPv4 (100.64.0.0/10) or IPv6 (fd7a:115c:a1e0::/48)."""
    if not isinstance(ip_str, str) or not ip_str.strip():
        return False
    try:
        addr = ipaddress.ip_address(_strip_ipv6_zone(ip_str.strip()))
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    if isinstance(addr, ipaddress.IPv4Address):
        return addr in TAILSCALE_IPV4_NET
    return addr in TAILSCALE_IPV6_NET


def validate_bind_host(host: str) -> str:
    """Validate that server bind host is localhost or a Tailscale interface IP."""
    if not isinstance(host, str) or not host.strip():
        raise SecurityError("invalid_bind_host", "Bind host must be a non-empty string.")
    cleaned = host.strip()
    if cleaned.lower() == "localhost":
        return "127.0.0.1"
    if not is_allowed_ip(cleaned):
        raise SecurityError(
            "invalid_bind_host",
            f"Bind host '{cleaned}' is not allowed. Only localhost (127.0.0.1/::1) "
            "or Tailscale interface IPs (100.64.0.0/10, fd7a:115c:a1e0::/48) are permitted.",
        )
    return str(ipaddress.ip_address(_strip_ipv6_zone(cleaned)))


def detect_tailscale_ips() -> List[str]:
    """Detect local Tailscale interface IPs on macOS via `ifconfig` (shell=False)."""
    try:
        proc = subprocess.run(
            ["ifconfig"],
            shell=False,
            check=False,
            capture_output=True,
            text=True,
            timeout=3,
        )
    except (OSError, subprocess.SubprocessError):
        return []

    if proc.returncode != 0:
        return []

    found: List[str] = []
    seen = set()
    for match in re.finditer(r"^\s+inet6?\s+([^\s%]+)", proc.stdout, flags=re.MULTILINE):
        raw_ip = match.group(1).strip()
        if is_tailscale_ip(raw_ip):
            canonical = str(ipaddress.ip_address(raw_ip))
            if canonical not in seen:
                seen.add(canonical)
                found.append(canonical)
    return found


def _canonical_hostname(hostname: str) -> str:
    lowered = hostname.strip().lower()
    try:
        addr = ipaddress.ip_address(_strip_ipv6_zone(lowered))
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        return str(addr)
    except ValueError:
        return lowered


def parse_host_header(host_header: str) -> Tuple[str, Optional[int]]:
    """Parse HTTP Host header into (canonical_hostname, optional_port)."""
    raw = host_header.strip()
    if not raw or any(ch in raw for ch in ("/", "\\", "@", " ", "\t", "\r", "\n")):
        raise SecurityError("host_forbidden", "Malformed Host header.", status_code=403)

    if raw.startswith("["):
        end_bracket = raw.find("]")
        if end_bracket <= 1:
            raise SecurityError("host_forbidden", "Malformed IPv6 Host header.", status_code=403)
        host_part = raw[1:end_bracket]
        rest = raw[end_bracket + 1 :]
        port: Optional[int] = None
        if rest:
            if not rest.startswith(":"):
                raise SecurityError("host_forbidden", "Malformed Host port.", status_code=403)
            port_str = rest[1:]
            if not port_str.isdigit():
                raise SecurityError("host_forbidden", "Invalid Host port.", status_code=403)
            port = int(port_str)
    else:
        if raw.count(":") > 1:
            raise SecurityError("host_forbidden", "Unbracketed IPv6 Host header.", status_code=403)
        if ":" in raw:
            host_part, port_str = raw.rsplit(":", 1)
            if not port_str.isdigit():
                raise SecurityError("host_forbidden", "Invalid Host port.", status_code=403)
            port = int(port_str)
        else:
            host_part = raw
            port = None

    if not host_part:
        raise SecurityError("host_forbidden", "Empty Host header.", status_code=403)
    if port is not None and not (1 <= port <= 65535):
        raise SecurityError("host_forbidden", "Host port out of range.", status_code=403)

    return _canonical_hostname(host_part), port


def validate_host_header(
    host_header: Optional[str],
    allowed_hostnames: Optional[Sequence[str]] = None,
) -> Tuple[str, Optional[int]]:
    """Defend against DNS rebinding by allowing only localhost, Tailscale IPs, or explicit allowlist."""
    if not host_header or not isinstance(host_header, str):
        raise SecurityError(
            "host_forbidden",
            "Missing Host header.",
            status_code=403,
        )

    hostname, port = parse_host_header(host_header)
    extra_allowed = {h.strip().lower() for h in (allowed_hostnames or ()) if h.strip()}

    if hostname == "localhost" or is_allowed_ip(hostname) or hostname in extra_allowed:
        return hostname, port

    raise SecurityError(
        "host_forbidden",
        f"Host '{host_header}' is not permitted (localhost or Tailscale only).",
        status_code=403,
    )


def validate_origin_header(
    origin_header: Optional[str],
    req_host: Tuple[str, Optional[int]],
    server_port: Optional[int] = None,
    allowed_hostnames: Optional[Sequence[str]] = None,
) -> None:
    """Validate Origin header on browser requests to block Cross-Origin CSRF."""
    if origin_header is None:
        return

    cleaned = origin_header.strip()
    if not cleaned or cleaned.lower() == "null":
        raise SecurityError(
            "origin_forbidden",
            "Cross-origin or null Origin header is forbidden.",
            status_code=403,
        )

    parsed = urlsplit(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise SecurityError(
            "origin_forbidden",
            f"Origin '{origin_header}' is malformed or uses an unsupported scheme.",
            status_code=403,
        )
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise SecurityError(
            "origin_forbidden",
            f"Origin '{origin_header}' must not include path or query components.",
            status_code=403,
        )

    origin_host = _canonical_hostname(parsed.hostname)
    extra_allowed = {h.strip().lower() for h in (allowed_hostnames or ()) if h.strip()}
    if not (origin_host == "localhost" or is_allowed_ip(origin_host) or origin_host in extra_allowed):
        raise SecurityError(
            "origin_forbidden",
            f"Cross-origin request from '{origin_header}' is forbidden.",
            status_code=403,
        )

    try:
        origin_port = parsed.port
    except ValueError as exc:
        raise SecurityError("origin_forbidden", "Invalid Origin port.", status_code=403) from exc

    default_origin_port = 443 if parsed.scheme == "https" else 80
    effective_origin_port = origin_port if origin_port is not None else default_origin_port

    req_hostname, req_port = req_host
    effective_req_port = (
        req_port
        if req_port is not None
        else (server_port if server_port is not None else default_origin_port)
    )

    if origin_host != req_hostname or effective_origin_port != effective_req_port:
        raise SecurityError(
            "origin_forbidden",
            f"Origin '{origin_header}' does not match target Host.",
            status_code=403,
        )


def validate_sec_fetch_site(sec_fetch_site: Optional[str]) -> None:
    """Reject cross-site browser requests advertised via Fetch Metadata."""
    if sec_fetch_site is None:
        return
    cleaned = sec_fetch_site.strip().lower()
    if cleaned == "cross-site":
        raise SecurityError(
            "cross_site_forbidden",
            "Cross-site browser requests are forbidden.",
            status_code=403,
        )


def validate_resource_id(value: Any, field_name: str = "id") -> str:
    if not isinstance(value, str) or not ID_PATTERN.match(value):
        raise ValidationError(
            "invalid_id",
            f"'{field_name}' must match ^[a-z0-9][a-z0-9_-]{{0,63}}$.",
        )
    return value


def slugify_id(name: str, existing_ids: Iterable[str]) -> str:
    """Generate a unique URL-safe resource ID from a human-readable name (NFC-normalized)."""
    existing = set(existing_ids)
    normalized_name = unicodedata.normalize("NFC", name)
    ascii_part = re.sub(r"[^a-z0-9]+", "-", normalized_name.lower()).strip("-")
    if not ascii_part:
        digest = hashlib.sha256(normalized_name.encode("utf-8")).hexdigest()[:8]
        ascii_part = f"item-{digest}"
    base = ascii_part[:56]
    candidate = base
    suffix = 2
    while candidate in existing:
        candidate = f"{base}-{suffix}"
        suffix += 1
    return candidate


def _norm_compare(path: str) -> str:
    return unicodedata.normalize("NFC", posixpath.normpath(path))


def _is_within_root(path: str, root: str, allow_equal: bool = False) -> bool:
    p = _norm_compare(path)
    r = _norm_compare(root)
    if r == "/":
        return True if allow_equal else p != "/"
    if p == r:
        return allow_equal
    return p.startswith(r.rstrip("/") + "/")


def _check_realpath_containment(path: str, roots: Sequence[str], allow_equal: bool = False) -> bool:
    """Resolve all existing ancestor symlinks via realpath and verify containment in roots."""
    resolved_path = os.path.realpath(path)
    for root in roots:
        resolved_root = os.path.realpath(root)
        if _is_within_root(resolved_path, resolved_root, allow_equal=allow_equal):
            return True
    return False


def _check_no_symlinks_under_root(normalized_path: str, root: str) -> None:
    """Reject any symbolic link at any segment strictly beneath `root` up to `normalized_path`."""
    rel = posixpath.relpath(_norm_compare(normalized_path), _norm_compare(root))
    if rel in (".", "") or rel.startswith(".."):
        return

    current = posixpath.normpath(root)
    for segment in rel.split("/"):
        if not segment or segment == ".":
            continue
        current = posixpath.join(current, segment)
        if os.path.islink(current):
            raise SecurityError(
                "symlink_forbidden",
                f"Symbolic link detected along path: '{current}'.",
            )


def _is_protected_cleanup_path(path: str) -> bool:
    norm_p = _norm_compare(path)
    home_dir = _norm_compare(os.path.expanduser("~"))
    home_real = _norm_compare(os.path.realpath(home_dir))
    if norm_p in (home_dir, home_real):
        return True
    for protected in PROTECTED_CLEANUP_PATHS:
        if norm_p == _norm_compare(protected) or norm_p == _norm_compare(os.path.realpath(protected)):
            return True
    return False


def _is_bare_volume_root(path: str, matched_root: Optional[str] = None) -> bool:
    """Return True if path is a bare volume mount root (e.g. /Volumes/<vol>)."""
    norm_p = _norm_compare(path)
    volumes_roots = {"/Volumes", _norm_compare(os.path.realpath("/Volumes"))}
    if matched_root is not None and posixpath.basename(_norm_compare(matched_root)) == "Volumes":
        volumes_roots.add(_norm_compare(matched_root))
        volumes_roots.add(_norm_compare(os.path.realpath(matched_root)))

    for vroot in volumes_roots:
        if _is_within_root(norm_p, vroot, allow_equal=False):
            rel = posixpath.relpath(norm_p, vroot)
            if "/" not in rel:
                return True
    return False


def check_raw_path_safety(
    raw_path: Any,
    field_name: str = "path",
    allow_tilde: bool = False,
) -> str:
    """Validate path string before normalization: reject control chars, traversal, and relative paths."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValidationError("invalid_path", f"'{field_name}' must be a non-empty path string.")
    if len(raw_path) > 1024:
        raise ValidationError("invalid_path", f"'{field_name}' exceeds maximum path length.")
    if any(ord(ch) < 32 or ch == "\x7f" for ch in raw_path):
        raise SecurityError("invalid_path", f"'{field_name}' contains forbidden control characters.")
    if "\\" in raw_path:
        raise SecurityError("invalid_path", f"'{field_name}' must use POSIX '/' separators.")

    # Reject traversal segments BEFORE normalization or tilde expansion.
    raw_segments = raw_path.split("/")
    if any(seg == ".." for seg in raw_segments):
        raise SecurityError(
            "path_traversal",
            f"Path traversal ('..') is forbidden in '{field_name}'.",
        )

    candidate = raw_path
    if allow_tilde and (candidate == "~" or candidate.startswith("~/")):
        candidate = os.path.expanduser(candidate)

    if not candidate.startswith("/"):
        raise ValidationError("invalid_path", f"'{field_name}' must be an absolute path.")

    normalized = posixpath.normpath(candidate)
    if normalized.startswith("//"):
        normalized = "/" + normalized.lstrip("/")
    if any(seg == ".." for seg in normalized.split("/")):
        raise SecurityError(
            "path_traversal",
            f"Path traversal ('..') is forbidden in '{field_name}'.",
        )
    return normalized


def _parse_env_roots(env_suffix: str) -> Optional[Tuple[str, ...]]:
    raw = get_env(env_suffix)
    if not raw:
        return None
    roots = tuple(posixpath.normpath(os.path.expanduser(p)) for p in raw.split(":") if p.strip())
    return roots or None


def default_allowed_app_roots() -> Tuple[str, ...]:
    env_roots = _parse_env_roots("ALLOWED_APP_ROOTS")
    if env_roots:
        return env_roots
    return (
        "/Applications",
        "/System/Applications",
        posixpath.normpath(os.path.expanduser("~/Applications")),
        "/Volumes",
    )


def default_allowed_data_roots() -> Tuple[str, ...]:
    env_roots = _parse_env_roots("ALLOWED_DATA_ROOTS")
    if env_roots:
        return env_roots
    return (
        "/Volumes",
        posixpath.normpath(os.path.expanduser("~/Library/Application Support")),
        posixpath.normpath(os.path.expanduser("~/Games")),
        posixpath.normpath(os.path.expanduser("~/.cache")),
    )


def default_allowed_volume_roots() -> Tuple[str, ...]:
    env_roots = _parse_env_roots("ALLOWED_VOLUME_ROOTS")
    if env_roots:
        return env_roots
    return ("/Volumes",)


def default_allowed_cleanup_roots() -> Tuple[str, ...]:
    env_roots = _parse_env_roots("ALLOWED_CLEANUP_ROOTS")
    if env_roots:
        return env_roots
    return (
        "/Volumes",
        posixpath.normpath(os.path.expanduser("~/.cache")),
        posixpath.normpath(os.path.expanduser("~/Library/Caches")),
        posixpath.normpath(os.path.expanduser("~/Library/Logs")),
    )


def validate_app_path(
    raw_path: Any,
    allowed_roots: Optional[Sequence[str]] = None,
) -> str:
    """Validate macOS .app bundle path against traversal, extension, and allowed roots."""
    normalized = check_raw_path_safety(raw_path, field_name="app_path", allow_tilde=True)
    basename = posixpath.basename(normalized)
    if not basename.endswith(".app") or basename == ".app":
        raise ValidationError(
            "invalid_app_path",
            "'app_path' must point to a valid macOS '.app' bundle.",
        )

    roots = tuple(allowed_roots) if allowed_roots is not None else default_allowed_app_roots()
    if not any(_is_within_root(normalized, root, allow_equal=False) for root in roots):
        raise SecurityError(
            "invalid_app_path",
            f"'app_path' must be inside an allowed applications directory: {', '.join(roots)}.",
        )

    if not _check_realpath_containment(normalized, roots, allow_equal=False):
        raise SecurityError(
            "symlink_escape",
            "'app_path' resolves outside allowed application roots.",
        )
    return normalized


def validate_data_path(
    raw_path: Any,
    allowed_roots: Optional[Sequence[str]] = None,
) -> str:
    """Validate optional game data directory path (including realpath & depth checks)."""
    normalized = check_raw_path_safety(raw_path, field_name="data_path", allow_tilde=True)
    resolved = os.path.realpath(normalized)
    if _is_protected_cleanup_path(normalized) or _is_protected_cleanup_path(resolved):
        raise SecurityError("invalid_data_path", "'data_path' cannot point to a protected system root.")

    roots = tuple(allowed_roots) if allowed_roots is not None else default_allowed_data_roots()
    matched_root = next(
        (root for root in roots if _is_within_root(normalized, root, allow_equal=False)),
        None,
    )
    if matched_root is None:
        raise SecurityError(
            "invalid_data_path",
            f"'data_path' must be inside an allowed data root: {', '.join(roots)}.",
        )

    if not _check_realpath_containment(normalized, roots, allow_equal=False):
        raise SecurityError(
            "symlink_escape",
            "'data_path' resolves outside allowed data roots.",
        )

    if _is_bare_volume_root(normalized, matched_root) or _is_bare_volume_root(resolved, matched_root):
        raise ValidationError(
            "invalid_data_path",
            "'data_path' under /Volumes must be a subdirectory inside a volume (e.g. /Volumes/<vol>/<dir>).",
        )

    return normalized


def validate_volume_path(
    raw_path: Any,
    ejectable: bool,
    allowed_volume_roots: Optional[Sequence[str]] = None,
) -> str:
    """Validate a volume mount path ('/' non-ejectable, or single-level '/Volumes/<name>')."""
    normalized = check_raw_path_safety(raw_path, field_name="path")
    if normalized == "/":
        if ejectable:
            raise ValidationError(
                "invalid_volume",
                "Root volume '/' cannot be marked as ejectable.",
            )
        return "/"

    roots = (
        tuple(allowed_volume_roots)
        if allowed_volume_roots is not None
        else default_allowed_volume_roots()
    )
    matched_root: Optional[str] = None
    for root in roots:
        if _is_within_root(normalized, root, allow_equal=False):
            rel = posixpath.relpath(_norm_compare(normalized), _norm_compare(root))
            if "/" not in rel and rel not in ("", ".", ".."):
                matched_root = root
                break

    if matched_root is None:
        raise SecurityError(
            "invalid_volume_path",
            f"Volume path must be '/' (non-ejectable) or a direct mount point under: {', '.join(roots)}.",
        )

    if not _check_realpath_containment(normalized, [matched_root], allow_equal=False):
        raise SecurityError(
            "symlink_escape",
            "Volume path resolves outside allowed volume roots.",
        )
    return normalized


def validate_cleanup_target_path(
    raw_path: Any,
    allowed_roots: Optional[Sequence[str]] = None,
) -> str:
    """Defense-in-depth validation for registered cleanup targets (including ancestor symlinks & realpath)."""
    normalized = check_raw_path_safety(raw_path, field_name="cleanup_path", allow_tilde=True)
    resolved = os.path.realpath(normalized)

    if _is_protected_cleanup_path(normalized) or _is_protected_cleanup_path(resolved):
        raise SecurityError(
            "protected_path",
            f"Refusing to operate on protected path '{normalized}'.",
        )

    roots = (
        tuple(allowed_roots)
        if allowed_roots is not None
        else default_allowed_cleanup_roots()
    )
    matched_root = next(
        (root for root in roots if _is_within_root(normalized, root, allow_equal=False)),
        None,
    )
    if matched_root is None:
        raise SecurityError(
            "invalid_cleanup_path",
            f"Cleanup target '{normalized}' is outside allowed cleanup roots.",
        )

    # Reject any symlink at the target OR at any intermediate ancestor beneath the allowed root.
    _check_no_symlinks_under_root(normalized, matched_root)

    if not _check_realpath_containment(normalized, roots, allow_equal=False):
        raise SecurityError(
            "symlink_escape",
            f"Cleanup target '{normalized}' resolves outside allowed cleanup roots.",
        )

    # Never allow deleting an entire volume root (/Volumes/<vol>), neither directly nor via realpath.
    if _is_bare_volume_root(normalized, matched_root) or _is_bare_volume_root(resolved, matched_root):
        raise SecurityError(
            "protected_path",
            "Refusing to clean an entire volume root under /Volumes.",
        )

    return normalized


def require_strict_confirm(
    payload: Dict[str, Any],
    action_name: str,
    details: Optional[Dict[str, Any]] = None,
) -> None:
    """Require explicit boolean confirm=true before any destructive or mutating system action."""
    confirm = payload.get("confirm")
    if not isinstance(confirm, bool) or confirm is not True:
        raise ValidationError(
            "confirm_required",
            f"Confirmation required for {action_name}: pass boolean confirm=true after preview.",
            details=details,
        )


def resolve_static_path(web_dir: Path, request_path: str) -> Path:
    """Safely resolve a static asset path under web_dir, blocking all traversal attempts."""
    if "\x00" in request_path or "\\" in request_path:
        raise SecurityError("path_traversal", "Invalid characters in path.", status_code=403)

    decoded = unquote(request_path)
    if "\x00" in decoded or "\\" in decoded:
        raise SecurityError("path_traversal", "Invalid characters in path.", status_code=403)

    raw_segments = request_path.split("/")
    decoded_segments = decoded.split("/")
    if any(seg == ".." for seg in raw_segments) or any(seg == ".." for seg in decoded_segments):
        raise SecurityError(
            "path_traversal",
            "Path traversal is forbidden.",
            status_code=403,
        )

    stripped = decoded.lstrip("/")
    rel = "index.html" if stripped == "" else unicodedata.normalize("NFC", stripped)

    base_resolved = web_dir.resolve()
    candidate = (base_resolved / rel).resolve()
    try:
        candidate.relative_to(base_resolved)
    except ValueError as exc:
        raise SecurityError(
            "path_traversal",
            "Access outside web root is forbidden.",
            status_code=403,
        ) from exc

    return candidate
