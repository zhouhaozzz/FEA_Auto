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
    w.show()
    for i in range(5):
        w.nav.setCurrentRow(i)
        app.processEvents()
        assert w.stack.currentIndex() == i
        assert not w.grab().isNull()
    assert len(w.beams) == 3
    w.generate()
    until = time.time() + 12
    while w.job and time.time() < until:
        app.processEvents()
        time.sleep(0.03)
    assert not w.job and len(list(w.heatdir.glob("*.txt"))) == 3
    w.estimate_file(next(w.heatdir.glob("*.txt")))
    assert w.preview_u.lines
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
