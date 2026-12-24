from functools import partial
from pathlib import Path
from threading import Event

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFileDialog,
    QHeaderView,
    QLineEdit,
    QMessageBox,
    QSpinBox,
    QSplitter,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .__main__ import busy
from .journal import atomic
from .modeling import (
    LINKS,
    MODEL_DEFINITIONS,
    SWITCHES,
    TITLES,
    build,
    defaults,
    expand,
    keys,
    load_design,
    restore_queue,
    save_design,
)
from .preview import Preview, parameters
from .solver import ROOT
from .widgets import (
    button,
    combo,
    fill,
    grid,
    label,
    path_label,
    row,
    show_path,
)


class Sketch(QWidget):
    def __init__(self):
        super().__init__()
        self.design = None
        self.setMinimumHeight(132)

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#14232f"))
        if self.design:
            d = self.design
            v = parameters(d)
            length, width, depth, mid = [v[k] for k in ("l", "b", "t", "OFHC_L_mid")]
            w = self.width()
            p.setPen(QColor("#bfd2e5"))
            p.drawText(
                12,
                22,
                f"{d.prefix}    {d.model}   ·   {length:g} × {width:g} × {depth:g} mm",
            )
            scale = (w - 46) / length
            p.setPen(QPen(QColor("#51758c"), 1))
            p.setBrush(QColor("#274559"))
            p.drawRect(QRectF(23, 43, w - 46, 54))
            p.setPen(QPen(QColor("#52dac3"), 2))
            p.drawLine(
                int((w - v["l_optics"] * scale) / 2),
                43,
                int((w + v["l_optics"] * scale) / 2),
                43,
            )
            if "l_ingac" in v:
                p.fillRect(
                    QRectF(
                        (w - v["l_ingac"] * scale) / 2, 54, v["l_ingac"] * scale, 21
                    ),
                    QColor("#477f91"),
                )
            if v.get("kaicao") == "yes" or v.get("notch_enabled") == "yes":
                level = v.get("cao_optics", v.get("notch_optics"))
                h = v.get("cao_height", v.get("notch_t"))
                p.fillRect(
                    QRectF(23, 43 + 54 * level / depth, w - 46, 54 * h / depth),
                    QColor("#101821"),
                )

            def pipe(center, size):
                p.fillRect(
                    QRectF(w / 2 + (center - size / 2) * scale, 60, size * scale, 9),
                    QColor("#f3b66d"),
                )

            pipe(0, mid)
            if "OFHC_L_side" in v:
                side = v["OFHC_L_side"]
                for sign in [-1, 1]:
                    pipe(sign * ((mid + side) / 2 + v["GAP_CU"]), side)
            p.setPen(QColor("#f3b66d"))
            p.drawText(12, 121, f"中部铜管    {mid:g} mm")
            p.setPen(QColor("#85acbe"))
            p.drawText(w - 139, 121, "侧视示意 · 非等比例")
        p.end()


