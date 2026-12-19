"""Locate (or build) the privileged helper and compute the pkexec command line."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import zipapp
from typing import Optional

from . import __version__

INSTALLED_HELPERS = ("/usr/lib/winlinusb-burn/winlinusb-burn-helper", "/usr/libexec/winlinusb-burn/winlinusb-burn-helper",
                     "/usr/local/lib/winlinusb-burn/winlinusb-burn-helper")
SYSTEM_PYTHONS = ("/usr/bin/python3", "/bin/python3", "/usr/local/bin/python3")


def in_appimage() -> bool:
    return bool(os.environ.get("APPIMAGE")) and bool(os.environ.get("APPDIR"))


def _package_dir() -> str:
    appdir = os.environ.get("APPDIR")
    if appdir:
        bundled_source = os.path.join(appdir, "usr", "lib", "winlinusb-burn", "source", "winlinusb_burn")
        if os.path.isfile(os.path.join(bundled_source, "helper.py")):
            return bundled_source
    return os.path.dirname(os.path.abspath(__file__))


def _runtime_dir() -> str:
    base = os.environ.get("XDG_RUNTIME_DIR")
    if not base or not os.path.isdir(base):
        base = tempfile.gettempdir()
    d = os.path.join(base, f"winlinusb-burn-{os.getuid()}")
    os.makedirs(d, mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)
    return d


def build_helper_zipapp() -> str:
    """Pack the (stdlib-only) helper into a single .pyz that root can read.

    Root usually cannot read files inside an AppImage's FUSE mount, so the
    helper is copied into the user's private runtime directory first.
    """
    out = os.path.join(_runtime_dir(), f"winlinusb-burn-helper-{__version__}.pyz")
    staging = tempfile.mkdtemp(prefix="helper-", dir=_runtime_dir())
    try:
        pkg_src = _package_dir()
        pkg_dst = os.path.join(staging, "winlinusb_burn")
        os.makedirs(os.path.join(pkg_dst, "core"))
        for name in ("__init__.py", "helper.py"):
            shutil.copy2(os.path.join(pkg_src, name), pkg_dst)
        for name in os.listdir(os.path.join(pkg_src, "core")):
            if name.endswith(".py"):
                shutil.copy2(os.path.join(pkg_src, "core", name), os.path.join(pkg_dst, "core"))
        tmp_out = out + ".tmp"
        zipapp.create_archive(staging, tmp_out, interpreter=None, main="winlinusb_burn.helper:_zip_main")
        os.chmod(tmp_out, 0o600)
        os.replace(tmp_out, out)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return out


def system_python() -> Optional[str]:
    for p in SYSTEM_PYTHONS:
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def helper_command() -> list[str]:
    """Command that starts the helper with root privileges."""
    if os.geteuid() == 0:
        prefix: list[str] = []
    else:
        pkexec = shutil.which("pkexec") or ("/usr/bin/pkexec" if os.path.exists("/usr/bin/pkexec") else None)
        if not pkexec:
            raise RuntimeError("pkexec (polkit) is not installed; it is required to obtain root privileges.")
        prefix = [pkexec]

    if not in_appimage():
        for path in INSTALLED_HELPERS:
            if os.path.isfile(path) and os.access(path, os.X_OK):
                # Only use the installed helper if it belongs to this installation.
                if _package_dir().startswith(("/usr/lib/winlinusb-burn", "/usr/share/winlinusb-burn", "/usr/local/lib/winlinusb-burn")):
                    return prefix + [path]
    # The helper only needs the standard library: prefer the host's python3
    # (an AppImage-bundled interpreter is not readable by root).
    py = system_python()
    if not py and not in_appimage():
        py = sys.executable
    if not py:
        raise RuntimeError("python3 is required on the host system to run the privileged helper.")
    return prefix + [py, build_helper_zipapp()]
