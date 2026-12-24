import math

import numpy as np
import pytest
from openpyxl import Workbook

from studio.flux import Beam, export, integrate, read_grid, workbook
from studio.optics import analyze, report
from studio.screen import Screen, Section


def test_heat(tmp_path):
    b = Beam("M1 SASE_100k", 1, 50, 10, 2, 1.5)
    for k in (2, 4, 6):
        g = b.grid(k)
        assert abs(integrate(g) / b.watts - math.erf(k / 2**1.5) ** 2) < 5e-5
    export([b], tmp_path / "new")
    a = read_grid(tmp_path / "new" / b.filename)
    for x, y in zip(a, g):
        np.testing.assert_allclose(x, y, rtol=1e-13)
    with pytest.raises(FileExistsError):
        export([b], tmp_path / "new")


def test_sheet(tmp_path):
    w = Workbook()
    for i, v in enumerate([50, 23, 4, 0.07, 0.1235]):
        w.active.append(["M1 SASE_100k" if not i else None, "parameter", v])
    f = tmp_path / "params.xlsx"
    w.save(f)
    assert workbook(f)[0].watts == 0.124
    with pytest.raises(ValueError):
        Beam("../example", 1, 50, 2, 2, 3)
    with pytest.raises(ValueError):
        Beam("M1 SASE_100k", 1, 50, 2, 0, 3)


def test_optics(tmp_path):
    f = tmp_path / "001_M1_50nm_30.0_0.3_path.txt"
    x = np.linspace(0, 1, 201)
    y = 4e-6 * (x - 0.5) ** 2 + 1e-6 * x
    np.savetxt(f, np.column_stack((x, x, x, x, y)), header="s\tx\ty\tz\tu", comments="")
    r = analyze(f)
    assert abs(r["radius_km"] - 125) < 1e-6
    assert r["detrended_nm"] < 1e-9 and abs(r["PV_nm"] - 1000) < 1e-7
    assert np.isclose(analyze(f, 400)["footprint_mm"], 410)
    rows = report(
        [f], tmp_path / "test.xlsx", [Beam("M1 SASE_100k", 1, 50, 50, 1, 1)], span=4
    )
    assert rows[0]["footprint_mm"] < 215
    f.write_text("a\tb\n1 2 3 4 nan\n")
    with pytest.raises(ValueError):
        analyze(f)


def test_section():
    model = Screen(Section(nx=12, nz=4, cooling_length=0.65))
    q = np.ones_like(model.x)
    q[[0, -1]] *= 0.5
    q /= q.sum()
    t, u = model.solve(q)
    p = model.section
    assert np.allclose(
        t[model.top], (1 / p.h + p.thickness / p.k) / (p.width * p.length)
    )
    assert np.max(abs(model.solve(0 * q)[1])) == 0
    g = model.gaussian(40)
    out = model.sweep([q, g], [[0.2, 0.4], [1, 2]])
    np.testing.assert_allclose(out[0], model.solve(0.2 * q + 0.4 * g), atol=1e-14)
