"""Excel / parameter / sampled map to solver-ready power density."""

import re
import shutil
from functools import partial
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .flux import (
    Beam,
    audit,
    export,
    header_units,
    import_grid,
    integrate,
    workbook,
    write_grid,
)
from .library import convert_into
from .outputs import remember, remember_paths
from .plots import Plot
from .widgets import (
    button,
    combo,
    fill,
    grid,
    label,
    path_label,
    reveal,
    row,
    segmented,
    show_path,
    stamp,
)


def convert_map(g, name, dest, csv):
    if (
        not re.fullmatch(r"[\w .()-]+", name)
        or name.strip(" .") != name
        or Path(name).is_reserved()
    ):
        raise ValueError("请填写有效的输出文件名，不用输入扩展名")
    dest.mkdir(parents=True, exist_ok=False)
    file = dest / (name + (".csv" if csv else ".txt"))
    write_grid(file, g, f"X / mm    Y / mm    {len(g[0])} x {len(g[1])}", csv)
    return [[file.name, None, integrate(g), float(g[2].max())]]


class Converter(QWidget):
    def __init__(self, host, template, standalone):
        super().__init__()
        self.host = host
        self.template = template
        self.standalone = standalone
        self.dest = host.prefs.path("conversion", host.files / "Heatload")
        self.out = None
        self.source = None
        self.mapfile = None
        self.mapdata = None
        self.beams = []
        self.host.beams = []
        self.setAcceptDrops(True)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(10)
        tabs = QHBoxLayout()
        v.addLayout(tabs)
        self.mode = segmented(
            tabs, ["Excel 批量转换", "手动输入", "已有分布 TXT / CSV"], self.switch
        )
        tabs.addStretch()
        self.span = combo(["2σ   (±1σ)", "4σ   (±2σ)", "6σ   (±3σ)"])
        self.equal = QCheckBox("等比例坐标")
        self.equal.setToolTip(
            "等比例显示时每毫米占相同像素，长镜上的光斑会更窄。PNG 采用各轴独立缩放，标出真实坐标。"
        )
        self.equal.toggled.connect(self.preview)
        self.span.setCurrentIndex(2)
        self.span.currentIndexChanged.connect(self.preview)
        self.range_label = label("光斑范围")
        tabs.addWidget(self.range_label)
        tabs.addWidget(self.span)
        tabs.addWidget(self.equal)
        split = QSplitter(Qt.Vertical)
        split.setChildrenCollapsible(False)
        v.addWidget(split, 1)
        self.pages = QStackedWidget()
        split.addWidget(self.pages)

        def pane():
            w = QWidget()
            self.pages.addWidget(w)
            box = QVBoxLayout(w)
            box.setContentsMargins(0, 0, 0, 6)
            return box

        box = pane()
        self.src = path_label()
        self.select = combo(["转换全部", "仅选中行"])
        self.select.currentIndexChanged.connect(self.preview)
        row(
            box,
            button("打开 Excel", self.pick_excel),
            self.src,
            button("另存模板", self.save_template),
            self.select,
        )
        self.table = grid(
            box, ["分组", "波长 / nm", "σx / mm", "σy / mm", "吸收功率 / W"]
        )
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.verticalHeader().setDefaultSectionSize(30)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.itemSelectionChanged.connect(self.preview)
        self.table.currentCellChanged.connect(self.preview)
        self.table.cellDoubleClicked.connect(self.edit_selected)
        box = pane()
        box.addWidget(
            label("输入高斯光斑参数。σ 是标准差，功率填整个光斑的吸收功率。", "Note")
        )
        form = QHBoxLayout()
        box.addLayout(form)
        self.fields = []
        for pairs in [
            [("分组", "M1 SASE_10k"), ("波长 / nm", "50")],
            [("σx / mm", "57.7"), ("σy / mm", "2.5")],
            [("吸收功率 / W", "0.805"), ("文件序号", "1")],
        ]:
            part = QFormLayout()
            for title, val in pairs:
                e = QLineEdit(val)
                e.textChanged.connect(self.preview)
                part.addRow(title, e)
                self.fields.append(e)
            form.addLayout(part)
        row(
            box,
            button("带入 Excel 当前行", self.edit_selected),
            label("可修改参数再转换，原 Excel 不会被改写。", "Note"),
            None,
        )
        box.addStretch()
        box = pane()
        self.mapsrc = path_label()
        row(box, button("打开 TXT / CSV", self.pick_map), self.mapsrc)
        self.units = combo(["mm", "m", "µm", "cm"])
        self.qunits = combo(["W/mm²", "W/m²", "W/cm²", "mW/mm²"])
        self.swap = QCheckBox("交换 X、Y")
        self.mapname = QLineEdit()
        self.mapname.setPlaceholderText("不含扩展名")
        row(
            box,
            label("原坐标"),
            self.units,
            label("原密度"),
            self.qunits,
            self.swap,
            label("输出名"),
            self.mapname,
        )
        box.addWidget(
            label(
                "输入三列 X、Y、功率密度，支持乱序完整矩形网格。请核对输入单位，输出统一为 mm 和 W/mm²。",
                "Note",
            )
        )
        box.addStretch()
        for e in [self.units, self.qunits]:
            e.currentIndexChanged.connect(self.read_map)
        self.swap.toggled.connect(self.read_map)
        self.mapname.textChanged.connect(self.preview)
        self.pages.setMinimumHeight(164)
        bottom = QWidget()
        vb = QVBoxLayout(bottom)
        vb.setContentsMargins(0, 6, 0, 0)
        self.metrics = label("")
        vb.addWidget(self.metrics)
        self.plot = Plot()
        vb.addWidget(self.plot, 1)
        split.addWidget(bottom)
        self.split = split
        split.setSizes([215, 305])
        self.layout_choice = combo(
            ["ANSYS  ·  三列 TXT + PNG", "原版分目录  ·  TXT + PNG", "带表头 CSV + PNG"]
        )
        self.layout_choice.currentIndexChanged.connect(self.preview)
        self.where = path_label()
        self.change = button("更改目录", self.choose_dest)
        self.reset = button("用热载库", lambda: self.set_dest(host.files / "Heatload"))
        self.inspect = button("核对已有载荷", self.check)
        row(v, self.layout_choice, self.where, self.change, self.reset, self.inspect)
        self.openout = button("打开输出", lambda: reveal(self.out))
        self.send = button("用于求解", self.use)
        self.send.setVisible(not standalone)
        self.send.setEnabled(False)
        self.openout.setEnabled(False)
        self.go = button("开始转换", self.generate, True)
        self.hint = path_label()
        row(v, self.hint, self.openout, self.send, self.go)
        show_path(self.where, "保存到  " + str(self.dest))
        last = host.prefs.path("workbook", template)
        if not last.is_file():
            last = template
        self.set_excel(last, example=last == template)
        self.switch(0)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        path = Path(event.mimeData().urls()[0].toLocalFile())
        if path.suffix.lower() == ".xlsx":
            self.mode.button(0).click()
            self.set_excel(path)
        elif path.suffix.lower() in (".txt", ".csv"):
            self.mode.button(2).click()
            self.load_map(path)
        else:
            self.host.msg.setText("请拖入一个 .xlsx、.txt 或 .csv 文件")

    def edit_selected(self, *_):
        if not self.beams or self.table.currentRow() < 0:
            return
        beam = self.beams[self.table.currentRow()]
        for w, x in zip(
            self.fields,
            [beam.label, beam.nm, beam.sx, beam.sy, beam.watts, beam.column],
        ):
            w.blockSignals(True)
            w.setText(str(x))
            w.blockSignals(False)
        self.mode.button(1).click()

    def switch(self, i):
        self.pages.setCurrentIndex(i)
        if hasattr(self, "split"):
            self.split.setSizes([224, 312] if i == 0 else [164, 372])
        self.inspect.setVisible(i == 0)
        self.span.setVisible(i != 2)
        self.range_label.setVisible(i != 2)
        self.layout_choice.model().item(1).setEnabled(i != 2)
        if i == 2 and self.layout_choice.currentIndex() == 1:
            self.layout_choice.setCurrentIndex(0)
        self.preview()

    def pick_excel(self):
        f, _ = QFileDialog.getOpenFileName(self, "选择参数表", "", "Excel (*.xlsx)")
        if f:
            self.set_excel(Path(f))

    def set_excel(self, path, example=False):
        try:
            self.beams = workbook(path)
        except Exception as exc:
            self.beams = []
            self.host.beams = []
            if hasattr(self.host, "results"):
                self.host.results.link_excel([], path)
            self.table.setRowCount(0)
            show_path(self.src, str(exc))
            self.host.msg.setText(str(exc))
            self.preview()
            return
        self.source = path
        if not example:
            self.host.prefs.save(workbook=path, optical_excel=None)
        self.host.beams = self.beams
        if hasattr(self.host, "results"):
            self.host.results.link_excel(self.beams, path)
        show_path(
            self.src,
            ("模板预览  ·  " if example else "")
            + path.name
            + f"   /   {len(self.beams)} 组   ·   可拖入文件",
        )
        self.src.setToolTip(str(path))
        self.table.blockSignals(True)
        fill(self.table, [[b.label, b.nm, b.sx, b.sy, b.watts] for b in self.beams])
        self.table.setCurrentCell(0, 0)
        self.table.blockSignals(False)
        self.preview()

    def save_template(self):
        f, _ = QFileDialog.getSaveFileName(
            self, "另存为参数模板", "参数模板.xlsx", "Excel (*.xlsx)"
        )
        if f:
            try:
                shutil.copyfile(self.template, f)
                self.host.msg.setText("模板已保存    " + f)
            except OSError as exc:
                self.host.msg.setText(str(exc))

    def pick_map(self):
        f, _ = QFileDialog.getOpenFileName(
            self, "读取三列分布", "", "功率密度 (*.txt *.csv)"
        )
        if f:
            self.load_map(Path(f))

    def load_map(self, path):
        self.mapfile = None
        self.mapdata = None
        show_path(self.mapsrc, path)
        try:
            length, density = header_units(path)
        except (ValueError, OSError) as exc:
            self.invalid(str(exc))
            return
        self.units.setCurrentText(length or "mm")
        self.qunits.setCurrentText(density or "W/mm²")
        self.swap.setChecked(False)
        self.host.msg.setText(
            "已从表头读取单位，请核对后转换。"
            if length and density
            else "未识别完整单位，请核对原坐标和原密度。"
        )
        self.mapfile = path
        self.mapname.blockSignals(True)
        self.mapname.setText(path.stem)
        self.mapname.blockSignals(False)
        self.read_map()

    def read_map(self, *_):
        if not self.mapfile:
            return
        self.mapdata = None
        try:
            self.mapdata = import_grid(
                self.mapfile,
                self.units.currentText(),
                self.qunits.currentText(),
                self.swap.isChecked(),
            )
        except Exception as exc:
            self.invalid(str(exc))
            return
        self.preview()

    def data(self):
        mode = self.pages.currentIndex()
        if mode == 0:
            if not self.beams:
                raise ValueError("请打开正确的参数 Excel")
            if not self.select.currentIndex():
                return self.beams
            items = [
                self.beams[r.row()] for r in self.table.selectionModel().selectedRows()
            ]
            if not items:
                raise ValueError("请在表中选中要导出的行")
            return items
        if mode == 1:
            name, nm, sx, sy, w, n = [f.text().strip() for f in self.fields]
            if not n.isdecimal() or len(n) > 3 or not 1 <= int(n) <= 999:
                raise ValueError("文件序号应为 1 到 999")
            try:
                values = list(map(float, [nm, sx, sy, w]))
            except ValueError:
                raise ValueError("请填写波长、σx、σy 和功率的数值") from None
            return [Beam(name, int(n), *values)]
        if self.mapdata is None:
            raise ValueError("打开三列数据后即可预览")
        if not self.mapname.text().strip():
            raise ValueError("请填写输出名")
        return []

    def invalid(self, message):
        self.plot.empty(message[:70])
        self.go.setText("等待输入")
        self.metrics.setText("等待有效输入")
        self.go.setEnabled(False)
        self.send.setEnabled(False)
        show_path(self.hint, message)

    def preview(self, *_):
        self.send.setEnabled(False)
        self.openout.setEnabled(self.out is not None)
        try:
            selected = self.data()
            span = 2 + 2 * self.span.currentIndex()
            if selected:
                b = selected[0]
                if self.pages.currentIndex() == 0 and self.table.currentRow() >= 0:
                    current = self.beams[self.table.currentRow()]
                    if current in selected:
                        b = current
                g = b.grid(span)
                detail = f"吸收 {b.watts:g} W     范围内 {integrate(g) / b.watts:.2%}"
                name = b.filename
                if self.layout_choice.currentIndex() == 1:
                    name = "/".join([*b.label.rsplit("_", 1), name])
            else:
                g = self.mapdata
                detail = "保留输入网格"
                name = self.mapname.text().strip() + ".txt"
            if self.layout_choice.currentIndex() == 2:
                name = name[:-4] + ".csv"
            self.metrics.setText(
                f"{len(g[0])} × {len(g[1])}      {detail}     积分 {integrate(g):.6g} W     采样峰值 {g[2].max():.6g} W/mm²"
                + (
                    "    ·    等比例"
                    if self.equal.isChecked()
                    else "    ·    适配窗口显示"
                )
            )
            self.plot.heat(g, self.equal.isChecked())
            show_path(self.hint, "预览   " + name)
            self.go.setText(f"转换 {len(selected) or 1} 份")
            self.go.setEnabled(True)
        except (ValueError, ArithmeticError) as exc:
            self.invalid(str(exc))

    def choose_dest(self):
        d = self.host.folder("选择转换输出目录，下次自动使用", self.dest)
        if d:
            self.set_dest(d)

    def set_dest(self, d):
        self.dest = d
        self.host.prefs.save(conversion=d)
        show_path(self.where, "保存到  " + str(d))
        self.send.setEnabled(False)

    def check(self):
        if not self.beams:
            return
        d = self.dest
        if not any(d.glob("*.txt")):
            d = self.host.folder("选择已有的热载荷目录", self.host.heatdir)
        if d:
            f = self.host.files / "Heatload" / "核对记录" / f"audit_{stamp()}.csv"
            run = partial(audit, self.beams, d, f, 2 * (1 + self.span.currentIndex()))

            def fn():
                f.parent.mkdir(exist_ok=True, parents=True)
                return run()

            def done(rows):
                remember(self.host.runtime, f)
                self.host.msg.setText(
                    f"一致 {sum(r[-1] == 'match' for r in rows)}    不一致 {sum(r[-1] == 'mismatch' for r in rows)}    无对应模板 {sum(r[-1] == 'no reference' for r in rows)}    {f}"
                )
                self.out = f.parent
                self.openout.setEnabled(True)
                self.send.setEnabled(False)

            self.host.async_job(fn, done)

    def generate(self):
        if self.host.job:
            return
        try:
            selected = self.data()
        except ValueError as exc:
            self.invalid(str(exc))
            return
        if self.dest != self.host.files / "Heatload" and not self.dest.is_dir():
            self.host.msg.setText(
                f"自选目录不可用，请更改目录或使用热载库。{self.dest}"
            )
            return
        idx = self.layout_choice.currentIndex()
        span = 2 * (self.span.currentIndex() + 1)
        name = self.mapname.text().strip()
        grid = self.mapdata

        def write(folder):
            if selected:
                return export(selected, folder, span, idx == 1, idx == 2)
            return convert_map(grid, name, folder, idx == 2)

        fn = partial(convert_into, self.dest, write, idx)
        self.setEnabled(False)

        def done(result):
            rows, d, ready = result
            self.names = [r[0] for r in rows]
            self.out = d
            self.openout.setEnabled(True)
            self.send.setEnabled(ready)
            self.send.setToolTip(
                "切换到求解页，尚不启动 ANSYS"
                if self.send.isEnabled()
                else "请使用 ANSYS 三列 TXT，文件名示例 001_50nm_M1 SASE_100k"
            )
            show_path(self.hint, f"已转换 {len(rows)} 份分布和 {len(rows)} 张图")
            note = (
                ""
                if remember_paths(self.host.runtime, [d / r[0] for r in rows])
                else "（路径未记入导出记录）"
            )
            self.host.msg.setText(f"已保存{note}    {d}")

        self.host.async_job(fn, done, lambda: self.setEnabled(True))

    def use(self):
        self.host.set_heat(self.out, self.names)
