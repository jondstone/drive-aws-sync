import time
from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMessageBox,
    QProgressBar,
    QScrollArea,
    QSizePolicy,
    QWidget,
    QPushButton,
    QStyle,
    QStyleOptionButton,
    QVBoxLayout,
)
from synctool.executor import FileProgress, RunProgress, RunResult
from synctool.models import Kind
from synctool.util import fmt_bytes, open_path

class ConfirmDialog(QDialog):
    """
    Require explicit acknowledgment of every approved deletion plan.
    """
    def __init__(
        self,
        parent,
        items,
        dest_kind: str,
    ):
        """
        Build the selected action summary and deletion acknowledgment controls.
        """
        super().__init__(parent)
        self.setWindowTitle("Confirm sync")
        self.setObjectName("confirmSync")
        self.setMinimumWidth(560)
        self.setStyleSheet("""
            QDialog#confirmSync { background: #1c1c1e; }
            QLabel { color: #f0f0f2; font-size: 14px; background: transparent; }
            QLabel#confirmTitle { font-size: 25px; font-weight: 700; }
            QLabel#confirmSubtitle, QLabel#transferSize { color: #b5b5bd; }
            QLabel#deleteSize { color: #ff9399; }
            QLabel#statCount { font-size: 28px; font-weight: 600; }
            QFrame#statDivider { background: #424247; }
            QFrame#deleteNotice { background: #302022; border: 1px solid #754044; border-radius: 8px; }
            QLabel#deleteTitle { font-size: 15px; font-weight: 600; }
            QLabel#deleteDetail { color: #d4babc; }
            QLabel#deleteIcon { color: #ff9399; font-size: 18px; font-weight: 700;
                border: 2px solid #ff9399; border-radius: 12px; }
            QCheckBox { color: #f0f0f2; font-size: 14px; spacing: 12px; background: transparent; }
            QCheckBox::indicator { width: 24px; height: 24px; border: none; background: transparent; }
            QFrame#confirmFooter { border-top: 1px solid #38383d; background: #202022; }
            QPushButton { min-width: 84px; padding: 9px 14px; font-size: 14px;
                color: #f0f0f2; background: #303033; border: 1px solid #65656d; border-radius: 7px; }
            QPushButton:hover { background: #3a3a40; border-color: #85858f; }
            QPushButton#confirmButton { background: #3b5bdb; border-color: #3b5bdb; font-weight: 600; }
            QPushButton#confirmButton:hover { background: #4c6ef5; }
            QPushButton#confirmButton:disabled { background: #303957; border-color: #303957; color: #9299af; }
        """)
        counts = {kind: sum(item.kind is kind for item in items) for kind in Kind}
        deletes = counts[Kind.DELETED]
        nbytes = sum(item.transfer_bytes for item in items)
        delete_bytes = sum(item.delete_bytes for item in items)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        content = QVBoxLayout()
        content.setContentsMargins(24, 24, 24, 24)
        content.setSpacing(20)
        layout.addLayout(content)

        heading = QVBoxLayout()
        heading.setSpacing(5)
        title = QLabel("Ready to sync")
        title.setObjectName("confirmTitle")
        subtitle = QLabel("Review the changes before continuing.")
        subtitle.setObjectName("confirmSubtitle")
        heading.addWidget(title)
        heading.addWidget(subtitle)
        content.addLayout(heading)

        stats = QHBoxLayout()
        stats.setSpacing(18)
        for index, (kind, label, color) in enumerate((
            (Kind.NEW, "New files", "#a3df83"),
            (Kind.CHANGED, "Updated", "#9acbff"),
            (Kind.DELETED, "Deleted", "#ff9399"),
        )):
            if index:
                divider = QFrame()
                divider.setObjectName("statDivider")
                divider.setFixedSize(1, 44)
                stats.addWidget(divider, alignment=Qt.AlignVCenter)
            column = QVBoxLayout()
            column.setSpacing(4)
            count = QLabel(f"{counts[kind]:,}")
            count.setObjectName("statCount")
            count.setStyleSheet(f"color: {color};")
            column.addWidget(count, alignment=Qt.AlignHCenter)
            column.addWidget(QLabel(label), alignment=Qt.AlignHCenter)
            stats.addLayout(column, 1)
        content.addLayout(stats)
        sizes = QHBoxLayout()
        sizes.setSpacing(24)
        transfer = QLabel(f"{fmt_bytes(nbytes)} to transfer")
        transfer.setObjectName("transferSize")
        deleted_size = QLabel(f"{fmt_bytes(delete_bytes)} to delete")
        deleted_size.setObjectName("deleteSize")
        sizes.addWidget(transfer)
        sizes.addWidget(deleted_size)
        sizes.addStretch()
        content.addLayout(sizes)

        self.ack = None
        if deletes:
            notice = QFrame()
            notice.setObjectName("deleteNotice")
            notice_layout = QGridLayout(notice)
            notice_layout.setContentsMargins(16, 16, 16, 16)
            notice_layout.setSpacing(12)
            icon = QLabel("!")
            icon.setObjectName("deleteIcon")
            icon.setFixedSize(24, 24)
            icon.setAlignment(Qt.AlignCenter)
            notice_layout.addWidget(icon, 0, 0, alignment=Qt.AlignVCenter)
            notice_layout.setColumnStretch(1, 1)
            files = f"{deletes:,} {'file' if deletes == 1 else 'files'}"
            effect = f"{files} will be permanently deleted"
            detail = "All S3 versions and delete markers will be removed." if dest_kind == "s3" else ""
            deletion_title = QLabel(effect)
            deletion_title.setObjectName("deleteTitle")
            deletion_title.setWordWrap(True)
            notice_layout.addWidget(deletion_title, 0, 1)
            if detail:
                deletion_detail = QLabel(detail)
                deletion_detail.setObjectName("deleteDetail")
                deletion_detail.setWordWrap(True)
                notice_layout.addWidget(deletion_detail, 1, 1)
            self.ack = _AcknowledgmentCheckBox("I understand and want to continue.")
            self.ack.toggled.connect(lambda checked: self.ok.setEnabled(checked))
            notice_layout.addWidget(self.ack, 2 if detail else 1, 0, 1, 2)
            content.addWidget(notice)

        footer = QFrame()
        footer.setObjectName("confirmFooter")
        buttons = QHBoxLayout(footer)
        buttons.setContentsMargins(24, 16, 24, 16)
        buttons.setSpacing(10)
        buttons.addStretch()
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        self.ok = QPushButton("Sync now")
        self.ok.setObjectName("confirmButton")
        self.ok.setDefault(True)
        self.ok.setEnabled(self.ack is None)
        self.ok.clicked.connect(self.accept)
        buttons.addWidget(cancel)
        buttons.addWidget(self.ok)
        layout.addWidget(footer)

