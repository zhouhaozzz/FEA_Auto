from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QFileDialog,
    QHeaderView,
    QLabel,
    QMessageBox,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .figures import (
    PROFILES,
    TRENDS,
    Chart,
    batches,
    condition,
    four_plan,
    render,
    save_chart,
    save_four,
    trend_chart,
    write_image,
)
from .flux import workbook
from .outputs import remember, remember_paths
from .plots import Plot
from .results import AUTO_GROUP, METRICS, check_sources, export_report, scan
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


class PrintPreview(QLabel):
    def __init__(self, data):
        super().__init__()
        self.image = QPixmap()
        self.image.loadFromData(data, "PNG")
        self.setAlignment(Qt.AlignCenter)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.setPixmap(
            self.image.scaled(self.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation)
        )


class ResultsPage(QWidget):
    def __init__(self, host, history):
        super().__init__()
        self.host = host
        self.history = history = host.prefs.path("history", history)
        self.source = (
            host.queue
            if (host.queue / "studio.sqlite3").exists() or not history.is_dir()
            else history
        )
        self.source = host.prefs.path(
            "result_source",
            host.results_root if host.results_root.is_dir() else self.source,
        )
        if not self.source.is_dir() and self.source != host.queue:
            self.source = (
                host.results_root if host.results_root.is_dir() else host.queue
            )
        self.loaded = False
        self.records = []
        self.visible = []
        self.custom = host.prefs.get("post")
        self.dest = Path(self.custom) if self.custom else host.post_root
        self.current_chart = None
        self.beams = host.beams
        self.excel = host.converter.source
        last = host.prefs.path(
            "optical_excel",
            host.prefs.path("workbook", self.excel or host.converter.template),
        )
        if last != self.excel:
            try:
                self.beams = workbook(last)
                self.excel = last
            except Exception:
                self.beams = []
                self.excel = last
                self.host.msg.setText(f"上次光斑表无法打开，请检查 {last}")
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
        self.restore_scope()
        self.history_btn = button("原版历史", lambda: self.set_source(self.history))
        self.history_btn.setVisible(history.is_dir())
        row(
            v,
            button("项目结果", lambda: self.set_source(host.results_root)),
            button("外部目录…", self.choose),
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
        self.filters = [combo([]) for _ in range(4)]
        self.problem = QCheckBox("仅待复核")
        self.problem.toggled.connect(self.filter)
        self.total = label("", "Note")
        self.total.setMinimumWidth(148)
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
        self.view = combo(["面形对比", "去二次面形", "斜率对比", "铜管趋势 · 原版"])
        self.view.setCurrentIndex(3)
        self.trend_metric = combo([METRICS[k] for k in TRENDS])
        self.intersections = QCheckBox("标交点")
        self.intersections.setChecked(True)
        self.intersections.setToolTip(
            "在趋势图和四图中标出前 20 个交点。取消可隐藏密集标注，仍保留可疑点。"
        )
        self.intersections.toggled.connect(self.plot)
        self.view.currentIndexChanged.connect(self.plot)
        self.trend_metric.currentIndexChanged.connect(self.plot)
        self.detail = path_label()
        self.preview = button("大图预览", self.preview_image)
        self.preview.setEnabled(False)
        row(
            vb,
            self.view,
            self.trend_metric,
            self.intersections,
            self.detail,
            self.preview,
            button("同长度对比", self.compare_profiles),
            button("定位文件", self.locate),
        )
        self.chart = Plot()
        vb.addWidget(self.chart, 1)
        split.addWidget(chart)
        split.setSizes([240, 325])
        self.dpi = QSpinBox()
        self.dpi.setRange(72, 1200)
        self.dpi.setValue(300)
        self.dpi.setSuffix(" DPI")
        self.quick = button("保存当前图", self.quick_save, True)
        self.quick.setToolTip("直接保存当前图为 PNG，保留缩放范围")
        self.quick.setEnabled(False)
        self.single = button("另存为…", self.save_image)
        self.single.setEnabled(False)
        self.single.setToolTip("单独保存 PNG、SVG、PDF 或 TIFF，保留当前缩放范围")
        self.four = button("保存原版四图", self.save_batch)
        self.four.setEnabled(False)
        self.collect = QCheckBox("附原数据")
        self.collect.setToolTip("附上筛选出的路径和同名面数据。保留源目录中的文件。")
        self.bundle = QCheckBox("打包 ZIP")
        self.bundle.setToolTip("保存报表时附上当前可见的图，并额外生成 ZIP")
        self.save = button("保存报表", self.export)
        self.save.setEnabled(False)
        self.folder_label = path_label()
        self.open = button("打开目录", lambda: self.host.open_dir(self.dest))
        self.reset = button("按镜号保存", lambda: self.set_dest(None))
        row(
            v,
            self.folder_label,
            button("更改位置", self.choose_dest),
            self.reset,
            self.open,
        )
        self.update_dest()
        row(
            v,
            self.dpi,
            self.quick,
            self.single,
            self.four,
            None,
            self.collect,
            self.bundle,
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

    @property
    def real_excel(self):
        return bool(self.excel and self.excel != self.host.converter.template)

    def restore_scope(self):
        # An example sheet is never an implicit source of physical parameters.
        span = self.host.prefs.get("optical_span", 6) if self.real_excel else 0
        self.scope.blockSignals(True)
        self.scope.setCurrentIndex(span // 2 if span in (0, 2, 4, 6) else 0)
        self.scope.blockSignals(False)
        self.group.setVisible(bool(self.scope.currentIndex()))

    def reset_groups(self):
        self.group.blockSignals(True)
        self.group.clear()
        first = AUTO_GROUP if self.real_excel else "指定参数组"
        self.group.addItems([first] + sorted(set(b.label for b in self.beams)))
        self.group.blockSignals(False)

    def link_excel(self, beams, path):
        self.beams = beams
        self.excel = path
        self.pick.setToolTip(str(path))
        self.reset_groups()
        self.restore_scope()
        if self.scope.currentIndex():
            self.loaded = False
            self.records = []
            self.populate()

    def pick_excel(self):
        f, _ = QFileDialog.getOpenFileName(self, "打开光斑参数", "", "Excel (*.xlsx)")
        if f:
            try:
                self.link_excel(workbook(f), Path(f))
                self.host.prefs.save(optical_excel=Path(f))
                self.reload()
            except Exception as exc:
                self.host.msg.setText(str(exc))

    def choose(self):
        d = self.host.folder("选择结果根目录，可包含多个镜号和子目录", self.source)
        if d:
            self.set_source(d)

    def queue(self):
        self.set_source(self.host.queue)

    def set_source(self, d, *, refresh=True):
        self.source = Path(d)
        self.host.prefs.save(result_source=self.source)
        self.loaded = False
        self.reset_groups()
        if refresh:
            self.reload()

    def change_scope(self, *_):
        self.group.setVisible(bool(self.scope.currentIndex()))
        if self.real_excel:
            self.host.prefs.save(optical_span=2 * self.scope.currentIndex())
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
        if self.source.is_relative_to(self.host.results_root):
            rel = self.source.relative_to(self.host.results_root)
            if rel.name == "path":
                rel = rel.parent
            desc = "项目  /  " + rel.as_posix() if rel.parts else "项目结果"
        elif self.source.is_relative_to(self.history):
            desc = (
                "原版  /  " + self.source.name
                if self.source != self.history
                else "原版历史"
            )
        elif self.source == self.host.queue:
            desc = "本机队列"
        else:
            desc = str(self.source)
        show_path(self.where, desc)
        self.where.setToolTip(str(self.source))
        span = 2 * self.scope.currentIndex()
        if span and not self.real_excel and self.group.currentIndex() <= 0:
            self.chart.empty("请选择光斑参数组。将按镜号筛选，并按波长截取。")
            self.host.msg.setText(
                "当前仅有示例模板。请打开实际光斑 Excel，或明确选择示例参数组。"
            )
            return
        group = self.group.currentText() if span else ""
        self.scope_text += "   " + group if span else ""
        if span and not self.real_excel:
            self.scope_text += "（示例）"
        self.setEnabled(False)
        self.chart.empty("正在读取并校验结果…")
        self.host.async_job(
            partial(
                scan,
                self.source,
                span,
                self.beams,
                group,
                beam_file=self.excel if span else None,
            ),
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
        if not self.real_excel and not self.scope.currentIndex():
            self.host.msg.setText(
                f"全长 · 共 {len(records)} 条，{count} 条待复核。选择实际光斑 Excel 即可按镜号和波长截取。"
            )
            return
        self.host.msg.setText(
            f"{self.scope_text}    {len(records)} 条记录，{count} 条待复核。滚轮缩放，双击图复位。保存当前图会保留缩放。"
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
                    (r.summary + "\n" if r.metrics else "")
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
        self.update_dest()
        self.save.setEnabled(bool(self.visible))
        self.total.setText(
            f"{len(self.visible)}/{len(self.records)} 条  ·  待复核 {sum(bool(r.issue) for r in self.visible)}"
        )
        n = len(batches(self.visible))
        self.four.setEnabled(bool(n))
        self.four.setText("保存原版四图" if n <= 1 else f"批量存图 · {n} 组")
        self.four.setToolTip(
            f"按当前筛选范围分组，保存 {4 * n} 张 PNG。每组包括高度、斜率和两项去二次结果。"
        )
        self.save.setToolTip(
            f"导出筛选的 {len(self.visible)} 条到 {self.dest}，默认只保存 Excel"
        )
        if self.visible:
            first = next(
                (
                    i
                    for i in range(t.rowCount())
                    if self.visible[t.item(i, 0).data(Qt.UserRole)].metrics
                ),
                0,
            )
            t.blockSignals(True)
            t.setCurrentCell(first, 0)
            t.blockSignals(False)
            self.compare()
        else:
            self.plot()

    def selected(self):
        return [
            self.visible[index.data(Qt.UserRole)]
            for index in self.table.selectionModel().selectedRows(0)
        ]

    def compare_profiles(self):
        if self.view.currentIndex() == 3:
            self.view.blockSignals(True)
            self.view.setCurrentIndex(0)
            self.view.blockSignals(False)
        self.compare()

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
            if r.length == ref.length and condition(r) == condition(ref):
                for k in range(t.columnCount()):
                    t.item(j, k).setSelected(True)
        t.blockSignals(False)
        self.plot()

    def locate(self, *_):
        if self.selected():
            reveal(self.selected()[0].file.parent)

    def plot(self, *_):
        selected = self.selected()
        self.current_chart = None
        self.quick.setEnabled(False)
        self.single.setEnabled(False)
        self.preview.setEnabled(False)
        mode = self.view.currentIndex()
        self.trend_metric.setVisible(mode == 3)
        self.intersections.setVisible(mode == 3)
        if not selected:
            show_path(self.detail, "点击表格行查看曲线")
            self.chart.empty("没有选中的结果")
            return
        ref = selected[0]
        if not ref.metrics:
            show_path(self.detail, ref.issue)
            self.chart.empty(ref.issue)
            return
        lines = []
        notes = []
        if mode == 3:
            key = list(TRENDS)[self.trend_metric.currentIndex()]
            rows = batches(self.visible).get(condition(ref), [])
            try:
                self.current_chart = trend_chart(
                    rows, key, self.intersections.isChecked()
                )
            except ValueError as exc:
                self.chart.empty(str(exc))
                show_path(self.detail, str(exc))
                return
            notes.append(
                f"{ref.mirror}  镜长 {ref.mirror_mm:g} mm  ·  中心 S {ref.bounds['center_s_mm']:g} mm"
            )
        else:
            plotted = []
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
                plotted.append(r)
                lines.append((r.title, x, y, np.zeros(len(x), dtype=bool)))
            if any(r.clipped for r in selected):
                notes.insert(0, "光斑超出镜长，已取全长")
            if len(selected) == 1 and ref.metrics:
                notes.append(
                    f"镜长 {ref.mirror_mm:g} mm   ·   范围 {ref.metrics['footprint_mm']:.3g} mm   ·   去二次斜率 {ref.metrics['detrended_nrad']:.4g} nrad"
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
            if len(selected) > 6:
                notes.insert(0, "仅显示前 6 条")
            if len({line[0] for line in lines}) != len(lines):
                lines = [
                    (f"{i + 1}  {name}", *data) for i, (name, *data) in enumerate(lines)
                ]
            if lines:
                label, tag = PROFILES[mode]
                self.current_chart = Chart(
                    f"{ref.mirror}_{tag}.png", label, lines, plotted, False
                )
        if self.current_chart:
            self.chart.show_chart(self.current_chart)
            self.quick.setEnabled(True)
            self.single.setEnabled(True)
            self.preview.setEnabled(True)
        else:
            self.chart.empty("无法绘制，请查看复核说明")
        show_path(self.detail, "    ".join(notes))
        self.detail.setToolTip(ref.title + "\n" + ref.summary)

    def update_dest(self):
        mirrors = {r.mirror for r in self.visible if r.mirror}
        self.dest = Path(self.custom) if self.custom else self.host.post_root
        if not self.custom and len(mirrors) == 1:
            self.dest /= next(iter(mirrors))
        if (
            not self.custom
            and self.source.is_relative_to(self.history)
            and self.host.prefs.get("history")
        ):
            self.dest /= "原版"
        show_path(self.folder_label, "保存到    " + str(self.dest))
        self.reset.setEnabled(bool(self.custom))
        self.open.setToolTip(str(self.dest))
        self.save.setToolTip(f"保存到 {self.dest}")

    def set_dest(self, path):
        self.custom = str(path) if path else None
        self.host.prefs.save(post=self.custom)
        self.update_dest()
        self.host.msg.setText(f"保存位置已记住    {self.dest}")

    def choose_dest(self):
        d = self.host.folder("选择图片和报表的保存位置", self.dest)
        if d:
            self.set_dest(d)

    def quick_save(self):
        chart = self.current_chart
        if self.host.job or not chart or not self.prepare_folder():
            return
        path = self.dest / chart.name
        replace = path.exists()
        if replace and not self.confirm_replace([path]):
            self.host.msg.setText("已取消，原图保留。")
            return
        self.host.async_job(
            partial(
                save_chart,
                chart,
                path,
                self.dpi.value(),
                self.chart.limits(),
                replace=replace,
            ),
            self.saved_images,
        )

    def preview_image(self):
        chart = self.current_chart
        if self.host.job or not chart:
            return
        limits = self.chart.limits()
        dpi = self.dpi.value()

        def show(data):
            win = QDialog(self)
            win.setAttribute(Qt.WA_DeleteOnClose)
            win.setWindowTitle(f"{chart.name}    ·    导出预览")
            win.resize(self.window().size() * 0.86)
            layout = QVBoxLayout(win)
            layout.addWidget(PrintPreview(data), 1)
            row(
                layout,
                label(f"{dpi} DPI    ·    {chart.ylabel}", "Note"),
                None,
                button("关闭", win.close),
                button(
                    "保存当前图…",
                    lambda: self.choose_image(chart, limits, dpi, win),
                    True,
                ),
            )
            win.open()

        self.host.async_job(partial(render, chart, min(300, dpi), limits=limits), show)

    def save_image(self):
        chart = self.current_chart
        if self.host.job or not chart:
            return
        self.choose_image(chart, self.chart.limits(), self.dpi.value())

    def choose_image(self, chart, limits, dpi, preview=None):
        if self.host.job:
            return
        if not self.custom and not self.prepare_folder():
            return
        target, kind = QFileDialog.getSaveFileName(
            preview or self,
            "单独保存当前图",
            str(self.dest / Path(chart.name).stem),
            "PNG (*.png);;SVG (*.svg);;PDF (*.pdf);;TIFF (*.tif *.tiff)",
        )
        if not target:
            return
        path = Path(target)
        if not path.suffix:
            extension = {"SVG": ".svg", "PDF": ".pdf", "TIFF": ".tiff"}.get(
                kind.partition(" ")[0], ".png"
            )
            path = path.with_suffix(extension)
            if path.exists() and not self.confirm_replace([path]):
                return

        def saved(paths):
            if path.parent != self.dest:
                self.set_dest(path.parent)
            self.saved_images(paths)

        if preview:
            preview.accept()
        self.host.async_job(
            partial(save_chart, chart, path, dpi, limits),
            saved,
        )

    def prepare_folder(self):
        try:
            if self.custom and not self.dest.is_dir():
                raise OSError(f"自选目录不可用 {self.dest}")
            self.dest.mkdir(parents=True, exist_ok=True)
            return True
        except OSError as exc:
            self.host.msg.setText(f"请更换保存位置。{exc}")
            return False

    def confirm_replace(self, paths):
        return (
            QMessageBox.question(
                self,
                "替换已有图片",
                f"已存在 {len(paths)} 张同名图片，是否替换？\n"
                + "\n".join(str(p) for p in paths[:4])
                + ("\n…" if len(paths) > 4 else ""),
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            == QMessageBox.Yes
        )

    def save_batch(self):
        if self.host.job or not self.visible or not self.prepare_folder():
            return
        d = self.dest
        try:
            existing = [
                p for p, _ in four_plan(self.visible, d, direct=True) if p.exists()
            ]
        except (ValueError, OSError) as exc:
            self.host.msg.setText(str(exc))
            return
        if existing and not self.confirm_replace(existing):
            self.host.msg.setText("已取消，原图均保留。")
            return
        self.host.async_job(
            partial(
                save_four,
                list(self.visible),
                d,
                self.dpi.value(),
                existing,
                self.intersections.isChecked(),
                direct=True,
            ),
            self.saved_images,
        )

    def saved_images(self, paths):
        self.last = paths[0].parent if len(paths) <= 4 else self.dest
        self.open.setEnabled(True)
        self.open.setToolTip(str(self.last))
        indexed = remember_paths(self.host.runtime, paths)
        note = "" if indexed else "（部分路径未记入导出记录）"
        self.host.msg.setText(
            f"已单独保存 {len(paths)} 张图{note}    {paths[0] if len(paths) == 1 else self.last}"
        )

    def export(self):
        if self.host.job or not self.visible:
            return
        if not self.prepare_folder():
            return
        out = self.dest / ("Report_" + stamp())
        pack = self.bundle.isChecked()
        chart = self.current_chart if pack else None
        limits = self.chart.limits() if chart else None
        dpi = self.dpi.value()
        records, scope, collect = (
            list(self.visible),
            self.scope_text,
            self.collect.isChecked(),
        )

        mirrors = {r.mirror for r in records if r.mirror}
        book = self.dest / (
            (next(iter(mirrors)) + "_" if len(mirrors) == 1 else "") + "面形统计.xlsx"
        )
        simple = not collect and not pack
        replace = book.exists()
        if (
            simple
            and replace
            and QMessageBox.question(
                self,
                "替换报表",
                f"是否替换已有报表？\n{book}",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            != QMessageBox.Yes
        ):
            self.host.msg.setText("已取消，原报表保留。")
            return

        def fn():
            if simple:
                with TemporaryDirectory() as tmp:
                    folder = export_report(records, Path(tmp) / "report", scope)
                    write_image(
                        book, (folder / "面形统计.xlsx").read_bytes(), replace=replace
                    )
                return book
            if chart:
                check_sources(chart.records)
            png = render(chart, dpi, limits=limits) if chart else None
            return export_report(records, out, scope, png, collect, pack)

        def done(path):
            self.last = path.parent if simple else path
            self.open.setEnabled(True)
            note = (
                ""
                if remember(self.host.runtime, path)
                else "（自选路径未记入导出记录）"
            )
            self.open.setToolTip(str(path))
            self.host.msg.setText(
                f"已保存报表与压缩包{note}    {path}.zip"
                if pack
                else f"已保存报表{note}    {path if simple else path / '面形统计.xlsx'}"
            )

        self.save.setEnabled(False)
        self.host.async_job(fn, done, lambda: self.save.setEnabled(bool(self.visible)))
