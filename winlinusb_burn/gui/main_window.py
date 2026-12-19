"""Main WinLinUSB-Burn window (Rufus-style single page)."""

from __future__ import annotations

import os
import time
from typing import Optional

from PyQt6.QtCore import QProcess, QSize, Qt, QTimer, QUrl
from PyQt6.QtGui import QAction, QDesktopServices, QIcon, QKeySequence
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import APP_NAME, __version__
from ..core.deps import install_hint, missing_tools
from ..core.device import Device, block_fingerprint, list_devices
from ..core.iso import IsoInfo
from ..core.protocol import (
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
from ..core.unattend import validate_username
from ..core.utils import human_size
from ..launcher import helper_command
from .workers import UEFI_NTFS_URL, DownloadWorker, HashWorker, InspectWorker, cache_dir, uefi_ntfs_cached

PHASE_TITLES = {
    "inspecting": "Inspecting image",
    "unmounting": "Unmounting",
    "preparing": "Preparing drive",
    "partitioning": "Partitioning",
    "formatting": "Formatting",
    "writing": "Writing image",
    "copying": "Copying files",
    "splitting_wim": "Splitting install.wim",
    "customizing": "Customising Windows setup",
    "bootloader": "Installing bootloader",
    "syncing": "Flushing cache to USB",
    "verifying": "Verifying",
}

MODE_LABELS = {
    MODE_WINDOWS: "Windows installer (partition + copy files)",
    MODE_RAW: "DD image (raw block write)",
    MODE_EXTRACT: "ISO extract to FAT32 (UEFI)",
}


def app_icon() -> QIcon:
    candidates = [
        os.path.join(os.path.dirname(__file__), "..", "data", "winlinusb-burn.svg"),
        "/usr/share/icons/hicolor/scalable/apps/winlinusb-burn.svg",
    ]
    for c in candidates:
        if os.path.isfile(c):
            return QIcon(os.path.abspath(c))
    return QIcon.fromTheme("media-removable")


def fmt_eta(seconds: float) -> str:
    seconds = int(max(0, seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


class MainWindow(QMainWindow):
    def __init__(self, initial_iso: Optional[str] = None):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} {__version__}")
        self.setWindowIcon(app_icon())
        self.setAcceptDrops(True)
        self.setMinimumWidth(620)

        self.devices: list[Device] = []
        self.iso_info: Optional[IsoInfo] = None
        self.iso_path: str = ""
        self.proc: Optional[QProcess] = None
        self._proc_buf = b""
        self._job_ok = False
        self._job_error: Optional[tuple[str, str]] = None
        self._cancel_requested = False
        self._started_at = 0.0
        self._fingerprint = ""
        self._workers: list = []
        self._uefi_ntfs_path = uefi_ntfs_cached()

        self._build_ui()
        self._build_actions()
        self.refresh_devices()

        self.hotplug_timer = QTimer(self)
        self.hotplug_timer.timeout.connect(self._poll_hotplug)
        self.hotplug_timer.start(1500)

        if initial_iso:
            QTimer.singleShot(0, lambda: self.load_iso(initial_iso))
        self._update_state()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(8)

        # header
        header = QHBoxLayout()
        logo = QLabel()
        logo.setPixmap(app_icon().pixmap(QSize(44, 44)))
        titles = QVBoxLayout()
        t = QLabel(APP_NAME)
        t.setObjectName("title")
        st = QLabel("Write Linux & Windows ISO images to bootable USB drives")
        st.setObjectName("subtitle")
        titles.addWidget(t)
        titles.addWidget(st)
        header.addWidget(logo)
        header.addLayout(titles, 1)
        root.addLayout(header)

        # ---- drive properties
        drive_box = QGroupBox("Drive Properties")
        form = QFormLayout(drive_box)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        dev_row = QHBoxLayout()
        self.device_combo = QComboBox()
        self.device_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.device_combo.currentIndexChanged.connect(self._update_state)
        self.refresh_btn = QToolButton()
        self.refresh_btn.setIcon(QIcon.fromTheme("view-refresh"))
        self.refresh_btn.setText("⟳")
        self.refresh_btn.setToolTip("Refresh drive list")
        self.refresh_btn.clicked.connect(self.refresh_devices)
        dev_row.addWidget(self.device_combo, 1)
        dev_row.addWidget(self.refresh_btn)
        form.addRow("Device", dev_row)

        self.show_fixed = QCheckBox("List fixed (non-USB) disks too – advanced")
        self.show_fixed.setToolTip("The disk running this system is never listed.")
        self.show_fixed.toggled.connect(self._on_show_fixed)
        form.addRow("", self.show_fixed)

        iso_row = QHBoxLayout()
        self.iso_edit = QLineEdit()
        self.iso_edit.setReadOnly(True)
        self.iso_edit.setPlaceholderText("Select or drop an ISO image…")
        self.select_btn = QPushButton("SELECT")
        self.select_btn.clicked.connect(self.choose_iso)
        iso_row.addWidget(self.iso_edit, 1)
        iso_row.addWidget(self.select_btn)
        form.addRow("Boot selection", iso_row)

        self.iso_info_label = QLabel("No image selected.")
        self.iso_info_label.setObjectName("isoInfo")
        self.iso_info_label.setWordWrap(True)
        form.addRow("", self.iso_info_label)

        self.mode_combo = QComboBox()
        for mode in (MODE_WINDOWS, MODE_RAW, MODE_EXTRACT):
            self.mode_combo.addItem(MODE_LABELS[mode], mode)
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        form.addRow("Write mode", self.mode_combo)

        scheme_row = QHBoxLayout()
        self.scheme_combo = QComboBox()
        self.scheme_combo.addItem("MBR", SCHEME_MBR)
        self.scheme_combo.addItem("GPT", SCHEME_GPT)
        self.scheme_combo.currentIndexChanged.connect(self._update_state)
        self.target_label = QLabel()
        self.target_label.setObjectName("muted")
        scheme_row.addWidget(self.scheme_combo)
        scheme_row.addWidget(QLabel("Target system:"))
        scheme_row.addWidget(self.target_label, 1)
        form.addRow("Partition scheme", scheme_row)
        root.addWidget(drive_box)

        # ---- format options
        fmt_box = QGroupBox("Format Options")
        fform = QFormLayout(fmt_box)
        fform.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.label_edit = QLineEdit()
        self.label_edit.setPlaceholderText("Volume label")
        fform.addRow("Volume label", self.label_edit)

        fs_row = QHBoxLayout()
        self.fs_combo = QComboBox()
        self.fs_combo.addItem("FAT32 (recommended – boots everywhere)", FS_FAT32)
        self.fs_combo.addItem("NTFS (no file splitting)", FS_NTFS)
        self.fs_combo.currentIndexChanged.connect(self._update_state)
        fs_row.addWidget(self.fs_combo, 1)
        fform.addRow("File system", fs_row)

        uefi_row = QHBoxLayout()
        self.uefi_label = QLabel()
        self.uefi_label.setObjectName("muted")
        self.uefi_label.setWordWrap(True)
        self.uefi_dl_btn = QPushButton("Download")
        self.uefi_dl_btn.setToolTip(f"Download the UEFI:NTFS boot image by Pete Batard (Rufus)\n{UEFI_NTFS_URL}")
        self.uefi_dl_btn.clicked.connect(self._download_uefi_ntfs)
        self.uefi_browse_btn = QPushButton("Browse…")
        self.uefi_browse_btn.clicked.connect(self._browse_uefi_ntfs)
        uefi_row.addWidget(self.uefi_label, 1)
        uefi_row.addWidget(self.uefi_dl_btn)
        uefi_row.addWidget(self.uefi_browse_btn)
        self.uefi_row_widget = QWidget()
        self.uefi_row_widget.setLayout(uefi_row)
        uefi_row.setContentsMargins(0, 0, 0, 0)
        fform.addRow("UEFI:NTFS", self.uefi_row_widget)

        self.bios_check = QCheckBox("Add legacy BIOS boot support (GRUB → bootmgr)")
        self.bios_check.setChecked(True)
        self.verify_check = QCheckBox("Verify the drive after writing")
        opts = QVBoxLayout()
        opts.addWidget(self.bios_check)
        opts.addWidget(self.verify_check)
        fform.addRow("Options", opts)
        root.addWidget(fmt_box)

        # ---- windows customisation
        self.win_box = QGroupBox("Windows Customisation (autounattend.xml)")
        wl = QVBoxLayout(self.win_box)
        self.w_hw = QCheckBox("Remove requirement for TPM 2.0, Secure Boot, 4 GB+ RAM and supported CPU")
        self.w_online = QCheckBox("Remove requirement for an online Microsoft account")
        acc_row = QHBoxLayout()
        self.w_local = QCheckBox("Create a local account named")
        self.w_local_name = QLineEdit()
        self.w_local_name.setPlaceholderText("username")
        self.w_local_name.setMaxLength(20)
        self.w_local_name.setText(os.environ.get("USER", "")[:20])
        self.w_local.toggled.connect(self._update_state)
        self.w_local_name.textChanged.connect(self._update_state)
        acc_row.addWidget(self.w_local)
        acc_row.addWidget(self.w_local_name, 1)
        self.w_privacy = QCheckBox("Skip privacy / data collection questions")
        self.w_bitlocker = QCheckBox("Disable BitLocker automatic device encryption")
        for w in (self.w_hw, self.w_online):
            wl.addWidget(w)
        wl.addLayout(acc_row)
        wl.addWidget(self.w_privacy)
        wl.addWidget(self.w_bitlocker)
        root.addWidget(self.win_box)

        # ---- status
        status_box = QGroupBox("Status")
        sl = QVBoxLayout(status_box)
        self.warning_label = QLabel()
        self.warning_label.setObjectName("warning")
        self.warning_label.setWordWrap(True)
        self.warning_label.hide()
        sl.addWidget(self.warning_label)
        self.phase_label = QLabel("Ready")
        self.phase_label.setObjectName("phase")
        sl.addWidget(self.phase_label)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self.progress.setFormat("READY")
        sl.addWidget(self.progress)
        self.stats_label = QLabel("")
        self.stats_label.setObjectName("muted")
        sl.addWidget(self.stats_label)
        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("log")
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(5000)
        self.log_view.setMinimumHeight(140)
        self.log_view.hide()
        sl.addWidget(self.log_view)
        root.addWidget(status_box)

        # ---- buttons
        btns = QHBoxLayout()
        self.about_btn = QPushButton("About")
        self.about_btn.clicked.connect(self.show_about)
        self.log_btn = QPushButton("Log")
        self.log_btn.setCheckable(True)
        self.log_btn.toggled.connect(self._toggle_log)
        self.hash_btn = QPushButton("SHA-256")
        self.hash_btn.setToolTip("Compute the SHA-256 checksum of the selected image")
        self.hash_btn.clicked.connect(self.compute_hash)
        self.start_btn = QPushButton("START")
        self.start_btn.setObjectName("start")
        self.start_btn.clicked.connect(self.start)
        self.close_btn = QPushButton("CLOSE")
        self.close_btn.clicked.connect(self._close_or_cancel)
        btns.addWidget(self.about_btn)
        btns.addWidget(self.log_btn)
        btns.addWidget(self.hash_btn)
        btns.addStretch(1)
        btns.addWidget(self.start_btn)
        btns.addWidget(self.close_btn)
        root.addLayout(btns)

        self.setCentralWidget(central)

    def _build_actions(self) -> None:
        open_act = QAction("Open ISO", self)
        open_act.setShortcut(QKeySequence.StandardKey.Open)
        open_act.triggered.connect(self.choose_iso)
        self.addAction(open_act)
        refresh = QAction("Refresh", self)
        refresh.setShortcut(QKeySequence("F5"))
        refresh.triggered.connect(self.refresh_devices)
        self.addAction(refresh)
        log_act = QAction("Log", self)
        log_act.setShortcut(QKeySequence("Ctrl+L"))
        log_act.triggered.connect(lambda: self.log_btn.toggle())
        self.addAction(log_act)

    # ------------------------------------------------------------------ devices
    def _on_show_fixed(self, checked: bool) -> None:
        if checked:
            res = QMessageBox.warning(
                self,
                "List fixed disks",
                "This will also list internal hard drives and SSDs (but never the disk running this system).\n\n"
                "Writing to the wrong disk destroys all of its data. Continue?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if res != QMessageBox.StandardButton.Yes:
                self.show_fixed.blockSignals(True)
                self.show_fixed.setChecked(False)
                self.show_fixed.blockSignals(False)
                return
        self.refresh_devices()

    def _poll_hotplug(self) -> None:
        if self.proc is not None:
            return
        fp = block_fingerprint()
        if fp != self._fingerprint:
            self.refresh_devices()

    def refresh_devices(self) -> None:
        self._fingerprint = block_fingerprint()
        current = self.selected_device()
        current_path = current.path if current else None
        try:
            self.devices = list_devices(include_fixed=self.show_fixed.isChecked())
        except Exception as exc:  # noqa: BLE001
            self.devices = []
            self.log(f"Could not list drives: {exc}")
        self.device_combo.blockSignals(True)
        self.device_combo.clear()
        for d in self.devices:
            self.device_combo.addItem(QIcon.fromTheme("drive-removable-media-usb"), d.description, d.path)
        if not self.devices:
            self.device_combo.addItem("No USB drives found – plug one in", None)
        if current_path:
            idx = self.device_combo.findData(current_path)
            if idx >= 0:
                self.device_combo.setCurrentIndex(idx)
        self.device_combo.blockSignals(False)
        self._update_state()

    def selected_device(self) -> Optional[Device]:
        path = self.device_combo.currentData() if hasattr(self, "device_combo") else None
        for d in self.devices:
            if d.path == path:
                return d
        return None

    # ------------------------------------------------------------------ ISO
    def choose_iso(self) -> None:
        start = os.path.dirname(self.iso_path) if self.iso_path else os.path.expanduser("~/Downloads")
        if not os.path.isdir(start):
            start = os.path.expanduser("~")
        path, _ = QFileDialog.getOpenFileName(
            self, "Select a disk image", start, "Disk images (*.iso *.img *.ISO *.IMG);;All files (*)"
        )
        if path:
            self.load_iso(path)

    def load_iso(self, path: str) -> None:
        if not os.path.isfile(path):
            QMessageBox.warning(self, APP_NAME, f"File not found:\n{path}")
            return
        self.iso_path = os.path.abspath(path)
        self.iso_info = None
        self.iso_edit.setText(self.iso_path)
        self.iso_info_label.setText("Inspecting image…")
        self._update_state()
        w = InspectWorker(self.iso_path, self)
        w.finished_ok.connect(self._on_iso_inspected)
        w.failed.connect(self._on_iso_failed)
        self._track(w)
        w.start()

    def _on_iso_inspected(self, info: IsoInfo) -> None:
        if info.path != self.iso_path:
            return
        self.iso_info = info
        details = [f"<b>{info.summary}</b>", f"{human_size(info.size)}"]
        if info.label:
            details.append(f"label “{info.label}”")
        text = " · ".join(details)
        if info.notes:
            text += "<br>" + "<br>".join(info.notes)
        self.iso_info_label.setText(text)
        idx = self.mode_combo.findData(info.recommended_mode)
        self.mode_combo.setCurrentIndex(idx)
        self.label_edit.setText(info.label or "ISOFORGE")
        if info.is_windows:
            self.fs_combo.setCurrentIndex(self.fs_combo.findData(FS_FAT32))
            # Windows 11 needs UEFI; most modern PCs are UEFI -> GPT, but MBR works on both.
            self.scheme_combo.setCurrentIndex(self.scheme_combo.findData(SCHEME_MBR))
        self.log(f"Image: {info.path}")
        self.log(f"  {info.summary}; hybrid={info.is_hybrid} udf={info.udf} listing={info.listing_source}")
        self._update_state()

    def _on_iso_failed(self, err: str) -> None:
        self.iso_info = None
        self.iso_info_label.setText(f"<span style='color:#ff5c5c'>Could not read image: {err}</span>")
        self._update_state()

    # ------------------------------------------------------------------ UEFI:NTFS
    def _download_uefi_ntfs(self) -> None:
        dest = os.path.join(cache_dir(), "uefi-ntfs.img")
        self.uefi_dl_btn.setEnabled(False)
        self.uefi_label.setText("Downloading…")
        w = DownloadWorker(UEFI_NTFS_URL, dest, self)
        w.finished_ok.connect(self._on_uefi_downloaded)
        w.failed.connect(lambda e: (self.uefi_label.setText(f"Download failed: {e}"), self._update_state()))
        self._track(w)
        w.start()

    def _on_uefi_downloaded(self, path: str) -> None:
        self._uefi_ntfs_path = path
        self.log(f"UEFI:NTFS image saved to {path}")
        self._update_state()

    def _browse_uefi_ntfs(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Select uefi-ntfs.img", os.path.expanduser("~"),
                                              "Disk images (*.img);;All files (*)")
        if path:
            self._uefi_ntfs_path = path
            self._update_state()

    # ------------------------------------------------------------------ state
    def _on_mode_changed(self) -> None:
        mode = self.mode_combo.currentData()
        if mode == MODE_EXTRACT:
            self.fs_combo.setCurrentIndex(self.fs_combo.findData(FS_FAT32))
        self._update_state()

    def current_mode(self) -> str:
        return self.mode_combo.currentData() or MODE_RAW

    def _update_state(self) -> None:
        busy = self.proc is not None
        mode = self.current_mode()
        is_raw = mode == MODE_RAW
        is_win = mode == MODE_WINDOWS
        fs = self.fs_combo.currentData()
        scheme = self.scheme_combo.currentData()

        for w in (self.device_combo, self.refresh_btn, self.select_btn, self.show_fixed, self.mode_combo,
                  self.hash_btn):
            w.setEnabled(not busy)
        self.mode_combo.setEnabled(not busy and self.iso_info is not None)
        self.scheme_combo.setEnabled(not busy and not is_raw)
        self.label_edit.setEnabled(not busy and not is_raw)
        self.fs_combo.setEnabled(not busy and is_win)
        self.verify_check.setEnabled(not busy and is_raw)
        self.bios_check.setEnabled(not busy and is_win and scheme == SCHEME_MBR)
        self.win_box.setEnabled(not busy and is_win)
        self.w_local_name.setEnabled(self.w_local.isChecked())
        self.hash_btn.setEnabled(not busy and bool(self.iso_path))

        show_uefi = is_win and fs == FS_NTFS
        self.uefi_row_widget.setVisible(show_uefi)
        if show_uefi:
            if self._uefi_ntfs_path:
                self.uefi_label.setText(f"Using {os.path.basename(self._uefi_ntfs_path)} for UEFI boot of NTFS.")
            elif self.uefi_label.text() != "Downloading…":
                self.uefi_label.setText("Not available – UEFI boot will need NTFS-capable firmware.")
            self.uefi_dl_btn.setEnabled(not busy)
            self.uefi_browse_btn.setEnabled(not busy)

        if is_raw:
            self.target_label.setText("as provided by the image (BIOS and/or UEFI)")
        elif scheme == SCHEME_GPT:
            self.target_label.setText("UEFI (non-CSM)")
        else:
            self.target_label.setText("BIOS or UEFI" if (is_win and self.bios_check.isChecked()) else "UEFI (or CSM)")

        warnings = []
        if self.iso_info and not busy:
            if is_raw and self.iso_info.is_windows:
                warnings.append("Windows images are not hybrid: DD mode will most likely NOT boot.")
            if is_win and not self.iso_info.is_windows:
                warnings.append("This image does not look like a Windows installer.")
            if mode == MODE_EXTRACT and self.iso_info.kind == "hybrid":
                warnings.append("Extract mode may break Linux images that locate their files by volume label; DD mode is recommended.")
            if mode == MODE_EXTRACT and self.iso_info.has_oversize_files:
                warnings.append("The image contains files larger than 4 GiB which FAT32 cannot store.")
            cats = ("all",) if is_raw else ("all", "windows")
            if is_win and fs == FS_FAT32 and (self.iso_info.needs_wim_split or not self.iso_info.files):
                cats += ("split",)
            if is_win and fs == FS_NTFS:
                cats += ("ntfs",)
            miss = missing_tools(cats)
            if miss:
                warnings.append("Missing tools: " + ", ".join(t.command for t in miss) +
                                ".\n" + install_hint(miss))
            dev = self.selected_device()
            if dev and self.iso_info.size > dev.size:
                warnings.append(f"The image ({human_size(self.iso_info.size)}) is larger than the drive.")
        if self.w_local.isChecked() and is_win:
            err = validate_username(self.w_local_name.text())
            if err:
                warnings.append(err)
        self.warning_label.setText("⚠ " + "\n⚠ ".join(warnings) if warnings else "")
        self.warning_label.setVisible(bool(warnings))

        blocking = any(w.startswith(("Missing tools", "The image (", "Account name", "That account")) for w in warnings)
        self.start_btn.setEnabled(
            not busy and self.iso_info is not None and self.selected_device() is not None and not blocking
        )
        self.close_btn.setText("CANCEL" if busy else "CLOSE")
        self.close_btn.setObjectName("danger" if busy else "")
        self.close_btn.style().unpolish(self.close_btn)
        self.close_btn.style().polish(self.close_btn)

    # ------------------------------------------------------------------ log
    def log(self, text: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        self.log_view.appendPlainText(f"[{stamp}] {text}")

    def _toggle_log(self, on: bool) -> None:
        self.log_view.setVisible(on)
        self.adjustSize()

    # ------------------------------------------------------------------ hash
    def compute_hash(self) -> None:
        if not self.iso_path:
            return
        self.hash_btn.setEnabled(False)
        self.phase_label.setText("Computing SHA-256…")
        w = HashWorker(self.iso_path, self)
        w.progress.connect(lambda d, t: (self.progress.setValue(d), self.progress.setFormat("%p%")))
        w.finished_ok.connect(self._on_hash)
        w.failed.connect(lambda e: QMessageBox.warning(self, APP_NAME, f"Checksum failed: {e}"))
        w.finished.connect(lambda: (self._reset_progress(), self._update_state()))
        self._track(w)
        w.start()

    def _on_hash(self, digest: str) -> None:
        self.log(f"SHA-256 {os.path.basename(self.iso_path)}: {digest}")
        box = QMessageBox(self)
        box.setWindowTitle("Checksum")
        box.setText(f"<b>{os.path.basename(self.iso_path)}</b><br><br>SHA-256:<br><tt>{digest}</tt>")
        box.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        copy = box.addButton("Copy", QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Close)
        box.exec()
        if box.clickedButton() is copy:
            QApplication.clipboard().setText(digest)

    def _reset_progress(self) -> None:
        self.progress.setValue(0)
        self.progress.setFormat("READY")
        self.phase_label.setText("Ready")
        self.stats_label.setText("")

    # ------------------------------------------------------------------ job
    def build_job(self) -> Job:
        dev = self.selected_device()
        assert dev is not None and self.iso_info is not None
        mode = self.current_mode()
        fs = self.fs_combo.currentData() if mode == MODE_WINDOWS else FS_FAT32
        return Job(
            iso=self.iso_path,
            device=dev.path,
            mode=mode,
            device_size=dev.size,
            device_serial=dev.serial,
            scheme=self.scheme_combo.currentData(),
            filesystem=fs,
            label=self.label_edit.text().strip() or self.iso_info.label,
            verify=self.verify_check.isChecked() and mode == MODE_RAW,
            allow_fixed=self.show_fixed.isChecked(),
            legacy_bios=self.bios_check.isChecked(),
            uefi_ntfs_image=self._uefi_ntfs_path if (mode == MODE_WINDOWS and fs == FS_NTFS) else "",
            windows=WindowsOptions(
                bypass_hw_checks=self.w_hw.isChecked(),
                bypass_online_account=self.w_online.isChecked(),
                local_account=self.w_local_name.text().strip() if self.w_local.isChecked() else "",
                skip_privacy_questions=self.w_privacy.isChecked(),
                disable_bitlocker=self.w_bitlocker.isChecked(),
            ) if mode == MODE_WINDOWS else WindowsOptions(),
        )

    def start(self) -> None:
        dev = self.selected_device()
        if dev is None or self.iso_info is None:
            return
        job = self.build_job()
        res = QMessageBox.warning(
            self,
            f"{APP_NAME} – confirm",
            f"<b>ALL DATA ON THIS DEVICE WILL BE DESTROYED:</b><br><br>{dev.description}"
            + (f"<br>Mounted at: {', '.join(dev.mountpoints)}" if dev.mountpoints else "")
            + "<br><br>Do you want to continue?",
            QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if res != QMessageBox.StandardButton.Ok:
            return
        try:
            cmd = helper_command()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, APP_NAME, str(exc))
            return

        self.log(f"Starting: mode={job.mode} device={job.device} scheme={job.scheme} fs={job.filesystem}")
        self.log("$ " + " ".join(cmd))
        self._job_ok = False
        self._job_error = None
        self._cancel_requested = False
        self._proc_buf = b""
        self._started_at = time.monotonic()
        self.progress.setValue(0)
        self.progress.setFormat("Waiting for authorisation…")
        self.phase_label.setText("Requesting administrator privileges…")

        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.SeparateChannels)
        proc.readyReadStandardOutput.connect(self._on_stdout)
        proc.readyReadStandardError.connect(self._on_stderr)
        proc.finished.connect(self._on_finished)
        proc.errorOccurred.connect(self._on_proc_error)
        self.proc = proc
        self._update_state()
        proc.start(cmd[0], cmd[1:])
        proc.write((job.to_json() + "\n").encode())

    def _on_stdout(self) -> None:
        assert self.proc is not None
        self._proc_buf += bytes(self.proc.readAllStandardOutput())
        *lines, self._proc_buf = self._proc_buf.split(b"\n")
        for raw in lines:
            line = raw.decode("utf-8", "replace")
            msg = parse_message(line)
            if msg is None:
                if line.strip():
                    self.log(line)
                continue
            self._handle_message(msg)

    def _on_stderr(self) -> None:
        if self.proc is None:
            return
        for line in bytes(self.proc.readAllStandardError()).decode("utf-8", "replace").splitlines():
            if line.strip():
                self.log(f"stderr: {line}")

    def _handle_message(self, msg: dict) -> None:
        t = msg.get("type")
        if t == "phase":
            name = msg.get("name", "")
            self.phase_label.setText(msg.get("message") or PHASE_TITLES.get(name, name))
            self.progress.setValue(0)
            self.progress.setFormat(PHASE_TITLES.get(name, name).upper())
            self.stats_label.setText("")
            self.log(f"==> {msg.get('message')}")
        elif t == "progress":
            total = msg.get("bytes_total") or 0
            done = msg.get("bytes_done") or 0
            speed = msg.get("speed_bps") or 0
            phase = msg.get("phase", "")
            frac = done / total if total else 0
            self.progress.setValue(int(frac * 1000))
            self.progress.setFormat(f"{PHASE_TITLES.get(phase, phase)} – {frac * 100:.1f}%")
            if phase == "syncing":
                rem = msg.get("remaining_bytes", total - done)
                self.stats_label.setText(f"{human_size(rem)} still in the write cache")
            else:
                parts = [f"{human_size(done)} / {human_size(total)}"]
                if speed:
                    parts.append(f"{human_size(speed)}/s")
                    parts.append(f"ETA {fmt_eta((total - done) / speed)}")
                parts.append(f"elapsed {fmt_eta(time.monotonic() - self._started_at)}")
                self.stats_label.setText("  ·  ".join(parts))
        elif t == "log":
            level = msg.get("level", "info")
            prefix = {"warning": "WARNING: ", "error": "ERROR: "}.get(level, "")
            self.log(prefix + str(msg.get("message", "")))
            if level == "warning":
                self.stats_label.setText(str(msg.get("message", "")))
        elif t == "done":
            self._job_ok = True
            self.log(f"✔ {msg.get('message')}")
        elif t == "error":
            self._job_error = (msg.get("code", "ERROR"), msg.get("message", ""))
            self.log(f"✘ [{msg.get('code')}] {msg.get('message')}")

    def _on_proc_error(self, err) -> None:
        if err == QProcess.ProcessError.FailedToStart:
            self.log("Failed to start the helper process.")
            self._finish_ui()
            QMessageBox.critical(self, APP_NAME, "Could not start the privileged helper (pkexec).")

    def _on_finished(self, code: int, _status) -> None:
        self._on_stdout()
        elapsed = fmt_eta(time.monotonic() - self._started_at)
        self.log(f"Helper exited with code {code} after {elapsed}")
        self._finish_ui()
        if self._job_ok:
            self.progress.setValue(1000)
            self.progress.setFormat("READY – SAFE TO REMOVE")
            self.phase_label.setText("Done! The USB drive is ready to boot.")
            self.stats_label.setText(f"Completed in {elapsed}")
            QApplication.alert(self)
            QMessageBox.information(self, APP_NAME, f"The USB drive is ready to boot.\n\nCompleted in {elapsed}.")
        else:
            self.progress.setValue(0)
            if code in (126, 127) and self._job_error is None:
                self.progress.setFormat("NOT AUTHORISED")
                self.phase_label.setText("Authorisation was cancelled or failed.")
                return
            if self._job_error and self._job_error[0] == "CANCELLED":
                self.progress.setFormat("CANCELLED")
                self.phase_label.setText("Cancelled. The drive is probably not usable – write it again.")
                return
            self.progress.setFormat("FAILED")
            code_s, message = self._job_error or ("UNKNOWN", f"The helper exited with code {code}.")
            self.phase_label.setText(f"Failed: {message}")
            if not self.log_btn.isChecked():
                self.log_btn.setChecked(True)
            QMessageBox.critical(self, APP_NAME, f"{message}\n\n(code: {code_s})")

    def _finish_ui(self) -> None:
        if self.proc is not None:
            self.proc.deleteLater()
        self.proc = None
        self.refresh_devices()
        self._update_state()

    def cancel_job(self) -> None:
        if self.proc is None:
            return
        res = QMessageBox.question(
            self, APP_NAME, "Cancel the current operation?\nThe drive will be left in an unusable state.",
        )
        if res != QMessageBox.StandardButton.Yes:
            return
        self._cancel_requested = True
        self.phase_label.setText("Cancelling…")
        self.proc.write(b"cancel\n")
        self.proc.closeWriteChannel()

    def _close_or_cancel(self) -> None:
        if self.proc is not None:
            self.cancel_job()
        else:
            self.close()

    # ------------------------------------------------------------------ misc
    def _track(self, worker) -> None:
        self._workers.append(worker)
        worker.finished.connect(lambda: self._workers.remove(worker) if worker in self._workers else None)

    def show_about(self) -> None:
        box = QMessageBox(self)
        box.setWindowTitle(f"About {APP_NAME}")
        box.setIconPixmap(app_icon().pixmap(QSize(64, 64)))
        box.setText(
            f"<h2>{APP_NAME} {__version__}</h2>"
            "<p>Create bootable USB drives from Linux and Windows ISO images.</p>"
            "<p>© 2026 George-Octavian Padurariu (DeathOnCity)<br>"
            "Licensed under the Apache License 2.0.</p>"
            "<p>This binary uses PyQt6 (GPLv3) and Qt 6 (LGPLv3); "
            "redistribution must follow their applicable terms. "
            "Qt is copyright The Qt Company Ltd. and other contributors. "
            "License texts and source references are included in the distribution.</p>"
            "<p>Windows legacy BIOS boot uses GRUB; NTFS UEFI boot uses "
            "<a href='https://github.com/pbatard/uefi-ntfs'>UEFI:NTFS</a> by Pete Batard. "
            "It is downloaded from upstream and is not included in this package.</p>"
        )
        box.setTextFormat(Qt.TextFormat.RichText)
        licenses_button = box.addButton("Third-party licenses", QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Close)
        box.exec()
        if box.clickedButton() is licenses_button:
            appdir = os.environ.get("APPDIR")
            candidates = [
                os.path.join(appdir, "usr", "share", "doc", "winlinusb-burn", "licenses") if appdir else "",
                "/usr/share/doc/winlinusb-burn/licenses",
            ]
            license_dir = next((path for path in candidates if path and os.path.isdir(path)), "")
            if license_dir:
                QDesktopServices.openUrl(QUrl.fromLocalFile(license_dir))
            else:
                QMessageBox.information(
                    self,
                    APP_NAME,
                    "Third-party license texts are available in packaging/THIRD_PARTY_NOTICES.md.",
                )

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if self.proc is None and event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:  # noqa: N802
        for url in event.mimeData().urls():
            if url.isLocalFile():
                self.load_iso(url.toLocalFile())
                break

    def closeEvent(self, event) -> None:  # noqa: N802
        if self.proc is not None:
            QMessageBox.warning(self, APP_NAME, "A write operation is in progress. Cancel it first.")
            event.ignore()
            return
        for w in list(self._workers):
            if isinstance(w, HashWorker):
                w.stop()
            w.wait(2000)
        event.accept()
