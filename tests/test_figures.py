from dataclasses import replace

import numpy as np
import pytest
from PIL import Image

from src.summary_plot import figure, find_curve_intersections
from studio.figures import batches, save_chart, save_four, trend_chart
from studio.journal import sha
from studio.outputs import catalog, remember_paths
from studio.results import Record


def sample(root):
    out = []
    for i, (wave, length, height) in enumerate(
        [(100, 222, 0), (100, 221, 2), (50, 221, 0), (50, 222, 2)]
    ):
        path = root / f"source_{i}.txt"
        path.write_text("sample")
        out.append(
            Record(
                path,
                "M1",
                wave,
                30,
                length,
                f"data/{wave}nm/path",
                metrics=dict(
                    height_nm=height,
                    slope_nrad=height + 3,
                    detrended_nm=height / 2,
                    detrended_nrad=height + 1,
                ),
                digest=sha(path),
                mirror_mm=650,
                family=str(wave),
                configuration="common",
            )
        )
    return out


def test_style_and_intersections(tmp_path):
    records = sample(tmp_path)
    chart = trend_chart(records, "height_nm")
    assert chart.name == "M1_height_rms.png"
    assert [line[0] for line in chart.series] == ["50 nm", "100 nm"]
    a, b = chart.series
    assert find_curve_intersections(*a[1:3], *b[1:3]) == [(221.5, 1.0)]
    fig, n = figure(chart.series, chart.ylabel)
    assert n == 1
    np.testing.assert_allclose(fig.get_size_inches(), [7.2, 4.8])
    ax = fig.axes[0]
    assert ax.get_xlabel() == "OFHC Length / mm"
    assert ax.get_ylabel() == "Height error RMS / nm"
    assert ax.lines[0].get_linewidth() == 1.2
    assert not ax.get_legend().get_frame_on()
    assert ax.texts[0].get_text() == "(221.5, 1)"
    fig.clear()
    fig, n = figure(chart.series, chart.ylabel, intersections=False)
    assert not n and not fig.axes[0].texts
    fig.clear()
    records[0].issue = "suspect"
    chart = trend_chart(records, "height_nm")
    fig, n = figure(chart.series, chart.ylabel)
    assert not n and fig.axes[0].texts[0].get_text().startswith("suspect")
    fig.clear()


def test_four_grouping_and_existing_files(tmp_path):
    rows = sample(tmp_path)
    assert len(batches(rows)) == 1
    for change in (
        dict(temp=25),
        dict(group="different"),
        dict(configuration="other"),
        dict(mirror_mm=700),
    ):
        assert len(batches(rows + [replace(rows[0], **change)])) == 2
    with pytest.raises(ValueError, match="重复长度"):
        trend_chart(rows + [rows[0]], "slope_nrad")
    with pytest.raises(ValueError, match="不同载荷"):
        trend_chart([rows[0], replace(rows[1], family="other")], "slope_nrad")
    with pytest.raises(ValueError, match="相同镜号"):
        trend_chart([rows[0], replace(rows[1], temp=25)], "height_nm")
    with pytest.raises(ValueError):
        save_four([], tmp_path, 72)
    dest = tmp_path / "出图"
    old = dest / "M1/plots/M1_slope_rms_remove.png"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"original")
    with pytest.raises(FileExistsError):
        save_four(rows, dest, 72)
    assert list(old.parent.iterdir()) == [old] and old.read_bytes() == b"original"
    paths = save_four(rows, dest, 72, replace=[old])
    assert {p.name for p in paths} == {
        "M1_height_rms.png",
        "M1_slope_rms.png",
        "M1_height_rms_remove.png",
        "M1_slope_rms_remove.png",
    }
    assert set(old.parent.iterdir()) == set(paths)
    assert remember_paths(tmp_path, paths)
    assert {item.path for item in catalog(tmp_path)[0]} == set(paths)
    assert not list(tmp_path.rglob("*.zip"))
    groups = save_four(rows + [replace(rows[0], temp=25)], tmp_path / "多工况", 72)
    assert len(groups) == 8 and len({p.parent for p in groups}) == 2


@pytest.mark.parametrize("suffix", [".png", ".svg", ".pdf", ".tif", ".tiff"])
def test_standalone_and_changed_source(tmp_path, suffix):
    row = sample(tmp_path)[0]
    chart = trend_chart([row], "detrended_nrad")
    fig, _ = figure(chart.series, chart.ylabel, limits=((221, 223), (0, 3)))
    assert fig.axes[0].lines[0].get_marker() == "o"
    assert fig.axes[0].get_xlim() == (221, 223)
    fig.clear()
    path = tmp_path / "输出" / ("单张" + suffix)
    assert save_chart(chart, path, 150) == [path]
    assert list(path.parent.iterdir()) == [path]
    if suffix == ".svg":
        assert b"<svg" in path.read_bytes()
    elif suffix == ".pdf":
        assert path.read_bytes().startswith(b"%PDF")
    else:
        with Image.open(path) as photo:
            # PNG stores whole pixels per metre, so allow half a unit after rounding.
            assert abs(photo.info["dpi"][0] - 150) <= 0.0254 / 2
            assert photo.getpixel((0, 0))[:3] == (255, 255, 255)
    digest = sha(path)
    row.file.write_text("changed")
    with pytest.raises(ValueError, match="刷新"):
        save_chart(chart, path, 150)
    assert sha(path) == digest
