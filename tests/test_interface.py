import os
import time

os.environ["QT_QPA_PLATFORM"] = "offscreen"
import pytest

from studio import ui
from studio.__main__ import dispatch
from studio.flux import audit, export, workbook
from studio.solver import ROOT


def test_app(tmp_path, monkeypatch):
    monkeypatch.setattr(ui, "LOCAL", tmp_path)
    monkeypatch.setattr(ui, "RUNTIME", tmp_path / "run")
    monkeypatch.setattr(ui, "DATA", tmp_path / "files")
    app = ui.QApplication.instance() or ui.QApplication([])
    w = ui.Window()
    # Qt calls QWidget.metric() during layout, even for pages not yet shown.
    assert callable(w.results.metric)
    assert w.results.logicalDpiX() > 0 and w.results.logicalDpiY() > 0
    w.show()
    for i in range(6):
        w.nav.setCurrentRow(i)
        app.processEvents()
        assert w.stack.currentIndex() == i
        assert not w.grab().isNull()
    assert len(w.beams) == 3
    wait(app, w)
    w.nav.setCurrentRow(0)
    c = w.converter
    c.go.click()
    wait(app, w)
    assert len(list(c.out.glob("*.txt"))) == 3 and w.heatdir == c.out
    assert c.out == w.files / "Heatload"
    assert len(list((c.out / "预览图").glob("*.png"))) == 3
    c.go.click()
    wait(app, w)
    assert len(list(c.out.glob("*.txt"))) == 3 and not list(c.out.glob("Heatload_*"))
    w.nav.setCurrentRow(5)
    wait(app, w)
    assert w.project.table.rowCount() == 1
    w.project.tabs.button(1).click()
    wait(app, w)
    assert w.outputs.selected().path.parent == c.out
    w.nav.setCurrentRow(0)
    c.send.click()
    assert w.stack.currentIndex() == 2 and w.heatdir == c.out
    initial = c.out
    monkeypatch.setattr(w, "folder", lambda *_: initial)
    c.inspect.click()
    wait(app, w)
    assert c.out == w.files / "Heatload/核对记录"
    w.nav.setCurrentRow(5)
    wait(app, w)
    w.outputs.category.setCurrentText("载荷核对")
    assert "一致 3 " in w.outputs.selected().title
    w.nav.setCurrentRow(0)
    c.mode.button(1).click()
    c.fields[2].setText("-4")
    assert not c.go.isEnabled()
    c.edit_selected()
    assert c.go.isEnabled()
    c.mode.button(2).click()
    c.load_map(next(w.heatdir.glob("*.txt")))
    c.swap.click()
    (tmp_path / "自选导出").mkdir()
    c.set_dest(tmp_path / "自选导出")
    c.go.click()
    wait(app, w)
    assert len(list(c.out.glob("*.txt"))) == 1
    w.nav.setCurrentRow(1)
    m = w.models
    m.table.item(3, 2).setText("223")
    m.table.item(3, 3).setText("1")
    assert len(m.active) == 3
    m.add.click()
    m.add.click()
    assert len(m.queue) == 3
    for kind in ("INGA 1", "INGA 3", "IN 1"):
        m.type.setCurrentText(kind)
        assert m.active and m.active[0].model == kind
    monkeypatch.setattr("studio.model_page.busy", lambda: True)
    m.start_btn.click()
    assert not w.job and "隔离建模" in w.msg.text() and "ANSYS" in w.msg.text()
    m.workers.setValue(4)
    m.isolated.click()
    assert not m.workers.isEnabled() and m.workers.value() == 1
    monkeypatch.setattr(ui.QMessageBox, "question", lambda *_: ui.QMessageBox.No)
    m.start_btn.click()
    assert not w.job and len(m.queue) == 3
    calls = []

    def simulate(
        designs, root, existing, workers, stop, tick, *, isolated, allow_launch, publish
    ):
        assert allow_launch
        calls.append((len(designs), workers, isolated))
        return root, ["暂停"] * len(designs)

    monkeypatch.setattr("studio.model_page.build", simulate)
    monkeypatch.setattr(ui.QMessageBox, "question", lambda *_: ui.QMessageBox.Yes)
    m.start_btn.click()
    assert m.running and not m.isolated.isEnabled()
    wait(app, w)
    assert calls == [(3, 1, True)]
    assert m.isolated.isEnabled() and not m.workers.isEnabled()
    assert not m.use.isEnabled()
    m.isolated.click()
    assert m.workers.isEnabled() and m.workers.value() == 4
    w.close()
    w = ui.Window()
    assert len(w.models.queue) == 3
    w.nav.setCurrentRow(5)
    wait(app, w)
    w.project.tabs.button(1).click()
    wait(app, w)
    assert len(w.outputs.items) == 5 and c.out in {
        x.path.parent for x in w.outputs.items
    }
    assert w.converter.dest == c.dest and len(w.heat_names) == 3
    w.close()
    w = ui.Window(True)
    w.show()
    app.processEvents()
    assert not w.nav.isVisible() and not w.converter.send.isVisible()
    w.close()


