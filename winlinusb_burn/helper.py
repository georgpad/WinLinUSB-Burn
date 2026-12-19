"""winlinusb-burn-helper: the only part of WinLinUSB-Burn that runs as root.

Invoked through ``pkexec``. Reads one JSON job line from stdin, streams NDJSON
progress on stdout, and aborts when it reads ``cancel`` (or stdin closes).

Exit codes: 0 success, 1 error, 2 cancelled, 3 internal error, 4 bad usage.
"""

from __future__ import annotations

import os
import signal
import sys
import threading
import traceback


def _ensure_path() -> None:
    # Allow running as a plain script or zipapp: make the package importable.
    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.dirname(here)
    if root not in sys.path:
        sys.path.insert(0, root)


def main(argv: list[str] | None = None) -> int:
    _ensure_path()
    from winlinusb_burn import __version__
    from winlinusb_burn.core.jobs import run_job
    from winlinusb_burn.core.protocol import Cancelled, AppError, Job, Reporter

    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("--version", "-V"):
        print(f"winlinusb-burn-helper {__version__}")
        return 0

    # stdout carries the protocol; keep it line buffered.
    try:
        sys.stdout.reconfigure(line_buffering=True)  # type: ignore[attr-defined]
    except AttributeError:
        pass
    reporter = Reporter(stream=sys.stdout)

    if os.geteuid() != 0:
        reporter.error("NOT_ROOT", "winlinusb-burn-helper must run as root (use pkexec).")
        return 4

    job_file = None
    if len(argv) == 2 and argv[0] == "--job":
        job_file = argv[1]

    try:
        if job_file:
            with open(job_file, "r", encoding="utf-8") as fh:
                line = fh.read()
        else:
            line = sys.stdin.readline()
        if not line.strip():
            reporter.error("BAD_JOB", "No job specification received on stdin.")
            return 4
        job = Job.from_json(line)
    except (ValueError, TypeError) as exc:
        reporter.error("BAD_JOB", f"Invalid job specification: {exc}")
        return 4

    def stdin_watcher() -> None:
        # 'cancel' or EOF (frontend died) aborts the job.
        try:
            for raw in sys.stdin:
                if raw.strip().lower() == "cancel":
                    break
        except Exception:
            pass
        reporter.cancel()

    if not job_file:
        threading.Thread(target=stdin_watcher, daemon=True).start()

    def on_signal(signum, _frame):
        reporter.cancel()

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, on_signal)
    os.umask(0o022)

    reporter.log(f"winlinusb-burn-helper {__version__} started (pid {os.getpid()})")
    try:
        run_job(job, reporter)
        return 0
    except Cancelled as exc:
        reporter.error(exc.code, exc.message)
        return 2
    except AppError as exc:
        reporter.error(exc.code, exc.message)
        return 1
    except Exception as exc:  # pragma: no cover - unexpected failures
        for line in traceback.format_exc().splitlines():
            reporter.log(line, level="debug")
        reporter.error("INTERNAL", f"Unexpected error: {exc}")
        return 3


def _zip_main() -> None:
    sys.exit(main())


if __name__ == "__main__":
    sys.exit(main())
