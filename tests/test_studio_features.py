import ast
from pathlib import Path

import numpy as np
import pytest
from openpyxl import load_workbook

from studio.flux import export, import_grid, integrate, read_grid, workbook, write_grid
from studio.modeling import (
    MODEL_DEFINITIONS,
    build,
    defaults,
    expand,
    keys,
    load_design,
    save_design,
)
from studio.results import export_report, scan
from studio.solver import ROOT, plan


def test_legacy_paths_choose_full_export(tmp_path):
    for folder in ("Deformation", "Deformation_all"):
        (tmp_path / folder).mkdir()
    name = "1_M1_50nm_30.0_0.221_path.txt"
    short = tmp_path / "Deformation" / name
    short.write_text("0 0\n0.3 1\n0.65 0\n")
    full = tmp_path / "Deformation_all" / name
    full.write_text("s\tx\ty\tz\tu\n0 0 0 0 0\n0.3 0.3 0 0 1e-6\n0.65 0.65 0 0 0\n")
    rows = scan(tmp_path)
    assert len(rows) == 1 and rows[0].file == full and rows[0].metrics
    assert scan(short.parent)[0].issue
    full.unlink()
    assert scan(tmp_path)[0].issue


def test_original_layout(tmp_path):
    beams = workbook(ROOT / "examples/beams.xlsx")
    export(beams, tmp_path / "layout", grouped=True)
    for b in beams:
        p = tmp_path / "layout/M1 DEMO/1k" / b.filename
        assert p.with_suffix(".png").stat().st_size > 1000
        assert np.allclose(read_grid(p)[2], b.grid()[2])


def test_non_gaussian_roundtrip(tmp_path):
    path = tmp_path / "input.csv"
    path.write_text(
        "X_m,Y_m,PowerDensity_Wperm2\n0.003,0.002,5000000\n0,0,1000000\n0.003,0,3000000\n0,0.002,2000000\n"
    )
    from studio.flux import header_units

    assert header_units(path) == ("m", "W/m²")
    g = import_grid(path, "m", "W/m²")
    assert np.array_equal(g[2], [[1, 3], [2, 5]])
    assert integrate(g) == 16.5
    h = import_grid(path, "m", "W/m²", True)
    assert np.array_equal(h[2], g[2].T) and integrate(h) == 16.5
    write_grid(tmp_path / "to.txt", g, "X mm")
    write_grid(tmp_path / "to.csv", g, "X mm", True)
    for actual in (read_grid(tmp_path / "to.txt"), import_grid(tmp_path / "to.csv")):
        for a, b in zip(g, actual):
            np.testing.assert_array_equal(a, b)
    path.write_text("0 0 1\n0 1 1\n1 1 1\n1 1 1")
    with pytest.raises(ValueError, match="重复"):
        import_grid(path)


@pytest.mark.parametrize("model", list(MODEL_DEFINITIONS))
def test_geometry_io(model, tmp_path):
    values = defaults(model)
    values["l"] = ["650", "651", "1"]
    values["OFHC_L_mid"] = ["221", "222", "0.5"]
    tasks = expand(model, "M2", values)
    assert len(tasks) == 6
    assert tasks[-1].args[keys(model).index("l_optics")] == "0.631"
    path = tmp_path / "test.txt"
    save_design(path, model, "M2", values)
    assert expand(*load_design(path)) == tasks
    assert expand(*load_design(tasks[0].name)) == [tasks[0]]
    # Read positional assignments from the real scripts without importing CAD.
    code = (ROOT / "Geometry" / MODEL_DEFINITIONS[model]["script"]).read_text(
        encoding="utf-8-sig"
    )
    args = {}
    for node in ast.parse(code).body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            expr = ast.unparse(node.value)
            if expr.startswith(("float(sys.argv[", "sys.argv[")):
                args[node.targets[0].id] = int(expr.split("[")[1].split("]")[0])
    assert [args[key] for key in keys(model)] == list(range(1, len(keys(model)) + 1))
    calls = []

    def mock(cmd, cwd, env, timeout):
        assert Path(cmd[3]).parent == cwd / "Geometry"
        assert env["FEA_GEOMETRY_PREFIX"] == "M2"
        assert env["TEMP"] == str(cwd / "tmp")
        assert cmd[4:] == list(tasks[0].args)
        calls.append(cwd)
        if len(calls) == 1:
            raise RuntimeError("crash")
        dest = cwd / "Files/Model"
        dest.mkdir(parents=True)
        (dest / tasks[0].name).write_bytes(b"model")

    with pytest.raises(RuntimeError, match="ANSYS"):
        build(
            tasks,
            tmp_path / "run",
            tmp_path / "inputs",
            runner=mock,
            guard=lambda: True,
        )

    def go():
        return build(
            [tasks[0]] * 2,
            tmp_path / "run",
            tmp_path / "inputs",
            runner=mock,
            guard=lambda: False,
        )

    output, statuses = go()
    assert len(set(calls)) == 2 and statuses == ["新建"]
    assert go()[1] == ["复用"]
    (output / "Model" / tasks[0].name).write_bytes(b"broken")
    assert go()[1] == ["新建"] and len(calls) == 3


