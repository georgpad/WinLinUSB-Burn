"""Read-only ISO inspection: decide between raw (dd) and Windows/extract modes.

No root needed. Uses the raw image header for boot/hybrid detection and
``7z`` (UDF + ISO9660) for the file listing, falling back to a small built-in
ISO9660/Joliet reader when 7z is not installed.
"""

from __future__ import annotations

import os
import re
import struct
import subprocess
from dataclasses import dataclass, field
from typing import Optional

from .protocol import MODE_EXTRACT, MODE_RAW, MODE_WINDOWS
from .utils import FAT32_MAX_FILE, which

SECTOR = 2048

KIND_WINDOWS = "windows"
KIND_LINUX_HYBRID = "hybrid"
KIND_UEFI_ONLY = "uefi"       # not hybrid, but has EFI loaders -> extract to FAT32
KIND_UNKNOWN = "unknown"


@dataclass
class IsoInfo:
    path: str
    size: int = 0
    label: str = ""
    kind: str = KIND_UNKNOWN
    is_hybrid: bool = False         # MBR boot signature + partition table in sector 0
    has_gpt: bool = False
    el_torito: bool = False
    udf: bool = False
    has_efi: bool = False
    has_bios: bool = False
    efi_arches: list[str] = field(default_factory=list)  # x64, ia32, aa64 ...
    files: dict[str, int] = field(default_factory=dict)  # lower-case path -> size
    listing_source: str = ""
    install_image: str = ""         # e.g. sources/install.wim
    install_image_size: int = 0
    largest_file: tuple[str, int] = ("", 0)
    windows_version: str = ""
    notes: list[str] = field(default_factory=list)

    @property
    def is_windows(self) -> bool:
        return self.kind == KIND_WINDOWS

    @property
    def needs_wim_split(self) -> bool:
        return self.install_image.endswith(".wim") and self.install_image_size > FAT32_MAX_FILE

    @property
    def has_oversize_files(self) -> bool:
        return self.largest_file[1] > FAT32_MAX_FILE

    @property
    def windows_arch(self) -> list[str]:
        mapping = {"x64": "amd64", "aa64": "arm64", "ia32": "x86"}
        arches = [mapping[a] for a in self.efi_arches if a in mapping]
        return arches or ["amd64"]

    @property
    def recommended_mode(self) -> str:
        if self.kind == KIND_WINDOWS:
            return MODE_WINDOWS
        if self.kind == KIND_LINUX_HYBRID:
            return MODE_RAW
        if self.kind == KIND_UEFI_ONLY:
            return MODE_EXTRACT
        return MODE_RAW

    @property
    def summary(self) -> str:
        kinds = {
            KIND_WINDOWS: "Windows installer",
            KIND_LINUX_HYBRID: "Hybrid ISO (Linux/BSD/other) – bootable when written in DD mode",
            KIND_UEFI_ONLY: "UEFI bootable ISO (non-hybrid) – will be extracted to FAT32",
            KIND_UNKNOWN: "Unknown / possibly non-bootable image",
        }
        text = kinds[self.kind]
        if self.kind == KIND_WINDOWS and self.windows_version:
            text = f"{self.windows_version} installer"
        boot = []
        if self.has_bios:
            boot.append("BIOS")
        if self.has_efi:
            boot.append("UEFI" + (f" ({', '.join(self.efi_arches)})" if self.efi_arches else ""))
        if boot:
            text += " · " + " + ".join(boot)
        return text


# ---------------------------------------------------------------- header probing


def _probe_header(info: IsoInfo, fh) -> None:
    fh.seek(0)
    head = fh.read(SECTOR * 32 + 4096)
    # Hybrid MBR: 0x55AA signature and at least one non-empty partition entry.
    if len(head) >= 512 and head[510:512] == b"\x55\xaa":
        entries = [head[446 + i * 16 : 462 + i * 16] for i in range(4)]
        if any(e[4] != 0 and struct.unpack_from("<I", e, 12)[0] > 0 for e in entries):
            info.is_hybrid = True
    if head[512:520] == b"EFI PART":
        info.has_gpt = True
        info.is_hybrid = True
    # Volume descriptors start at sector 16.
    for idx in range(16, 32):
        off = idx * SECTOR
        desc = head[off : off + SECTOR]
        if len(desc) < 7:
            break
        vtype, ident = desc[0], desc[1:6]
        if ident == b"CD001":
            if vtype == 1 and not info.label:
                info.label = desc[40:72].decode("ascii", "replace").strip()
            elif vtype == 0 and desc[7:30].startswith(b"EL TORITO SPECIFICATION"):
                info.el_torito = True
            elif vtype == 255:
                pass
        elif ident in (b"NSR02", b"NSR03"):
            info.udf = True
        elif ident in (b"BEA01", b"TEA01"):
            continue


