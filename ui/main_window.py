import sys
import threading
from pathlib import Path
from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)
from synctool.config import Config, load_config
from synctool.executor import RunResult
from synctool.models import DiffItem, Kind
from synctool.runlog import latest_log
from synctool.service import ScanOutcome
from synctool.state import StateDB
from synctool.util import fmt_bytes, open_path
from .dialogs import ConfirmDialog, ProgressDialog, ResultDialog
from .table_model import COLOR, DiffDelegate, DiffModel, DiffProxy
from .workers import ScanWorker, SyncWorker

QSS = """
QMainWindow, QDialog, QWidget#mainRoot { background: #1c1c1e; color: #f0f0f2; }
QWidget { color: #f0f0f2; font-size: 13px; }
QLabel { background: transparent; }
QLabel#mainTitle { font-size: 26px; font-weight: 700; }
QLabel#mainSubtitle { color: #b5b5bd; }
QLabel[h1="true"] { font-size: 18px; font-weight: 700; }
QPushButton { padding: 8px 14px; border: 1px solid #65656d; border-radius: 7px; background: #303033; }
QPushButton:hover { background: #3a3a40; border-color: #85858f; }
QPushButton:disabled { color: #929299; border-color: #414147; background: #28282c; }
QPushButton[primary="true"] { background: #3b5bdb; color: white; border-color: #3b5bdb; font-weight: 600; }
QPushButton[primary="true"]:hover { background: #4c6ef5; }
QPushButton[primary="true"]:disabled { background: #303957; border-color: #303957; color: #9299af; }
QLineEdit, QComboBox { padding: 8px 10px; border: 1px solid #65656d; border-radius: 7px; background: #29292c; selection-background-color: #3b5bdb; }
QLineEdit:focus, QComboBox:focus { border-color: #7995ff; }
QLineEdit:disabled, QComboBox:disabled { color: #929299; border-color: #414147; }
QCheckBox { spacing: 7px; }
QTableView { background: #202022; alternate-background-color: #252527; border: 1px solid #65656d; border-radius: 8px; gridline-color: transparent; selection-background-color: #35446d; selection-color: #ffffff; }
QTableView::item { padding: 4px 8px; }
QHeaderView { background: #303033; }
QHeaderView::section { background: #303033; color: #ececf0; padding: 9px 8px; border: none; border-bottom: 1px solid #65656d; font-weight: 600; }
QTableCornerButton::section { background: #303033; border: none; }
QFrame#mainFooter { border-top: 1px solid #414147; }
QLabel#selectedSummary { font-size: 14px; }
QMenuBar, QMenu { background: #202022; color: #f0f0f2; }
QMenuBar::item:selected, QMenu::item:selected { background: #35446d; }
QStatusBar { background: #1c1c1e; color: #b5b5bd; }
QProgressBar { border: 1px solid #65656d; border-radius: 6px; text-align: center; background: #29292c; height: 16px; }
QProgressBar::chunk { background: #3b5bdb; border-radius: 5px; }
QListWidget { background: #202022; border: 1px solid #65656d; }
"""

