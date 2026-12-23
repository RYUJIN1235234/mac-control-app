"""Safe OS/subprocess operations adapter (always shell=False, mockable in tests)."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import time
from typing import Any, Dict, List, Optional, Set


# APFS/system helper volumes macOS may mount under /Volumes; never offered as user disks.
SYSTEM_VOLUME_NAMES = frozenset(
    {"Recovery", "Preboot", "VM", "Update", "xarts", "iSCPreboot", "Hardware", "Data"}
)


class SystemOps:
    """Encapsulates all OS and filesystem side effects for clean testing and security."""

    def is_mounted(self, volume_path: str) -> bool:
        if volume_path == "/":
            return os.path.isdir("/")
        if not os.path.isdir(volume_path):
            return False
        # For real macOS /Volumes/<name> entries, require actual mountpoint status
        # so stale empty folders under /Volumes are not mistaken for mounted disks.
        if volume_path.startswith("/Volumes/"):
            return os.path.ismount(volume_path)
        return True

    def list_mounted_volumes(self, volumes_root: str = "/Volumes") -> List[str]:
        """Return currently mounted external volume mount points directly under /Volumes.

        Symlinks (e.g. the boot volume alias '/Volumes/Macintosh HD' -> '/') and hidden
        entries are skipped so only real, separately mounted disks are reported.
        """
        try:
            names = sorted(os.listdir(volumes_root))
        except OSError:
            return []
        mounted: List[str] = []
        for name in names:
            if not name or name.startswith(".") or name in SYSTEM_VOLUME_NAMES:
                continue
            if name.startswith("com.apple."):
                continue
            path = os.path.join(volumes_root, name)
            if os.path.islink(path) or not os.path.isdir(path):
                continue
            if os.path.ismount(path):
                mounted.append(path)
        return mounted

    def get_disk_usage(self, volume_path: str) -> Optional[Dict[str, Any]]:
        if not self.is_mounted(volume_path):
            return None
        try:
            usage = shutil.disk_usage(volume_path)
        except OSError:
            return None
        total = int(usage.total)
        used = int(usage.used)
        free = int(usage.free)
        used_percent = round((used / total) * 100.0, 1) if total > 0 else 0.0
        return {
            "total_bytes": total,
            "used_bytes": used,
            "free_bytes": free,
            "used_percent": used_percent,
        }

    def is_app_installed(self, app_path: str) -> bool:
        return os.path.isdir(app_path)

    def get_dir_stats(
        self,
        path: str,
        *,
        max_entries: Optional[int] = None,
        max_seconds: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Compute recursive file count and byte size without following symlinks."""
        if not os.path.exists(path) or os.path.islink(path):
            return {"exists": False, "file_count": 0, "size_bytes": 0, "truncated": False}

        if os.path.isfile(path):
            try:
                size = os.lstat(path).st_size
            except OSError:
                size = 0
            return {"exists": True, "file_count": 1, "size_bytes": size, "truncated": False}

        total_files = 0
        total_bytes = 0
        scanned_entries = 0
        truncated = False
        deadline = (time.monotonic() + max_seconds) if max_seconds is not None else None

        stack = [path]
        while stack:
            if deadline is not None and time.monotonic() >= deadline:
                truncated = True
                break
            current = stack.pop()
            try:
                with os.scandir(current) as it:
                    for entry in it:
                        scanned_entries += 1
                        if max_entries is not None and scanned_entries > max_entries:
                            truncated = True
                            break
                        if (
                            deadline is not None
                            and (scanned_entries & 0xFF) == 0
                            and time.monotonic() >= deadline
                        ):
                            truncated = True
                            break
                        try:
                            if entry.is_symlink():
                                total_files += 1
                                total_bytes += entry.stat(follow_symlinks=False).st_size
                            elif entry.is_dir(follow_symlinks=False):
                                stack.append(entry.path)
                            elif entry.is_file(follow_symlinks=False):
                                total_files += 1
                                total_bytes += entry.stat(follow_symlinks=False).st_size
                        except OSError:
                            continue
                if truncated:
                    break
            except OSError:
                continue

        return {
            "exists": True,
            "file_count": total_files,
            "size_bytes": total_bytes,
            "truncated": truncated,
        }

    def list_running_processes(self) -> List[Dict[str, Any]]:
        """List running OS processes via two `ps` calls (shell=False) to avoid macOS 16-char comm truncation."""
        comm_by_pid = self._run_ps_column("comm=")
        args_by_pid = self._run_ps_column("args=")

        if not comm_by_pid and not args_by_pid:
            return []

        all_pids = sorted(set(comm_by_pid.keys()) | set(args_by_pid.keys()))
        results: List[Dict[str, Any]] = []
        for pid in all_pids:
            full_comm = comm_by_pid.get(pid, "")
            command = args_by_pid.get(pid, "") or full_comm
            if not full_comm:
                full_comm = command.split(None, 1)[0] if command else ""
            name = os.path.basename(full_comm.rstrip("/")) if full_comm else ""
            results.append(
                {
                    "pid": pid,
                    "name": name,
                    "executable": full_comm,
                    "command": command,
                }
            )
        return results

    def _run_ps_column(self, col_spec: str) -> Dict[int, str]:
        try:
            proc = subprocess.run(
                ["ps", "-axo", f"pid=,{col_spec}"],
                shell=False,
                check=False,
                capture_output=True,
                text=True,
                timeout=5,
            )
        except (OSError, subprocess.SubprocessError):
            return {}

        if proc.returncode != 0:
            return {}

        parsed: Dict[int, str] = {}
        for raw_line in proc.stdout.splitlines():
            stripped = raw_line.lstrip()
            if not stripped:
                continue
            parts = stripped.split(None, 1)
            if len(parts) < 2:
                continue
            try:
                pid = int(parts[0])
            except ValueError:
                continue
            parsed[pid] = parts[1].strip()
        return parsed

    def list_pids_using_volume(self, volume_path: str) -> Set[int]:
        """Return PIDs holding open file descriptors on `volume_path` via `lsof` (shell=False)."""
        if volume_path == "/" or not self.is_mounted(volume_path):
            return set()
        try:
            proc = subprocess.run(
                ["lsof", "-t", "--", volume_path],
                shell=False,
                check=False,
                capture_output=True,
                text=True,
                timeout=5,
            )
        except (OSError, subprocess.SubprocessError):
            return set()

        pids: Set[int] = set()
        for line in proc.stdout.splitlines():
            line = line.strip()
            if line.isdigit():
                pids.add(int(line))
        return pids

    def launch_app(self, app_path: str) -> Dict[str, Any]:
        """Launch a registered macOS application using `open -a` (shell=False)."""
        try:
            proc = subprocess.run(
                ["open", "-a", app_path],
                shell=False,
                check=False,
                capture_output=True,
                text=True,
                timeout=15,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return {
                "success": False,
                "returncode": -1,
                "stdout": "",
                "stderr": str(exc),
            }
        return {
            "success": proc.returncode == 0,
            "returncode": proc.returncode,
            "stdout": proc.stdout.strip(),
            "stderr": proc.stderr.strip(),
        }

    def terminate_processes(
        self,
        processes: List[Dict[str, Any]],
        timeout_sec: float = 5.0,
        reap_timeout_sec: float = 1.0,
    ) -> List[Dict[str, Any]]:
        """Gracefully terminate processes with SIGTERM, escalating to SIGKILL after timeout."""
        outcomes: List[Dict[str, Any]] = []
        alive_pids: List[Dict[str, Any]] = []
        self_pid = os.getpid()

        for proc in processes:
            try:
                pid = int(proc["pid"])
            except (KeyError, TypeError, ValueError):
                continue
            name = str(proc.get("name", ""))

            # Defensive guard: never signal PID <= 1 (process group / init) or ourselves.
            if pid <= 1 or pid == self_pid:
                outcomes.append(
                    {
                        "pid": pid,
                        "name": name,
                        "signal": "SKIPPED",
                        "terminated": False,
                        "error": f"Refused to signal protected PID {pid}.",
                    }
                )
                continue

            try:
                os.kill(pid, signal.SIGTERM)
                alive_pids.append({"pid": pid, "name": name, "signal": "SIGTERM"})
            except ProcessLookupError:
                outcomes.append(
                    {"pid": pid, "name": name, "signal": "NONE", "terminated": True}
                )
            except OSError as exc:
                outcomes.append(
                    {
                        "pid": pid,
                        "name": name,
                        "signal": "SIGTERM",
                        "terminated": False,
                        "error": str(exc),
                    }
                )

        # Always check liveness at least once before escalating (even when timeout_sec == 0).
        deadline = time.monotonic() + max(0.0, float(timeout_sec))
        remaining = list(alive_pids)
        checked_once = False
        while remaining and (not checked_once or time.monotonic() < deadline):
            checked_once = True
            still_running = []
            for item in remaining:
                try:
                    os.kill(item["pid"], 0)
                    still_running.append(item)
                except ProcessLookupError:
                    outcomes.append(
                        {
                            "pid": item["pid"],
                            "name": item["name"],
                            "signal": "SIGTERM",
                            "terminated": True,
                        }
                    )
                except PermissionError:
                    still_running.append(item)
                except OSError:
                    still_running.append(item)
            remaining = still_running
            if remaining and time.monotonic() < deadline:
                time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))

        killed_pending: List[Dict[str, Any]] = []
        for item in remaining:
            pid = item["pid"]
            try:
                os.kill(pid, signal.SIGKILL)
                killed_pending.append(item)
            except ProcessLookupError:
                outcomes.append(
                    {
                        "pid": pid,
                        "name": item["name"],
                        "signal": "SIGTERM",
                        "terminated": True,
                    }
                )
            except OSError as exc:
                outcomes.append(
                    {
                        "pid": pid,
                        "name": item["name"],
                        "signal": "SIGKILL",
                        "terminated": False,
                        "error": str(exc),
                    }
                )

        # Briefly wait for SIGKILL'd processes to release FDs before diskutil eject.
        if killed_pending:
            reap_deadline = time.monotonic() + max(0.0, float(reap_timeout_sec))
            pending = list(killed_pending)
            while pending:
                still_alive = []
                for item in pending:
                    try:
                        os.kill(item["pid"], 0)
                        still_alive.append(item)
                    except ProcessLookupError:
                        outcomes.append(
                            {
                                "pid": item["pid"],
                                "name": item["name"],
                                "signal": "SIGKILL",
                                "terminated": True,
                            }
                        )
                    except OSError:
                        still_alive.append(item)
                pending = still_alive
                if not pending or time.monotonic() >= reap_deadline:
                    break
                time.sleep(min(0.05, max(0.0, reap_deadline - time.monotonic())))

            for item in pending:
                outcomes.append(
                    {
                        "pid": item["pid"],
                        "name": item["name"],
                        "signal": "SIGKILL",
                        "terminated": False,
                        "error": "Process still alive after SIGKILL reap timeout.",
                    }
                )

        return outcomes

    def eject_volume(self, volume_path: str) -> Dict[str, Any]:
        """Eject a mounted external volume via `diskutil eject` (shell=False)."""
        try:
            proc = subprocess.run(
                ["diskutil", "eject", volume_path],
                shell=False,
                check=False,
                capture_output=True,
                text=True,
                timeout=30,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return {
                "success": False,
                "returncode": -1,
                "stdout": "",
                "stderr": str(exc),
            }
        return {
            "success": proc.returncode == 0,
            "returncode": proc.returncode,
            "stdout": proc.stdout.strip(),
            "stderr": proc.stderr.strip(),
        }

    def clean_directory_contents(self, target_path: str) -> Dict[str, Any]:
        """Remove files and subdirectories inside `target_path` without following symlinks."""
        if not os.path.exists(target_path):
            return {
                "existed": False,
                "deleted_files": 0,
                "freed_bytes": 0,
                "errors": [],
            }
        if os.path.islink(target_path):
            return {
                "existed": True,
                "deleted_files": 0,
                "freed_bytes": 0,
                "errors": ["Refused to clean symlink target."],
            }
        if not os.path.isdir(target_path):
            return {
                "existed": True,
                "deleted_files": 0,
                "freed_bytes": 0,
                "errors": ["Refused to clean non-directory target in contents mode."],
            }

        deleted_files = 0
        freed_bytes = 0
        errors: List[str] = []

        def _remove_tree(dir_path: str, remove_self: bool) -> None:
            nonlocal deleted_files, freed_bytes
            try:
                entries = list(os.scandir(dir_path))
            except OSError as exc:
                errors.append(f"{dir_path}: {exc}")
                return

            for entry in entries:
                try:
                    if entry.is_symlink():
                        size = entry.stat(follow_symlinks=False).st_size
                        os.unlink(entry.path)
                        deleted_files += 1
                        freed_bytes += size
                    elif entry.is_dir(follow_symlinks=False):
                        _remove_tree(entry.path, remove_self=True)
                    else:
                        size = entry.stat(follow_symlinks=False).st_size
                        os.unlink(entry.path)
                        deleted_files += 1
                        freed_bytes += size
                except OSError as exc:
                    errors.append(f"{entry.path}: {exc}")

            if remove_self:
                try:
                    os.rmdir(dir_path)
                except OSError as exc:
                    errors.append(f"{dir_path}: {exc}")

        _remove_tree(target_path, remove_self=False)
        return {
            "existed": True,
            "deleted_files": deleted_files,
            "freed_bytes": freed_bytes,
            "errors": errors,
        }