def wait(app, w):
    until = time.monotonic() + 14
    while (
        w.job or (not w.standalone and w.outputs.reader)
    ) and time.monotonic() < until:
        app.processEvents()
        time.sleep(0.02)
    app.processEvents()
    assert not w.job, w.msg.text()
    assert w.standalone or not w.outputs.reader


def test_results_ui(tmp_path, monkeypatch):
    from zipfile import ZipFile

    import numpy as np
    from openpyxl import load_workbook

    monkeypatch.setattr(ui, "LOCAL", tmp_path)
    monkeypatch.setattr(ui, "RUNTIME", tmp_path / "run")
    monkeypatch.setattr(ui, "DATA", tmp_path / "files")
    src = tmp_path / "validation_data/results"
    src.mkdir(parents=True)
    for n in range(4):
        for wave in (10, 20, 30):
            x = np.linspace(0, 0.65, 202)
            y = (n + wave) * 1e-6 * (x - 0.3) ** 2
            f = src / f"00{n}_M1_{wave}nm_30.0_0.22{n}_path.txt"
            np.savetxt(
                f, np.column_stack((x, x, x, x, y)), header="s\tx\ty\tz\tu", comments=""
            )
    app = ui.QApplication.instance() or ui.QApplication([])
    w = ui.Window()
    w.resize(1120, 690)
    w.show()
    w.nav.setCurrentRow(4)
    wait(app, w)
    r = w.results
    assert len(r.records) == 12 and len(r.chart.series) == 3
    assert r.view.currentIndex() == 3 and r.dpi.value() == 300
    assert not r.bundle.isChecked() and not r.collect.isChecked()
    assert r.single.isEnabled() and r.four.isEnabled()
    assert r.chart.limits() is None
    name = "studio.results_page.QFileDialog.getSaveFileName"
    monkeypatch.setattr(name, lambda *_: ("", ""))
    r.single.click()
    assert not w.job and not list(r.dest.iterdir())
    path = r.dest / "当前图"
    monkeypatch.setattr(name, lambda *_: (str(path), "SVG (*.svg)"))
    r.single.click()
    wait(app, w)
    svg = path.with_suffix(".svg")
    assert list(r.dest.iterdir()) == [svg]
    assert "OFHC Length / mm" in svg.read_text(encoding="utf8")
    w.nav.setCurrentRow(5)
    wait(app, w)
    w.project.tabs.button(1).click()
    wait(app, w)
    assert w.outputs.selected().path == svg and "图片" in w.outputs.info.text()
    w.nav.setCurrentRow(4)
    from PySide6.QtWidgets import QDialog, QPushButton

    r.preview.click()
    wait(app, w)
    win = r.findChild(QDialog)
    assert win and win.isVisible()
    path = tmp_path / "预览另存.png"
    monkeypatch.setattr(name, lambda *_: (str(path), "PNG (*.png)"))
    next(b for b in win.findChildren(QPushButton) if "保存当前图" in b.text()).click()
    wait(app, w)
    assert path.read_bytes().startswith(b"\x89PNG")
    r.compare_profiles()
    assert r.view.currentIndex() == 0
    for mode in range(3):
        r.view.setCurrentIndex(mode)
        assert len(r.chart.series) == 3 and r.single.isEnabled()
        assert not r.trend_metric.isVisible()
    r.view.setCurrentIndex(3)
    assert r.trend_metric.isVisible()
    r.trend_metric.setCurrentIndex(1)
    assert r.chart.unit == "nrad"
    assert len(r.chart.series) == 3 and all(
        len(line[1]) == 4 for line in r.chart.series
    )
    r.filters[1].setCurrentIndex(1)
    assert len(r.visible) == 4 and len(r.chart.series) == 1
    monkeypatch.setattr(w, "folder", lambda *_: tmp_path / "四图")
    (tmp_path / "四图").mkdir()
    r.choose_dest()
    monkeypatch.setattr(w, "folder", lambda *_: pytest.fail("重复选择保存位置"))
    r.four.click()
    wait(app, w)
    assert r.last == tmp_path / "四图"
    assert len(list(r.last.glob("*.png"))) == 4
    monkeypatch.setattr(ui.QMessageBox, "question", lambda *_: ui.QMessageBox.No)
    r.four.click()
    assert "取消" in w.msg.text() and not w.job
    r.save.click()
    wait(app, w)
    assert (r.last / "M1_面形统计.xlsx").exists()
    assert not (r.last / "当前视图.png").exists()
    assert not (r.last / "raw").exists()
    assert not list(tmp_path.rglob("*.zip"))
    r.bundle.click()
    r.collect.click()
    r.save.click()
    wait(app, w)
    assert load_workbook(r.last / "面形统计.xlsx").active.max_row == 5
    assert len(list(r.last.rglob("*_path.txt"))) == 4
    with ZipFile(r.last.with_suffix(".zip")) as pack:
        assert "当前视图.png" in pack.namelist()
    assert r.last.parent == tmp_path / "四图"
    w.nav.setCurrentRow(5)
    wait(app, w)
    assert w.outputs.items[0].path == r.last and "ZIP" in w.outputs.items[0].detail
    assert len(w.outputs.items) == 8
    w.nav.setCurrentRow(4)
    r.scope.setCurrentIndex(2)
    assert not r.visible and not r.save.isEnabled()
    r.group.setCurrentIndex(1)
    wait(app, w)
    assert len(r.visible) == 12 and r.records[0].foot == 112
    r.problem.click()
    assert not r.visible and not r.save.isEnabled()
    assert not r.single.isEnabled() and not r.four.isEnabled()
    w.close()
    w = ui.Window()
    assert w.results.dest == tmp_path / "四图"
    w.nav.setCurrentRow(4)
    wait(app, w)
    w.results.trend_metric.setCurrentIndex(4)
    w.results.quick.click()
    wait(app, w)
    assert (w.results.dest / "M1_pv.png").is_file()
    w.close()


