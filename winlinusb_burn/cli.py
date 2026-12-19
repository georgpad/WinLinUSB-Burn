"""winlinusb-burn-cli: command-line frontend.

    winlinusb-burn-cli list [--all]
    winlinusb-burn-cli inspect IMAGE.iso
    winlinusb-burn-cli write IMAGE.iso /dev/sdX [--mode auto|raw|windows|extract] [options]
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import threading

from . import __version__
from .core.deps import TOOLS, check_tools, install_hint, missing_tools
from .core.device import find_device, list_devices
from .core.iso import inspect_iso
from .core.protocol import (
    FS_FAT32,
    FS_NTFS,
    MODE_EXTRACT,
    MODE_RAW,
    MODE_WINDOWS,
    SCHEME_GPT,
    SCHEME_MBR,
    Job,
    WindowsOptions,
    parse_message,
)
from .core.unattend import validate_username
from .core.utils import human_size


def cmd_list(args) -> int:
    devs = list_devices(include_fixed=args.all)
    if not devs:
        print("No removable drives found." + ("" if args.all else " (use --all to include fixed disks)"))
        return 1
    for d in devs:
        print(f"{d.path:<14} {human_size(d.size, binary=False):>10}  {d.transport or '-':<5} "
              f"{(d.vendor + ' ' + d.model).strip() or 'Unknown'}  {','.join(d.labels)}")
    return 0


def cmd_inspect(args) -> int:
    info = inspect_iso(args.image)
    print(f"Image:        {info.path}")
    print(f"Size:         {human_size(info.size)}")
    print(f"Label:        {info.label or '-'}")
    print(f"Type:         {info.summary}")
    print(f"Hybrid:       {'yes' if info.is_hybrid else 'no'}   El Torito: {'yes' if info.el_torito else 'no'}"
          f"   UDF: {'yes' if info.udf else 'no'}")
    if info.install_image:
        print(f"Install img:  {info.install_image} ({human_size(info.install_image_size)})"
              + ("  -> will be split for FAT32" if info.needs_wim_split else ""))
    print(f"Recommended:  --mode {info.recommended_mode}")
    for n in info.notes:
        print(f"Note:         {n}")
    return 0


def cmd_doctor(_args) -> int:
    status = check_tools()
    for t in TOOLS:
        print(f"[{'OK' if status[t.command] else '--'}] {t.command:<14} {t.purpose}")
    miss = [t for t in TOOLS if not status[t.command]]
    if miss:
        print("\nInstall missing tools with:\n" + install_hint(miss))
    return 0


def _progress_line(msg: dict) -> str:
    total = msg.get("bytes_total") or 0
    done = msg.get("bytes_done") or 0
    pct = 100.0 * done / total if total else 0.0
    speed = msg.get("speed_bps") or 0
    bar = "#" * int(pct / 2.5)
    return f"\r  [{bar:<40}] {pct:5.1f}%  {human_size(done)} / {human_size(total)}  {human_size(speed)}/s   "


def cmd_write(args) -> int:
    from .launcher import helper_command

    image = os.path.abspath(args.image)
    info = inspect_iso(image)
    mode = info.recommended_mode if args.mode == "auto" else args.mode
    dev = find_device(args.device)
    if dev is None:
        print(f"error: {args.device} is not a disk", file=sys.stderr)
        return 1
    err = validate_username(args.local_account or "")
    if err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    if mode != MODE_RAW:
        miss = missing_tools(("all", "windows") + (("split",) if info.needs_wim_split and args.fs == FS_FAT32 else ()))
        if miss:
            print("error: missing tools: " + ", ".join(t.command for t in miss) + "\n" + install_hint(miss), file=sys.stderr)
            return 1

    print(f"Image : {image}\n        {info.summary}")
    print(f"Target: {dev.description}")
    print(f"Mode  : {mode}" + (f" ({args.scheme.upper()}, {args.fs.upper()})" if mode != MODE_RAW else ""))
    if not args.yes:
        print(f"\nWARNING: ALL DATA ON {dev.path} WILL BE DESTROYED.")
        if input("Type 'yes' to continue: ").strip().lower() != "yes":
            print("Aborted.")
            return 2

    job = Job(
        iso=image,
        device=dev.path,
        mode=mode,
        device_size=dev.size,
        device_serial=dev.serial,
        scheme=args.scheme,
        filesystem=args.fs,
        label=args.label or info.label,
        verify=args.verify,
        allow_fixed=args.allow_fixed,
        legacy_bios=not args.no_bios,
        uefi_ntfs_image=os.path.abspath(args.uefi_ntfs) if args.uefi_ntfs else "",
        windows=WindowsOptions(
            bypass_hw_checks=args.bypass_requirements,
            bypass_online_account=args.offline_account,
            local_account=args.local_account or "",
            skip_privacy_questions=args.skip_privacy,
            disable_bitlocker=args.no_bitlocker,
        ),
    )
    cmd = helper_command()
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
    assert proc.stdin and proc.stdout
    proc.stdin.write(job.to_json() + "\n")
    proc.stdin.flush()
    result = {"ok": False}
    in_progress = False
    try:
        for line in proc.stdout:
            msg = parse_message(line)
            if msg is None:
                continue
            t = msg["type"]
            if t == "progress":
                sys.stdout.write(_progress_line(msg))
                sys.stdout.flush()
                in_progress = True
                continue
            if in_progress:
                print()
                in_progress = False
            if t == "phase":
                print(f"==> {msg.get('message')}")
            elif t == "log" and (args.verbose or msg.get("level") in ("warning", "error")):
                print(f"    {msg.get('message')}")
            elif t == "done":
                result["ok"] = True
                print(f"\n✔ {msg.get('message')}")
            elif t == "error":
                print(f"\n✘ [{msg.get('code')}] {msg.get('message')}", file=sys.stderr)
    except KeyboardInterrupt:
        print("\nCancelling...")
        try:
            proc.stdin.write("cancel\n")
            proc.stdin.flush()
        except (BrokenPipeError, OSError):
            pass
    rc = proc.wait()
    if rc in (126, 127) and not result["ok"]:
        print("Authorization failed or was cancelled.", file=sys.stderr)
    return 0 if result["ok"] else (rc or 1)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="winlinusb-burn-cli", description="Write Linux and Windows ISO images to USB drives.")
    p.add_argument("--version", action="version", version=f"WinLinUSB-Burn {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("list", help="list removable drives")
    s.add_argument("--all", action="store_true", help="include fixed (non-system) disks")
    s.set_defaults(func=cmd_list)

    s = sub.add_parser("inspect", help="inspect an ISO image")
    s.add_argument("image")
    s.set_defaults(func=cmd_inspect)

    s = sub.add_parser("doctor", help="check required system tools")
    s.set_defaults(func=cmd_doctor)

    s = sub.add_parser("write", help="write an image to a drive")
    s.add_argument("image")
    s.add_argument("device")
    s.add_argument("--mode", choices=("auto", MODE_RAW, MODE_WINDOWS, MODE_EXTRACT), default="auto")
    s.add_argument("--scheme", choices=(SCHEME_MBR, SCHEME_GPT), default=SCHEME_MBR)
    s.add_argument("--fs", choices=(FS_FAT32, FS_NTFS), default=FS_FAT32)
    s.add_argument("--label", default="")
    s.add_argument("--verify", action="store_true", help="verify after writing (raw mode)")
    s.add_argument("--no-bios", action="store_true", help="do not install GRUB for legacy BIOS (Windows/MBR)")
    s.add_argument("--uefi-ntfs", metavar="IMG", help="UEFI:NTFS image for NTFS + UEFI boot")
    s.add_argument("--allow-fixed", action="store_true", help="allow non-removable disks (never the system disk)")
    s.add_argument("--bypass-requirements", action="store_true", help="Windows 11: skip TPM/Secure Boot/RAM/CPU checks")
    s.add_argument("--offline-account", action="store_true", help="Windows 11: allow setup without a Microsoft account")
    s.add_argument("--local-account", metavar="NAME", help="Windows: create this local administrator account")
    s.add_argument("--skip-privacy", action="store_true", help="Windows: skip OOBE privacy questions")
    s.add_argument("--no-bitlocker", action="store_true", help="Windows: disable automatic device encryption")
    s.add_argument("-y", "--yes", action="store_true", help="do not ask for confirmation")
    s.add_argument("-v", "--verbose", action="store_true")
    s.set_defaults(func=cmd_write)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
