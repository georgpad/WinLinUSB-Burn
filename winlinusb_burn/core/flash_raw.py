"""DD-mode: block-by-block copy of a (hybrid) ISO to the raw device."""

from __future__ import annotations

import fcntl
import hashlib
import os
import stat

from .protocol import AppError, Reporter
from .utils import human_size, sync_with_progress

CHUNK = 4 * 1024 * 1024
FSYNC_EVERY = 256 * 1024 * 1024   # keep the page cache honest so progress is real
BLKFLSBUF = 0x1261                # flush block device buffers (linux/fs.h)
BLKGETSIZE64 = 0x80081272


def device_size(fd: int) -> int:
    st = os.fstat(fd)
    if stat.S_ISBLK(st.st_mode):
        buf = bytearray(8)
        fcntl.ioctl(fd, BLKGETSIZE64, buf)
        return int.from_bytes(buf, "little")
    return st.st_size


def _drop_cache(fd: int) -> None:
    try:
        if stat.S_ISBLK(os.fstat(fd).st_mode):
            fcntl.ioctl(fd, BLKFLSBUF, 0)
    except OSError:
        pass
    try:
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
    except (OSError, AttributeError):
        pass


def write_raw(iso: str, target: str, reporter: Reporter, verify: bool = False) -> None:
    total = os.path.getsize(iso)
    if total == 0:
        raise AppError("INVALID_ISO", "The image file is empty.")

    is_block = stat.S_ISBLK(os.stat(target).st_mode)
    flags = os.O_WRONLY | getattr(os, "O_CLOEXEC", 0)
    if is_block:
        flags |= os.O_EXCL  # fails with EBUSY if anything still has the device mounted
    try:
        out = os.open(target, flags)
    except OSError as exc:
        raise AppError("DEVICE_BUSY", f"Cannot open {target} for writing: {exc.strerror}") from exc

    try:
        cap = device_size(out)
        if is_block and total > cap:
            raise AppError(
                "TOO_SMALL",
                f"The image ({human_size(total)}) is larger than the drive ({human_size(cap)}).",
            )
        if is_block:
            # Wipe stale GPT backup at the end of the drive so firmware isn't confused.
            reporter.phase("preparing", "Clearing old partition tables...")
            tail = min(1024 * 1024, cap)
            os.pwrite(out, b"\0" * tail, cap - tail)
            os.pwrite(out, b"\0" * min(1024 * 1024, cap), 0)

        reporter.phase("writing", f"Writing image to {target} (DD mode)...")
        written = 0
        since_sync = 0
        with open(iso, "rb", buffering=0) as src:
            while True:
                reporter.check_cancel()
                buf = src.read(CHUNK)
                if not buf:
                    break
                view = memoryview(buf)
                while view:
                    n = os.write(out, view)
                    view = view[n:]
                written += len(buf)
                since_sync += len(buf)
                if since_sync >= FSYNC_EVERY:
                    os.fsync(out)
                    since_sync = 0
                reporter.progress("writing", written, total)
        reporter.progress("writing", written, total, force=True)
        sync_with_progress(reporter, fd=out)

        if verify:
            verify_raw(iso, out, total, reporter)
    finally:
        os.close(out)


def verify_raw(iso: str, out_fd: int, total: int, reporter: Reporter) -> None:
    reporter.phase("verifying", "Verifying written data...")
    _drop_cache(out_fd)
    path = f"/proc/self/fd/{out_fd}"
    done = 0
    with open(iso, "rb", buffering=0) as a, open(path, "rb", buffering=0) as b:
        while done < total:
            reporter.check_cancel()
            want = min(CHUNK, total - done)
            x = a.read(want)
            y = b.read(want)
            if x != y:
                # locate the first differing byte for the report
                pos = next((i for i in range(min(len(x), len(y))) if x[i] != y[i]), min(len(x), len(y)))
                raise AppError(
                    "VERIFY_FAILED",
                    f"Verification failed at offset {done + pos}: the drive may be faulty or counterfeit.",
                )
            done += len(x)
            reporter.progress("verifying", done, total)
    reporter.progress("verifying", total, total, force=True)
    reporter.log("Verification passed: data on the drive matches the image.")


def sha256_file(path: str, progress=None, cancelled=None) -> str:
    h = hashlib.sha256()
    total = os.path.getsize(path)
    done = 0
    with open(path, "rb") as fh:
        while True:
            if cancelled and cancelled():
                raise AppError("CANCELLED", "Cancelled")
            buf = fh.read(CHUNK)
            if not buf:
                break
            h.update(buf)
            done += len(buf)
            if progress:
                progress(done, total)
    return h.hexdigest()