class ProgressDialog(QDialog):
    """
    Show overall and per-file progress for both local and cloud mirrors.
    """

    def __init__(self, parent, total: int, cancel_event, dest_kind: str, destination: str):
        """
        Build the transfer monitor and start its elapsed-time timer.
        """
        super().__init__(parent)
        self._cloud = dest_kind == "s3"
        self.setWindowTitle("Syncing to cloud" if self._cloud else "Syncing locally")
        self.resize(760, 560)
        self.setMinimumSize(680, 440)
        self.setObjectName("transferDialog")
        self.setStyleSheet("""
            QDialog#transferDialog { background: #1c1c1e; }
            QLabel { color: #f0f0f2; font-size: 14px; background: transparent; }
            QLabel#transferHeading { font-size: 24px; font-weight: 700; }
            QLabel#destination, QLabel#overallBytes, QLabel#itemCount,
            QLabel#activeCount, QLabel#transferFolder, QLabel#fileBytes,
            QLabel#elapsed, QLabel#transferStatus { color: #b5b5bd; }
            QLabel#overallPercent { font-size: 20px; font-weight: 700; }
            QLabel#sectionHeading { font-size: 17px; font-weight: 600; }
            QLabel#transferName, QLabel#filePercent { font-weight: 600; }
            QProgressBar { background: #39393f; border: none; border-radius: 6px; }
            QProgressBar::chunk { background: #5575f6; border-radius: 6px; }
            QProgressBar#overallProgress { min-height: 12px; max-height: 12px; }
            QProgressBar#fileProgress { min-height: 7px; max-height: 7px; border-radius: 3px; }
            QProgressBar#fileProgress::chunk { border-radius: 3px; }
            QFrame#transferRow { border-bottom: 1px solid #38383d; }
            QFrame#transferFooter { border-top: 1px solid #38383d; background: #202022; }
            QScrollArea, QWidget#transferList { border: none; background: transparent; }
            QPushButton { min-width: 84px; padding: 9px 14px; font-size: 14px;
                color: #f0f0f2; background: #303033; border: 1px solid #65656d; border-radius: 7px; }
            QPushButton:hover { background: #3a3a40; border-color: #85858f; }
            QPushButton:disabled { color: #929299; }
        """)
        self.cancel_event, self._finished = cancel_event, False
        self._started = self._last_tick = time.monotonic()
        self._bytes_done = self._last_tick_bytes = 0
        self._rows: dict[str, _TransferRow] = {}
        self._last_sequence = 0
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        content = QVBoxLayout()
        content.setContentsMargins(24, 24, 24, 16)
        content.setSpacing(14)
        layout.addLayout(content, 1)
        self.title = QLabel("Uploading files" if self._cloud else "Copying files")
        self.title.setObjectName("transferHeading")
        content.addWidget(self.title)
        target = QLabel(f"{'Drive B' if self._cloud else 'Drive A'} → {destination}")
        target.setObjectName("destination")
        target.setTextFormat(Qt.PlainText)
        target.setWordWrap(True)
        content.addWidget(target)
        content.addSpacing(6)
        overall = QHBoxLayout()
        overall.addWidget(QLabel("Overall progress"))
        overall.addStretch()
        self.percent = QLabel("0%")
        self.percent.setObjectName("overallPercent")
        overall.addWidget(self.percent)
        content.addLayout(overall)
        self.bar = QProgressBar()
        self.bar.setObjectName("overallProgress")
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.bar.setValue(0)
        content.addWidget(self.bar)
        totals = QHBoxLayout()
        self.items = QLabel(f"0 / {total:,} files")
        self.items.setObjectName("itemCount")
        self.bytes = QLabel("0 B / 0 B")
        self.bytes.setObjectName("overallBytes")
        totals.addWidget(self.items)
        totals.addStretch()
        totals.addWidget(self.bytes)
        content.addLayout(totals)
        content.addSpacing(6)
        active = QHBoxLayout()
        label = QLabel("Active transfers")
        label.setObjectName("sectionHeading")
        active.addWidget(label)
        active.addStretch()
        self.active_count = QLabel("0 active")
        self.active_count.setObjectName("activeCount")
        active.addWidget(self.active_count)
        content.addLayout(active)
        self.status = QLabel("Preparing transfers…")
        self.status.setObjectName("transferStatus")
        self.status.setWordWrap(True)
        content.addWidget(self.status)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setMinimumHeight(140)
        container = QWidget()
        container.setObjectName("transferList")
        self.transfers = QVBoxLayout(container)
        self.transfers.setContentsMargins(0, 0, 0, 0)
        self.transfers.setSpacing(0)
        self.transfers.addStretch()
        scroll.setWidget(container)
        content.addWidget(scroll, 1)
        footer = QFrame()
        footer.setObjectName("transferFooter")
        bottom = QHBoxLayout(footer)
        bottom.setContentsMargins(24, 16, 24, 16)
        bottom.setSpacing(20)
        self.speed = QLabel("0 B/s")
        self.speed.setMinimumWidth(100)
        self.elapsed = QLabel("Elapsed 00:00")
        self.elapsed.setObjectName("elapsed")
        bottom.addWidget(self.speed)
        bottom.addWidget(self.elapsed)
        bottom.addStretch()
        self.btn = QPushButton("Cancel")
        self.btn.clicked.connect(self.reject)
        bottom.addWidget(self.btn)
        layout.addWidget(footer)
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self._tick)
        self.timer.start()

    def update_progress(self, progress: RunProgress) -> None:
        """
        Refresh overall totals and active-file rows from a worker snapshot.
        """
        if progress.sequence and progress.sequence <= self._last_sequence:
            return
        self._last_sequence = progress.sequence
        active = {file.rel_path: file for file in progress.active}
        for path in list(self._rows):
            if path not in active:
                row = self._rows.pop(path)
                self.transfers.removeWidget(row)
                row.deleteLater()
        for path, file in active.items():
            if path not in self._rows:
                row = _TransferRow()
                self._rows[path] = row
                self.transfers.insertWidget(self.transfers.count() - 1, row)
            self._rows[path]._update_progress(file)
        fractional = sum(file.bytes_done / file.total_bytes for file in progress.active if file.total_bytes)
        fraction = min(1, (progress.done + fractional) / progress.total) if progress.total else 1
        self.bar.setValue(int(fraction * 1000))
        self.percent.setText(f"{int(fraction * 100)}%")
        self.items.setText(f"{progress.done:,} / {progress.total:,} files")
        self.bytes.setText(f"{fmt_bytes(progress.bytes_done)} / {fmt_bytes(progress.total_bytes)}")
        self._bytes_done = progress.bytes_done
        self.active_count.setText(f"{len(active):,} active")
        deleting = progress.phase == "delete"
        self.title.setText("Cancelling…" if self.cancel_event.is_set() else
                           ("Deleting files" if deleting else ("Uploading files" if self._cloud else "Copying files")))
        self.status.setText(progress.status or ("Deleting files…" if deleting else "Preparing transfers…"))
        self.status.setVisible(not active)

    def reject(self):
        """
        Request cancellation when the progress dialog is closed.
        """
        if self._finished:
            return super().reject()
        if QMessageBox.question(self, "Cancel sync", "Stop after the files currently in flight?") == QMessageBox.Yes:
            self.cancel_event.set()
            self.btn.setEnabled(False)
            self.title.setText("Cancelling…")

    def finish(self):
        """
        Stop the progress timer and close the completed run dialog.
        """
        self.timer.stop()
        self._finished = True
        self.accept()

    def _tick(self) -> None:
        """
        Refresh transfer speed and elapsed time independently of worker updates.
        """
        now = time.monotonic()
        speed = max(0, self._bytes_done - self._last_tick_bytes) / max(0.001, now - self._last_tick)
        self.speed.setText(f"{fmt_bytes(speed)}/s")
        elapsed = int(now - self._started)
        hours, remainder = divmod(elapsed, 3600)
        minutes, seconds = divmod(remainder, 60)
        duration = f"{hours:02d}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes:02d}:{seconds:02d}"
        self.elapsed.setText(f"Elapsed {duration}")
        self._last_tick, self._last_tick_bytes = now, self._bytes_done

