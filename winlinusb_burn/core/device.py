"""Block device discovery and safety checks (based on ``lsblk --json``)."""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

from .protocol import AppError
from .utils import human_size, which

LSBLK_COLUMNS = "NAME,PATH,SIZE,MODEL,VENDOR,TRAN,RM,HOTPLUG,TYPE,RO,LABEL,FSTYPE,SERIAL,MOUNTPOINTS"
LSBLK_COLUMNS_OLD = "NAME,PATH,SIZE,MODEL,VENDOR,TRAN,RM,HOTPLUG,TYPE,RO,LABEL,FSTYPE,SERIAL,MOUNTPOINT"

# Mount points that identify the running system's disk(s).
SYSTEM_MOUNTS = {"/", "/boot", "/boot/efi", "/efi", "/usr", "/var", "/home", "/opt", "/srv", "[SWAP]"}

DEVICE_RE = re.compile(r"^/dev/(sd[a-z]+|vd[a-z]+|hd[a-z]+|mmcblk\d+|nvme\d+n\d+|xvd[a-z]+)$")


def _bool(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    if v is None:
        return False
    return str(v).strip() in ("1", "true", "True")


def _str(v: Any) -> str:
    return "" if v is None else str(v).strip()


@dataclass
class Device:
    path: str
    name: str
    size: int
    model: str = ""
    vendor: str = ""
    serial: str = ""
    transport: str = ""
    removable: bool = False
    hotplug: bool = False
    readonly: bool = False
    is_system: bool = False
    mountpoints: list[str] = field(default_factory=list)
    labels: list[str] = field(default_factory=list)

    @property
    def is_usb_like(self) -> bool:
        if self.transport == "usb":
            return True
        if self.transport in ("sata", "ata", "nvme", "sas", "fc", "iscsi"):
            return False
        if self.name.startswith("mmcblk") and (self.removable or self.hotplug):
            return True
        return self.removable

    @property
    def description(self) -> str:
        brand = " ".join(x for x in (self.vendor, self.model) if x) or "Unknown device"
        label = f" [{', '.join(self.labels)}]" if self.labels else ""
        return f"{brand}{label} ({self.path}) – {human_size(self.size, binary=False)}"


def _collect(node: dict[str, Any], key: str) -> Iterable[str]:
    value = node.get(key)
    if isinstance(value, list):
        for v in value:
            if v:
                yield str(v)
    elif value:
        yield str(value)
    for child in node.get("children") or []:
        yield from _collect(child, key)


def run_lsblk() -> dict[str, Any]:
    exe = which("lsblk")
    if not exe:
        raise AppError("MISSING_TOOL", "lsblk (util-linux) is required.")
    env = dict(os.environ, LC_ALL="C")
    for cols in (LSBLK_COLUMNS, LSBLK_COLUMNS_OLD):
        proc = subprocess.run([exe, "-J", "-b", "-o", cols], capture_output=True, text=True, env=env)
        if proc.returncode == 0:
            return json.loads(proc.stdout)
    raise AppError("LSBLK_FAILED", proc.stderr.strip() or "lsblk failed")


def parse_lsblk(data: dict[str, Any]) -> list[Device]:
    devices: list[Device] = []
    for node in data.get("blockdevices") or []:
        if _str(node.get("type")) != "disk":
            continue
        name = _str(node.get("name"))
        path = _str(node.get("path")) or f"/dev/{name}"
        mounts = sorted(set(_collect(node, "mountpoints")) | set(_collect(node, "mountpoint")))
        labels = []
        for child in node.get("children") or []:
            lab = _str(child.get("label"))
            if lab and lab not in labels:
                labels.append(lab)
        devices.append(
            Device(
                path=path,
                name=name,
                size=int(node.get("size") or 0),
                model=_str(node.get("model")),
                vendor=_str(node.get("vendor")),
                serial=_str(node.get("serial")),
                transport=_str(node.get("tran")).lower(),
                removable=_bool(node.get("rm")),
                hotplug=_bool(node.get("hotplug")),
                readonly=_bool(node.get("ro")),
                is_system=any(m in SYSTEM_MOUNTS for m in mounts),
                mountpoints=mounts,
                labels=labels,
            )
        )
    return devices


def list_devices(include_fixed: bool = False, data: Optional[dict[str, Any]] = None) -> list[Device]:
    """Return candidate target drives: USB/removable by default, never the system disk."""
    devices = parse_lsblk(data if data is not None else run_lsblk())
    result = []
    for d in devices:
        if d.is_system or d.size <= 0 or d.readonly:
            continue
        if not DEVICE_RE.match(d.path):
            continue
        if not include_fixed and not d.is_usb_like:
            continue
        result.append(d)
    return result


def find_device(path: str, data: Optional[dict[str, Any]] = None) -> Optional[Device]:
    real = os.path.realpath(path)
    for d in parse_lsblk(data if data is not None else run_lsblk()):
        if d.path == path or d.path == real:
            return d
    return None


def validate_target(
    path: str,
    expected_size: int = 0,
    expected_serial: str = "",
    allow_fixed: bool = False,
    data: Optional[dict[str, Any]] = None,
) -> Device:
    """Re-verify the target inside the privileged helper. Never trust the GUI."""
    if not DEVICE_RE.match(path):
        raise AppError("INVALID_DEVICE", f"{path} is not a supported whole-disk block device path.")
    if os.path.islink(path) or not os.path.exists(path):
        raise AppError("INVALID_DEVICE", f"{path} does not exist.")
    dev = find_device(path, data)
    if dev is None:
        raise AppError("INVALID_DEVICE", f"{path} is not a disk.")
    if dev.is_system:
        raise AppError(
            "SYSTEM_DISK",
            f"Refusing to write to {path}: it holds a mounted system filesystem ({', '.join(dev.mountpoints)}).",
        )
    if dev.readonly:
        raise AppError("READ_ONLY", f"{path} is read-only (write-protect switch?).")
    if not allow_fixed and not dev.is_usb_like:
        raise AppError("NOT_REMOVABLE", f"Refusing to write to {path}: it is not a USB/removable drive.")
    if expected_size and dev.size != expected_size:
        raise AppError("DEVICE_CHANGED", f"{path} changed since it was selected (size mismatch).")
    if expected_serial and dev.serial and dev.serial != expected_serial:
        raise AppError("DEVICE_CHANGED", f"{path} changed since it was selected (serial mismatch).")
    return dev


def block_fingerprint() -> str:
    """Cheap string that changes whenever disks are added/removed (for hot-plug polling)."""
    try:
        entries = []
        for name in sorted(os.listdir("/sys/block")):
            try:
                with open(f"/sys/block/{name}/size", "r", encoding="ascii") as fh:
                    entries.append(f"{name}:{fh.read().strip()}")
            except OSError:
                entries.append(name)
        return "|".join(entries)
    except OSError:
        return ""