def _el_torito_platforms(fh) -> tuple[bool, bool]:
    """Return (bios, efi) boot entries present in the El Torito catalog."""
    bios = efi = False
    try:
        fh.seek(17 * SECTOR)
        br = fh.read(SECTOR)
        if br[7:30] != b"EL TORITO SPECIFICATION":
            return False, False
        cat_lba = struct.unpack_from("<I", br, 71)[0]
        fh.seek(cat_lba * SECTOR)
        cat = fh.read(SECTOR)
        if cat[0] != 1:
            return False, False
        platform = cat[1]
        if cat[32] == 0x88:  # bootable default entry
            bios = platform != 0xEF
            efi = platform == 0xEF
        # section headers follow
        off = 64
        while off + 32 <= len(cat):
            hdr = cat[off]
            if hdr not in (0x90, 0x91):
                break
            plat = cat[off + 1]
            count = struct.unpack_from("<H", cat, off + 2)[0]
            if plat == 0xEF:
                efi = True
            elif plat == 0:
                bios = True
            off += 32 + 32 * count
            if hdr == 0x91:
                break
    except (OSError, struct.error, IndexError):
        pass
    return bios, efi


# ---------------------------------------------------------------- listing


def _list_with_7z(path: str, udf: bool) -> Optional[dict[str, int]]:
    exe = which("7z") or which("7zz") or which("7za")
    if not exe:
        return None
    types = (["-tudf"] if udf else []) + [None]
    for t in types:
        cmd = [exe, "l", "-slt", "-ba"] + ([t] if t else []) + [path]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120,
                                  env=dict(os.environ, LC_ALL="C"))
        except (OSError, subprocess.TimeoutExpired):
            continue
        if proc.returncode != 0:
            continue
        files: dict[str, int] = {}
        cur: dict[str, str] = {}

        def flush() -> None:
            p = cur.get("Path")
            if p and cur.get("Folder", "-") != "+" and not cur.get("Attributes", "").startswith("D"):
                try:
                    files[p.replace("\\", "/").lstrip("/").lower()] = int(cur.get("Size") or 0)
                except ValueError:
                    files[p.lower()] = 0

        for line in proc.stdout.splitlines():
            if not line.strip():
                flush()
                cur = {}
                continue
            if " = " in line:
                k, v = line.split(" = ", 1)
                cur[k.strip()] = v
        flush()
        # A Windows ISO opened through its ISO9660 bridge only shows README.TXT.
        if files and not (len(files) == 1 and "readme.txt" in files and udf):
            return files
    return None