class ResultDialog(QDialog):
    """
    Present successes, failures, logs and an explicit retry action.
    """
    def __init__(self, parent, res: RunResult, logs_dir):
        """
        Build the run totals, failure list and log and retry controls.
        """
        super().__init__(parent)
        self.retry = False
        self.setWindowTitle("Sync complete")
        self.setMinimumWidth(560)
        ok, bad = len(res.succeeded), len(res.failed)
        lay = QVBoxLayout(self)
        head = QLabel(f"Succeeded: {ok:,}   Failed: {bad:,}")
        head.setTextFormat(Qt.PlainText)
        head.setStyleSheet(
            f"font-size:24px;font-weight:700;color:{'#cf222e' if bad else '#1a7f37'}"
        )
        lay.addWidget(head)
        sub = (f"{fmt_bytes(res.bytes_done)} transferred · {fmt_bytes(res.bytes_deleted)} deleted "
               f"in {res.duration:.0f}s")
        if res.cancelled:
            sub += f" · {res.cancelled:,} cancelled"
        lay.addWidget(QLabel(sub))
        if bad:
            lst = QListWidget()
            for f in res.failed[:300]:
                lst.addItem(f"{f.item.action.value.upper():6s} {f.item.rel_path}  —  {f.reason}")
            lst.setMinimumHeight(140)
            lay.addWidget(lst)
            if bad > 300:
                lay.addWidget(QLabel(f"… {bad - 300:,} more in the log"))
        row = QHBoxLayout()
        b_log = QPushButton("Open log")
        b_log.clicked.connect(lambda: open_path(res.log_path))
        b_dir = QPushButton("Open log folder")
        b_dir.clicked.connect(lambda: open_path(logs_dir))
        row.addWidget(b_log)
        row.addWidget(b_dir)
        row.addStretch()
        if bad:
            b_retry = QPushButton("Retry failed")
            b_retry.clicked.connect(self._retry)
            row.addWidget(b_retry)
        close = QPushButton("Close")
        close.setProperty("primary", True)
        close.setDefault(True)
        close.clicked.connect(self.accept)
        row.addWidget(close)
        lay.addLayout(row)

    def _retry(self):
        """
        Request a retry of failed actions and close the result dialog.
        """
        self.retry = True
        self.accept()

