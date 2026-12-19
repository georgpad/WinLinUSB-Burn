"""NDJSON protocol spoken between ``winlinusb-burn-helper`` (root) and its frontends.

The helper writes one JSON object per line on stdout:

    {"type": "phase", "name": "partitioning", "message": "..."}
    {"type": "progress", "phase": "copying", "bytes_done": 1, "bytes_total": 2, "speed_bps": 3}
    {"type": "log", "level": "info", "message": "..."}
    {"type": "done", "message": "USB drive is ready to boot."}
    {"type": "error", "code": "DEVICE_BUSY", "message": "..."}

The frontend writes the job spec as a single JSON line on the helper's stdin,
and may later write ``cancel`` on its own line to abort the job.
"""

from __future__ import annotations

import json
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Optional, TextIO

# ---------------------------------------------------------------- job spec

MODE_RAW = "raw"            # dd-style block copy (Linux / hybrid ISOs)
MODE_WINDOWS = "windows"    # Windows installer (partition, copy, split wim, bootloader)
MODE_EXTRACT = "extract"    # Generic UEFI: partition, format FAT32, copy files
MODES = (MODE_RAW, MODE_WINDOWS, MODE_EXTRACT)

SCHEME_MBR = "mbr"
SCHEME_GPT = "gpt"

FS_FAT32 = "fat32"
FS_NTFS = "ntfs"
FS_EXFAT = "exfat"


@dataclass
class WindowsOptions:
    bypass_hw_checks: bool = False      # TPM 2.0 / Secure Boot / RAM / CPU checks
    bypass_online_account: bool = False  # Allow offline/local account (BypassNRO)
    local_account: str = ""             # Create this local account automatically
    skip_privacy_questions: bool = False
    disable_bitlocker: bool = False     # Prevent automatic device encryption
    regional_from_host: bool = False    # Reserved

    def any_enabled(self) -> bool:
        return any(
            (
                self.bypass_hw_checks,
                self.bypass_online_account,
                bool(self.local_account.strip()),
                self.skip_privacy_questions,
                self.disable_bitlocker,
            )
        )


@dataclass
class Job:
    iso: str
    device: str
    mode: str = MODE_RAW
    # identity of the device as seen by the GUI; re-verified by the helper
    device_size: int = 0
    device_serial: str = ""
    scheme: str = SCHEME_MBR
    filesystem: str = FS_FAT32
    label: str = ""
    verify: bool = False
    allow_fixed: bool = False           # allow non-removable (but never system) disks
    legacy_bios: bool = True            # install GRUB (i386-pc) for BIOS boot of Windows
    uefi_ntfs_image: str = ""           # path to uefi-ntfs.img (NTFS + UEFI boot)
    windows: WindowsOptions = field(default_factory=WindowsOptions)

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Job":
        data = dict(data)
        win = WindowsOptions(**(data.pop("windows", None) or {}))
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        unknown = set(data) - known
        if unknown:
            raise ValueError(f"Unknown job fields: {', '.join(sorted(unknown))}")
        job = cls(windows=win, **data)
        if job.mode not in MODES:
            raise ValueError(f"Invalid mode: {job.mode!r}")
        if job.scheme not in (SCHEME_MBR, SCHEME_GPT):
            raise ValueError(f"Invalid partition scheme: {job.scheme!r}")
        if job.filesystem not in (FS_FAT32, FS_NTFS, FS_EXFAT):
            raise ValueError(f"Invalid filesystem: {job.filesystem!r}")
        return job

    @classmethod
    def from_json(cls, line: str) -> "Job":
        return cls.from_dict(json.loads(line))


# ---------------------------------------------------------------- errors


class AppError(Exception):
    """An expected failure with a machine-readable code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class Cancelled(AppError):
    def __init__(self) -> None:
        super().__init__("CANCELLED", "Operation cancelled by user.")


# ---------------------------------------------------------------- reporter


class Reporter:
    """Emits protocol messages and carries the cancellation flag.

    Pipelines receive a Reporter and call :meth:`phase`, :meth:`progress`
    and :meth:`check_cancel`. The default implementation writes NDJSON to a
    stream; tests and the CLI can pass a callback instead.
    """

    def __init__(
        self,
        stream: Optional[TextIO] = None,
        callback: Optional[Callable[[dict[str, Any]], None]] = None,
        progress_interval: float = 0.25,
    ):
        self._stream = stream if stream is not None else (None if callback else sys.stdout)
        self._callback = callback
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._interval = progress_interval
        self._last_progress = 0.0
        self._speed_samples: list[tuple[float, int]] = []
        self._speed_phase = ""

    # -- emitting ---------------------------------------------------------
    def emit(self, msg: dict[str, Any]) -> None:
        with self._lock:
            if self._callback:
                self._callback(msg)
            if self._stream is not None:
                self._stream.write(json.dumps(msg) + "\n")
                self._stream.flush()

    def phase(self, name: str, message: str) -> None:
        self._speed_samples.clear()
        self._speed_phase = name
        self._last_progress = 0.0
        self.emit({"type": "phase", "name": name, "message": message})

    def log(self, message: str, level: str = "info") -> None:
        self.emit({"type": "log", "level": level, "message": message})

    def progress(self, phase: str, done: int, total: int, force: bool = False, **extra: Any) -> None:
        now = time.monotonic()
        if phase != self._speed_phase:
            self._speed_samples.clear()
            self._speed_phase = phase
        if not force and now - self._last_progress < self._interval and done < total:
            return
        self._last_progress = now
        self._speed_samples.append((now, done))
        # moving window of ~3 s for a stable speed figure
        while len(self._speed_samples) > 2 and now - self._speed_samples[0][0] > 3.0:
            self._speed_samples.pop(0)
        speed = 0
        if len(self._speed_samples) >= 2:
            (t0, b0), (t1, b1) = self._speed_samples[0], self._speed_samples[-1]
            if t1 > t0:
                speed = max(0, int((b1 - b0) / (t1 - t0)))
        msg = {
            "type": "progress",
            "phase": phase,
            "bytes_done": int(done),
            "bytes_total": int(total),
            "speed_bps": speed,
        }
        msg.update(extra)
        self.emit(msg)

    def done(self, message: str) -> None:
        self.emit({"type": "done", "message": message})

    def error(self, code: str, message: str) -> None:
        self.emit({"type": "error", "code": code, "message": message})

    # -- cancellation -----------------------------------------------------
    def cancel(self) -> None:
        self._cancel.set()

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def check_cancel(self) -> None:
        if self._cancel.is_set():
            raise Cancelled()


def parse_message(line: str) -> Optional[dict[str, Any]]:
    """Parse one NDJSON line from the helper; returns None for non-JSON noise."""
    line = line.strip()
    if not line or not line.startswith("{"):
        return None
    try:
        msg = json.loads(line)
    except json.JSONDecodeError:
        return None
    return msg if isinstance(msg, dict) and "type" in msg else None
