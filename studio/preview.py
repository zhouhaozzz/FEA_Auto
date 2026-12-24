"""Offline HTML view and isolated tessellator for the parameter editor."""

import json
import os
import sys
from pathlib import Path

from PySide6.QtCore import QProcess, QProcessEnvironment, Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .modeling import SWITCHES, keys
from .widgets import button, label, row

TEMPLATE = Path(__file__).with_suffix(".html")


def parameters(design):
    return {
        k: float(x) * 1000 if k not in SWITCHES else x
        for k, x in zip(keys(design.model), design.args)
    }


def scene_script(design, parts):
    payload = {
        "prefix": design.prefix,
        "model": design.model,
        "values": parameters(design),
        "parts": parts,
    }
    return (
        "setScene("
        + json.dumps(payload, allow_nan=False, separators=(",", ":")).replace(
            "<", "\\u003c"
        )
        + ");"
    )


class Preview(QWidget):
    def __init__(self, fallback, enlarge, status):
        super().__init__()
        self.status = status
        self.fallback = fallback
        self.view = self.design = self.pending = self.script = None
        self.failed = self.loaded = False
        self.source = ""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)
        self.title = label("三维预览")
        self.retry = button("重试", self.restart)
        self.retry.hide()
        self.export = button("导出 HTML", self.save)
        self.export.setToolTip("保存当前模型的交互式三维预览，可在浏览器中离线查看")
        self.export.setEnabled(False)
        self.enlarge = button("放大", enlarge)
        row(layout, self.title, None, self.retry, self.export, self.enlarge)
        self.stack = QStackedWidget()
        self.stack.setMinimumSize(335, 202)
        layout.addWidget(self.stack, 1)
        self.message = label("正在生成三维预览…", "Note")
        self.message.setAlignment(Qt.AlignCenter)
        self.message.setWordWrap(True)
        self.stack.addWidget(self.message)
        self.stack.addWidget(self.fallback)

        self.worker = QProcess(self)
        self.worker.setWorkingDirectory(str(TEMPLATE.resolve().parent.parent))
        env = QProcessEnvironment.systemEnvironment()
        env.insert("OPENBLAS_NUM_THREADS", "1")
        env.insert("OMP_NUM_THREADS", "1")
        env.insert("PYTHONUTF8", "1")
        self.worker.setProcessEnvironment(env)
        self.worker.readyReadStandardOutput.connect(self.receive)
        self.worker.errorOccurred.connect(self.worker_error)
        self.worker.finished.connect(self.worker_error)
        self.delay = QTimer(self)
        self.delay.setSingleShot(True)
        self.delay.timeout.connect(self.request)
        self.timeout = QTimer(self)
        self.timeout.setSingleShot(True)
        self.timeout.timeout.connect(lambda: self.fail("预览生成超时"))
        QApplication.instance().aboutToQuit.connect(self.stop)

    def showEvent(self, event):
        if not self.failed and not self.view:
            self.open_view()
        if self.loaded and self.design and not self.script:
            self.delay.start(1)

    def hideEvent(self, event):
        self.stop()

    def open_view(self):
        try:
            if QApplication.platformName() == "offscreen":
                os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu")
            from PySide6.QtWebEngineWidgets import QWebEngineView

            self.html = TEMPLATE.read_text(encoding="utf8")
        except (ImportError, OSError) as exc:
            self.fail(f"三维预览组件不可用，请安装 requirements.txt 中的依赖。{exc}")
            return
        self.view = QWebEngineView()
        self.view.setAcceptDrops(False)
        self.view.setContextMenuPolicy(Qt.NoContextMenu)
        self.view.page().setBackgroundColor(QColor("#122231"))
        self.view.loadFinished.connect(self.ready)
        self.view.renderProcessTerminated.connect(self.renderer_stopped)
        self.stack.addWidget(self.view)
        self.timeout.start(15000)
        self.view.setHtml(self.html)

    def ready(self, ok):
        if self.sender() != self.view or self.failed:
            return
        self.timeout.stop()
        if not ok:
            self.fail("三维页面加载失败")
            return
        self.loaded = True
        self.request()

    def renderer_stopped(self, *_):
        if self.sender() == self.view:
            self.fail("三维显示进程已退出")

    def set_design(self, design, source, error=""):
        self.source = source
        self.title.setText(
            ("二维示意" if self.failed else "三维预览") + "  ·  " + source
        )
        self.fallback.design = design
        self.fallback.update()
        if design and design == self.design:
            return
        self.design = design
        self.script = None
        if self.loaded and not self.pending:
            self.timeout.stop()
        self.export.setEnabled(False)
        self.delay.stop()
        if not design:
            self.message.setText(error)
            self.stack.setCurrentWidget(self.message)
        elif self.failed:
            self.stack.setCurrentWidget(self.fallback)
        else:
            self.message.setText("正在生成三维预览…")
            self.stack.setCurrentWidget(self.message)
            if self.isVisible():
                self.delay.start(55)

    def request(self):
        if (
            not self.loaded
            or self.failed
            or self.pending
            or self.script
            or not self.design
            or not self.isVisible()
        ):
            return
        self.pending = self.design
        self.timeout.start(10000)
        if self.worker.state() == QProcess.NotRunning:
            self.worker.start(sys.executable, ["-B", "-u", "-m", "studio.preview_mesh"])
            # On Windows, FailedToStart can clear pending before start() returns.
            if self.pending is None:
                return
        payload = (json.dumps(parameters(self.pending)) + "\n").encode()
        if not self.worker.isWritable() or self.worker.write(payload) != len(payload):
            self.fail("无法发送三维预览参数")

    def receive(self):
        if not self.worker.isReadable() or not self.worker.canReadLine():
            return
        line = bytes(self.worker.readLine())
        pending, self.pending = self.pending, None
        self.timeout.stop()
        if self.failed or not pending:
            return
        if pending != self.design:
            self.delay.start(1)
            return
        try:
            parts = json.loads(line)
            if not parts:
                raise ValueError("空几何")
            self.script = scene_script(pending, parts)
        except ValueError:
            self.fail("无法生成该组尺寸的三维几何")
            return
        self.stack.setCurrentWidget(self.view)
        self.timeout.start(10000)
        view = self.view

        def rendered(ok):
            if (
                self.view is not view
                or self.design != pending
                or self.failed
                or not self.script
            ):
                return
            self.timeout.stop()
            if ok:
                self.export.setEnabled(True)
            else:
                self.fail("三维绘制失败")

        self.view.page().runJavaScript(self.script + "true", 0, rendered)

    def worker_error(self, *_):
        if self.pending:
            self.fail("三维几何进程异常退出，请检查预览依赖或参数")

    def stop(self):
        self.delay.stop()
        self.pending = None
        if not self.export.isEnabled():
            self.script = None
        if self.loaded:
            self.timeout.stop()
        if self.worker.state() != QProcess.NotRunning:
            self.worker.kill()
            self.worker.waitForFinished(500)
        if self.worker.isReadable():
            self.worker.readAllStandardOutput()

    def fail(self, reason):
        self.failed = True
        self.timeout.stop()
        self.stop()
        self.script = None
        self.export.setEnabled(False)
        self.retry.show()
        self.title.setText("二维示意  ·  " + self.source)
        if self.design:
            self.stack.setCurrentWidget(self.fallback)
        self.status.setText(reason + "。已切换到二维示意，参数和建模队列保留。")
        self.retry.setToolTip(reason)

    def restart(self):
        if self.view:
            self.stack.removeWidget(self.view)
            self.view.deleteLater()
            self.view = None
        self.failed = self.loaded = False
        self.retry.hide()
        self.title.setText("三维预览  ·  " + self.source)
        self.stack.setCurrentWidget(self.message)
        self.status.setText("拖动旋转，滚轮缩放，右键平移，双击复位。")
        self.open_view()

    def save(self):
        if not self.script:
            return
        html = self.html.replace("/*__SCENE__*/", self.script)
        name = f"{self.design.prefix}_{self.design.model}_3D.html"
        path, _ = QFileDialog.getSaveFileName(
            self, "导出离线三维预览", name, "HTML (*.html)"
        )
        if path:
            try:
                Path(path).write_text(html, encoding="utf8")
                self.status.setText(f"已保存离线三维预览   {path}")
            except OSError as exc:
                self.status.setText(str(exc))
