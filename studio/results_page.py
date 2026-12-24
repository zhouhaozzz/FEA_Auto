from functools import partial
from io import BytesIO
from pathlib import Path

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFileDialog,
    QHeaderView,
    QSplitter,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .flux import workbook
from .outputs import destination, remember
from .plots import Plot
from .results import METRICS, export_report, groups, scan
from .widgets import (
    button,
    combo,
    grid,
    label,
    path_label,
    reveal,
    row,
    show_path,
    stamp,
)


class ResultsPage(QWidget):
    def __init__(self, host, history):
        super().__init__()
        self.host = host
        self.history = history
        self.source = (
            host.queue
            if (host.queue / "studio.sqlite3").exists() or not history.is_dir()
            else history
        )
        self.loaded = False
        self.records = []
        self.visible = []
        self.dest = destination(host.runtime, "后处理")
        self.beams = host.beams
        self.excel = host.converter.source
        self.setAcceptDrops(True)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(9)
        self.where = path_label()
        self.scope = combo(["全长", "2σ 光斑", "4σ 光斑", "6σ 光斑"])
        self.group = combo([])
        self.group.setMinimumWidth(146)
        self.pick = button("光斑 Excel", self.pick_excel)
        self.pick.setToolTip(str(self.excel))
        self.reset_groups()
        self.history_btn = button("历史副本", lambda: self.set_source(self.history))
        self.history_btn.setVisible(history.is_dir())
        row(
            v,
            button("打开结果目录", self.choose),
            button("本机任务", self.queue),
            self.history_btn,
            button("刷新", self.reload),
            self.where,
            self.scope,
            self.group,
            self.pick,
        )
        self.scope.currentIndexChanged.connect(self.change_scope)
        self.group.currentIndexChanged.connect(self.reload)
        self.group.hide()
        self.pick.hide()
        self.filters = [combo([]) for _ in range(4)]
        self.problem = QCheckBox("仅待复核")
        self.problem.toggled.connect(self.filter)
        self.total = label("", "Note")
        row(
            v,
            *self.filters,
            self.problem,
            button("重置", self.clear_filters),
            None,
            self.total,
        )
        for f in self.filters:
            f.currentIndexChanged.connect(self.filter)
        split = QSplitter(Qt.Vertical)
        split.setChildrenCollapsible(False)
        v.addWidget(split, 1)
        top = QWidget()
        vt = QVBoxLayout(top)
        vt.setContentsMargins(0, 0, 0, 5)
        self.table = grid(
            vt,
            [
                "镜号",
                "波长 nm",
                "水温 °C",
                "铜管 mm",
                "高度 σ nm",
                "斜率 nrad",
                "PV nm",
                "去二次 nm",
                "半径 km",
                "状态",
            ],
        )
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.verticalHeader().setDefaultSectionSize(30)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.horizontalHeader().setMinimumSectionSize(72)
        self.table.setMinimumHeight(128)
        self.table.itemSelectionChanged.connect(self.plot)
        self.table.cellDoubleClicked.connect(self.locate)
        self.table.sortItems(3, Qt.AscendingOrder)
        split.addWidget(top)
        chart = QWidget()
        vb = QVBoxLayout(chart)
        vb.setContentsMargins(0, 7, 0, 0)
        self.view = combo(["面形对比", "去二次面形", "斜率对比", "铜管长度趋势"])
        self.trend_metric = combo(list(METRICS.values())[:6])
        self.trend_metric.hide()
        self.view.currentIndexChanged.connect(self.plot)
        self.trend_metric.currentIndexChanged.connect(self.plot)
        self.detail = path_label()
        row(
            vb,
            self.view,
            self.trend_metric,
            self.detail,
            button("同长度对比", self.compare),
            button("定位文件", self.locate),
        )
        self.chart = Plot()
        vb.addWidget(self.chart, 1)
        split.addWidget(chart)
        split.setSizes([240, 325])
        self.collect = QCheckBox("附带原始数据")
        self.collect.setToolTip("附上筛选出的路径和同名面数据。保留源目录中的文件。")
        self.save = button("导出报表与图", self.export, True)
        self.save.setEnabled(False)
        self.open = button("打开导出目录", lambda: reveal(self.last))
        self.open.setEnabled(False)
        self.save_note = path_label()
        row(
            v,
            self.collect,
            self.save_note,
            button("更改保存位置", self.choose_dest),
            self.open,
            self.save,
        )
        self.chart.empty("打开历史结果文件夹，或查看已完成的本机任务")

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        f = Path(event.mimeData().urls()[0].toLocalFile())
        if f.is_dir():
            self.set_source(f)

    def reset_groups(self):
        self.group.blockSignals(True)
        self.group.clear()
        self.group.addItems(["指定参数组"] + sorted(set(b.label for b in self.beams)))
        self.group.blockSignals(False)

    def link_excel(self, beams, path):
        self.beams = beams
        self.excel = path
        self.pick.setToolTip(str(path))
        self.reset_groups()
        if self.scope.currentIndex():
            self.loaded = False
            self.records = []
            self.populate()

    def pick_excel(self):
        f, _ = QFileDialog.getOpenFileName(self, "打开光斑参数", "", "Excel (*.xlsx)")
        if f:
            try:
                self.link_excel(workbook(f), Path(f))
                self.reload()
            except Exception as exc:
                self.host.msg.setText(str(exc))

    def choose(self):
        d = self.host.folder("选择结果根目录，可包含多个镜号和子目录", self.source)
        if d:
            self.set_source(d)

    def queue(self):
        self.set_source(self.host.queue)

    def set_source(self, d):
        self.source = d
        self.scope.blockSignals(True)
        self.scope.setCurrentIndex(0)
        self.scope.blockSignals(False)
        self.change_scope()

    def change_scope(self, *_):
        use = bool(self.scope.currentIndex())
        self.group.setVisible(use)
        self.pick.setVisible(use)
        self.reload()

    def reload(self, *_):
        if self.host.job:
            self.loaded = False
            self.records = []
            self.populate()
            self.host.msg.setText("请等当前操作结束，再刷新数据")
            return
        self.records = []
        self.loaded = False
        self.populate()
        self.scope_text = self.scope.currentText()
        desc = (
            "本机队列"
            if self.source == self.host.queue
            else "历史副本"
            if self.source == self.history
            else self.source.name
        )
        show_path(
            self.where,
            desc if self.scope.currentIndex() else desc + "   ·   " + str(self.source),
        )
        self.where.setToolTip(str(self.source))
        span = 2 * self.scope.currentIndex()
        if span and self.group.currentIndex() <= 0:
            self.chart.empty("请选择光斑参数组。将按镜号筛选，并按波长截取。")
            self.host.msg.setText("请确认频率和镜号，光斑取自所选参数组。")
            return
        group = self.group.currentText() if span else ""
        self.scope_text += "   " + group if span else ""
        self.setEnabled(False)
        self.chart.empty("正在读取并校验结果…")
        self.host.async_job(
            partial(scan, self.source, span, self.beams, group),
            self.finish,
            lambda: self.setEnabled(True),
        )

    def finish(self, records):
        self.loaded = True
        self.records = records
        self.populate()
        if not records:
            self.chart.empty(
                "这里还没有可读结果。打开包含 *_path.txt 的文件夹，支持多层子目录。"
            )
        count = sum(bool(r.issue) for r in records)
        self.host.msg.setText(
            f"{self.scope_text}    {len(records)} 条记录，{count} 条待复核。双击表格可打开原目录，按 Ctrl 多选对比。"
        )

    def populate(self):
        for i, (key, title, unit) in enumerate(
            [
                ("mirror", "全部镜号", ""),
                ("wave", "全部波长", " nm"),
                ("temp", "全部水温", " °C"),
                ("length", "全部铜管", " mm"),
            ]
        ):
            f = self.filters[i]
            f.blockSignals(True)
            f.clear()
            f.addItem(title, None)
            for n in sorted(
                {
                    getattr(r, key)
                    for r in self.records
                    if getattr(r, key) not in (None, "")
                }
            ):
                f.addItem((f"{n:g}" if isinstance(n, float) else n) + unit, n)
            f.blockSignals(False)
        self.clear_filters()

    def clear_filters(self):
        for f in [*self.filters, self.problem]:
            f.blockSignals(True)
        for f in self.filters:
            f.setCurrentIndex(0)
        self.problem.setChecked(False)
        for f in [*self.filters, self.problem]:
            f.blockSignals(False)
        self.filter()

    def filter(self, *_):
        self.visible = [
            r
            for r in self.records
            if (not self.problem.isChecked() or r.issue)
            and all(
                f.currentIndex() <= 0 or f.currentData() == v
                for f, v in zip(self.filters, [r.mirror, r.wave, r.temp, r.length])
            )
        ]
        t = self.table
        t.blockSignals(True)
        t.setSortingEnabled(False)
        t.setRowCount(0)
        t.setRowCount(len(self.visible))
        for i, r in enumerate(self.visible):
            values = [
                r.mirror,
                r.wave,
                r.temp,
                r.length,
                *[
                    r.metrics.get(key)
                    for key in (
                        "height_nm",
                        "slope_nrad",
                        "PV_nm",
                        "detrended_nm",
                        "radius_km",
                    )
                ],
                "待复核" if r.issue else "已检查" if r.checked else "样本少",
            ]
            for j, v in enumerate(values):
                item = QTableWidgetItem()
                item.setData(
                    Qt.DisplayRole,
                    float(f"{v:.7g}")
                    if isinstance(v, float)
                    else v
                    if v not in (None, "")
                    else "—",
                )
                item.setTextAlignment(Qt.AlignCenter)
                item.setData(Qt.UserRole, i)
                if j == 9:
                    item.setForeground(
                        QColor(
                            "#ffb581"
                            if r.issue
                            else "#58dacb"
                            if r.checked
                            else "#92a9bf"
                        )
                    )
                item.setToolTip(
                    (
                        f"镜长 {r.mirror_mm:g} mm    实际范围 {r.metrics['footprint_mm']:.5g} mm\n"
                        if r.mirror_mm and r.metrics
                        else ""
                    )
                    + (
                        r.issue
                        or (
                            "已检查局部突变"
                            if r.checked
                            else "同工况至少需要 4 个长度才能判断突变"
                        )
                    )
                    + "\n"
                    + str(r.file)
                )
                t.setItem(i, j, item)
        t.setSortingEnabled(True)
        t.blockSignals(False)
        self.save.setEnabled(bool(self.visible))
        self.total.setText(
            f"{len(self.visible)} / {len(self.records)} 条   ·   待复核 {sum(bool(r.issue) for r in self.visible)}"
        )
        show_path(
            self.save_note, f"导出筛选的 {len(self.visible)} 条  ·  Excel、当前图和 ZIP"
        )
        if self.visible:
            t.setCurrentCell(0, 0)
            self.compare()
        else:
            self.plot()

    def selected(self):
        return [
            self.visible[index.data(Qt.UserRole)]
            for index in self.table.selectionModel().selectedRows(0)
        ]

    def compare(self):
        t = self.table
        i = t.currentRow()
        if i < 0:
            return
        ref = self.visible[t.item(i, 0).data(Qt.UserRole)]
        t.blockSignals(True)
        t.clearSelection()
        for j in range(t.rowCount()):
            r = self.visible[t.item(j, 0).data(Qt.UserRole)]
            if (r.mirror, r.temp, r.length, r.mirror_mm) == (
                ref.mirror,
                ref.temp,
                ref.length,
                ref.mirror_mm,
            ):
                for k in range(t.columnCount()):
                    t.item(j, k).setSelected(True)
        t.blockSignals(False)
        self.plot()

    def locate(self, *_):
        if self.selected():
            reveal(self.selected()[0].file.parent)

    def plot(self, *_):
        selected = self.selected()
        mode = self.view.currentIndex()
        self.trend_metric.setVisible(mode == 3)
        if not selected:
            show_path(self.detail, "点击表格行查看曲线")
            self.chart.empty("没有选中的结果")
            return
        ref = selected[0]
        lines = []
        notes = []
        if mode == 3:
            key = list(METRICS)[self.trend_metric.currentIndex()]
            unit = METRICS[key].split()[-1]
            for items in groups(self.visible):
                first = items[0]
                if (
                    first.mirror != ref.mirror
                    or first.temp != ref.temp
                    or first.mirror_mm != ref.mirror_mm
                ):
                    continue
                points = [
                    (r.length, r.metrics[key])
                    for r in items
                    if r.metrics[key] is not None
                ]
                if len(set(p[0] for p in points)) != len(points) or len(points) < 2:
                    continue
                x, y = np.array(points).T
                lines.append((f"{first.wave:g} nm  {first.group[-12:]}", x, y))
            notes.append(f"{ref.mirror}   {ref.temp} °C   ·   筛选范围内各长度")
        else:
            unit = "nrad" if mode == 2 else "nm"
            for r in selected[:6]:
                if r.issue:
                    notes.append(r.issue)
                if not r.metrics:
                    continue
                try:
                    x, y, residual = r.curve()
                except (OSError, ValueError) as exc:
                    notes.append(str(exc))
                    continue
                if mode == 1:
                    y = residual
                if mode == 2:
                    y = np.diff(y) * 1000 / np.diff(x)
                    x = (x[1:] + x[:-1]) / 2
                lines.append((r.title, x, y))
            if any(r.clipped for r in selected):
                notes.insert(0, "光斑超出镜长，已取全长")
            if len(selected) == 1 and ref.metrics:
                notes.append(
                    f"范围 {ref.metrics['footprint_mm']:.3g} mm   ·   去二次斜率 {ref.metrics['detrended_nrad']:.4g} nrad"
                )
            else:
                lengths = {r.mirror_mm for r in selected if r.mirror_mm}
                suffix = (
                    f"镜长 {next(iter(lengths)):g} mm"
                    if len(lengths) == 1
                    else "多种镜长"
                )
                notes.append(
                    f"选中 {len(selected)} 条   ·   {suffix}   ·   镜面中心为零"
                )
        if len(lines) > 6 or (mode != 3 and len(selected) > 6):
            notes.insert(0, "仅显示前 6 条")
        if not lines:
            self.chart.empty(
                "趋势需要同镜号、同波长和水温下至少两个不同长度"
                if mode == 3
                else "无法绘制，请查看复核说明"
            )
        else:
            if len(set(r[0] for r in lines)) != len(lines):
                lines = [
                    (f"{i + 1}  {name}", x, y) for i, (name, x, y) in enumerate(lines)
                ]
            self.chart.curves(lines[:6], unit, mode == 3)
        show_path(self.detail, "    ".join(notes))

    def choose_dest(self):
        d = self.host.folder("每次导出新建独立报告目录", self.dest)
        if d:
            self.dest = d
            self.host.msg.setText(f"将保存至 {d}")

    def export(self):
        if self.host.job or not self.visible:
            return
        out = self.dest / ("Report_" + stamp())
        buf = BytesIO()
        if self.chart.series:
            self.chart.figure.savefig(buf, format="png", dpi=200)
        fn = partial(
            export_report,
            list(self.visible),
            out,
            self.scope_text,
            buf.getvalue(),
            self.collect.isChecked(),
        )

        def done(path):
            self.last = path
            self.open.setEnabled(True)
            note = "" if remember(self.host.runtime, path) else "（自选路径未记入成果中心）"
            self.host.msg.setText(f"已保存报表与压缩包{note}    {path}.zip")

        self.save.setEnabled(False)
        self.host.async_job(fn, done, lambda: self.save.setEnabled(bool(self.visible)))
