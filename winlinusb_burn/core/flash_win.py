"""Windows / extract mode.

Pipeline (destructive steps only start after the ISO has been mounted and the
plan validated):

  mount ISO (ro) -> plan files / check tools & space -> unmount target ->
  wipe -> partition (MBR or GPT) -> format FAT32 / NTFS -> [UEFI:NTFS] ->
  copy files (install.wim excluded when it must be split) ->
  wimlib-imagex split -> autounattend.xml -> GRUB for legacy BIOS -> sync
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from dataclasses import dataclass, field
from typing import Optional

from .protocol import (
    FS_EXFAT,
    FS_FAT32,
    FS_NTFS,
    MODE_WINDOWS,
    SCHEME_GPT,
    SCHEME_MBR,
    Cancelled,
    AppError,
    Job,
    Reporter,
)
from .unattend import generate_autounattend, needs_windows_pe_pass
from .utils import (
    FAT32_MAX_FILE,
    human_size,
    partition_path,
    run,
    settle,
    sync_with_progress,
    temp_mount,
    unmount_device,
    wait_for_node,
    which,
)

MiB = 1024 * 1024
COPY_CHUNK = 4 * MiB
FSYNC_EVERY = 128 * MiB
SPLIT_MB = 3800
WIM_REL = "sources/install.wim"
GRUB_I386_DIR = "/usr/lib/grub/i386-pc"


# ---------------------------------------------------------------- planning


@dataclass
class CopyPlan:
    files: list[tuple[str, int]] = field(default_factory=list)  # relative path, size
    dirs: list[str] = field(default_factory=list)
    total_copy: int = 0
    split_wim: Optional[str] = None        # relative path of WIM to split
    split_size: int = 0
    skipped_links: list[str] = field(default_factory=list)

    @property
    def total(self) -> int:
        return self.total_copy + self.split_size


def plan_copy(src_root: str, filesystem: str) -> CopyPlan:
    plan = CopyPlan()
    oversize: list[tuple[str, int]] = []
    for dirpath, dirnames, filenames in os.walk(src_root, followlinks=False):
        rel_dir = os.path.relpath(dirpath, src_root)
        rel_dir = "" if rel_dir == "." else rel_dir
        dirnames.sort()
        for d in list(dirnames):
            full = os.path.join(dirpath, d)
            if os.path.islink(full):
                plan.skipped_links.append(os.path.join(rel_dir, d))
                dirnames.remove(d)
            else:
                plan.dirs.append(os.path.join(rel_dir, d))
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            rel = os.path.join(rel_dir, name)
            if os.path.islink(full):
                target = os.path.realpath(full)
                if not (os.path.isfile(target) and target.startswith(os.path.realpath(src_root) + os.sep)):
                    plan.skipped_links.append(rel)
                    continue
            try:
                size = os.path.getsize(full)
            except OSError:
                plan.skipped_links.append(rel)
                continue
            if filesystem == FS_FAT32 and size > FAT32_MAX_FILE:
                if rel.replace(os.sep, "/").lower() == WIM_REL:
                    plan.split_wim = rel
                    plan.split_size = size
                    continue
                oversize.append((rel, size))
                continue
            plan.files.append((rel, size))
            plan.total_copy += size
    if oversize:
        names = ", ".join(f"{p} ({human_size(s)})" for p, s in oversize[:3])
        raise AppError(
            "FILE_TOO_LARGE",
            f"These files are larger than FAT32's 4 GiB limit and cannot be split: {names}. "
            "Choose NTFS as the file system.",
        )
    return plan


# ---------------------------------------------------------------- copying


def _write_all(fh, data: bytes | bytearray | memoryview) -> None:
    """Write the entire buffer to an unbuffered stream, handling short writes."""
    view = memoryview(data)
    while view:
        written = fh.write(view)
        if not written:
            raise OSError("Short write (0 bytes written)")
        view = view[written:]


def copy_tree(src_root: str, dst_root: str, plan: CopyPlan, reporter: Reporter, done_offset: int = 0) -> int:
    """Copy planned files with byte-accurate progress. Returns bytes copied."""
    for d in plan.dirs:
        os.makedirs(os.path.join(dst_root, d), exist_ok=True)
    done = done_offset
    total = plan.total
    for rel, _size in plan.files:
        reporter.check_cancel()
        src = os.path.join(src_root, rel)
        dst = os.path.join(dst_root, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(src, "rb", buffering=0) as fi, open(dst, "wb", buffering=0) as fo:
            since_sync = 0
            while True:
                reporter.check_cancel()
                buf = fi.read(COPY_CHUNK)
                if not buf:
                    break
                _write_all(fo, buf)
                done += len(buf)
                since_sync += len(buf)
                if since_sync >= FSYNC_EVERY:
                    os.fsync(fo.fileno())
                    since_sync = 0
                reporter.progress("copying", done, total, file=rel)
    reporter.progress("copying", done, total, force=True)
    return done - done_offset


def split_wim(src: str, dst_swm: str, reporter: Reporter, done_offset: int, total: int) -> None:
    exe = which("wimlib-imagex")
    if not exe:
        raise AppError("MISSING_TOOL", "wimlib-imagex is required to split install.wim (package 'wimtools').")
    reporter.phase("splitting_wim", "Splitting install.wim into FAT32-safe chunks...")
    reporter.log(f"$ wimlib-imagex split {src} {dst_swm} {SPLIT_MB}", level="debug")
    proc = subprocess.Popen(
        [exe, "split", src, dst_swm, str(SPLIT_MB)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env=dict(os.environ, LC_ALL="C"),
    )
    assert proc.stdout is not None
    pattern = re.compile(rb"(\d+) MiB of (\d+) MiB")
    buf = b""
    wim_size = max(os.path.getsize(src), 1)
    tail: list[str] = []
    try:
        while True:
            if reporter.cancelled:
                proc.terminate()
                proc.wait()
                raise Cancelled()
            chunk = proc.stdout.read1(4096) if hasattr(proc.stdout, "read1") else proc.stdout.read(4096)
            if not chunk:
                break
            buf += chunk
            parts = re.split(rb"[\r\n]", buf)
            buf = parts.pop()
            for line in parts:
                m = pattern.search(line)
                if m:
                    cur, tot = int(m.group(1)), max(int(m.group(2)), 1)
                    reporter.progress("splitting_wim", done_offset + wim_size * cur // tot, total)
                elif line.strip():
                    text = line.decode("utf-8", "replace").strip()
                    tail.append(text)
                    reporter.log(text, level="debug")
        rc = proc.wait()
    finally:
        if proc.poll() is None:
            proc.kill()
    if rc != 0:
        raise AppError("WIM_SPLIT_FAILED", "wimlib-imagex split failed: " + (tail[-1] if tail else f"exit {rc}"))
    reporter.progress("splitting_wim", done_offset + wim_size, total, force=True)


# ---------------------------------------------------------------- partitioning


def fat_label(label: str) -> str:
    clean = re.sub(r"[^A-Z0-9_\-]", "", label.upper().replace(" ", "_"))
    return (clean or "ISOFORGE")[:11]


def ntfs_label(label: str) -> str:
    return (label.strip() or "ISOFORGE")[:32]


def partition_and_format(job: Job, dev_size: int, reporter: Reporter, uefi_img_size: int) -> str:
    """Create the partition table and file systems. Returns the data partition path."""
    device = job.device
    reporter.phase("partitioning", f"Creating {job.scheme.upper()} partition table and {job.filesystem.upper()} file system...")
    run(["wipefs", "--all", "--force", device], reporter, check=False)
    # Zero the first and last MiB (old MBR/GPT + backup GPT).
    with open(device, "r+b", buffering=0) as fh:
        fh.write(b"\0" * MiB)
        fh.seek(max(dev_size - MiB, 0))
        fh.write(b"\0" * MiB)
        os.fsync(fh.fileno())
    settle(reporter)

    total_mib = dev_size // MiB
    uefi_mib = (uefi_img_size + MiB - 1) // MiB if uefi_img_size else 0
    end_data = total_mib - 1 - uefi_mib  # leave last MiB free for the backup GPT
    if end_data < 64:
        raise AppError("TOO_SMALL", "The drive is too small.")
    parted_fs = {FS_FAT32: "fat32", FS_NTFS: "ntfs", FS_EXFAT: "ntfs"}[job.filesystem]

    cmd = ["parted", "-s", "-a", "optimal", device]
    if job.scheme == SCHEME_GPT:
        cmd += ["mklabel", "gpt", "mkpart", "ISOFORGE", parted_fs, "1MiB", f"{end_data}MiB",
                "set", "1", "msftdata", "on"]
        if uefi_mib:
            cmd += ["mkpart", "UEFI_NTFS", "fat16", f"{end_data}MiB", f"{end_data + uefi_mib}MiB",
                    "set", "2", "esp", "on"]
    else:
        cmd += ["mklabel", "msdos", "mkpart", "primary", parted_fs, "1MiB", f"{end_data}MiB",
                "set", "1", "boot", "on"]
        if uefi_mib:
            cmd += ["mkpart", "primary", "fat16", f"{end_data}MiB", f"{end_data + uefi_mib}MiB",
                    "set", "2", "esp", "on"]
    run(cmd, reporter, code="PARTITION_FAILED")
    run(["partprobe", device], reporter, check=False)
    settle(reporter)
    part1 = partition_path(device, 1)
    wait_for_node(part1)
    # Desktop auto-mounters may grab new partitions; make sure nothing holds them.
    unmount_device(device, reporter)

    reporter.phase("formatting", f"Formatting {part1} as {job.filesystem.upper()}...")
    if job.filesystem == FS_FAT32:
        run(["mkfs.fat", "-F", "32", "-n", fat_label(job.label), part1], reporter, code="FORMAT_FAILED")
    elif job.filesystem == FS_NTFS:
        run(["mkntfs", "-Q", "-F", "-L", ntfs_label(job.label), part1], reporter, code="FORMAT_FAILED")
    else:
        run(["mkfs.exfat", "-L", (job.label or "ISOFORGE")[:15], part1], reporter, code="FORMAT_FAILED")

    if uefi_mib:
        part2 = partition_path(device, 2)
        wait_for_node(part2)
        reporter.log("Writing UEFI:NTFS boot partition")
        with open(job.uefi_ntfs_image, "rb") as src, open(part2, "r+b", buffering=0) as dst:
            _write_all(dst, src.read())
            os.fsync(dst.fileno())
    settle(reporter)
    unmount_device(device, reporter)
    return part1


class _Mount:
    """Enter a temp_mount() context, retrying the ntfs3 -> ntfs-3g fallback properly."""

    def __init__(self, part: str, filesystem: str, reporter: Reporter):
        self.part, self.fs, self.reporter = part, filesystem, reporter
        self._cm = None

    def __enter__(self) -> str:
        candidates = []
        if self.fs == FS_NTFS:
            candidates = [
                ("ntfs-3g", ("windows_names",)),
                ("ntfs-3g", ()),
                ("ntfs3", ("windows_names", "iocharset=utf8")),
                ("ntfs3", ()),
                (None, ()),
            ]
        elif self.fs == FS_FAT32:
            candidates = [("vfat", ("utf8",)), ("vfat", ())]
        else:
            candidates = [("exfat", ())]
        last: Optional[Exception] = None
        for fstype, opts in candidates:
            cm = temp_mount(
                self.part,
                options=opts,
                fstype=fstype,
                reporter=self.reporter,
                name="usb",
                strict_unmount=True,
            )
            try:
                mnt = cm.__enter__()
            except AppError as exc:
                last = exc
                continue
            self._cm = cm
            return mnt
        raise AppError("MOUNT_FAILED", f"Could not mount {self.part}: {last}")

    def __exit__(self, *exc):
        if self._cm is not None:
            return self._cm.__exit__(*exc)
        return False


# ---------------------------------------------------------------- bootloader


def install_grub_bios(job: Job, part: str, mnt: str, reporter: Reporter) -> bool:
    """Make Windows media bootable on legacy BIOS: GRUB in the MBR chainloads bootmgr."""
    if not os.path.isdir(GRUB_I386_DIR):
        reporter.log(
            "GRUB i386-pc modules not found (package 'grub-pc-bin'); skipping legacy BIOS support. "
            "The drive will still boot on UEFI.",
            level="warning",
        )
        return False
    grub = which("grub-install") or which("grub2-install")
    if not grub:
        reporter.log("grub-install not found; skipping legacy BIOS support.", level="warning")
        return False
    reporter.phase("bootloader", "Installing GRUB for legacy BIOS boot...")
    boot_dir = os.path.join(mnt, "boot")
    run(
        [os.path.basename(grub), "--target=i386-pc", "--force", "--no-floppy",
         f"--boot-directory={boot_dir}", "--install-modules=part_msdos fat ntfs exfat ntldr search search_fs_uuid normal configfile",
         job.device],
        reporter,
        code="BOOTLOADER_FAILED",
    )
    uuid = run(["blkid", "-s", "UUID", "-o", "value", part], reporter, check=False).stdout.strip()
    fsmod = {FS_FAT32: "fat", FS_NTFS: "ntfs", FS_EXFAT: "exfat"}[job.filesystem]
    search = f"search --no-floppy --fs-uuid --set=root {uuid}" if uuid else "set root=(hd0,msdos1)"
    cfg = (
        "# Generated by WinLinUSB-Burn - chainload the Windows boot manager on BIOS systems\n"
        "insmod part_msdos\n"
        f"insmod {fsmod}\n"
        "insmod ntldr\n"
        "set timeout=0\n"
        f"{search}\n"
        "ntldr /bootmgr\n"
        "boot\n"
    )
    os.makedirs(os.path.join(boot_dir, "grub"), exist_ok=True)
    with open(os.path.join(boot_dir, "grub", "grub.cfg"), "w", encoding="utf-8") as fh:
        fh.write(cfg)
    return True


# ---------------------------------------------------------------- main entry


def _iso_mount(iso: str, reporter: Reporter):
    """Mount the ISO read-only, preferring UDF (Windows media) and falling back to auto."""

    class _IsoMount:
        def __enter__(self_inner):
            last = None
            for fstype in ("udf", "iso9660", None):
                cm = temp_mount(iso, options=("loop", "ro"), fstype=fstype, reporter=reporter, name="iso")
                try:
                    mnt = cm.__enter__()
                except AppError as exc:
                    last = exc
                    continue
                entries = {e.lower() for e in os.listdir(mnt)}
                if fstype == "udf" or entries - {"readme.txt"}:
                    self_inner.cm = cm
                    return mnt
                cm.__exit__(None, None, None)
            raise AppError("ISO_MOUNT_FAILED", f"Could not mount the ISO image: {last}")

        def __exit__(self_inner, *exc):
            return self_inner.cm.__exit__(*exc)

    return _IsoMount()


def write_extracted(job: Job, dev_size: int, reporter: Reporter, arches: Optional[list[str]] = None) -> None:
    windows = job.mode == MODE_WINDOWS
    reporter.phase("inspecting", "Mounting and inspecting the ISO image...")
    with _iso_mount(job.iso, reporter) as iso_mnt:
        lower = {e.lower(): e for e in os.listdir(iso_mnt)}
        if windows and "sources" not in lower:
            raise AppError("NOT_WINDOWS", "This image does not look like a Windows installer (no 'sources' folder).")
        plan = plan_copy(iso_mnt, job.filesystem)
        for link in plan.skipped_links[:20]:
            reporter.log(f"Skipping symlink/special file: {link}", level="warning")
        if plan.split_wim and not which("wimlib-imagex"):
            raise AppError(
                "MISSING_TOOL",
                "install.wim is larger than 4 GiB and must be split, but wimlib-imagex is not installed. "
                "Install 'wimtools' (Debian/Ubuntu) or 'wimlib' (Fedora/Arch), or choose NTFS.",
            )
        uefi_img_size = 0
        if job.filesystem == FS_NTFS and job.uefi_ntfs_image:
            if not os.path.isfile(job.uefi_ntfs_image):
                raise AppError("MISSING_FILE", f"UEFI:NTFS image not found: {job.uefi_ntfs_image}")
            uefi_img_size = os.path.getsize(job.uefi_ntfs_image)
        elif job.filesystem == FS_NTFS:
            reporter.log("No UEFI:NTFS image: UEFI boot will only work on firmware that can read NTFS.", level="warning")
        needed = int(plan.total * 1.03) + 64 * MiB
        if needed > dev_size:
            raise AppError("TOO_SMALL", f"The drive is too small: {human_size(needed)} needed, {human_size(dev_size)} available.")
        reporter.log(
            f"Plan: {len(plan.files)} files, {human_size(plan.total_copy)} to copy"
            + (f", split {plan.split_wim} ({human_size(plan.split_size)})" if plan.split_wim else "")
        )

        # ---- destructive part starts here
        unmount_device(job.device, reporter)
        part = partition_and_format(job, dev_size, reporter, uefi_img_size)

        with _Mount(part, job.filesystem, reporter) as usb_mnt:
            reporter.phase("copying", "Copying files to the USB drive...")
            done = copy_tree(iso_mnt, usb_mnt, plan, reporter)
            if plan.split_wim:
                dst = os.path.join(usb_mnt, os.path.splitext(plan.split_wim)[0] + ".swm")
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                split_wim(os.path.join(iso_mnt, plan.split_wim), dst, reporter, done, plan.total)

            if windows and job.windows.any_enabled():
                reporter.phase("customizing", "Writing Windows customisation answer file...")
                xml = generate_autounattend(job.windows, arches or ["amd64"])
                if needs_windows_pe_pass(job.windows):
                    existing = [n for n in os.listdir(usb_mnt) if n.lower() == "autounattend.xml"]
                    for n in existing:
                        reporter.log(f"Replacing existing {n} from the ISO", level="warning")
                        os.remove(os.path.join(usb_mnt, n))
                    target_xml = os.path.join(usb_mnt, "autounattend.xml")
                    reporter.log("Writing autounattend.xml to USB root")
                else:
                    sources_dir = lower.get("sources", "sources")
                    panther_dir = os.path.join(usb_mnt, sources_dir, "$OEM$", "$$", "Panther")
                    os.makedirs(panther_dir, exist_ok=True)
                    target_xml = os.path.join(panther_dir, "unattend.xml")
                    reporter.log(f"Writing unattend.xml to {sources_dir}/$OEM$/$$/Panther/unattend.xml")
                with open(target_xml, "w", encoding="utf-8", newline="\r\n") as fh:
                    fh.write(xml)

            if windows and job.scheme == SCHEME_MBR and job.legacy_bios:
                if "bootmgr" in lower:
                    install_grub_bios(job, part, usb_mnt, reporter)
                else:
                    reporter.log("No 'bootmgr' on the ISO; legacy BIOS boot not configured.", level="warning")

            reporter.check_cancel()
            sync_with_progress(reporter)
        time.sleep(0.2)
