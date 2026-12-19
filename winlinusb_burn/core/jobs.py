"""Execute a validated Job (runs as root inside winlinusb-burn-helper)."""

from __future__ import annotations

import os
import stat

from .device import validate_target
from .flash_raw import write_raw
from .flash_win import write_extracted
from .iso import inspect_iso
from .protocol import MODE_RAW, AppError, Job, Reporter
from .utils import human_size, unmount_device


def run_job(job: Job, reporter: Reporter, skip_device_checks: bool = False) -> None:
    # ---- validate the image
    try:
        st = os.stat(job.iso)
    except OSError as exc:
        raise AppError("INVALID_ISO", f"Cannot access image {job.iso}: {exc.strerror}") from exc
    if not stat.S_ISREG(st.st_mode):
        raise AppError("INVALID_ISO", f"{job.iso} is not a regular file.")

    # ---- re-verify the target device (never trust the frontend)
    if skip_device_checks:
        dev_size = os.path.getsize(job.device)
    else:
        dev = validate_target(job.device, job.device_size, job.device_serial, job.allow_fixed)
        dev_size = dev.size
        reporter.log(f"Target: {dev.description}")
    if st.st_size > dev_size:
        raise AppError(
            "TOO_SMALL", f"The image ({human_size(st.st_size)}) does not fit on the drive ({human_size(dev_size)})."
        )
    reporter.log(f"Image: {job.iso} ({human_size(st.st_size)}), mode: {job.mode}")

    if job.mode == MODE_RAW:
        reporter.phase("unmounting", "Unmounting drive partitions...")
        if not skip_device_checks:
            unmount_device(job.device, reporter)
        write_raw(job.iso, job.device, reporter, verify=job.verify)
        reporter.done("USB drive is ready to boot.")
        return

    arches = None
    try:
        arches = inspect_iso(job.iso).windows_arch
    except Exception:  # inspection is best-effort here
        arches = ["amd64"]
    write_extracted(job, dev_size, reporter, arches=arches)
    reporter.done("USB drive is ready to boot.")