def test_project_mirrors_and_restart(tmp_path, monkeypatch):
    from examples.create_results import generate
    from studio.library import Preferences
    from studio.modeling import defaults, expand

    monkeypatch.setattr(ui, "LOCAL", tmp_path)
    monkeypatch.setattr(ui, "RUNTIME", tmp_path / "run")
    monkeypatch.setattr(ui, "DATA", tmp_path / "files")
    for mirror in ("M1", "M2"):
        d = expand("IN 1", mirror, defaults("IN 1"))[0]
        model = ui.DATA / "Model" / d.name
        model.parent.mkdir(exist_ok=True, parents=True)
        model.write_bytes(b"cad")
    generate(tmp_path / "old/M1 SASE/10k")
    generate(ui.DATA / "结果/M1/path")
    ui.RUNTIME.mkdir()
    Preferences(ui.RUNTIME).save(history=tmp_path / "old")
    app = ui.QApplication.instance() or ui.QApplication([])
    w = ui.Window()
    w.show()
    p = w.project
    assert w.nav.currentRow() == 5 and p.table.rowCount() == 2
    assert p.table.item(0, 5).text() == p.table.item(0, 7).text() == "42"
    p.legacy.click()
    wait(app, w)
    assert len(w.results.records) == 42 and w.results.dest == ui.DATA / "后处理/M1/原版"
    w.nav.setCurrentRow(5)
    p.analysis.click()
    wait(app, w)
    assert len(w.results.records) == 42 and w.results.dest == ui.DATA / "后处理/M1"
    w.nav.setCurrentRow(5)
    p.table.selectRow(1)
    p.solve.click()
    assert w.mirror.currentText() == "M2" and len(w.listed) == 1
    loads = ui.DATA / "Heatload"
    loads.mkdir()
    names = ["001_10nm_M1 DEMO_10k.txt", "002_20nm_M1 DEMO_10k.txt"]
    for name in names:
        (loads / name).write_bytes(b"heat")
    w.set_heat(loads, names[:1])
    assert w.mirror.currentText() == "M1" and w.totals[1].text() == "1"
    w.close()
    w = ui.Window()
    assert w.settings()["mirror"] == "M1" and w.heat_names == names[:1]
    w.nav.setCurrentRow(4)
    wait(app, w)
    assert w.results.source == ui.DATA / "结果/M1/path"
    w.close()


