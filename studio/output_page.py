"""A single place to locate model batches, solver results and exports."""

from datetime import datetime
from functools import partial

from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import (
    QApplication,
    QHeaderView,
    QLineEdit,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from .cleanup import review_cad
from .outputs import catalog
from .widgets import button, combo, fill, grid, label, reveal, row


def _size(n):
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024 or unit == "GiB":
            return f"{n:.1f} {unit}"
        n /= 1024


class OutputPage(QWidget):
    def __init__(self, host, job_type):
        super().__init__()
        self.host = host
        self.job_type = job_type
        self.reader = None
        self.items = []
        self.visible = []
        self.warning = ""
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(12)
        self.category = combo(
            ["全部类型", "建模", "功率密度", "求解", "后处理", "载荷核对"]
        )
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索镜号、波长、日期或路径")
        self.search.setClearButtonEnabled(True)
        self.count = label("", "Note")
        self.refresh = button("刷新", self.reload)
        row(v, self.category, self.search, self.count, self.refresh)
        self.table = grid(v, ["成果", "类型", "内容", "更新时间 ↓"])
        head = self.table.horizontalHeader()
        head.setSectionResizeMode(0, QHeaderView.Stretch)
        for i, width in [(1, 114), (2, 194), (3, 198)]:
            head.setSectionResizeMode(i, QHeaderView.Interactive)
            self.table.setColumnWidth(i, width)
        self.path = QLineEdit()
        self.path.setReadOnly(True)
        self.path.setPlaceholderText("选中一项即可查看完整路径")
        self.copy = button("复制路径", self.copy_path)
        self.open = button("打开所在目录", self.open_folder, True)
        row(v, self.path, self.copy, self.open)
        self.info = label("", "Note")
        self.info.setWordWrap(True)
        v.addWidget(self.info)
        self.batch = button("查看批次与日志", self.open_batch)
        self.check = button("检查临时文件", self.preview)
        self.analyze = button("分析本机结果", host.show_results)
        row(v, self.batch, self.check, None, self.analyze)
        self.category.currentIndexChanged.connect(self.filter_items)
        self.search.textChanged.connect(self.filter_items)
        self.table.itemSelectionChanged.connect(self.select)
        self.table.cellDoubleClicked.connect(self.open_folder)
        self.select()

    def reload(self):
        # Reading the catalogue is independent of an active modelling job.
        if self.reader:
            return
        self.count.setText("正在查找成果…")
        self.refresh.setEnabled(False)
        self.reader = self.job_type(partial(catalog, self.host.runtime))
        self.reader.signals.result.connect(self.loaded)
        QThreadPool.globalInstance().start(self.reader)

    def loaded(self, data, error):
        self.reader = None
        self.refresh.setEnabled(True)
        if error:
            self.warning = error
        else:
            self.items, self.warning = data
        self.filter_items()

    def filter_items(self):
        old = self.selected()
        category = self.category.currentText()
        term = self.search.text().strip().casefold()
        rows = []
        self.visible = []
        selected = 0
        for item in self.items:
            if self.category.currentIndex() and item.category != category:
                continue
            date = datetime.fromtimestamp(item.modified).strftime("%Y-%m-%d %H:%M:%S")
            values = [item.title, item.category, item.detail, date]
            if term not in " ".join([*values, str(item.path)]).casefold():
                continue
            if old and item.path == old.path:
                selected = len(rows)
            rows.append(values)
            self.visible.append(item)
        self.table.blockSignals(True)
        self.table.clearSelection()
        fill(self.table, rows)
        if rows:
            self.table.selectRow(selected)
        self.table.blockSignals(False)
        self.count.setText(f"{len(rows)} / {len(self.items)} 项")
        self.select()

    def selected(self):
        indices = self.table.selectionModel().selectedRows()
        if indices and indices[0].row() < len(self.visible):
            return self.visible[indices[0].row()]

    def select(self):
        item = self.selected()
        self.path.setText(str(item.path) if item else "")
        self.path.setCursorPosition(0)
        self.path.setToolTip(self.path.text())
        self.open.setEnabled(bool(item))
        self.copy.setEnabled(bool(item))
        self.batch.setVisible(bool(item and item.batch))
        self.check.setVisible(bool(item and item.batch))
        self.analyze.setVisible(bool(item and item.category == "求解"))
        if not self.items:
            message = "还没有成果。完成建模、求解或导出后，回到这里查看。"
        elif not item:
            message = "没有匹配的成果，试试切换到全部类型或清空搜索。"
        elif item.batch:
            message = "新建模型校验后自动清理临时副本。旧批次可先检查再清理，保留模型、日志、断点和失败现场。"
        elif item.category == "求解":
            message = "按队列完成记录列出。分析本机结果时会重新校验断点。请保留原位置以便续算。"
        elif item.category == "后处理":
            if item.path.is_file():
                message = "已单独保存图片。可复制完整文件路径，或双击打开所在目录。"
            else:
                message = "打开目录可查看面形统计表。"
                if "ZIP" in item.detail:
                    message += " 同名 ZIP 在上一级目录。"
        else:
            message = "此处保留各次导出。双击一行可直接打开所在目录。"
        self.info.setText((self.warning + " " + message).strip())

    def copy_path(self):
        QApplication.clipboard().setText(self.path.text())
        self.info.setText("已复制完整路径。")

    def open_folder(self):
        item = self.selected()
        if item and item.path.exists():
            reveal(item.path if item.path.is_dir() else item.path.parent)
        else:
            self.info.setText("文件可能已移走，请刷新列表。")

    def open_batch(self):
        item = self.selected()
        if item and item.batch and item.batch.is_dir():
            reveal(item.batch)

    def preview(self):
        item = self.selected()
        if not item or not item.batch:
            return
        if self.host.models.running:
            self.info.setText("建模正在运行，请等本批结束后再检查。")
            return
        self.host.async_job(
            partial(review_cad, self.host.runtime, item.batch),
            partial(self.confirm, item),
        )

    def confirm(self, item, preview):
        if not preview:
            self.host.msg.setText(
                "本批没有可安全清理的临时目录。失败、未校验及含额外文件的目录已跳过。"
            )
            return
        size = _size(sum(entry[-1] for entry in preview.values()))
        if (
            QMessageBox.question(
                self,
                "清理已完成的建模临时文件",
                f"{item.title}  ·  {item.detail}\n{item.batch}\n\n"
                f"可清理 {len(preview)} 个已完成的临时目录，预计释放 {size}。\n"
                "将归档建模日志，删除脚本副本和临时文件（含临时 SCDOCX）。保留 PMDB、材料、断点和失败现场。\n\n"
                "删除后无法撤销。现在清理吗？",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            != QMessageBox.Yes
        ):
            self.host.msg.setText("已取消，所有文件均保留。")
            return

        def done(removed):
            message = f"已清理 {len(removed)} 个临时目录，跳过 {len(preview) - len(removed)} 个。模型和日志均保留。"
            self.info.setText(message)
            self.host.msg.setText(message)

        self.host.async_job(
            partial(review_cad, self.host.runtime, item.batch, preview), done
        )