class ModelPage(QWidget):
    progress = Signal(str, str)

    def __init__(self, host):
        super().__init__()
        self.host = host
        self.queue = {}
        self.active = []
        self.stop = Event()
        self.running = False
        self.finished = None
        self.presets = {}
        self.model = None
        self.progress.connect(self.status)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(10)
        self.prefix = QLineEdit("M1")
        self.prefix.setFixedWidth(82)
        self.prefix.setMaxLength(12)
        self.type = combo(list(MODEL_DEFINITIONS))
        self.top = row(
            v,
            label("镜号"),
            self.prefix,
            label("冷却结构"),
            self.type,
            None,
            button(
                "读取现有参数", lambda: self.load(ROOT / "src/parameters_modeling.txt")
            ),
            button("导入 TXT / PMDB", self.choose),
            button("保存参数", self.save),
        )
        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        left = self.editor = QWidget()
        l = QVBoxLayout(left)
        l.setContentsMargins(0, 0, 9, 0)
        l.addWidget(label("单位 mm   ·   单件填初值，批量扫描再填终值和步长", "Note"))
        table = self.table = grid(l, ["参数", "初值", "终值", "步长"])
        table.setColumnWidth(0, 150)
        table.setSelectionBehavior(QAbstractItemView.SelectItems)
        table.setEditTriggers(QAbstractItemView.AllEditTriggers)
        table.verticalHeader().setDefaultSectionSize(33)
        self.summary = label("")
        self.summary.setWordWrap(True)
        l.addWidget(self.summary)
        self.add = button("加入队列", self.enqueue, True)
        row(l, button("恢复默认值", self.reset), None, self.add)
        split.addWidget(left)
        right = QWidget()
        box = QVBoxLayout(right)
        box.setContentsMargins(9, 0, 0, 0)
        self.preview = Preview(Sketch(), self.toggle_preview, self.host.msg)
        box.addWidget(self.preview, 3)
        self.jobs_panel = QWidget()
        box.addWidget(self.jobs_panel, 2)
        box = QVBoxLayout(self.jobs_panel)
        box.setContentsMargins(0, 0, 0, 0)
        self.escape = QShortcut(Qt.Key_Escape, self)
        self.escape.setContext(Qt.WidgetWithChildrenShortcut)
        self.escape.setEnabled(False)
        self.escape.activated.connect(self.restore_preview)
        self.count = label("建模队列", "Note")
        self.remove = button("移除选中", self.delete)
        self.clear = button("清空", self.clear_queue)
        row(box, self.count, None, self.remove, self.clear)
        self.jobs = grid(box, ["镜号", "结构", "铜管 mm", "状态"])
        self.jobs.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.jobs.verticalHeader().setDefaultSectionSize(29)
        self.jobs.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.jobs.currentCellChanged.connect(self.select)
        self.workers = QSpinBox()
        self.workers.setRange(1, 16)
        self.isolated = QCheckBox("隔离建模")
        self.isolated.setToolTip(
            "原求解运行时可用。单独启动后台 SpaceClaim 2024 R2，低优先级逐件建模。"
            "仍需可用的建模许可证，并共享系统内存。"
        )
        self.isolated.toggled.connect(self.toggle_isolation)
        self.start_btn = button("开始建模", self.start, True)
        self.pause = button("暂停", self.stop.set)
        self.pause.setEnabled(False)
        row(
            box,
            self.isolated,
            None,
            label("并发"),
            self.workers,
            None,
            self.pause,
            self.start_btn,
        )
        split.addWidget(right)
        split.setSizes([430, 570])
        v.addWidget(split, 1)
        self.note = path_label()
        self.open = button(
            "打开模型库", lambda: self.host.open_dir(self.host.files / "Model")
        )
        self.use = button("转到求解", self.apply)
        row(v, self.note, self.open, self.use)
        self.type.currentTextChanged.connect(self.switch)
        self.prefix.textChanged.connect(self.refresh)
        self.table.itemChanged.connect(self.refresh)
        self.switch(self.type.currentText())
        self.cache = host.runtime / "model_queue.json"
        if self.cache.is_file():
            try:
                self.queue = {d.name: d for d in restore_queue(self.cache)}
            except (OSError, ValueError, TypeError, KeyError):
                self.host.msg.setText("上次建模队列无法恢复，原文件已保留")
        self.rebuild(save=False)

    def toggle_preview(self):
        expand = not self.editor.isHidden()
        self.editor.setHidden(expand)
        self.jobs_panel.setHidden(expand)
        self.escape.setEnabled(expand)
        self.preview.enlarge.setText("收起" if expand else "放大")

    def toggle_isolation(self, enabled):
        if enabled:
            self.normal_workers = self.workers.value()
            self.workers.setValue(1)
            self.host.msg.setText(self.isolated.toolTip())
        else:
            self.workers.setValue(self.normal_workers)
            self.host.msg.setText("常规建模会在检测到其他 ANSYS 任务时暂停启动。")
        self.workers.setEnabled(not enabled and not self.running)

    def restore_preview(self):
        if self.editor.isHidden():
            self.toggle_preview()

    def values(self):
        return {
            k: [("no", "yes")[self.table.cellWidget(i, 1).currentIndex()], "", ""]
            if k in SWITCHES
            else [self.table.item(i, j).text().strip() for j in range(1, 4)]
            for i, k in enumerate(keys(self.model))
        }

    def switch(self, model, values=None):
        if self.model:
            self.presets[self.model] = self.values()
        self.model = model
        values = values or self.presets.get(model, defaults(model))
        t = self.table
        t.blockSignals(True)
        t.setRowCount(0)
        t.setRowCount(len(keys(model)))
        for i, k in enumerate(keys(model)):
            name = QTableWidgetItem(TITLES[k])
            name.setToolTip(k)
            name.setFlags(Qt.ItemIsEnabled)
            t.setItem(i, 0, name)
            if k in SWITCHES:
                c = combo(["关", "开"])
                c.setCurrentIndex(int(values[k][0] == "yes"))
                c.currentIndexChanged.connect(self.refresh)
                t.setCellWidget(i, 1, c)
                for j in (2, 3):
                    cell = QTableWidgetItem("—")
                    cell.setFlags(Qt.NoItemFlags)
                    t.setItem(i, j, cell)
            else:
                for j, text in enumerate(values[k], 1):
                    cell = QTableWidgetItem(text)
                    cell.setTextAlignment(Qt.AlignCenter)
                    if k in LINKS:
                        cell.setToolTip("留空使用联动值，镜长减 20 mm 或镜宽减 2 mm")
                    t.setItem(i, j, cell)
        t.blockSignals(False)
        self.refresh()

    def reset(self):
        self.switch(self.model, defaults(self.model))

    def refresh(self, *_):
        if not self.model:
            return
        self.jobs.setCurrentCell(-1, -1)
        self.jobs.clearSelection()
        try:
            self.active = expand(
                self.model, self.prefix.text().strip().upper(), self.values()
            )
            first, last = self.active[0], self.active[-1]
            mid = float(first.args[3]) * 1000
            end = float(last.args[3]) * 1000
            optical = [
                float(first.args[keys(self.model).index(k)]) * 1000 for k in LINKS
            ]
            detail = (
                f"{len(self.active)} 个模型    ·    中部铜管 {mid:g}"
                + (f" – {end:g}" if mid != end else "")
                + " mm"
            )
            self.summary.setText(
                detail
                + f"\n光学面留空时联动    ·    首件 {optical[0]:g} × {optical[1]:g} mm"
            )
            self.preview.set_design(
                first, "扫描首件" if len(self.active) > 1 else "当前参数"
            )
            self.add.setEnabled(not self.running)
        except ValueError as exc:
            self.active = []
            self.summary.setText(str(exc))
            self.add.setEnabled(False)
            self.preview.set_design(None, "检查参数", str(exc))

    def load(self, path):
        try:
            model, prefix, values = load_design(path)
        except (OSError, ValueError) as exc:
            self.host.msg.setText(str(exc))
            return
        self.type.blockSignals(True)
        self.type.setCurrentText(model)
        self.type.blockSignals(False)
        self.prefix.setText(prefix)
        self.switch(model, values)
        self.host.msg.setText(
            f"已载入 {Path(path).name}   ·   已换算为毫米，尚未加入队列"
        )

    def choose(self):
        f, _ = QFileDialog.getOpenFileName(
            self,
            "读取模型名或原版参数",
            str(self.host.files / "Model"),
            "参数或模型 (*.txt *.pmdb)",
        )
        if f:
            self.load(f)

    def save(self):
        if not self.active:
            self.host.msg.setText(self.summary.text())
            return
        f, _ = QFileDialog.getSaveFileName(
            self, "另存参数", "parameters_modeling.txt", "参数文件 (*.txt)"
        )
        if f:
            try:
                save_design(f, self.model, self.active[0].prefix, self.values())
                self.host.msg.setText(f"已保存原版米制参数    {f}")
            except (ValueError, OSError) as exc:
                self.host.msg.setText(str(exc))

    def enqueue(self):
        old = len(self.queue)
        self.queue.update({d.name: d for d in self.active})
        self.rebuild()
        self.host.msg.setText(
            f"当前队列 {len(self.queue)} 个模型，可移除选中项或再加一批。"
        )
        show_path(
            self.note,
            f"新增 {len(self.queue) - old} 个，重复 {len(self.active) - len(self.queue) + old} 个。只复用已有文件，不覆盖源模型。",
        )

    def clear_queue(self):
        self.queue.clear()
        self.rebuild()

    def delete(self):
        for index in self.jobs.selectionModel().selectedRows():
            self.queue.pop(self.jobs.item(index.row(), 0).toolTip(), None)
        self.rebuild()

    def rebuild(self, save=True):
        if save:
            try:
                atomic(self.cache, list(self.queue))
            except OSError as exc:
                self.host.msg.setText(f"队列未保存   {exc}")
        self.finished = None
        self.use.setEnabled(False)
        self.start_btn.setEnabled(bool(self.queue))
        self.count.setText(f"建模队列    {len(self.queue)}")
        show_path(self.note, "修改左侧参数后加入队列，同名模型自动去重。")
        fill(
            self.jobs,
            [
                [
                    d.prefix,
                    d.model,
                    float(d.args[3]) * 1000,
                    "已有"
                    if (self.host.files / "Model" / d.name).is_file()
                    else "待建",
                ]
                for d in self.queue.values()
            ],
        )
        self.indices = {}
        for i, d in enumerate(self.queue.values()):
            self.jobs.item(i, 0).setToolTip(d.name)
            self.indices[d.name] = i
        self.refresh()

    def select(self, i, *_):
        if i >= 0 and self.jobs.item(i, 0):
            d = self.queue.get(self.jobs.item(i, 0).toolTip())
            if d:
                self.preview.set_design(d, f"队列第 {i + 1} 件")

    def status(self, name, status):
        if name in self.indices:
            cell = self.jobs.item(self.indices[name], 3)
            cell.setText(status.split(" ")[0])
            cell.setToolTip(status)
        if not status.startswith(("失败", "暂停")):
            self.completed += 1
        self.count.setText(f"已完成    {self.completed} / {len(self.queue)}")

    def lock(self, flag):
        self.running = flag
        for widget in [
            self.start_btn,
            self.remove,
            self.clear,
            self.add,
            self.isolated,
        ]:
            widget.setEnabled(not flag)
        self.workers.setEnabled(not flag and not self.isolated.isChecked())
        self.pause.setEnabled(flag)
        self.refresh()

    def start(self):
        if self.host.job:
            self.host.msg.setText("请等当前操作完成")
            return
        copy_only = all(
            (self.host.files / "Model" / n).is_file()
            and (self.host.files / "Model" / n).stat().st_size > 0
            for n in self.queue
        )
        isolated = self.isolated.isChecked()
        if (
            not copy_only
            and not isolated
            and (busy() or (self.host.q and self.host.q.poll() is None))
        ):
            self.host.msg.setText(
                "检测到 ANSYS 或调度队列，参数和队列已保留。可勾选“隔离建模”后再次开始，或等当前任务结束。"
            )
            return
        if not copy_only:
            message = f"共 {len(self.queue)} 个模型，已有模型直接复用，新建模型自动放入模型库。"
            if isolated:
                message += (
                    "\n新模型将用独立的后台 SpaceClaim 逐件生成，优先级低于正常。"
                    "\n不会接管原求解，但会使用建模许可证并共享 CPU 和内存，可能影响求解速度。"
                    "\n确认开始隔离建模？"
                )
            else:
                message += "其余模型需启动 ANSYS Geometry，是否继续？"
            if (
                QMessageBox.question(
                    self,
                    "建模确认",
                    message,
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No,
                )
                != QMessageBox.Yes
            ):
                return
        self.rebuild()
        self.completed = 0
        self.count.setText(f"已完成    0 / {len(self.queue)}")
        self.stop.clear()
        self.lock(True)
        fn = partial(
            build,
            list(self.queue.values()),
            self.host.runtime / "geometry",
            self.host.files,
            self.workers.value(),
            self.stop,
            self.progress.emit,
            isolated=isolated,
            allow_launch=not copy_only,
            publish=True,
        )
        self.host.async_job(fn, self.done, lambda: self.lock(False))
        if isolated and not copy_only:
            self.host.msg.setText(
                "隔离建模中，逐件生成。点击“暂停”后将在当前模型结束时停止。"
            )

    def done(self, result):
        self.finished, statuses = result
        self.open.setEnabled(True)
        incomplete = [s for s in statuses if s.startswith(("失败", "暂停"))]
        retained = sum(s.startswith("新建 ") for s in statuses)
        summary = f"队列 {len(statuses)} 件    ·    未完成 {len(incomplete)} 件"
        if retained:
            summary += f"    ·    {retained} 件临时目录已保留，可在项目文件检查"
        elif "新建" in statuses:
            summary += f"    ·    已清理 {statuses.count('新建')} 件成功任务的临时目录"
        else:
            summary += "    ·    再次启动将校验并复用已完成模型"
        self.use.setEnabled(not incomplete)
        self.host.refresh_library()
        show_path(self.note, summary)
        self.host.msg.setText(
            incomplete[0] if incomplete else str(self.finished / "Model")
        )

    def apply(self):
        self.host.match.setChecked(False)
        self.host.select_models(list(self.queue))
        self.host.remember_plan()
        self.host.nav.setCurrentRow(2)
        self.host.msg.setText(
            f"已切换至本批 {len(self.queue)} 个模型，当前载荷保持不变。"
        )
