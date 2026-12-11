from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import QStyle, QStyledItemDelegate, QStyleOptionViewItem
from synctool.models import Action, DiffItem, Kind
from synctool.util import fmt_bytes, fmt_time

HEADERS = ["", "Change", "Path", "Source size", "Dest size", "Source modified", "Dest modified"]
LABEL = {Kind.NEW: "New", Kind.CHANGED: "Updated", Kind.DELETED: "Deleted"}
COLOR = {
    Kind.NEW: QColor("#a3df83"),
    Kind.CHANGED: QColor("#9acbff"),
    Kind.DELETED: QColor("#ff9399"),
}

class DiffModel(QAbstractTableModel):
    """
    Expose diff rows virtually, with checkboxes controlling the approved plan.
    """

    selectionChanged = Signal()

    def __init__(self):
        """
        Initialize the table model with an empty diff list.
        """
        super().__init__()
        self.items: list[DiffItem] = []

    def set_items(self, items: list[DiffItem]) -> None:
        """
        Replace the table rows and notify listeners that selection has changed.
        """
        self.beginResetModel()
        self.items = items
        self.endResetModel()
        self.selectionChanged.emit()

    def rowCount(self, parent=QModelIndex()):
        """
        Return the number of diff rows for the requested model parent.
        """
        return 0 if parent.isValid() else len(self.items)

    def columnCount(self, parent=QModelIndex()):
        """
        Return the number of columns for the requested model parent.
        """
        return 0 if parent.isValid() else len(HEADERS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        """
        Return the label for a horizontal table header.
        """
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return HEADERS[section]
        return None

    def flags(self, index):
        """
        Return the interaction and checkbox flags for a diff cell.
        """
        f = Qt.ItemIsEnabled | Qt.ItemIsSelectable
        return f | Qt.ItemIsUserCheckable if index.column() == 0 else f

    def data(self, index, role=Qt.DisplayRole):
        """
        Return the display, sort, color or checkbox value for a diff cell.
        """
        if not index.isValid():
            return None
        it, c = self.items[index.row()], index.column()
        if role == Qt.CheckStateRole and c == 0:
            return Qt.Checked if it.selected else Qt.Unchecked
        if role == Qt.DisplayRole:
            return {
                1: LABEL[it.kind],
                2: it.rel_path,
                3: fmt_bytes(it.src.size) if it.src else "",
                4: fmt_bytes(it.dst.size) if it.dst else "",
                5: fmt_time(it.src.mtime) if it.src else "",
                6: fmt_time(it.dst.mtime) if it.dst else "",
            }.get(c)
        if role == Qt.UserRole:  # numeric/clean sort values
            return {
                0: int(it.selected),
                1: it.kind.value,
                2: it.rel_path.lower(),
                3: it.src.size if it.src else -1,
                4: it.dst.size if it.dst else -1,
                5: it.src.mtime if it.src else 0,
                6: it.dst.mtime if it.dst else 0,
            }[c]
        if role == Qt.ForegroundRole and c == 1:
            return COLOR[it.kind]
        if role == Qt.BackgroundRole and it.kind is Kind.DELETED:
            return QColor("#38272b")
        if role == Qt.TextAlignmentRole and c in (3, 4):
            return int(Qt.AlignRight | Qt.AlignVCenter)
        return None

    def setData(self, index, value, role=Qt.EditRole):
        """
        Update a row checkbox and notify selection listeners.
        """
        if role == Qt.CheckStateRole and index.column() == 0:
            checked = int(getattr(value, "value", value)) == 2
            self.items[index.row()].selected = checked
            self.dataChanged.emit(index, index, [Qt.CheckStateRole, Qt.UserRole])
            self.selectionChanged.emit()
            return True
        return False

    def set_rows_checked(self, rows: list[int], checked: bool) -> None:
        """
        Set the checked state of the specified source-model rows.
        """
        for r in rows:
            self.items[r].selected = checked
        if self.items:
            self.dataChanged.emit(
                self.index(0, 0), self.index(len(self.items) - 1, 0), [Qt.CheckStateRole]
            )
        self.selectionChanged.emit()

    def summary(self) -> dict:
        """
        Total the selected change counts and transfer and deletion bytes.
        """
        s = [i for i in self.items if i.selected]
        return {
            "new": sum(1 for i in s if i.kind is Kind.NEW),
            "changed": sum(1 for i in s if i.kind is Kind.CHANGED),
            "deleted": sum(1 for i in s if i.action is Action.DELETE),
            "bytes": sum(i.transfer_bytes for i in s),
            "delete_bytes": sum(i.delete_bytes for i in s),
            "selected": len(s),
            "total": len(self.items),
        }

class DiffDelegate(QStyledItemDelegate):
    """
    Keep deleted rows visibly red, including when highlighted or selected.
    """

    def paint(self, painter, option, index):
        """
        Paint deleted rows with a persistent red background and left accent.
        """
        deleted = index.siblingAtColumn(1).data(Qt.UserRole) == Kind.DELETED.value
        if not deleted:
            return super().paint(painter, option, index)
        styled = QStyleOptionViewItem(option)
        self.initStyleOption(styled, index)
        selected = bool(styled.state & QStyle.State_Selected)
        styled.state &= ~QStyle.State_Selected
        styled.backgroundBrush = QBrush(QColor("#553239" if selected else "#38272b"))
        option.widget.style().drawControl(QStyle.CE_ItemViewItem, styled, painter, option.widget)
        if index.column() == 0:
            painter.fillRect(
                option.rect.x(), option.rect.y(), 3, option.rect.height(), COLOR[Kind.DELETED]
            )

class DiffProxy(QSortFilterProxyModel):
    """
    Filter by change type and path while sorting underlying numeric values.
    """

    def __init__(self):
        """
        Initialize the change-type and path filters and numeric sorting.
        """
        super().__init__()
        self.kinds = set(Kind)
        self.text = ""
        self.setSortRole(Qt.UserRole)

    def set_kinds(self, kinds: set) -> None:
        """
        Apply the selected change types to the table filter.
        """
        self.kinds = kinds
        self.invalidateFilter()

    def set_text(self, text: str) -> None:
        """
        Apply the path search text to the table filter.
        """
        self.text = text.lower().strip()
        self.invalidateFilter()

    def filterAcceptsRow(self, row, parent):
        """
        Match a row against the selected change types and path search.
        """
        it = self.sourceModel().items[row]
        return it.kind in self.kinds and (not self.text or self.text in it.rel_path.lower())