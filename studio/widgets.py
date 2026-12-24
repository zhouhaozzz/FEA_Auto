"""Qt front end. All live solves run in a detached dispatcher."""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import (
    Qt,
    QUrl,
)
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
)

STYLE = """
QWidget {background:#101821;color:#e8eff6;font:14px "Microsoft YaHei UI"}
QFrame#Panel,QWidget#Panel {background:#17232f;border:1px solid #283949;border-radius:10px}
QLabel{background:transparent;border:none}
QLabel#Brand{font:700 22px "Segoe UI";color:#eaf6ff}
QLabel#Title{font-size:25px;font-weight:700}
QLabel#Note{color:#92a9bf;font-size:13px}
QLabel#Value{font:600 24px "Segoe UI";color:#58dacb}
QLabel#Tag{color:#65d7cf;font:600 12px "Segoe UI";letter-spacing:2px}
QPushButton,QComboBox,QSpinBox,QDoubleSpinBox,QLineEdit{background:#203344;border:1px solid #345067;border-radius:6px;padding:7px 11px}
QPushButton:hover{background:#2d495e}
QPushButton#accent{background:#48d6bc;border:1px solid #48d6bc;color:#0b2729;font-weight:700}
QPushButton#accent:hover{background:#7ae9d7}
QPushButton:disabled{color:#788997;background:#203344}
QListWidget{background:transparent;border:none;outline:0}
QListWidget::item{padding:13px 11px;border-radius:6px;color:#a3b9cc;margin:3px 0}
QListWidget::item:selected{background:#16413f;color:#73efda;font-weight:600}
QTableWidget{background:#14202b;alternate-background-color:#162531;border:1px solid #283949;border-radius:7px;selection-background-color:#205057;selection-color:#e6fff9;outline:0}
QHeaderView::section{background:#203040;color:#a7bdd2;padding:9px;border:none;font-size:13px}
QTableCornerButton::section{background:#203040;border:none}
QScrollBar:vertical {background:#13202b;width:10px}
QScrollBar::handle:vertical {background:#375163;min-height:20px;border-radius:4px}
QProgressBar{border:0;background:#26394a;height:10px;border-radius:5px}
QProgressBar::chunk{background:#46cdb7;border-radius:5px}
QPushButton:checked{color:#57dec9;background:#183e41;border-color:#359987}
QPushButton#accent:disabled{background:#26414a;color:#7d959c;border-color:#26414a}
QLineEdit:focus,QComboBox:focus{border-color:#57dec9}
QTableWidget QLineEdit{padding:0;background:#294458}
QTableWidget QComboBox{padding:2px}
QSplitter::handle{background:#2c4657}
QMenu{background:#203344;padding:6px}
QMenu::item{padding:7px 16px}
QMenu::item:selected{background:#215451}
QCheckBox::indicator {width:14px;height:14px;border-radius:3px;border:1px solid #5a738a;background:#1b3041}
QCheckBox::indicator:checked {background:#46cdb7;border:2px solid #95f5e2}
QToolTip {color:#152b36;background:#e5f9f4}
"""


def label(text, style=""):
    v = QLabel(text)
    v.setObjectName(style)
    v.setTextFormat(Qt.PlainText)
    return v


def button(title, fn, accent=False):
    b = QPushButton(title)
    b.setCursor(Qt.PointingHandCursor)
    if accent:
        b.setObjectName("accent")
    b.clicked.connect(lambda: fn())
    return b


def row(layout, *widgets):
    bar = QHBoxLayout()
    for w in widgets:
        if w is None:
            bar.addStretch()
        else:
            bar.addWidget(w)
    layout.addLayout(bar)
    return bar


def combo(values):
    c = QComboBox()
    c.addItems(values)
    return c


def grid(layout, names):
    t = QTableWidget(0, len(names))
    t.setHorizontalHeaderLabels(names)
    t.verticalHeader().hide()
    t.verticalHeader().setDefaultSectionSize(38)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setSelectionMode(QAbstractItemView.SingleSelection)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setWordWrap(False)
    t.setShowGrid(False)
    t.setAlternatingRowColors(True)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
    t.horizontalHeader().setSectionResizeMode(0, QHeaderView.Interactive)
    t.setColumnWidth(0, 302)
    layout.addWidget(t, 1)
    return t


def fill(t, rows):
    t.setRowCount(len(rows))
    for i, values in enumerate(rows):
        for j, v in enumerate(values):
            text = f"{v:.6g}" if isinstance(v, float) else str(v)
            item = QTableWidgetItem(text)
            item.setToolTip(text)
            if j:
                item.setTextAlignment(Qt.AlignCenter)
            if text in ["不一致", "失败", "校验失败"]:
                item.setForeground(QColor("#ffad80"))
            if text in ["通过", "完成", "运行中"]:
                item.setForeground(QColor("#54dcc2"))
            t.setItem(i, j, item)


def stamp():
    return datetime.now().strftime("%Y%m%d_%H%M%S_%f")


def reveal(folder):
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))


class PathLabel(QLabel):
    def setText(self, text):
        self.full_text = text
        self.fit()

    def fit(self):
        super().setText(
            self.fontMetrics().elidedText(
                getattr(self, "full_text", ""), Qt.ElideMiddle, max(0, self.width() - 3)
            )
        )

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit()


def path_label():
    from PySide6.QtWidgets import QSizePolicy

    w = PathLabel()
    w.setObjectName("Note")
    w.setTextFormat(Qt.PlainText)
    w.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
    w.setMinimumWidth(32)
    w.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return w


def show_path(widget, path):
    widget.setText(str(path))
    widget.setToolTip(str(path))


def segmented(layout, options, callback):
    from PySide6.QtWidgets import QButtonGroup

    group = QButtonGroup(layout)
    for i, title in enumerate(options):
        b = button(title, lambda: None)
        b.setCheckable(True)
        b.setChecked(i == 0)
        group.addButton(b, i)
        layout.addWidget(b)
    group.idClicked.connect(callback)
    return group
