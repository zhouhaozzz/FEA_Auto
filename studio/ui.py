"""Qt front end. All live solves run in a detached dispatcher."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

import psutil
from PySide6.QtCore import (
    QItemSelectionModel,
    QObject,
    QRunnable,
    QThreadPool,
    QTimer,
    Signal,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QListWidget,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .__main__ import DATA, LOCAL, ROOT, RUNTIME, busy
from .converter import Converter
from .journal import Journal, atomic
from .library import Preferences, import_inputs, project_plan
from .solver import DEFAULTS, LOAD, kind
from .widgets import (
    STYLE,
    button,
    combo,
    fill,
    grid,
    label,
    path_label,
    reveal,
    row,
    show_path,
    stamp,
)


@lru_cache(maxsize=1024)
def mapping_warning(folder):
    """Only inspect completed, immutable thermal logs. Keep solver status separate."""
    try:
        with (folder / "stage.log").open("rb") as log:
            for line in log:
                if b"[Warning]" not in line:
                    continue
                message = line.decode("utf8", errors="replace").lower()
                if any(
                    s in message
                    for s in ("源点", "搜索半径", "source point", "search radius")
                ):
                    return True
    except OSError:
        pass
    return False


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
    def __init__(self, standalone=False):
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
        self.resize(1040 if standalone else 1280, 800)
        self.standalone = standalone
        self.files = DATA
        self.runtime = RUNTIME
        self.runtime.mkdir(exist_ok=True, parents=True)
        self.queue = self.runtime / "queue"
        self.prefs = Preferences(self.runtime)
        self.results_root = self.files / "结果"
        self.post_root = self.files / "后处理"
        self.heatdir = self.prefs.path("heatdir", self.files / "Heatload")
        self.heat_names = self.prefs.get("heat_names")
        self.saved_plan = self.prefs.get("solve", {})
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
                "01    功率密度转换",
                "02    参数化建模",
                "03    项目与求解",
                "04    任务监控",
                "05    数据后处理",
                "06    项目文件",
            ]
        )
        sidebar.addWidget(nav, 1)
        self.load = label("", "Note")
        sidebar.addWidget(self.load)
        sidebar.addWidget(button("打开项目目录", self.open_exports))
        outer.addWidget(side)
        right = QVBoxLayout()
        right.setSpacing(13)
        self.stack = QStackedWidget()
        right.addWidget(self.stack, 1)
        self.msg = label("准备就绪", "Note")
        self.msg.setWordWrap(True)
        right.addWidget(self.msg)
        outer.addLayout(right, 1)
        template = LOCAL / "legacy_snapshot/matlab/package/参数模板.xlsx"
        if not template.exists():
            template = ROOT / "examples/beams.xlsx"
        v = self.page("FEA_CAL    /    HEAT FLUX", "功率密度分布转换")
        self.converter = Converter(self, template, standalone)
        v.addWidget(self.converter, 1)
        if standalone:
            self.setWindowTitle("功率密度分布转换器  ·  FEA_Cal")
            if self.beams:
                self.msg.setText(
                    "拖入 Excel、TXT 或 CSV。双击 Excel 中的工况可带入手动输入。"
                )
            side.hide()
            return
        from .model_page import ModelPage
        from .output_page import OutputPage
        from .results_page import ResultsPage

        self.models = ModelPage(self)
        self.page("GEOMETRY    /    PMDB", "参数化建模").addWidget(self.models, 1)
        self.home()
        self.monitor()
        self.results = ResultsPage(self, LOCAL / "validation_data/results")
        self.page("RESULTS    /    OPTICS", "数据后处理").addWidget(self.results, 1)
        self.outputs = OutputPage(self, Job)
        from .project_page import ProjectPage

        self.project = ProjectPage(self, self.outputs)
        self.page("PROJECT    /    FILES", "项目文件").addWidget(self.project, 1)
        nav.currentRowChanged.connect(self.navigate)
        nav.setCurrentRow(5)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(2000)
        self.refresh()
        self.restore_plan()
        if busy():
            self.msg.setText(
                "检测到 ANSYS 会话。可在参数化建模页勾选“隔离建模”。新求解需等原任务结束。"
            )

    def navigate(self, i):
        self.stack.setCurrentIndex(i)
        if not self.job:
            self.msg.setText(
                [
                    "可直接拖入文件。双击 Excel 工况可带入手动输入，导出不会自动启动求解。",
                    "预览可拖动旋转、滚轮缩放、右键平移、双击复位。已有求解运行时，可勾选“隔离建模”。",
                    "双击模型回到建模页编辑尺寸。求解前请先检查计划。",
                    "此处只显示新版队列，原有计算不会被接管。",
                    "选中一行查看对应工况的铜管趋势。可单独存图，或按筛选结果保存原版四图。",
                    "双击镜号打开结果。模型和热载荷集中保存，求解完成后按镜号整理。",
                ][i]
            )
        if i == 4 and not self.results.loaded:
            self.results.reload()
        if i == 3:
            self.refresh()
        if i == 2:
            self.refresh_library()
        if i == 5:
            self.project.reload()

    def open_dir(self, folder):
        try:
            folder.mkdir(parents=True, exist_ok=True)
            reveal(folder)
        except OSError as exc:
            self.msg.setText(str(exc))

    def open_exports(self):
        self.open_dir(self.files)

    def set_heat(self, path, names=None):
        self.heatdir = path
        self.heat_names = names
        self.prefs.save(heatdir=path, heat_names=names)
        chosen = self.settings()
        mirrors = {m[3] for name in names or [] if (m := LOAD.match(name))}
        self.match.setChecked(True)
        if mirrors and chosen["mirror"] not in mirrors:
            self.select_models(None, next(iter(mirrors)) if len(mirrors) == 1 else None)
        else:
            self.select_models(
                chosen["models"] if self.only_selection.isChecked() else None,
                chosen["mirror"],
            )
        self.nav.setCurrentRow(2)
        self.remember_plan()
        self.msg.setText(
            f"载荷范围为 {len(names)} 份指定文件，请检查匹配工况。"
            if names
            else "按镜号匹配目录内全部热载荷。"
        )

    def closeEvent(self, event):
        if self.job or (not self.standalone and self.outputs.reader):
            self.msg.setText("后台任务仍在执行，请等待完成后关闭。")
            event.ignore()
            return
        super().closeEvent(event)

    def page(self, tag, title):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 5, 0, 0)
        v.setSpacing(10)
        v.addWidget(label(tag, "Tag"))
        v.addWidget(label(title, "Title"))
        self.stack.addWidget(w)
        return v

    def async_job(self, fn, done, cleanup=None):
        if self.job:
            self.msg.setText("正在处理上一个操作")
            return
        self.msg.setText("正在处理…")
        self.cleanup = cleanup
        self.job = Job(fn)
        self.done = done
        self.job.signals.result.connect(self.finish)
        QThreadPool.globalInstance().start(self.job)

    def finish(self, value, error):
        self.job = None
        if self.cleanup:
            self.cleanup()
        if error:
            self.msg.setText(error)
            return
        self.msg.setText("处理完成")
        self.done(value)
        if not self.standalone and self.nav.currentRow() == 5 and not self.job:
            self.project.reload()
        if (
            not self.standalone
            and self.nav.currentRow() == 4
            and not self.results.loaded
            and self.results.scope.currentIndex() == 0
            and not self.job
        ):
            self.results.reload()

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
        self.where = path_label()
        v.addWidget(self.where)
        self.mirror = combo([])
        self.mirror.currentIndexChanged.connect(self.overview)
        self.mirror.activated.connect(lambda *_: self.only_selection.setChecked(False))
        self.match = QCheckBox("只列有载荷的模型")
        self.match.toggled.connect(self.overview)
        self.advanced = {
            k: DEFAULTS[k] for k in ("face_mm", "body_mm", "cu_mm", "inga_mm")
        }
        self.controls = {"timeout": 3600, "retries": 2}
        self.heat_btn = button("热载荷", lambda: None)
        heat_menu = QMenu(self.heat_btn)
        heat_menu.addAction(
            "使用项目热载库全部载荷", lambda: self.set_heat(self.files / "Heatload")
        )
        heat_menu.addAction("指定载荷文件…", self.choose_loads)
        heat_menu.addAction("使用外部载荷目录…", self.choose_heat)
        heat_menu.addAction("打开当前载荷目录", lambda: reveal(self.heatdir))
        self.heat_btn.setMenu(heat_menu)
        row(
            v,
            self.mirror,
            self.match,
            button("导入到项目", self.choose_files),
            self.heat_btn,
            button("刷新", self.refresh_library),
            None,
            button("检查计划", self.preview),
        )
        self.catalog = grid(
            v, ["镜号", "结构", "镜长 mm", "镜宽 mm", "镜厚 mm", "铜管 mm", "载荷数"]
        )
        self.catalog.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.catalog.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.catalog.cellDoubleClicked.connect(self.edit_design)
        self.only_selection = QCheckBox("仅求解选中行")
        self.workers = QSpinBox()
        self.workers.setRange(1, 32)
        self.workers.valueChanged.connect(lambda n: self.totals[3].setText(str(n)))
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
        row(
            v,
            self.only_selection,
            self.group,
            self.skip,
            None,
            button("网格与恢复", self.options),
            button("启动独立求解", self.start, True),
        )
        self.selector()

    def edit_design(self, i, *_):
        self.nav.setCurrentRow(1)
        self.models.load(self.listed[i])

    def options(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("网格与故障恢复")
        box = QFormLayout(dialog)
        entries = {}
        for key, title in zip(self.advanced, ["光学面", "镜体", "铜管", "铟镓"]):
            w = QDoubleSpinBox()
            w.setRange(0.001, 1000)
            w.setDecimals(3)
            w.setValue(self.advanced[key])
            w.setSuffix(" mm")
            entries[key] = w
            box.addRow(title, w)
        for key, title, lo, hi in [
            ("timeout", "每阶段超时（秒）", 1, 604800),
            ("retries", "失败后重试次数", 0, 5),
        ]:
            w = QSpinBox()
            w.setRange(lo, hi)
            w.setValue(self.controls[key])
            entries[key] = w
            box.addRow(title, w)
        actions = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        actions.accepted.connect(dialog.accept)
        actions.rejected.connect(dialog.reject)
        box.addRow(actions)
        if dialog.exec():
            for mapping in (self.advanced, self.controls):
                for k in mapping:
                    mapping[k] = entries[k].value()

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
            "将 Files、Model 或 Heatload 目录中的文件复制到项目", self.files
        )
        if folder and not self.job:

            def done(count):
                self.refresh_library()
                self.models.rebuild(save=False)
                self.msg.setText(f"已导入 {count} 个文件。已有相同文件自动跳过。")

            self.async_job(lambda: import_inputs(folder, self.files), done)

    def choose_loads(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "选择求解用的热载荷", str(self.heatdir), "热载荷 (*.txt)"
        )
        if paths:
            self.set_heat(Path(paths[0]).parent, [Path(p).name for p in paths])

    def choose_heat(self):
        folder = self.folder("选择热载荷目录", self.heatdir)
        if folder:
            self.set_heat(folder)

    def select_models(self, names, mirror=None):
        if names is not None:
            prefixes = {n.split("_")[0] for n in names}
            if len(prefixes) == 1:
                mirror = next(iter(prefixes))
        self.selector()
        index = self.mirror.findText(mirror or "")
        if mirror and index < 0:
            self.mirror.addItem(mirror)
            index = self.mirror.findText(mirror)
        self.mirror.setCurrentIndex(max(0, index))
        self.overview()
        self.only_selection.setChecked(names is not None)
        if names is not None:
            selected = set(names)
            selection = self.catalog.selectionModel()
            for i, p in enumerate(self.listed):
                if p.name in selected:
                    selection.select(
                        self.catalog.model().index(i, 0),
                        QItemSelectionModel.Select | QItemSelectionModel.Rows,
                    )
            if len(selection.selectedRows()) != len(selected):
                self.catalog.clearSelection()
                self.msg.setText("部分选中模型缺失或已被筛选隐藏，请重新选择。")

    def refresh_library(self):
        cfg = self.settings()
        self.select_models(
            cfg["models"] if self.only_selection.isChecked() else None, cfg["mirror"]
        )

    def remember_plan(self):
        self.saved_plan = dict(
            **self.settings(), workers=self.workers.value(), **self.controls
        )
        if not self.saved_plan["models"]:
            self.saved_plan["models"] = None
        self.prefs.save(solve=self.saved_plan)

    def restore_plan(self):
        plan = self.saved_plan
        cfg = plan.get("settings", {})
        for mapping, values in [(self.advanced, cfg), (self.controls, plan)]:
            for key in mapping:
                if key in values:
                    mapping[key] = values[key]
        self.workers.setValue(plan.get("workers", 1))
        self.temp.setValue(cfg.get("temperature", 30))
        self.film.setValue(cfg.get("center", 3000))
        self.side.setValue(cfg.get("side", 0))
        self.skip.setChecked(cfg.get("skip_first", False))
        self.group.setChecked(cfg.get("group", False))
        self.select_models(plan.get("models"), plan.get("mirror"))

    def overview(self, *args):
        mirror = self.mirror.currentText() if self.mirror.currentIndex() > 0 else ""
        self.heat_btn.setText(
            f"指定 {len(self.heat_names)} 份载荷"
            if self.heat_names is not None
            else "全部热载荷"
        )
        self.heat_btn.setToolTip("\n".join(self.heat_names or [str(self.heatdir)]))
        names = [
            p.name
            for p in self.heatdir.glob("*.txt")
            if self.heat_names is None or p.name in self.heat_names
        ]
        by_mirror = {}
        for name in names:
            parsed = LOAD.match(name)
            if parsed:
                by_mirror.setdefault(parsed[3], []).append(name)
        self.listed = []
        hidden = 0
        items = []
        used = set()
        for p in sorted((self.files / "Model").glob("*.pmdb")):
            cols = p.stem.split("_")
            if mirror and cols[0] != mirror:
                continue
            hits = by_mirror.get(cols[0], [])
            if self.match.isChecked() and not hits:
                hidden += 1
                continue
            try:
                items.append(
                    [
                        cols[0],
                        kind(p),
                        *[float(cols[k]) * 1000 for k in (1, 2, 3, 4)],
                        len(hits),
                    ]
                )
                self.listed.append(p)
                used.update(hits)
            except (IndexError, ValueError):
                hidden += 1
        self.catalog.clearSelection()
        fill(self.catalog, items)
        for i, p in enumerate(self.listed):
            for j in range(6):
                self.catalog.item(i, j).setToolTip(p.name)
            self.catalog.item(i, 6).setToolTip(
                "\n".join(by_mirror.get(items[i][0], [])) or "无匹配热载荷"
            )
        for l, n in zip(
            self.totals,
            [len(items), len(used), sum(i[-1] for i in items), self.workers.value()],
        ):
            l.setText(str(n))
        show_path(
            self.where, f"已隐藏 {hidden} 个模型    ·    载荷目录    {self.heatdir}"
        )
        self.where.setToolTip(f"模型    {self.files / 'Model'}\n载荷    {self.heatdir}")

    def settings(self):
        return dict(
            files=str(self.files),
            heat_dir=str(self.heatdir),
            heat_names=self.heat_names,
            mirror=self.mirror.currentText()
            if self.mirror.currentIndex() > 0
            else None,
            models=(
                [
                    self.listed[i.row()].name
                    for i in self.catalog.selectionModel().selectedRows()
                ]
                if self.only_selection.isChecked()
                else [p.name for p in self.listed]
                if self.match.isChecked()
                else None
            ),
            settings=dict(
                **self.advanced,
                group=self.group.isChecked(),
                skip_first=self.skip.isChecked(),
                temperature=self.temp.value(),
                center=self.film.value(),
                side=self.side.value(),
            ),
        )

    def preview(self):
        cfg = self.settings()
        if cfg["models"] == []:
            self.msg.setText("未选择有效模型，请选择表格行或检查载荷与镜号")
            return
        self.async_job(
            lambda: project_plan(self.queue, **cfg),
            lambda cases: self.msg.setText(
                f"检查完成    {len(cases)} 个求解组   /   {sum(len(c['heats']) for c in cases)} 个工况   /   未启动 ANSYS"
            ),
        )

    def start(self):
        if self.job or busy() or self.q and self.q.poll() is None:
            self.msg.setText("检测到已有求解器或队列，当前分析继续运行。")
            return
        cfg = dict(**self.settings(), workers=self.workers.value(), **self.controls)
        if cfg["models"] == []:
            self.msg.setText("未选择有效模型，请选择表格行或检查载荷与镜号")
            return
        self.async_job(
            lambda: project_plan(
                self.queue,
                **{
                    k: v
                    for k, v in cfg.items()
                    if k not in ("workers", "timeout", "retries")
                },
            ),
            lambda cases: self.confirm(cfg, cases),
        )

    def confirm(self, cfg, cases):
        if busy():
            self.msg.setText("检测到已有求解器，暂不启动。")
            return
        if (
            QMessageBox.question(
                self,
                "启动 Mechanical",
                f"将启动 {len(cases)} 组、共 {sum(len(c['heats']) for c in cases)} 个工况，并发上限 {cfg['workers']}。需要本机 ANSYS 许可证，是否启动？",
            )
            != QMessageBox.Yes
        ):
            return
        cfg["result_dir"] = str(self.results_root)
        self.saved_plan = cfg
        self.prefs.save(solve=cfg)
        path = self.queue / "plans" / f"plan_{stamp()}.json"
        path.parent.mkdir(exist_ok=True, parents=True)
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
        self.nav.setCurrentRow(3)
        self.msg.setText(str(self.log))

    def monitor(self):
        v = self.page("OPERATIONS   /   QUEUE", "求解监控")
        self.state = label("尚未提交新版任务，可在数据后处理中打开历史结果。", "Note")
        self.pause_btn = button("阶段结束后暂停", self.pause)
        self.analysis_btn = button("分析已完成结果", self.show_results, True)
        self.pause_btn.setEnabled(False)
        self.analysis_btn.setEnabled(False)
        row(
            v,
            self.state,
            None,
            self.pause_btn,
            self.analysis_btn,
        )
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        v.addWidget(self.bar)
        self.notice = label("")
        self.notice.setWordWrap(True)
        self.notice.setStyleSheet("color: #ffb581")
        self.show_log = button("打开日志目录", self.open_notice)
        self.notice.hide()
        self.show_log.hide()
        row(v, self.notice, self.show_log).setStretch(0, 1)
        self.last_queue_view = None
        self.records = grid(v, ["模型组", "阶段", "状态", "尝试", "详情"])
        self.records.cellDoubleClicked.connect(self.open_stage)
        v.addWidget(
            label(
                "双击已启动的阶段打开日志目录。重启同一配置可校验断点并继续。关闭窗口后独立队列仍可运行。",
                "Note",
            )
        )

    def stage_folder(self, record):
        key, _, stage = record["id"].rpartition("-")
        if (
            stage not in ("thermal", "structure", "optics")
            or not key.isalnum()
            or not record["tries"]
        ):
            return None
        path = (self.queue / key / f"{stage[0]}{record['tries']}").resolve()
        return path if path.is_relative_to(self.queue.resolve()) else None

    def open_stage(self, index, *_):
        folder = self.stage_folder(self.shown_rows[index])
        if folder and folder.is_dir():
            reveal(folder)
        else:
            self.msg.setText("该阶段暂无工作目录。")

    def open_notice(self):
        if self.notice_folder and self.notice_folder.is_dir():
            reveal(self.notice_folder)

    def show_results(self):
        self.analyze(self.queue)

    def analyze(self, source):
        if self.job:
            self.msg.setText("请等当前操作完成后再切换结果。")
            return
        self.results.source = source
        self.prefs.save(result_source=source)
        self.results.scope.blockSignals(True)
        self.results.scope.setCurrentIndex(0)
        self.results.scope.blockSignals(False)
        self.results.pick.hide()
        self.results.group.hide()
        self.results.loaded = False
        if self.nav.currentRow() == 4:
            self.results.reload()
        else:
            self.nav.setCurrentRow(4)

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
            report = self.queue / "publication.json"
            if report.exists() and report.stat().st_mtime >= self.log.stat().st_ctime:
                info = json.loads(report.read_text(encoding="utf8"))
                if info["errors"]:
                    self.msg.setText(
                        f"结果整理有 {len(info['errors'])} 项异常，可到项目文件补齐。{info['errors'][0]}"
                    )
                elif self.q.returncode == 0:
                    self.msg.setText(
                        f"已将 {info['count']} 个工况整理到 {self.results_root}"
                    )
            self.q = None
            if self.nav.currentRow() == 5:
                self.project.reload()
        if self.nav.currentRow() != 3 or not (self.queue / "studio.sqlite3").exists():
            return
        rows = Journal(self.queue).rows(current=True)
        paused = (self.queue / "pause").exists()
        view = (paused, [(r["id"], r["updated"]) for r in rows])
        if view == self.last_queue_view:
            return
        self.last_queue_view = view
        self.pause_btn.setEnabled(
            not paused and any(r["state"] in ("running", "pending") for r in rows)
        )
        self.analysis_btn.setEnabled(
            any(r["stage"] == "structure" and r["state"] == "done" for r in rows)
        )
        words = {
            "structure": "结构",
            "thermal": "热分析",
            "optics": "面形",
            "done": "完成",
            "running": "运行中",
            "paused": "已暂停",
            "failed": "失败",
            "pending": "排队中",
            "invalid": "校验失败",
            "interrupted": "已中断",
        }
        done = sum(r["state"] == "done" for r in rows)
        self.bar.setRange(0, max(1, len(rows)))
        self.bar.setValue(done)
        failures = [r for r in rows if r["state"] == "failed"]
        groups = [r for r in rows if r["stage"] == "optics"]
        state = f"完成 {sum(r['state'] == 'done' for r in groups)} / {len(groups)} 组    {done} / {len(rows)} 阶段    失败 {len(failures)}"
        if paused:
            state += (
                "    暂停中"
                if any(r["state"] == "running" for r in rows)
                else "    已暂停"
            )
        self.state.setText(state)
        warnings = {
            r["id"]: folder
            for r in rows
            if r["stage"] == "thermal"
            and r["state"] == "done"
            and (folder := self.stage_folder(r))
            and mapping_warning(folder)
        }
        message = ""
        self.notice_folder = None
        if failures:
            recent = failures[0]
            message = f"{words.get(recent['stage'], recent['stage'])}失败    {recent['detail']}"
            self.notice_folder = self.stage_folder(recent)
        elif warnings:
            message = f"{len(warnings)} 组有热载荷映射警告。请核对源点覆盖范围和边界插值，详见 stage.log。"
            self.notice_folder = next(iter(warnings.values()))
        self.notice.setText(message[:134] + ("…" if len(message) > 134 else ""))
        self.notice.setToolTip(message)
        self.notice.setVisible(bool(message))
        self.show_log.setVisible(bool(self.notice_folder))
        self.shown_rows = rows
        fill(
            self.records,
            [
                [
                    "载荷映射待复核"
                    if k == "detail" and r["id"] in warnings
                    else "已校验并保存"
                    if k == "detail" and r["state"] == "done"
                    else words.get(r[k], r[k])
                    for k in ("title", "stage", "state", "tries", "detail")
                ]
                for r in rows
            ],
        )


def main(standalone=False):
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    w = Window(standalone)
    w.show()
    return app.exec()
