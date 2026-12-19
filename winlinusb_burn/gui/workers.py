"""Background workers (QThread) for slow, unprivileged tasks."""

from __future__ import annotations

import os
import urllib.request

from PyQt6.QtCore import QThread, pyqtSignal

from ..core.flash_raw import sha256_file
from ..core.iso import inspect_iso

UEFI_NTFS_URL = "https://github.com/pbatard/rufus/raw/master/res/uefi/uefi-ntfs.img"


def cache_dir() -> str:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    d = os.path.join(base, "winlinusb-burn")
    os.makedirs(d, exist_ok=True)
    return d


def uefi_ntfs_cached() -> str:
    """Path of a usable UEFI:NTFS image (system-wide or cached), or ''."""
    for p in ("/usr/share/winlinusb-burn/uefi-ntfs.img", os.path.join(cache_dir(), "uefi-ntfs.img")):
        if os.path.isfile(p) and os.path.getsize(p) > 0:
            return p
    appdir = os.environ.get("APPDIR")
    if appdir:
        p = os.path.join(appdir, "usr/share/winlinusb-burn/uefi-ntfs.img")
        if os.path.isfile(p):
            return p
    return ""


class InspectWorker(QThread):
    finished_ok = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, path: str, parent=None):
        super().__init__(parent)
        self.path = path

    def run(self) -> None:
        try:
            self.finished_ok.emit(inspect_iso(self.path))
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))


class HashWorker(QThread):
    progress = pyqtSignal(int, int)
    finished_ok = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(self, path: str, parent=None):
        super().__init__(parent)
        self.path = path
        self._stop = False

    def stop(self) -> None:
        self._stop = True

    def run(self) -> None:
        try:
            digest = sha256_file(self.path, progress=lambda d, t: self.progress.emit(
                int(d * 1000 / max(t, 1)), 1000), cancelled=lambda: self._stop)
            self.finished_ok.emit(digest)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))


class DownloadWorker(QThread):
    finished_ok = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(self, url: str, dest: str, parent=None):
        super().__init__(parent)
        self.url, self.dest = url, dest

    def run(self) -> None:
        tmp = self.dest + ".part"
        try:
            req = urllib.request.Request(self.url, headers={"User-Agent": "WinLinUSB-Burn"})
            with urllib.request.urlopen(req, timeout=30) as resp, open(tmp, "wb") as fh:
                data = resp.read(16 * 1024 * 1024)
                if len(data) < 32 * 1024 or data[510:512] != b"\x55\xaa":
                    raise ValueError("Downloaded file does not look like a FAT boot image.")
                fh.write(data)
            os.replace(tmp, self.dest)
            self.finished_ok.emit(self.dest)
        except Exception as exc:  # noqa: BLE001
            try:
                os.remove(tmp)
            except OSError:
                pass
            self.failed.emit(str(exc))