def test_current_monitor(tmp_path, monkeypatch):
    from studio.journal import Journal

    monkeypatch.setattr(ui, "LOCAL", tmp_path)
    monkeypatch.setattr(ui, "RUNTIME", tmp_path / "run")
    monkeypatch.setattr(ui, "DATA", tmp_path / "files")
    opened = []
    monkeypatch.setattr(ui, "reveal", opened.append)
    app = ui.QApplication.instance() or ui.QApplication([])
    w = ui.Window()
    w.show()
    db = Journal(w.queue)
    db.seed([("OLD-thermal", "past", "thermal")])
    db.update("OLD-thermal", "failed", "old")
    db.seed([("ABC-" + s, "new", s) for s in ("thermal", "structure", "optics")])
    folder = w.queue / "ABC/t1"
    folder.mkdir(parents=True)
    (folder / "stage.log").write_text(
        "[Warning] 目标节点在源点数据的边界之外。\n", encoding="utf8"
    )
    data = folder / "data"
    data.write_bytes(b"thermal")
    db.update("ABC-thermal", "running")
    db.checkpoint("ABC-thermal", "ABC", [data], folder)
    w.nav.setCurrentRow(3)
    app.processEvents()
    assert w.records.rowCount() == 3 and "失败 0" in w.state.text()
    assert w.notice.isVisible() and "映射警告" in w.notice.text()
    w.show_log.click()
    assert opened == [folder]
    db.update("ABC-structure", "running")
    db.update("ABC-structure", "failed", "缺少坐标")
    (w.queue / "pause").touch()
    w.refresh()
    assert "缺少坐标" in w.notice.text() and "已暂停" in w.state.text()
    assert not w.pause_btn.isEnabled()
    w.close()


def test_audit(tmp_path):
    beams = workbook(ROOT / "examples/beams.xlsx")
    export(beams, tmp_path / "heat")
    assert all(
        row[-1] == "match"
        for row in audit(beams, tmp_path / "heat", tmp_path / "check.csv")
    )
    f = next((tmp_path / "heat").glob("*.txt"))
    f.rename(f.with_name(f.name.replace("DEMO", "OTHER")))
    assert (
        sum(
            r[-1] == "no reference"
            for r in audit(beams, tmp_path / "heat", tmp_path / "diff.csv")
        )
        == 1
    )


def test_busy_guard(tmp_path, monkeypatch):
    monkeypatch.setattr("studio.__main__.busy", lambda: True)
    with pytest.raises(RuntimeError, match="已有求解器"):
        dispatch(dict(files=str(tmp_path)), tmp_path / "run", True)
    assert not (tmp_path / "run").exists()


def test_real_excel_scope_survives_navigation_and_restart(tmp_path, monkeypatch):
    from shutil import copyfile

    from examples.create_results import generate

    monkeypatch.setattr(ui, "LOCAL", tmp_path)
    monkeypatch.setattr(ui, "RUNTIME", tmp_path / "runtime")
    monkeypatch.setattr(ui, "DATA", tmp_path / "project")
    source = tmp_path / "paths"
    generate(source)
    excel = tmp_path / "chosen.xlsx"
    copyfile(ROOT / "examples/beams.xlsx", excel)
    app = ui.QApplication.instance() or ui.QApplication([])
    w = ui.Window()
    w.show()
    w.converter.set_excel(excel)
    w.analyze(source)
    wait(app, w)
    r = w.results
    assert r.scope.currentIndex() == 3 and r.group.currentText() == "自动匹配"
    assert r.records[0].foot == 168 and "中心 S 325" in r.table.item(0, 0).toolTip()
    r.scope.setCurrentIndex(2)
    wait(app, w)
    w.analyze(source)
    wait(app, w)
    assert r.scope.currentIndex() == 2 and r.records[0].foot == 112
    w.close()
    w = ui.Window()
    w.show()
    w.nav.setCurrentRow(4)
    wait(app, w)
    assert w.results.scope.currentIndex() == 2 and w.results.records[0].foot == 112
    w.close()
    excel.unlink()
    w = ui.Window()
    w.show()
    w.nav.setCurrentRow(4)
    wait(app, w)
    assert not w.results.records and not w.results.quick.isEnabled()
    assert w.results.excel == excel and "chosen.xlsx" in w.msg.text()
    w.close()
