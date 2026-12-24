"""Actionable project overview. Internal work folders live in the maintenance tab."""

import re
from collections import Counter, defaultdict

from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .archive import publish
from .solver import LOAD
from .widgets import (
    button,
    combo,
    fill,
    grid,
    label,
    path_label,
    row,
    segmented,
    show_path,
)


def historical(root):
    entries = defaultdict(list)
    if root and root.is_dir():
        for folder in root.iterdir():
            match = re.fullmatch(r"(M\d+)(?:[ _].*)?", folder.name)
            if match and folder.is_dir():
                entries[match[1]].append(folder)
    return entries


def inventory(files, history=None):
    models = Counter(
        p.name.split("_")[0] for p in (files / "Model").glob("*.pmdb") if p.is_file()
    )
    loads = defaultdict(list)
    for p in (files / "Heatload").glob("*.txt"):
        if m := LOAD.match(p.name):
            loads[m[3]].append(m[2])
    root = files / "结果"
    mirrors = (
        set(models)
        | set(loads)
        | set(history or {})
        | {p.name for p in root.glob("M*") if p.is_dir()}
    )
    rows = []
    for m in sorted(
        (m for m in mirrors if re.fullmatch(r"M\d+", m)), key=lambda m: int(m[1:])
    ):
        d = root / m
        waves = sorted(set(loads[m]), key=lambda s: float(s[:-2]))
        counts = [
            sum(1 for f in d.rglob(pattern) if f.is_file())
            for pattern in ("*_temperature.txt", "*_path.txt", "*_face.txt")
        ]
        row = [
            m,
            models[m],
            len(loads[m]),
            "  /  ".join(w.replace("nm", "") for w in waves) or "—",
            *counts,
        ]
        if history:
            row.append(
                sum(
                    1
                    for folder in history.get(m, [])
                    for _ in folder.rglob("*_path.txt")
                )
            )
        rows.append(row)
    return rows


