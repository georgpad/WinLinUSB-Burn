"""Report which external tools are available on the host."""

from __future__ import annotations

import os
from dataclasses import dataclass

from .utils import which

GRUB_I386_DIR = "/usr/lib/grub/i386-pc"


@dataclass
class Tool:
    command: str
    purpose: str
    debian: str
    fedora: str
    arch: str
    required_for: str  # "all", "windows", "split", "ntfs", "bios", "inspect"


TOOLS = [
    Tool("lsblk", "List drives", "util-linux", "util-linux", "util-linux", "all"),
    Tool("pkexec", "Obtain root privileges", "pkexec", "polkit", "polkit", "all"),
    Tool("7z", "Inspect ISO contents (UDF)", "7zip", "p7zip-plugins", "7zip", "inspect"),
    Tool("parted", "Partition drives", "parted", "parted", "parted", "windows"),
    Tool("wipefs", "Erase old signatures", "util-linux", "util-linux", "util-linux", "windows"),
    Tool("mkfs.fat", "Format FAT32", "dosfstools", "dosfstools", "dosfstools", "windows"),
    Tool("mkntfs", "Format NTFS", "ntfs-3g", "ntfs-3g", "ntfs-3g", "ntfs"),
    Tool("wimlib-imagex", "Split install.wim > 4 GiB", "wimtools", "wimlib-utils", "wimlib", "split"),
    Tool("grub-install", "Legacy BIOS boot for Windows", "grub-pc-bin", "grub2-pc", "grub", "bios"),
]


def check_tools() -> dict[str, bool]:
    status = {}
    for t in TOOLS:
        found = bool(which(t.command) or (t.command == "7z" and (which("7zz") or which("7za"))))
        if t.command == "grub-install":
            found = found and os.path.isdir(GRUB_I386_DIR) or bool(which("grub2-install"))
        status[t.command] = found
    return status


def missing_tools(categories: tuple[str, ...] = ("all", "windows")) -> list[Tool]:
    status = check_tools()
    return [t for t in TOOLS if t.required_for in categories and not status[t.command]]


def install_hint(tools: list[Tool]) -> str:
    if not tools:
        return ""
    deb = " ".join(sorted({t.debian for t in tools}))
    fed = " ".join(sorted({t.fedora for t in tools}))
    arc = " ".join(sorted({t.arch for t in tools}))
    return (
        f"Debian/Ubuntu: sudo apt install {deb}\n"
        f"Fedora: sudo dnf install {fed}\n"
        f"Arch: sudo pacman -S {arc}"
    )
