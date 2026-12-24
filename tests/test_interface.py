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
    assert len(list(c.out.glob("*.txt"))) == 3 and w.heatdir != c.out
    assert c.out.parent == w.runtime / "成果/功率密度"
    w.nav.setCurrentRow(5)
    wait(app, w)
    assert w.outputs.selected().path == c.out
    w.nav.setCurrentRow(0)
    c.send.click()
    assert w.stack.currentIndex() == 2 and w.heatdir == c.out
    initial = c.out
    monkeypatch.setattr(w, "folder", lambda *_: initial)
    c.inspect.click()
    wait(app, w)
    assert c.out == w.runtime / "成果/载荷核对"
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
    c.dest = tmp_path / "自选导出"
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
        designs, root, existing, workers, stop, tick, *, isolated, allow_launch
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
    assert len(w.outputs.items) == 3 and c.out in {x.path for x in w.outputs.items}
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
    from openpyxl import load_workbook
    import numpy as np
    from zipfile import ZipFile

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
    r.view.setCurrentIndex(3)
    assert r.trend_metric.isVisible()
    r.trend_metric.setCurrentIndex(1)
    assert r.chart.unit == "nrad"
    assert len(r.chart.series) == 3 and all(
        len(line[1]) == 4 for line in r.chart.series
    )
    r.filters[1].setCurrentIndex(1)
    assert len(r.visible) == 4 and len(r.chart.series) == 1
    r.collect.click()
    r.save.click()
    wait(app, w)
    assert load_workbook(r.last / "面形统计.xlsx").active.max_row == 5
    assert len(list(r.last.rglob("*_path.txt"))) == 4
    with ZipFile(r.last.with_suffix(".zip")) as pack:
        assert "当前视图.png" in pack.namelist()
    assert r.last.parent == w.runtime / "成果/后处理"
    w.nav.setCurrentRow(5)
    wait(app, w)
    assert w.outputs.selected().path == r.last and "ZIP" in w.outputs.selected().detail
    w.nav.setCurrentRow(4)
    r.scope.setCurrentIndex(2)
    assert not r.visible and not r.save.isEnabled()
    r.group.setCurrentIndex(1)
    wait(app, w)
    assert len(r.visible) == 12 and r.records[0].foot == 112
    r.problem.click()
    assert not r.visible and not r.save.isEnabled()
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