class ProjectPage(QWidget):
    def __init__(self, host, history):
        super().__init__()
        self.host = host
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(12)
        top = QHBoxLayout()
        v.addLayout(top)
        self.tabs = segmented(top, ["按镜号查看", "导出记录与维护"], self.switch)
        top.addStretch()
        self.link = button("关联原版结果", self.link_history)
        top.addWidget(self.link)
        top.addWidget(button("导入到项目", host.choose_files))
        self.refresh = button("刷新", self.reload)
        top.addWidget(self.refresh)
        self.stack = QStackedWidget()
        v.addWidget(self.stack, 1)
        page = QWidget()
        self.stack.addWidget(page)
        self.stack.addWidget(history)
        box = QVBoxLayout(page)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(12)
        self.path = path_label()
        show_path(self.path, host.files)
        row(box, label("项目目录", "Note"), self.path)
        self.models = button("模型库", lambda: host.open_dir(host.files / "Model"))
        self.heats = button("热载库", lambda: host.open_dir(host.files / "Heatload"))
        self.post = button("后处理目录", self.open_post)
        self.destination = button("更改保存位置", self.choose_post)
        row(
            box,
            self.models,
            self.heats,
            button("全部结果", lambda: host.open_dir(host.results_root)),
            None,
            self.post,
            self.destination,
        )
        self.table = grid(
            box,
            [
                "镜号",
                "模型",
                "热载荷",
                "波长 / nm",
                "新版温度",
                "新版路径",
                "新版面数据",
                "原版路径",
            ],
        )
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Interactive)
        self.table.setColumnWidth(3, 213)
        self.table.verticalHeader().setDefaultSectionSize(39)
        self.table.itemSelectionChanged.connect(self.select)
        self.table.cellDoubleClicked.connect(self.open_mirror)
        self.where = path_label()
        self.config = combo([])
        self.config.currentIndexChanged.connect(self.detail)
        self.repair = button("补齐已算结果", self.recover)
        self.repair.setToolTip(
            "从已校验的本机断点恢复缺失文件，保留已修改的文件。不会启动求解。"
        )
        row(box, self.where, self.config, self.repair)
        self.open_button = button("打开结果", self.open_mirror)
        self.solve = button("查看模型", self.view_models)
        self.analysis = button("分析此镜", self.analyze, True)
        self.legacy = button("分析原版", self.analyze_legacy)
        self.history = {}
        self.buttons = {
            n: button(t, lambda n=n: host.open_dir(self.folder / n))
            for n, t in [("Thermal", "温度场"), ("path", "路径"), ("face", "面数据")]
        }
        row(
            box,
            self.solve,
            self.open_button,
            *self.buttons.values(),
            None,
            self.legacy,
            self.analysis,
        )
        self.mirror = None
        self.select()

    def switch(self, index):
        self.stack.setCurrentIndex(index)
        self.refresh.setVisible(index == 0)
        self.reload()

    def reload(self):
        if self.stack.currentIndex():
            self.host.outputs.reload()
            return
        history = self.host.results.history
        self.link.setToolTip(
            f"关联原版结果根目录，按镜号读取，不会改写原文件。\n{history}"
        )
        self.history = historical(history)
        self.table.setColumnHidden(7, not bool(self.history))
        rows = inventory(self.host.files, self.history)
        self.models.setText(f"模型库   {sum(r[1] for r in rows)}")
        self.heats.setText(f"热载库   {sum(r[2] for r in rows)}")
        old = self.mirror or self.host.saved_plan.get("mirror")
        self.table.blockSignals(True)
        self.table.clearSelection()
        fill(self.table, rows)
        if rows:
            initial = next((i for i, r in enumerate(rows) if r[5]), 0)
            self.table.selectRow(
                next((i for i, r in enumerate(rows) if r[0] == old), initial)
            )
        self.table.blockSignals(False)
        self.select()

    def select(self):
        selected = self.table.selectionModel().selectedRows()
        self.mirror = self.table.item(selected[0].row(), 0).text() if selected else None
        self.config.blockSignals(True)
        self.config.clear()
        if self.mirror:
            d = self.host.results_root / self.mirror
            self.config.addItem("主工况", d)
            for p in sorted(d.glob("工况 *")):
                if p.is_dir():
                    self.config.addItem(p.name, p)
        self.config.blockSignals(False)
        self.config.setVisible(self.config.count() > 1)
        self.detail()

    def choose_post(self):
        self.host.results.choose_dest()
        self.post.setToolTip(str(self.post_folder()))

    def post_folder(self):
        if self.host.results.custom:
            return self.host.results.dest
        return self.host.post_root / self.mirror if self.mirror else self.host.post_root

    def open_post(self):
        self.host.open_dir(self.post_folder())

    def detail(self, *_):
        self.post.setToolTip(str(self.post_folder()))
        self.folder = self.config.currentData()
        self.legacy.setVisible(bool(self.history))
        self.legacy.setEnabled(bool(self.history.get(self.mirror)))
        self.legacy.setToolTip(
            "\n".join(str(p) for p in self.history.get(self.mirror, []))
        )
        selected = self.table.selectionModel().selectedRows()
        self.solve.setEnabled(
            bool(selected and self.table.item(selected[0].row(), 1).text() != "0")
        )
        self.open_button.setEnabled(bool(self.folder and self.folder.is_dir()))
        for n, b in self.buttons.items():
            b.setEnabled(bool(self.folder and (self.folder / n).is_dir()))
        self.analysis.setEnabled(self.buttons["path"].isEnabled())
        show_path(
            self.where,
            "可导入现有 Files 目录，或从建模和转换开始。"
            if not self.mirror
            else self.folder
            if self.open_button.isEnabled()
            else self.history[self.mirror][0]
            if self.history.get(self.mirror)
            else f"{self.mirror}    暂无已整理的结果",
        )

    def open_mirror(self, *_):
        if self.open_button.isEnabled():
            self.host.open_dir(self.folder)
        elif self.history.get(self.mirror):
            self.analyze_legacy()
        elif self.solve.isEnabled():
            self.view_models()

    def link_history(self):
        results = self.host.results
        root = self.host.folder(
            "选择含 M1、M2 或 M1 SASE 等镜号子目录的原版结果根目录", results.history
        )
        if root:
            if not historical(root):
                self.host.msg.setText(
                    "未找到镜号子目录。请选择上一级目录，单个文件夹可用后处理的外部目录打开。"
                )
                return
            self.host.prefs.save(history=root)
            results.history = root
            results.history_btn.setVisible(True)
            self.reload()
            self.host.msg.setText(f"已关联原版结果    {root}")

    def analyze_legacy(self):
        paths = self.history.get(self.mirror, [])
        if len(paths) == 1:
            self.host.analyze(paths[0])
        elif paths:
            from PySide6.QtWidgets import QInputDialog

            name, ok = QInputDialog.getItem(
                self, "原版结果", "选择分组", [p.name for p in paths], editable=False
            )
            if ok:
                self.host.analyze(self.host.results.history / name)

    def view_models(self):
        self.host.match.setChecked(False)
        self.host.select_models(None, self.mirror)
        self.host.nav.setCurrentRow(2)

    def analyze(self):
        self.host.analyze(self.folder / "path")

    def recover(self):
        def done(result):
            n, errors = result
            self.reload()
            self.host.msg.setText(
                f"已核对 {n} 个工况。"
                + (
                    f"{len(errors)} 项需处理，{errors[0]}"
                    if errors
                    else "已补齐缺失结果，未启动求解。"
                )
            )

        if not self.host.job:
            self.host.async_job(
                lambda: publish(self.host.queue, self.host.results_root), done
            )
            self.host.msg.setText("正在校验本机断点并整理文件，大批次可能需要几分钟…")