def _list_iso9660(path: str, max_entries: int = 200_000) -> dict[str, int]:
    """Minimal ISO9660 reader (prefers Joliet names). Lists files with sizes."""
    files: dict[str, int] = {}
    with open(path, "rb") as fh:
        root = None
        joliet = False
        for idx in range(16, 64):
            fh.seek(idx * SECTOR)
            d = fh.read(SECTOR)
            if d[1:6] != b"CD001":
                break
            if d[0] == 255:
                break
            if d[0] == 2 and d[88:91] in (b"%/@", b"%/C", b"%/E"):
                root, joliet = d[156:190], True
            elif d[0] == 1 and root is None:
                root = d[156:190]
        if root is None:
            return files
        stack = [("", struct.unpack_from("<I", root, 2)[0], struct.unpack_from("<I", root, 10)[0])]
        seen = set()
        while stack and len(files) < max_entries:
            prefix, lba, size = stack.pop()
            if lba in seen:
                continue
            seen.add(lba)
            fh.seek(lba * SECTOR)
            data = fh.read(size)
            off = 0
            while off < len(data):
                ln = data[off]
                if ln == 0:
                    off = (off // SECTOR + 1) * SECTOR
                    continue
                rec = data[off : off + ln]
                off += ln
                if len(rec) < 34:
                    continue
                name_len = rec[32]
                raw = rec[33 : 33 + name_len]
                if raw in (b"\x00", b"\x01"):
                    continue
                name = raw.decode("utf-16-be", "replace") if joliet else raw.decode("ascii", "replace")
                name = name.split(";")[0].rstrip(".")
                ext_lba = struct.unpack_from("<I", rec, 2)[0]
                ext_size = struct.unpack_from("<I", rec, 10)[0]
                full = f"{prefix}{name}".lower()
                if rec[25] & 0x02:
                    stack.append((full + "/", ext_lba, ext_size))
                else:
                    files[full] = files.get(full, 0) + ext_size  # multi-extent files add up
    return files


# ---------------------------------------------------------------- classification


def _windows_version(info: IsoInfo) -> str:
    label = info.label.upper()
    f = info.files
    if any("win11" in k for k in f) or re.search(r"WIN\s*11", label):
        return "Windows 11"
    if "sources/install.wim" in f or "sources/install.esd" in f or "sources/install.swm" in f:
        if "bootmgr.efi" in f and "efi/microsoft/boot/efisys_noprompt.bin" in f:
            return "Windows 10/11"
        if "bootmgr.efi" in f:
            return "Windows 8/10/11"
        return "Windows Vista/7"
    if "sources/boot.wim" in f:
        return "Windows PE"
    return "Windows"


def inspect_iso(path: str) -> IsoInfo:
    info = IsoInfo(path=path)
    st = os.stat(path)
    info.size = st.st_size
    with open(path, "rb") as fh:
        _probe_header(info, fh)
        bios, efi = _el_torito_platforms(fh)
    info.has_bios = bios or (info.is_hybrid and not info.has_gpt)
    info.has_efi = efi

    files = _list_with_7z(path, info.udf)
    if files is not None:
        info.listing_source = "7z"
    else:
        try:
            files = _list_iso9660(path)
            info.listing_source = "iso9660"
        except (OSError, struct.error):
            files = {}
            info.listing_source = "none"
    info.files = files

    for name, arch in (("bootx64.efi", "x64"), ("bootia32.efi", "ia32"), ("bootaa64.efi", "aa64"),
                       ("bootarm.efi", "arm"), ("bootriscv64.efi", "riscv64"), ("bootloongarch64.efi", "loongarch64")):
        if f"efi/boot/{name}" in files:
            info.efi_arches.append(arch)
    if info.efi_arches or any(k.startswith("efi/boot/") and k.endswith(".efi") for k in files):
        info.has_efi = True
    if any(k.endswith(("isolinux.bin", "/ldlinux.sys")) for k in files) or "bootmgr" in files:
        info.has_bios = True

    if files:
        info.largest_file = max(files.items(), key=lambda kv: kv[1])

    for cand in ("sources/install.wim", "sources/install.esd", "sources/install.swm"):
        if cand in files:
            info.install_image = cand
            info.install_image_size = files[cand]
            break

    windows_markers = ("bootmgr" in files or "bootmgr.efi" in files or "efi/microsoft/boot/bcd" in files)
    windows_payload = bool(info.install_image) or "sources/boot.wim" in files
    if windows_markers and windows_payload:
        info.kind = KIND_WINDOWS
        info.windows_version = _windows_version(info)
        if info.needs_wim_split:
            info.notes.append(
                f"install.wim is {info.install_image_size / 1024**3:.2f} GiB (> 4 GiB): it will be split for FAT32."
            )
    elif info.udf and not files and not info.is_hybrid:
        # UDF image we couldn't list (no 7z) – almost certainly Windows.
        info.kind = KIND_WINDOWS
        info.windows_version = "Windows (unverified – install p7zip for full detection)"
        info.notes.append("Install '7zip'/'p7zip-full' for accurate ISO inspection.")
    elif info.is_hybrid:
        info.kind = KIND_LINUX_HYBRID
    elif info.has_efi:
        info.kind = KIND_UEFI_ONLY
    else:
        info.kind = KIND_UNKNOWN
        info.notes.append("No hybrid boot record or EFI loader found; the image may not be bootable from USB.")
    return info
