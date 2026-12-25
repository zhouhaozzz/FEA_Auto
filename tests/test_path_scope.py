import json
from io import BytesIO

import numpy as np
import pytest
from openpyxl import Workbook, load_workbook
from PIL import Image

from src.path_window import path_bounds
from studio.figures import render, save_chart, trend_chart
from studio.flux import Beam
from studio.journal import sha
from studio.results import export_report, optics_report, scan


def path(folder, mirror="M5", mm=600, origin=0, reverse=False):
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / f"001_{mirror}_50nm_30.0_0.221_path.txt"
    s = np.linspace(0, mm / 1000, mm // 5 + 1)
    x = s - mm / 2000
    np.savetxt(
        file,
        np.column_stack((s + origin, -x if reverse else x, x * 0, x * 0, x**3 * 1e-6)),
        header="S (m)\tX (m)\tY (m)\tZ (m)\tU (m)",
        comments="",
    )
    return file


def sheet(folder):
    book = Workbook()
    for m, k, sigma in [("M5", 10, 10), ("M5", 100, 50), ("M50", 100, 40)]:
        for i, value in enumerate([50, sigma, 2, 0.01, 3]):
            book.active.append([None if i else f"{m} SASE_{k}k", "beam", value])
    excel = folder / "beams.xlsx"
    book.save(excel)
    return excel


def test_auto_group_origin_reversal_and_trace(tmp_path):
    excel = sheet(tmp_path)
    first = path(tmp_path / "M5 SASE/100k/50nm", origin=0.02, reverse=True)
    path(tmp_path / "M50 SASE/100k", "M50", 650)
    rows = scan(tmp_path, 6, beam_file=excel)
    a, b = rows
    assert [r.beam_group for r in rows] == ["M5 SASE_100k", "M50 SASE_100k"]
    assert (a.foot, b.foot) == (300, 240)
    assert (a.mirror_mm, b.mirror_mm) == pytest.approx((600, 650))
    assert a.bounds["center_s_mm"] == pytest.approx(320)
    assert b.bounds["center_s_mm"] == pytest.approx(325)
    assert a.bounds["center_x_mm"] == pytest.approx(0)
    assert (a.bounds["start_x_mm"], a.bounds["end_x_mm"]) == pytest.approx((155, -155))
    assert a.bounds["points"] == 63 and not a.clipped
    assert a.metrics["footprint_mm"] == pytest.approx(310)
    assert "中心 S 320" in a.summary
    dest = export_report(rows, tmp_path / "report", "6σ")
    book = load_workbook(dest / "面形统计.xlsx", read_only=True)
    header, vals, _ = book.active.values
    record = dict(zip(header, vals))
    assert record["路径 SHA-256"] == sha(first)
    assert record["参数表 SHA-256"] == sha(excel)
    assert record["中心 S / mm"] == pytest.approx(320)
    book.close()
    output = tmp_path / "cli.xlsx"
    optics_report(tmp_path, output, excel)
    book = load_workbook(output, read_only=True)
    header, vals, _ = book["Optics"].values
    assert header[0] == "file" and dict(zip(header, vals))[
        "center_s_mm"
    ] == pytest.approx(320)
    book.close()


def test_changed_inputs_block_report_and_images(tmp_path):
    excel = sheet(tmp_path)
    file = path(tmp_path / "100k")
    rows = scan(tmp_path, 6, beam_file=excel)
    chart = trend_chart(rows, "height_nm")
    png = render(chart, 72)
    with Image.open(BytesIO(png)) as img:
        info = json.loads(img.info["Description"])
    assert info["windows"][0]["center_s_mm"] == 300
    assert info["windows"][0]["beam_sha256"] == sha(excel)
    assert str(tmp_path) not in json.dumps(info)
    for fmt in ("tiff", "pdf", "svg"):
        assert render(chart, 72, fmt)
    excel.write_bytes(b"changed")
    with pytest.raises(ValueError, match="光斑参数"):
        export_report(rows, tmp_path / "stale", "6σ")
    with pytest.raises(ValueError, match="光斑参数"):
        save_chart(chart, tmp_path / "stale.png", 72)
    assert not (tmp_path / "stale").exists() and not (tmp_path / "stale.png").exists()
    full = scan(tmp_path)
    file.write_bytes(b"changed")
    with pytest.raises(ValueError, match="刷新"):
        export_report(full, tmp_path / "stale", "全长")


def test_ambiguous_missing_or_conflicting_groups(tmp_path):
    excel = sheet(tmp_path)
    path(tmp_path)
    (r,) = scan(tmp_path, 6, beam_file=excel)
    assert not r.metrics and "2 组" in r.issue
    (r,) = scan(tmp_path, 6, group="M5 SASE_100k", beam_file=excel)
    assert r.metrics and r.foot == 300
    (r,) = scan(tmp_path, 6, [Beam("M50 SASE_100k", 1, 50, 10, 1, 2)])
    assert "0 组" in r.issue and not r.metrics
    path(tmp_path / "M5 SASE/20k")
    (bad,) = scan(tmp_path / "M5 SASE/20k", 6, beam_file=excel)
    assert "0 组" in bad.issue and not bad.metrics


def test_reject_bad_units_and_inconsistent_geometry(tmp_path):
    file = path(tmp_path)
    original = file.read_bytes()
    for unit in (b"(mm)", b"[cm]"):
        file.write_bytes(original.replace(b"(m)", unit, 1))
        (row,) = scan(tmp_path)
        assert "单位" in row.issue and not row.metrics
    file.write_bytes(original)
    (row,) = scan(tmp_path, length=650)
    assert "镜长" in row.issue and not row.metrics
    s = np.linspace(0, 0.6, 201)
    with pytest.raises(ValueError, match="标称"):
        path_bounds(s, s, None, 650)
    for bad in (np.zeros_like(s), s * 0.95):
        with pytest.raises(ValueError, match="坐标"):
            path_bounds(s, bad, None)
    with pytest.raises(ValueError, match="递增"):
        path_bounds(s[::-1], s, None)


def test_archive_metadata_cannot_override_measured_length(tmp_path):
    file = path(tmp_path / "path")
    model = "M5_0.65_0.06_0.05_0.221_0.63.pmdb"
    meta = dict(
        format="studio-1",
        models={model: "model"},
        waves={"50nm": "heat"},
        series=dict(
            geometry=["M5", "0.65", "0.06", "0.05", "0.63.pmdb"],
            group="M5 SASE_100k",
            settings={"skip_first": False},
        ),
        records={file.name: dict(hash=sha(file))},
    )
    (tmp_path / "工况.json").write_text(json.dumps(meta), encoding="utf8")
    (row,) = scan(tmp_path / "path")
    assert "标称" in row.issue and not row.metrics
    assert (
        row.model_name == model
        and row.heat_digest == "heat"
        and row.skip_first is False
    )

    path(tmp_path / "path", mm=650)
    meta["records"][file.name]["hash"] = sha(file)
    index = tmp_path / "工况.json"
    index.write_text(json.dumps(meta), encoding="utf8")
    (valid,) = scan(tmp_path)
    assert valid.metrics and valid.copper_unit == "模型文件名 (m)"
    meta["series"]["settings"]["skip_first"] = True
    index.write_text(json.dumps(meta), encoding="utf8")
    with pytest.raises(ValueError, match="工况索引"):
        export_report([valid], tmp_path / "stale", "全长")


def test_legacy_ignores_fixed_length(tmp_path):
    pytest.importorskip("pandas")
    from src.postprocess import cut_footprint, read_numeric_matrix

    file = path(tmp_path, origin=0.02)
    a = read_numeric_matrix(file)
    s, _ = cut_footprint(a[:, 0], a[:, 4], 300, 650)
    assert [s[0], s[-1]] == pytest.approx([0.165, 0.475])
    with file.open("ab") as stream:
        stream.write(b"0.8 0 0 0 broken\n")
    with pytest.raises(ValueError, match="无效"):
        read_numeric_matrix(file)
