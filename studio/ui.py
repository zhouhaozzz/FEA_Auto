"""Qt front end. All live solves run in a detached dispatcher."""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime
from functools import partial
from pathlib import Path

import numpy as np
import psutil
from PySide6.QtCore import (
    QObject,
    QPointF,
    QRectF,
    QRunnable,
    Qt,
    QThreadPool,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import QColor, QDesktopServices, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .__main__ import DATA, LOCAL, ROOT, RUNTIME, busy
from .flux import audit, export, integrate, pixels, workbook
from .journal import Journal, atomic
from .optics import report
from .screen import Screen, Section
from .solver import plan

STYLE = """
QWidget {background:#101821;color:#e8eff6;font:14px "Microsoft YaHei UI"}
QFrame#Panel,QWidget#Panel {background:#17232f;border:1px solid #283949;border-radius:10px}
QLabel{background:transparent;border:none}
QLabel#Brand{font:700 22px "Segoe UI";color:#eaf6ff}
QLabel#Title{font-size:25px;font-weight:700}
QLabel#Note{color:#92a9bf;font-size:13px}
QLabel#Value{font:600 24px "Segoe UI";color:#58dacb}
QLabel#Tag{color:#65d7cf;font:600 12px "Segoe UI";letter-spacing:2px}
QPushButton,QComboBox,QSpinBox,QDoubleSpinBox{background:#203344;border:1px solid #345067;border-radius:6px;padding:8px 13px}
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
            if text in ["不一致", "failed", "invalid"]:
                item.setForeground(QColor("#ffad80"))
            if text in ["通过", "done", "running"]:
                item.setForeground(QColor("#54dcc2"))
            t.setItem(i, j, item)


def stamp():
    return datetime.now().strftime("%Y%m%d_%H%M%S_%f")


class Chart(QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumHeight(205)
        self.lines = []
        self.bitmap = None

    def heat(self, g):
        x, y, z = g
        rgb = np.ascontiguousarray(pixels(z))
        self.bitmap = QImage(
            rgb.data, len(x), len(y), rgb.strides[0], QImage.Format_RGB888
        ).copy()
        self.caption = f"X   ±{x[-1]:.4g} mm       Y   ±{y[-1]:.4g} mm       采样峰值   {z.max():.5g} W/mm²       网格积分   {integrate(g):.6g} W"
        self.update()

    def plot(self, lines, caption):
        self.lines = lines
        self.caption = caption
        self.bitmap = None
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        p.setPen(QPen(QColor("#2b4154")))
        p.setBrush(QColor("#14232f"))
        p.drawRoundedRect(1, 1, w - 2, h - 2, 10, 10)
        p.setPen(QColor("#b8cddd"))
        p.drawText(20, 27, getattr(self, "caption", "选择数据以预览"))
        rect = QRectF(20, 44, w - 40, h - 62)
        if self.bitmap is not None:
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.drawImage(rect, self.bitmap)
        elif self.lines:
            rect.adjust(72, 7, -15, -20)
            lo = min(float(min(y)) for x, y in self.lines)
            hi = max(float(max(y)) for x, y in self.lines)
            span = max(hi - lo, 1e-14)
            for k in range(5):
                y = rect.top() + k * rect.height() / 4
                p.setPen(QColor("#293e51"))
                p.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
                p.setPen(QColor("#90aabe"))
                p.drawText(13, int(y) + 4, f"{hi - k * span / 4:.4g}")
            for (x, y), color in zip(self.lines, ["#4fdfc6", "#f7bd62"]):
                path = QPainterPath()
                for i, (a, b) in enumerate(zip(x, y)):
                    point = QPointF(
                        rect.left() + rect.width() * (a - x[0]) / (x[-1] - x[0]),
                        rect.bottom() - (b - lo) / span * rect.height(),
                    )
                    if i == 0:
                        path.moveTo(point)
                    else:
                        path.lineTo(point)
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(QColor(color), 2.4))
                p.drawPath(path)
            p.setPen(QColor("#90aabe"))
            p.drawText(90, h - 12, f"{x[0]:g} mm")
            p.drawText(w - 90, h - 12, f"{x[-1]:g} mm")
        p.end()


class Signals(QObject):
    result = Signal(object, object)


class Job(QRunnable):
    def __init__(self, fn):
        super().__init__()
        self.fn = fn
        self.signals = Signals()

    def run(self):
        try:
            result = self.fn()
        except Exception as e:
            self.signals.result.emit(None, str(e))
            return
        self.signals.result.emit(result, None)


class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        # Headless previews on Windows may start with an empty font catalogue.
        from PySide6.QtGui import QFontDatabase

        if os.name == "nt" and not QFontDatabase.families():
            for font in (
                "msyh.ttc",
                "msyhbd.ttc",
                "segoeui.ttf",
                "segoeuib.ttf",
                "seguisym.ttf",
            ):
                QFontDatabase.addApplicationFont(
                    str(Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / font)
                )
        self.setWindowTitle("FEA Studio   /   反射镜热结构分析")
        self.setStyleSheet(STYLE)
        self.resize(1280, 806)
        self.files = DATA
        self.runtime = RUNTIME
        self.runtime.mkdir(exist_ok=True, parents=True)
        self.queue = self.runtime / "queue"
        self.heatdir = self.files / "Heatload"
        self.job = None
        self.q = None
        center = QWidget()
        outer = QHBoxLayout(center)
        outer.setContentsMargins(16, 16, 24, 16)
        outer.setSpacing(24)
        self.setCentralWidget(center)
        side = QFrame()
        side.setObjectName("Panel")
        side.setFixedWidth(208)
        sidebar = QVBoxLayout(side)
        sidebar.setContentsMargins(14, 22, 14, 16)
        sidebar.setSpacing(10)
        sidebar.addWidget(label("◈  FEA Studio", "Brand"))
        sidebar.addWidget(label("MIRROR   /   2.0 α", "Tag"))
        sidebar.addSpacing(22)
        nav = self.nav = QListWidget()
        nav.addItems(
            [
                "01    项目与求解",
                "02    功率密度",
                "03    截面预估",
                "04    面形分析",
                "05    任务监控",
            ]
        )
        sidebar.addWidget(nav, 1)
        self.load = label("", "Note")
        sidebar.addWidget(self.load)
        sidebar.addWidget(
            button(
                "打开结果目录",
                lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.runtime))),
            )
        )
        outer.addWidget(side)
        right = QVBoxLayout()
        right.setSpacing(13)
        self.stack = QStackedWidget()
        right.addWidget(self.stack, 1)
        self.msg = label("准备就绪", "Note")
        self.msg.setWordWrap(True)
        right.addWidget(self.msg)
        outer.addLayout(right, 1)
        self.home()
        self.flux()
        self.screen()
        self.optics()
        self.monitor()
        nav.currentRowChanged.connect(self.stack.setCurrentIndex)
        nav.setCurrentRow(0)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(2000)
        self.refresh()
        self.overview()
        if busy():
            self.msg.setText(
                "检测到现有 ANSYS 任务，已保护原计算。可使用离线分析及计划检查。"
            )
        template = LOCAL / "legacy_snapshot/matlab/package/参数模板.xlsx"
        self.template(template if template.exists() else ROOT / "examples/beams.xlsx")

    def page(self, tag, title):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 5, 0, 0)
        v.setSpacing(14)
        v.addWidget(label(tag, "Tag"))
        v.addWidget(label(title, "Title"))
        self.stack.addWidget(w)
        return v

    def async_job(self, fn, done):
        if self.job:
            self.msg.setText("正在处理上一个操作")
            return
        self.msg.setText("正在处理…")
        self.job = Job(fn)
        self.done = done
        self.job.signals.result.connect(self.finish)
        QThreadPool.globalInstance().start(self.job)

    def finish(self, value, error):
        self.job = None
        if error:
            self.msg.setText(error)
            return
        self.msg.setText("处理完成")
        self.done(value)

    def folder(self, title, default):
        p = QFileDialog.getExistingDirectory(self, title, str(default))
        return Path(p) if p else None

    def home(self):
        v = self.page("WORKSPACE   /   MECHANICAL 2024 R2", "反射镜热结构分析")
        cards = QHBoxLayout()
        self.totals = []
        for key in ["几何模型", "热载荷文件", "匹配工况", "求解进程上限"]:
            card = QFrame()
            card.setObjectName("Panel")
            col = QVBoxLayout(card)
            col.setContentsMargins(19, 12, 12, 12)
            col.addWidget(label(key, "Note"))
            val = label("—", "Value")
            self.totals.append(val)
            col.addWidget(val)
            cards.addWidget(card)
        v.addLayout(cards)
        self.where = label("", "Note")
        v.addWidget(self.where)
        self.mirror = combo([])
        self.mirror.currentIndexChanged.connect(self.overview)
        row(
            v,
            self.mirror,
            button("选择 Files 目录", self.choose_files),
            button("切换热载荷目录", self.choose_heat),
            None,
            button("检查计划", self.preview),
        )
        self.catalog = grid(
            v, ["几何模型", "长度 / mm", "厚度 / mm", "铜管长度 / mm", "载荷数"]
        )
        self.workers = QSpinBox()
        self.workers.setRange(1, 32)
        self.workers.valueChanged.connect(self.overview)
        self.temp = QDoubleSpinBox()
        self.temp.setRange(-273, 500)
        self.temp.setDecimals(1)
        self.temp.setValue(30)
        self.film = QSpinBox()
        self.film.setRange(1, 1000000)
        self.film.setValue(3000)
        self.side = QSpinBox()
        self.side.setRange(0, 1000000)
        row(
            v,
            label("水温 °C"),
            self.temp,
            label("中心对流"),
            self.film,
            label("侧面对流"),
            self.side,
            None,
            label("并发上限"),
            self.workers,
        )
        self.group = QCheckBox("实验性多载荷网格复用")
        self.skip = QCheckBox("兼容旧版跳过首行")
        row(v, self.group, self.skip, None, button("启动独立求解", self.start, True))
        self.selector()

    def selector(self):
        self.mirror.blockSignals(True)
        self.mirror.clear()
        self.mirror.addItems(
            ["全部反射镜"]
            + sorted(
                {p.name.split("_")[0] for p in (self.files / "Model").glob("*.pmdb")}
            )
        )
        self.mirror.blockSignals(False)

    def choose_files(self):
        folder = self.folder(
            "选择含 Model、Heatload、Material 的 Files 目录", self.files
        )
        if folder:
            self.files = folder
            self.heatdir = folder / "Heatload"
            self.selector()
            self.overview()

    def choose_heat(self):
        folder = self.folder("选择热载荷目录", self.heatdir)
        if folder:
            self.heatdir = folder
            self.overview()

    def overview(self, *args):
        mirror = self.mirror.currentText() if self.mirror.currentIndex() > 0 else ""
        names = [p.name for p in self.heatdir.glob("*.txt")]
        items = []
        used = set()
        for p in sorted((self.files / "Model").glob("*.pmdb")):
            cols = p.stem.split("_")
            if mirror and cols[0] != mirror:
                continue
            hits = [
                n for n in names if "_" + cols[0] + " " in n or "_" + cols[0] + "_" in n
            ]
            used.update(hits)
            try:
                items.append(
                    [
                        p.stem[:31] + "…",
                        *[float(cols[k]) * 1000 for k in (1, 3, 4)],
                        len(hits),
                    ]
                )
            except (IndexError, ValueError):
                continue
        fill(self.catalog, items)
        for l, n in zip(
            self.totals,
            [len(items), len(used), sum(i[-1] for i in items), self.workers.value()],
        ):
            l.setText(str(n))
        self.where.setWordWrap(True)
        self.where.setText("载荷目录    " + str(self.heatdir))

    def settings(self):
        return dict(
            files=str(self.files),
            heat_dir=str(self.heatdir),
            mirror=self.mirror.currentText()
            if self.mirror.currentIndex() > 0
            else None,
            settings=dict(
                group=self.group.isChecked(),
                skip_first=self.skip.isChecked(),
                temperature=self.temp.value(),
                center=self.film.value(),
                side=self.side.value(),
            ),
        )

    def preview(self):
        cfg = self.settings()
        self.async_job(
            lambda: plan(**cfg),
            lambda cases: self.msg.setText(
                f"检查完成    {len(cases)} 个求解组   /   {sum(len(c['heats']) for c in cases)} 个工况   /   未启动 ANSYS"
            ),
        )

    def start(self):
        if busy() or self.q and self.q.poll() is None:
            self.msg.setText("检测到已有求解器或队列，当前分析继续运行。")
            return
        if (
            QMessageBox.question(
                self,
                "启动 Mechanical",
                "将占用本机 ANSYS 许可证。新版需要先核对载荷分组和基准结果，是否启动当前选择？",
            )
            != QMessageBox.Yes
        ):
            return
        cfg = dict(**self.settings(), workers=self.workers.value())
        path = self.runtime / f"plan_{stamp()}.json"
        atomic(path, cfg)
        self.log = path.with_suffix(".log")
        with self.log.open("w") as log:
            flags = (
                (subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW)
                if os.name == "nt"
                else 0
            )
            self.q = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "studio",
                    "solve",
                    "--mechanical",
                    "--config",
                    str(path),
                    "--root",
                    str(self.queue),
                ],
                cwd=ROOT,
                stdout=log,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                creationflags=flags,
            )
        self.nav.setCurrentRow(4)
        self.msg.setText(str(self.log))

    def flux(self):
        v = self.page("FEA_CAL   /   HEAT FLUX", "功率密度")
        self.span = combo(["2σ", "4σ", "6σ"])
        self.span.setCurrentIndex(2)
        self.span.currentIndexChanged.connect(self.beam_table)
        row(
            v,
            button("打开热参数 Excel", self.open_excel),
            self.span,
            None,
            button("核对现有载荷", self.check),
            button("导出并用于求解", self.generate, True),
        )
        self.heatmap = Chart()
        v.addWidget(self.heatmap)
        self.heatgrid = grid(
            v, ["工况", "σx / mm", "σy / mm", "吸收功率 / W", "积分 / W"]
        )
        self.heatgrid.currentCellChanged.connect(self.select_beam)
        self.heatnote = label("", "Note")
        v.addWidget(self.heatnote)

    def open_excel(self):
        file, _ = QFileDialog.getOpenFileName(
            self, "打开热载参数", "", "Excel (*.xlsx)"
        )
        if file:
            self.template(Path(file))

    def template(self, path):
        try:
            self.beams = workbook(path)
        except Exception as e:
            self.msg.setText(str(e))
            return
        self.heatnote.setWordWrap(True)
        self.heatnote.setText(str(path))
        self.beam_table()
        self.cases.clear()
        self.cases.addItems(["全长"] + sorted({b.label for b in self.beams}))

    def beam_table(self, *args):
        k = 2 * (self.span.currentIndex() + 1)
        fill(
            self.heatgrid,
            [
                [b.filename, b.sx, b.sy, b.watts, integrate(b.grid(k))]
                for b in self.beams
            ],
        )
        self.heatgrid.setCurrentCell(0, 0)
        self.select_beam(0)

    def select_beam(self, i, *args):
        if i >= 0 and i < len(self.beams):
            self.heatmap.heat(self.beams[i].grid((self.span.currentIndex() + 1) * 2))

    def check(self):
        f = self.runtime / f"audit_{stamp()}.csv"
        fn = partial(
            audit, self.beams, self.heatdir, f, 2 * (self.span.currentIndex() + 1)
        )
        self.async_job(
            fn,
            lambda rows: self.msg.setText(
                f"一致 {sum(r[-1] == 'match' for r in rows)}    不一致 {sum(r[-1] == 'mismatch' for r in rows)}    无对应模板 {sum(r[-1] == 'no reference' for r in rows)}    {f}"
            ),
        )

    def generate(self):
        d = self.runtime / f"Heatload_{stamp()}"

        def done(rows):
            self.heatdir = d
            self.overview()
            self.msg.setText(f"生成 {len(rows)} 份载荷，已切换输入目录    {d}")

        self.async_job(
            partial(export, self.beams, d, 2 * (self.span.currentIndex() + 1)), done
        )

    def screen(self):
        v = self.page("SCREENING   /   2D", "二维截面快速预估")
        v.addWidget(
            label(
                "均质矩形 · 平面应力 · 底部中心对流。此页只用于趋势预估，不包含三维接触和槽孔。",
                "Note",
            )
        )
        self.dim = []
        for txt, val in [("镜长", 650), ("厚度", 50), ("宽度", 60), ("冷却长度", 300)]:
            box = QDoubleSpinBox()
            box.setRange(0.1, 5000)
            box.setValue(val)
            box.setSuffix(" mm")
            self.dim.extend([label(txt), box])
        row(v, *self.dim)
        self.preview_t = Chart()
        self.preview_u = Chart()
        v.addWidget(self.preview_t, 1)
        v.addWidget(self.preview_u, 1)
        row(
            v,
            label(
                "k = 148 W/(m·K)   ·   E = 130 GPa   ·   ν = 0.28   ·   α = 2.6 ppm/K",
                "Note",
            ),
            None,
            button("载入 TXT 并求解", self.estimate, True),
        )

    def estimate(self):
        f, _ = QFileDialog.getOpenFileName(
            self, "热载荷", str(self.heatdir), "热载荷 (*.txt)"
        )
        if f:
            self.estimate_file(f)

    def estimate_file(self, f):
        dims = [b.value() / 1000 for b in self.dim[1::2]]
        try:
            m = Screen(Section(*dims, h=self.film.value()))
            q, total = m.load(f)
            dt, u = m.solve(q)
            x = m.x * 1000
            self.preview_t.plot([(x, dt[m.top])], "表面温升   /   K")
            self.preview_u.plot([(x, u[m.top] * 1e9)], "表面竖向位移   /   nm")
            self.msg.setText(
                f"{Path(f).name}    网格积分 {total:.5g} W    映射至镜体 {q.sum():.5g} W"
            )
        except Exception as e:
            self.msg.setText(str(e))

    def optics(self):
        v = self.page("OPTICS   /   SURFACE", "面形分析")
        self.cases = combo([])
        self.band = combo(["2σ", "4σ", "6σ"])
        self.band.setCurrentIndex(2)
        row(
            v,
            self.cases,
            self.band,
            None,
            button("选择路径目录并生成 Excel", self.report, True),
        )
        v.addWidget(
            label(
                "按所选分组匹配波长，截取靠近镜面中心的光斑。全长模式从路径直接读取镜长。",
                "Note",
            )
        )
        self.opts = grid(
            v,
            [
                "路径",
                "高度 σ / nm",
                "斜率 / nrad",
                "PV / nm",
                "去二次 / nm",
                "半径 / km",
            ],
        )

    def report(self):
        folder = self.folder(
            "选择同一反射镜的 *_path.txt 目录", LOCAL / "validation_data/results"
        )
        if not folder:
            return
        out = self.runtime / f"optics_{stamp()}.xlsx"

        def done(rows):
            fill(
                self.opts,
                [
                    [
                        r[k]
                        for k in (
                            "file",
                            "height_nm",
                            "slope_nrad",
                            "PV_nm",
                            "detrended_nm",
                            "radius_km",
                        )
                    ]
                    for r in rows
                ],
            )
            self.msg.setText(f"{len(rows)} 条面形记录    {out}")

        self.async_job(
            partial(
                report,
                folder.glob("*_path.txt"),
                out,
                self.beams if self.cases.currentIndex() > 0 else None,
                2 * (self.band.currentIndex() + 1),
                self.cases.currentText(),
            ),
            done,
        )

    def monitor(self):
        v = self.page("OPERATIONS   /   QUEUE", "求解监控")
        self.state = label("尚无任务", "Note")
        row(v, self.state, None, button("当前阶段结束后暂停", self.pause))
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        v.addWidget(self.bar)
        self.records = grid(v, ["模型组", "阶段", "状态", "尝试", "详情"])
        v.addWidget(
            label(
                "重启同一配置即可校验断点并继续。关闭窗口后已启动的独立队列仍可运行。",
                "Note",
            )
        )

    def pause(self):
        self.queue.mkdir(exist_ok=True)
        (self.queue / "pause").touch()
        self.msg.setText("暂停请求已写入")

    def refresh(self):
        self.load.setText(
            f"CPU  {psutil.cpu_percent():.0f}%      RAM  {psutil.virtual_memory().percent:.0f}%"
        )
        if self.q and self.q.poll() is not None:
            self.msg.setText(f"调度器退出码 {self.q.returncode}    {self.log}")
            self.q = None
        if self.nav.currentRow() != 4 or not (self.queue / "studio.sqlite3").exists():
            return
        rows = Journal(self.queue).rows()
        done = sum(r["state"] == "done" for r in rows)
        self.bar.setRange(0, max(1, len(rows)))
        self.bar.setValue(done)
        self.state.setText(
            f"完成 {done} / {len(rows)} 个阶段    失败 {sum(r['state'] == 'failed' for r in rows)}"
        )
        fill(
            self.records,
            [
                [r[k] for k in ("title", "stage", "state", "tries", "detail")]
                for r in rows[:500]
            ],
        )


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    w = Window()
    w.show()
    return app.exec()