def test_copy_and_plan(tmp_path):
    files = tmp_path / "files"
    for folder in ["Model", "Material", "Heatload"]:
        (files / folder).mkdir(parents=True)
    for mirror in ["M1", "M2"]:
        design = expand("IN 1", mirror, defaults("IN 1"))[0]
        (files / "Model" / design.name).write_bytes(b"old")
    (files / "Material/SYS.engd").write_bytes(b"library")
    (files / "Heatload/001_50nm_M2 SASE_100k.txt").write_text(
        "0,0,1\n0,1,1\n1,0,1\n1,1,1"
    )
    assert len(plan(files, models=[design.name])) == 1
    output, status = build(
        [design],
        tmp_path / "new",
        files,
        guard=lambda: True,
        runner=lambda *_: pytest.fail("must not run"),
    )
    assert (
        status == ["已有"] and (output / "Model" / design.name).read_bytes() == b"old"
    )
    assert len(plan(output, heat_dir=files / "Heatload")) == 1
    (files / "Model" / design.name).write_bytes(b"updated")
    out2, _ = build(
        [design],
        tmp_path / "new",
        files,
        guard=lambda: True,
        runner=lambda *_: pytest.fail("must not run"),
    )
    assert output != out2 and (out2 / "Model" / design.name).read_bytes() == b"updated"


def test_m7_and_validation():
    tasks = expand(*load_design(ROOT / "src/parameters_modeling.txt"))
    assert len(tasks) == 180 and tasks[-1].args[3] == "0.4"
    for invalid in (
        ["5", "1", "0"],
        ["1", "50000", "1"],
        ["1", "2", "-1"],
        ["700", "", ""],
        ["nan", "", ""],
    ):
        with pytest.raises(ValueError):
            expand("IN 1", "M7", {**defaults("IN 1"), "OFHC_L_mid": invalid})


def test_bad_results_isolated(tmp_path):
    sub = tmp_path / "M1 SASE" / "100k" / "50nm"
    sub.mkdir(parents=True)
    for n in range(8):
        x = np.linspace(0, 0.65, 202)
        y = (100 if n == 4 else 1) * 1e-6 * (x - 0.3) ** 2
        f = sub / f"00{n}_M1_50nm_30.0_0.22{n}_path.txt"
        np.savetxt(
            f, np.column_stack((x, x, x, x, y)), header="s\tx\ty\tz\tu", comments=""
        )
    (sub / "broken_path.txt").write_text("bad")
    (sub / "007_M1_50nm_30.0_0.227_face.txt").write_bytes(b"face")
    results = scan(tmp_path)
    assert len(results) == 9 and sum(bool(r.issue) for r in results) == 2
    assert next(r for r in results if r.length == 224).issue
    out = export_report(results, tmp_path / "Report", "full", collect=True)
    assert len(list(out.rglob("*_face.txt"))) == 1
    assert len(scan(tmp_path)) == 9
    assert load_workbook(out / "面形统计.xlsx")["待复核"].max_row == 3
    f.write_text("different")
    with pytest.raises(ValueError, match="刷新"):
        next(r for r in results if r.file == f).curve()


def test_mirror_length_and_group(tmp_path):
    from studio.flux import Beam

    for folder in ("10k", "100k"):
        d = tmp_path / "M5 SASE" / folder
        d.mkdir(parents=True)
        x = np.linspace(0, 0.6, 202)
        np.savetxt(
            d / "001_M5_50nm_30.0_0.221_path.txt",
            np.column_stack((x, x, x, x, (x - 0.3) ** 2 * 1e-6)),
            header="s\tx\ty\tz\tu",
            comments="",
        )
    beams = [Beam("M5 SASE_100k", 1, 50, 120, 2, 1)]
    rows = scan(tmp_path, 6, beams, beams[0].label)
    assert len(rows) == 1 and rows[0].mirror_mm == 600 and rows[0].clipped
    assert rows[0].metrics["footprint_mm"] == 600
    assert len(scan(tmp_path)) == 2