class MainWindow(QMainWindow):
    """
    Own the review workflow and keep background work off the Qt UI thread.
    """

    def __init__(self, cfg: Config | None = None):
        """
        Initialize the window, storage state, table model and mirror controls.
        """
        super().__init__()
        self.setWindowTitle("Sync Tool")
        self.setWindowIcon(QIcon(str(Path(__file__).with_name("icon.svg"))))
        self.resize(1320, 850)
        self.setMinimumSize(1100, 700)
        self.cfg = cfg or load_config()
        self.state = StateDB(self.cfg.state_path)
        self.outcome: ScanOutcome | None = None
        self.scan_worker: ScanWorker | None = None
        self.sync_worker: SyncWorker | None = None
        self._operation_active = False

        self.model, self.proxy = DiffModel(), DiffProxy()
        self.proxy.setSourceModel(self.model)
        self.model.selectionChanged.connect(self._update_summary)

        self._build_ui()
        self._build_menu()
        self.src.textChanged.connect(self._invalidate_plan)
        self.dst.textChanged.connect(self._invalidate_plan)
        self.mode.currentIndexChanged.connect(self._mirror_changed)
        self._mirror_changed()
        self._update_summary()

    def closeEvent(self, event) -> None:
        """
        Do not destroy a QThread or its database while work is still active.
        """
        if self._busy():
            self.statusBar().showMessage("Wait for the scan or cancel the sync before closing.")
            event.ignore()
            return
        self.state.close()
        event.accept()

    # UI
    def _build_ui(self) -> None:
        """
        Build the mirror controls, diff table and selected-action summary.
        """
        root = QWidget()
        root.setObjectName("mainRoot")
        self.setCentralWidget(root)
        lay = QVBoxLayout(root)
        lay.setContentsMargins(24, 18, 24, 12)
        lay.setSpacing(14)
        heading = QVBoxLayout()
        heading.setSpacing(4)
        title = QLabel("Sync files")
        title.setObjectName("mainTitle")
        subtitle = QLabel("Scan, review changes, then sync.")
        subtitle.setObjectName("mainSubtitle")
        heading.addWidget(title)
        heading.addWidget(subtitle)
        lay.addLayout(heading)
        lay.addSpacing(4)

        self.src = QLineEdit()
        self.dst = QLineEdit()
        self.src.setReadOnly(True)
        self.dst.setReadOnly(True)
        for label, edit in (("Source", self.src), ("Destination", self.dst)):
            row = QHBoxLayout()
            lab = QLabel(label)
            lab.setFixedWidth(98)
            row.addWidget(lab)
            row.addWidget(edit, 1)
            lay.addLayout(row)

        row = QHBoxLayout()
        lab = QLabel("Mode")
        lab.setFixedWidth(98)
        self.mode = QComboBox()
        self.mode.addItem("Local mirror", "local")
        self.mode.addItem("Cloud mirror", "cloud")
        self.mode.setMinimumWidth(310)
        self.scan_btn = QPushButton("Scan")
        self.scan_btn.setProperty("primary", True)
        self.scan_btn.setMinimumWidth(100)
        self.scan_btn.clicked.connect(self._on_scan)
        row.addWidget(lab)
        row.addWidget(self.mode)
        row.addStretch()
        row.addWidget(self.scan_btn)
        lay.addLayout(row)

        frow = QHBoxLayout()
        self.chk = {
            k: QCheckBox(t)
            for k, t in ((Kind.NEW, "New"), (Kind.CHANGED, "Changed"), (Kind.DELETED, "Deleted"))
        }
        for kind, c in self.chk.items():
            c.setStyleSheet(f"color: {COLOR[kind].name()};")
            c.setChecked(True)
            c.toggled.connect(self._filter_changed)
            frow.addWidget(c)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Filter by path…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.proxy.set_text)
        b_all, b_none = QPushButton("Select all"), QPushButton("Select none")
        b_all.clicked.connect(lambda: self._bulk(True))
        b_none.clicked.connect(lambda: self._bulk(False))
        frow.addSpacing(12)
        frow.addWidget(self.search, 1)
        frow.addWidget(b_all)
        frow.addWidget(b_none)
        lay.addLayout(frow)

        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setItemDelegate(DiffDelegate(self.table))
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QTableView.SelectRows)
        self.table.setSortingEnabled(True)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(34)
        self.table.setShowGrid(False)
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(QHeaderView.Interactive)
        h.setSectionResizeMode(2, QHeaderView.Stretch)
        for col, w in ((0, 36), (1, 100), (3, 105), (4, 105), (5, 165), (6, 165)):
            self.table.setColumnWidth(col, w)
        self.table.sortByColumn(2, Qt.AscendingOrder)
        lay.addWidget(self.table, 1)

        self.warn = QLabel()
        self.warn.setWordWrap(True)
        self.warn.setStyleSheet("color: #e5be7d;")
        self.warn.hide()
        lay.addWidget(self.warn)

        footer = QFrame()
        footer.setObjectName("mainFooter")
        bot = QHBoxLayout(footer)
        bot.setContentsMargins(0, 14, 0, 0)
        bot.setSpacing(16)
        self.summary = QLabel()
        self.summary.setObjectName("selectedSummary")
        self.summary.setTextFormat(Qt.RichText)
        self.summary.setWordWrap(True)
        self.sync_btn = QPushButton("Sync now")
        self.sync_btn.setProperty("primary", True)
        self.sync_btn.setMinimumWidth(130)
        self.sync_btn.setEnabled(False)
        self.sync_btn.clicked.connect(self._on_sync)
        bot.addWidget(self.summary, 1)
        bot.addWidget(self.sync_btn)
        lay.addWidget(footer)

        self.busy = QProgressBar()
        self.busy.setRange(0, 0)
        self.busy.setMaximumWidth(140)
        self.busy.hide()
        self.statusBar().addPermanentWidget(self.busy)

    def _build_menu(self) -> None:
        """
        Add the commands for opening the latest log and log folder.
        """
        m = self.menuBar().addMenu("&Log")
        a1 = QAction("Open last log", self)
        a1.triggered.connect(self._open_last_log)
        a2 = QAction("Open log folder", self)
        a2.triggered.connect(self._open_log_folder)
        m.addAction(a1)
        m.addAction(a2)

    # Helpers
    def _mirror_changed(self) -> None:
        """
        Display the configured endpoints and discard the previous mirror plan.
        """
        cloud = self.mode.currentData() == "cloud"
        bucket = self.cfg.aws_bucket
        if bucket.lower().startswith("s3://"):
            bucket = bucket[5:]
        bucket = bucket.strip("/")
        cloud_destination = f"s3://{bucket}" if bucket else ""
        self.src.setText(self.cfg.drive_b if cloud else self.cfg.drive_a)
        self.dst.setText(cloud_destination if cloud else self.cfg.drive_b)
        self.src.setPlaceholderText("Set DRIVE_B in .env" if cloud else "Set DRIVE_A in .env")
        self.dst.setPlaceholderText("Set AWS_BUCKET in .env" if cloud else "Set DRIVE_B in .env")
        self._invalidate_plan()

    def _filter_changed(self) -> None:
        """
        Apply the selected change-type filters to the diff table.
        """
        self.proxy.set_kinds({k for k, c in self.chk.items() if c.isChecked()})

    def _bulk(self, checked: bool) -> None:
        """
        Set the checked state of all currently visible diff rows.
        """
        rows = [
            self.proxy.mapToSource(self.proxy.index(r, 0)).row()
            for r in range(self.proxy.rowCount())
        ]
        self.model.set_rows_checked(rows, checked)

    def _update_summary(self) -> None:
        """
        Refresh selected action counts, byte totals and Sync button state.
        """
        s = self.model.summary()
        separator = "<span style='color:#73737c'>&nbsp;&nbsp; | &nbsp;&nbsp;</span>"
        counts = separator.join(
            f"<b style='color:{COLOR[kind].name()}'>{s[key]:,} {label}</b>"
            for kind, key, label in (
                (Kind.NEW, "new", "New"),
                (Kind.CHANGED, "changed", "Updated"),
                (Kind.DELETED, "deleted", "Deleted"),
            )
        )
        detail = f"{fmt_bytes(s['bytes'])} to transfer"
        detail += separator + f"{fmt_bytes(s['delete_bytes'])} to delete"
        if s["total"]:
            detail += separator + f"{s['selected']:,} of {s['total']:,} selected"
        self.summary.setText(counts + separator + detail)
        self.sync_btn.setEnabled(s["selected"] > 0 and not self._busy())

    def _busy(self) -> bool:
        """
        Return whether a scan or sync operation is active.
        """
        return self._operation_active

    def _set_busy(self, on: bool, msg: str = "") -> None:
        """
        Update controls and status text when background work starts or finishes.
        """
        self._operation_active = on
        self.busy.setVisible(on)
        self.scan_btn.setEnabled(not on)
        for control in (self.src, self.dst, self.mode):
            control.setEnabled(not on)
        self.statusBar().showMessage(msg)
        self._update_summary()

    def _invalidate_plan(self) -> None:
        """
        A plan is valid only for the inputs used to create it.
        """
        if not self._busy():
            self.outcome = None
            self.model.set_items([])
            self.warn.hide()
            self.statusBar().showMessage("Settings changed. Scan to review a new plan.")

    def _open_last_log(self) -> None:
        """
        Open the newest sync log using the default application.
        """
        p = latest_log(self.cfg.logs_dir)
        if p:
            open_path(p)
        else:
            QMessageBox.information(self, "Log", "No log yet. A log is written after each sync.")

    def _open_log_folder(self) -> None:
        """
        Create the log directory if needed and open it in Explorer.
        """
        self.cfg.logs_dir.mkdir(parents=True, exist_ok=True)
        open_path(self.cfg.logs_dir)

    # Scan
    def _on_scan(self) -> None:
        """
        Start a background scan of the selected mirror endpoints.
        """
        if self._busy():
            return
        if not self.src.text() or not self.dst.text():
            QMessageBox.critical(self, "Missing paths", "Set the mirror paths in .env and restart the app.")
            return
        self.outcome = None
        self.model.set_items([])
        self.warn.hide()
        self._set_busy(True, "Scanning…")
        w = ScanWorker(self.src.text(), self.dst.text(), self.cfg, self.state)
        w.status.connect(self.statusBar().showMessage)
        w.done.connect(self._scan_done)
        w.failed.connect(self._scan_failed)
        self.scan_worker = w
        w.start()

    def _scan_done(self, o: ScanOutcome) -> None:
        """
        Display the scan results and restore the main window controls.
        """
        self.scan_worker.wait()
        self.outcome = o
        self.model.set_items(o.items)
        self.warn.hide()
        self.scan_worker = None
        self._set_busy(
            False,
            f"Scanned {len(o.src_scan.entries):,} source / {len(o.dst_scan.entries):,} destination files"
            + ("" if o.items else " — in sync"),
        )

    def _scan_failed(self, msg: str) -> None:
        """
        Restore the controls and display the scan failure.
        """
        self.scan_worker.wait()
        self.scan_worker = None
        self._set_busy(False, "Scan failed")
        self.warn.setText(msg)
        self.warn.show()
        QMessageBox.critical(self, "Scan failed", msg)

    # Sync
    def _on_sync(self) -> None:
        """
        Confirm and execute the selected actions from the existing scan.
        """
        o = self.outcome
        if not o or self._busy():
            return
        sel = [i for i in self.model.items if i.selected]
        if not sel:
            return
        dlg = ConfirmDialog(
            self,
            sel,
            o.dest.kind,
        )
        if dlg.exec():
            self._start_sync(sel)

    def _start_sync(self, items: list[DiffItem]) -> None:
        """
        Start the sync worker and connect it to the transfer progress dialog.
        """
        self.cancel = threading.Event()
        self.prog = ProgressDialog(self, len(items), self.cancel,
                                   self.outcome.dest.kind, self.outcome.dest.label)
        w = SyncWorker(self.outcome, items, self.state, self.cfg, self.cancel)
        w.progress.connect(self.prog.update_progress)
        w.done.connect(self._sync_done)
        w.crashed.connect(self._sync_crashed)
        self.sync_worker = w
        self._set_busy(True, "Syncing…")
        w.start()
        self.prog.open()

    def _sync_done(self, res: RunResult) -> None:
        """
        Show the result and either retry failures or clear the reviewed plan.
        """
        self.sync_worker.wait()
        self.prog.finish()
        self.sync_worker = None
        self._set_busy(False, "Done")
        dlg = ResultDialog(self, res, self.cfg.logs_dir)
        dlg.exec()
        if dlg.retry and res.failed:
            self._start_sync([f.item for f in res.failed])
        else:
            self.outcome = None
            self.model.set_items([])
            self.warn.hide()
            self.statusBar().showMessage("Ready. Click Scan to review changes.")

    def _sync_crashed(self, msg: str) -> None:
        """
        Restore the main window after an unexpected sync failure.
        """
        self.sync_worker.wait()
        self.prog.finish()
        self.sync_worker = None
        self._set_busy(False, "Sync failed")
        QMessageBox.critical(self, "Sync failed", msg)

def run() -> int:
    """
    Start the Qt application and show the main window.
    """
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(QSS)
    try:
        win = MainWindow()
    except (ValueError, OSError) as exc:
        QMessageBox.critical(None, "Startup failed", str(exc))
        return 1
    app.setWindowIcon(win.windowIcon())
    win.show()
    return app.exec()