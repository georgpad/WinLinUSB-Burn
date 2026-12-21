"""Small helpers: running commands, sizes, sync tracking, mounting."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from typing import Iterator, Optional, Sequence

from .protocol import AppError, Reporter

FAT32_MAX_FILE = 4 * 1024**3 - 1  # 4 GiB - 1 byte

# Directory used by the helper for temporary mount points.
RUN_DIR = "/run/winlinusb-burn"


def human_size(n: float, binary: bool = True) -> str:
    base = 1024.0 if binary else 1000.0
    units = ["B", "KiB", "MiB", "GiB", "TiB"] if binary else ["B", "KB", "MB", "GB", "TB"]
    n = float(n)
    for unit in units:
        if abs(n) < base or unit == units[-1]:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= base
    return f"{n:.1f} {units[-1]}"


def which(name: str) -> Optional[str]:
    found = shutil.which(name)
    if found:
        return found
    # pkexec runs with a minimal PATH; also look in sbin directories
    for d in ("/usr/sbin", "/sbin", "/usr/local/sbin", "/usr/bin", "/bin"):
        p = os.path.join(d, name)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def run(
    cmd: Sequence[str],
    reporter: Optional[Reporter] = None,
    check: bool = True,
    code: str = "COMMAND_FAILED",
    input_text: Optional[str] = None,
    timeout: Optional[float] = None,
) -> subprocess.CompletedProcess:
    """Run a command, logging it to the reporter, raising AppError on failure."""
    exe = which(cmd[0])
    if exe is None:
        raise AppError("MISSING_TOOL", f"Required tool not found: {cmd[0]}")
    full = [exe, *cmd[1:]]
    if reporter:
        reporter.log("$ " + " ".join(cmd), level="debug")
    env = dict(os.environ, LC_ALL="C", LANG="C")
    proc = subprocess.run(
        full,
        input=input_text,
        capture_output=True,
        text=True,
        env=env,
        timeout=timeout,
    )
    if reporter:
        for stream in (proc.stdout, proc.stderr):
            for line in (stream or "").splitlines():
                if line.strip():
                    reporter.log(line.rstrip(), level="debug")
    if check and proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        tail = detail[-1] if detail else f"exit code {proc.returncode}"
        raise AppError(code, f"{cmd[0]} failed: {tail}")
    return proc


# ---------------------------------------------------------------- page cache


def meminfo_dirty_bytes() -> int:
    """Return Dirty + Writeback bytes from /proc/meminfo (0 if unavailable)."""
    total = 0
    try:
        with open("/proc/meminfo", "r", encoding="ascii") as fh:
            for line in fh:
                if line.startswith(("Dirty:", "Writeback:")):
                    parts = line.split()
                    total += int(parts[1]) * 1024
    except OSError:
        return 0
    return total


def sync_with_progress(reporter: Reporter, fd: Optional[int] = None, phase: str = "syncing") -> None:
    """Flush the page cache to disk while reporting live progress.

    Runs ``fsync(fd)`` (or ``sync()``) in a thread and polls Dirty/Writeback in
    /proc/meminfo so the user sees the remaining amount shrink instead of a
    frozen bar at 99%.
    """
    reporter.phase(phase, "Flushing write cache to USB drive...")
    start_dirty = max(meminfo_dirty_bytes(), 1)
    err: list[BaseException] = []

    def worker() -> None:
        try:
            if fd is not None:
                os.fsync(fd)
            else:
                os.sync()
        except BaseException as exc:  # pragma: no cover - surfaced below
            err.append(exc)

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    while t.is_alive():
        t.join(0.3)
        remaining = meminfo_dirty_bytes()
        start_dirty = max(start_dirty, remaining)
        reporter.progress(phase, start_dirty - remaining, start_dirty, remaining_bytes=remaining)
    if err:
        raise AppError("SYNC_FAILED", f"Failed to flush data to the drive: {err[0]}")
    reporter.progress(phase, start_dirty, start_dirty, force=True, remaining_bytes=0)


# ---------------------------------------------------------------- devices


def partition_path(device: str, number: int) -> str:
    """/dev/sdb + 1 -> /dev/sdb1 ; /dev/mmcblk0 + 1 -> /dev/mmcblk0p1."""
    if re.search(r"\d$", device):
        return f"{device}p{number}"
    return f"{device}{number}"


def wait_for_node(path: str, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if os.path.exists(path):
            return
        time.sleep(0.2)
    raise AppError("PARTITION_MISSING", f"Partition {path} did not appear after partitioning.")


def settle(reporter: Optional[Reporter] = None) -> None:
    if which("udevadm"):
        run(["udevadm", "settle", "--timeout=15"], reporter, check=False)
    else:
        time.sleep(1.0)


def mounts_of(device_prefix: str) -> list[tuple[str, str]]:
    """Return (source, mountpoint) entries whose source is device or one of its partitions."""
    out = []
    try:
        with open("/proc/self/mounts", "r", encoding="utf-8") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) < 2:
                    continue
                src, mnt = parts[0], parts[1].replace("\\040", " ")
                if src == device_prefix or re.fullmatch(re.escape(device_prefix) + r"p?\d+", src):
                    out.append((src, mnt))
    except OSError:
        pass
    return out


def unmount_device(device: str, reporter: Optional[Reporter] = None) -> None:
    """Unmount every partition of *device*; raise DEVICE_BUSY on failure."""
    entries = mounts_of(device)
    # unmount deepest mountpoints first
    for src, mnt in sorted(entries, key=lambda e: len(e[1]), reverse=True):
        if reporter:
            reporter.log(f"Unmounting {src} from {mnt}")
        res = run(["umount", mnt], reporter, check=False)
        if res.returncode != 0:
            time.sleep(1.0)
            res = run(["umount", mnt], reporter, check=False)
            if res.returncode != 0:
                res = run(["umount", "-l", mnt], reporter, check=False)
                if res.returncode != 0:
                    raise AppError("DEVICE_BUSY", f"Could not unmount {src} ({mnt}).")
    # swap partitions on the stick would keep it busy as well
    try:
        with open("/proc/swaps", "r", encoding="utf-8") as fh:
            for line in fh.readlines()[1:]:
                src = line.split()[0]
                if src == device or re.fullmatch(re.escape(device) + r"p?\d+", src):
                    run(["swapoff", src], reporter, check=False)
    except OSError:
        pass


@contextmanager
def temp_mount(
    source: str,
    options: Sequence[str] = (),
    fstype: Optional[str] = None,
    reporter: Optional[Reporter] = None,
    name: str = "mnt",
    strict_unmount: bool = False,
) -> Iterator[str]:
    """Mount *source* on a private temporary directory; always clean up."""
    os.makedirs(RUN_DIR, mode=0o700, exist_ok=True)
    mnt = tempfile.mkdtemp(prefix=f"{name}-", dir=RUN_DIR)
    cmd = ["mount"]
    if fstype:
        cmd += ["-t", fstype]
    if options:
        cmd += ["-o", ",".join(options)]
    cmd += [source, mnt]
    try:
        run(cmd, reporter, code="MOUNT_FAILED")
    except BaseException:
        os.rmdir(mnt)
        raise
    body_failed = False
    try:
        yield mnt
    except BaseException:
        body_failed = True
        raise
    finally:
        umount = which("umount") or "umount"
        last_res = None
        unmounted = False
        for attempt in range(8):
            res = subprocess.run([umount, mnt], capture_output=True, text=True)
            if res.returncode == 0:
                unmounted = True
                break
            last_res = res
            time.sleep(min(0.5 * (attempt + 1), 2.0))
        if not unmounted:
            detail = ""
            if last_res is not None:
                detail = (last_res.stderr or last_res.stdout or "").strip() or f"exit code {last_res.returncode}"
            if strict_unmount and not body_failed:
                raise AppError("UNMOUNT_FAILED", f"Could not cleanly unmount {mnt}: {detail}")
            subprocess.run([umount, "-l", mnt], capture_output=True, text=True)
        try:
            os.rmdir(mnt)
        except OSError:
            pass