class _AcknowledgmentCheckBox(QCheckBox):
    """
    Draw a consistent blue indicator while retaining native checkbox behavior.
    """

    def paintEvent(self, event):
        """
        Paint the checkbox text and its consistent blue indicator.
        """
        super().paintEvent(event)
        option = QStyleOptionButton()
        self.initStyleOption(option)
        bounds = self.style().subElementRect(QStyle.SE_CheckBoxIndicator, option, self)
        box = QRectF(bounds).adjusted(3, 3, -3, -3)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(QColor("#8da5ff"), 1.5))
        painter.setBrush(QColor("#3b5bdb" if self.isChecked() else "#242a40"))
        painter.drawRoundedRect(box, 3, 3)
        if self.isChecked():
            check = QPainterPath()
            check.moveTo(box.left() + box.width() * 0.22, box.top() + box.height() * 0.52)
            check.lineTo(box.left() + box.width() * 0.43, box.top() + box.height() * 0.74)
            check.lineTo(box.left() + box.width() * 0.80, box.top() + box.height() * 0.27)
            painter.setPen(QPen(Qt.white, 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.drawPath(check)

class _TransferRow(QFrame):
    """
    Display one active file with its path, bytes and percentage.
    """

    def __init__(self, parent=None):
        """
        Build the labels and progress bar for one active transfer.
        """
        super().__init__(parent)
        self.setObjectName("transferRow")
        self._path = ""
        layout = QGridLayout(self)
        layout.setContentsMargins(0, 12, 0, 12)
        layout.setHorizontalSpacing(16)
        layout.setVerticalSpacing(5)
        layout.setColumnStretch(0, 3)
        layout.setColumnStretch(1, 4)
        self.name = QLabel()
        self.name.setObjectName("transferName")
        self.folder = QLabel()
        self.folder.setObjectName("transferFolder")
        for label in (self.name, self.folder):
            label.setTextFormat(Qt.PlainText)
            label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            label.setMinimumWidth(0)
        self.bar = QProgressBar()
        self.bar.setObjectName("fileProgress")
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.bytes = QLabel()
        self.bytes.setObjectName("fileBytes")
        self.percent = QLabel("0%")
        self.percent.setObjectName("filePercent")
        self.percent.setMinimumWidth(44)
        self.percent.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        layout.addWidget(self.name, 0, 0)
        layout.addWidget(self.folder, 1, 0)
        layout.addWidget(self.bar, 0, 1)
        layout.addWidget(self.bytes, 1, 1)
        layout.addWidget(self.percent, 0, 2)

    def resizeEvent(self, event):
        """
        Refit the transfer filename and folder labels after resizing.
        """
        super().resizeEvent(event)
        self._elide_path()

    def _update_progress(self, progress: FileProgress) -> None:
        """
        Refresh one active file row from its transfer snapshot.
        """
        self._path = progress.rel_path
        self.setToolTip(self._path)
        fraction = progress.bytes_done / progress.total_bytes if progress.total_bytes else 0
        self.bar.setValue(int(fraction * 1000))
        self.percent.setText(f"{int(fraction * 100)}%")
        self.bytes.setText(f"{fmt_bytes(progress.bytes_done)} / {fmt_bytes(progress.total_bytes)}")
        self._elide_path()

    def _elide_path(self) -> None:
        """
        Shorten the filename and folder labels to fit the available width.
        """
        parts = self._path.rsplit("/", 1)
        name, folder = (parts[-1], parts[0] if len(parts) == 2 else "")
        self.name.setText(self.name.fontMetrics().elidedText(name, Qt.ElideMiddle, self.name.width()))
        self.folder.setText(self.folder.fontMetrics().elidedText(folder, Qt.ElideMiddle, self.folder.width()))