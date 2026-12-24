"""Geometry regression checks and a real, offline WebEngine round trip."""

import os
import time

import pytest

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtCore import QUrl
from PySide6.QtWidgets import QFileDialog

from studio import ui
from studio.modeling import defaults, expand
from studio.preview import parameters
from studio.preview_mesh import scene, solids


def sample(model):
    return parameters(expand(model, "M1", defaults(model))[0])


def test_in_symmetric_slots_and_pipes():
    v = sample("IN 1")
    mirror, front, back = list(solids(v))
    assert mirror[2].volume() == pytest.approx(650 * 60 * 50)
    assert front[2].bounding_box() == pytest.approx((-110.5, 30, -10, 110.5, 38, -2))
    assert back[2].bounding_box() == pytest.approx((-110.5, -38, -10, 110.5, -30, -2))
    assert front[2].genus() == back[2].genus() == 1  # through-bores
    v["kaicao"] = "yes"
    assert next(solids(v))[2].volume() == pytest.approx(650 * (60 * 50 - 2 * 7 * 7))
    optics = scene(v)[-1]
    assert optics["material"] == "optics"
    assert optics["vertices"][0] == pytest.approx([-315, -29, 0])


def test_inga_ring_and_straight_slot():
    v = sample("INGA 1")
    block, pipe, alloy = list(solids(v))
    assert pipe[2].bounding_box() == pytest.approx(
        (-110.5, 22, -22.5, 110.5, 62, -10.5)
    )
    assert alloy[2].bounding_box()[4] == pytest.approx(28)
    v["notch_enabled"] = "yes"
    cut = next(solids(v))[2]
    assert block[2].volume() - cut.volume() == pytest.approx((650 * 60 - 630 * 44) * 8)
    v.update(notch_enabled="no", xiakuan_ingac=550)
    assert next(solids(v))[2].volume() == pytest.approx(
        650 * 60 * 50 - 2 * 550 * 10 * 8
    )


def test_inga_three_segments_and_mounting_slots():
    v = sample("INGA 3")
    _, mid, pos, neg, alloy = list(solids(v))
    assert (mid[2].genus(), pos[2].genus(), neg[2].genus()) == (1, 2, 2)
    assert pos[2].bounding_box()[0] == pytest.approx(221 / 2 + 5)
    assert neg[2].bounding_box()[3] == pytest.approx(-221 / 2 - 5)
    assert (alloy[2] ^ pos[2]).volume() == pytest.approx(0)
    v.update(kong_length=35, GAP_CU=7)
    side = list(solids(v))[2][2]
    assert side.bounding_box()[0] == pytest.approx(221 / 2 + 7)
    assert pos[2].volume() - side.volume() == pytest.approx(10 * 13 * 3)


def test_preview_update_export_and_recovery(tmp_path, monkeypatch):
    monkeypatch.setattr(ui, "LOCAL", tmp_path)
    monkeypatch.setattr(ui, "RUNTIME", tmp_path / "run")
    monkeypatch.setattr(ui, "DATA", tmp_path / "files")
    app = ui.QApplication.instance() or ui.QApplication([])
    window = ui.Window()
    window.show()
    window.nav.setCurrentRow(1)
    m = window.models
    p = m.preview

    def wait(condition):
        until = time.monotonic() + 15
        while not condition() and time.monotonic() < until:
            app.processEvents()
            time.sleep(0.01)
        assert condition(), (window.msg.text(), p.retry.toolTip())

    def js(code, view=None):
        replies = []
        (view or p.view).page().runJavaScript(code, 0, replies.append)
        wait(lambda: bool(replies))
        return replies[0]

    try:
        wait(p.export.isEnabled)
        assert js("data.model") == "IN 1"
        assert js("pixels.some(pixel=>pixel!==0)")
        m.table.item(3, 2).setText("223")
        m.table.item(3, 3).setText("1")
        m.enqueue()
        m.type.setCurrentText("INGA 3")
        wait(p.export.isEnabled)
        assert js("data.parts.length") == 6
        assert js('$("split").click(); split')
        assert js('$("layers").lastChild.click(); hidden.has("copper")')
        assert js('$("reset").click(); !split && !hidden.size')
        m.jobs.selectRow(1)
        m.jobs.selectRow(2)
        wait(p.export.isEnabled)
        assert js("data.values.OFHC_L_mid") == 223
        assert js("data.model") == "IN 1"
        target = tmp_path / "preview.html"
        monkeypatch.setattr(
            QFileDialog, "getSaveFileName", lambda *_: (str(target), "")
        )
        p.export.click()
        standalone = type(p.view)()
        standalone.show()
        try:
            loaded = []
            standalone.loadFinished.connect(loaded.append)
            standalone.load(QUrl.fromLocalFile(str(target)))
            wait(lambda: bool(loaded))
            assert loaded[0] and js("data.values.OFHC_L_mid", standalone) == 223
            assert js("preset(3); yaw", standalone) == 90
        finally:
            standalone.close()

        m.table.item(3, 1).setText("900")
        assert not p.design and not p.export.isEnabled()
        m.reset()
        p.delay.stop()
        p.request()
        assert p.pending
        p.worker.kill()  # Only the preview worker started by this temporary window.
        wait(lambda: p.failed)
        assert p.fallback.isVisible() and m.add.isEnabled() and len(m.queue) == 3
        p.retry.click()
        wait(p.export.isEnabled)
        assert js("data.model") == "INGA 3"
        m.jobs.selectRow(2)
        m.delete()
        wait(p.export.isEnabled)
        assert js("data.model") == "INGA 3"
        assert len(m.queue) == 2 and m.jobs.currentRow() == -1
    finally:
        window.close()
        app.processEvents()
