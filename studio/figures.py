"""Publish standalone figures from the same filtered records used in the table."""

import json
import os
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np

from src.summary_plot import METRIC_DEFS, figure

from .journal import fingerprint
from .results import check_sources

ORIGINAL = ("height_nm", "slope_nrad", "detrended_nm", "detrended_nrad")
TRENDS = {k: (label, tag) for k, (_, label, tag) in zip(ORIGINAL, METRIC_DEFS)}
TRENDS.update(PV_nm=("Peak-to-valley / nm", "pv"), radius_km=("Radius / km", "radius"))
PROFILES = [
    ("Height error / nm", "height_profile"),
    ("Height error (remove) / nm", "height_profile_remove"),
    ("Slope error / nrad", "slope_profile"),
]


def condition(record):
    # Historical results can store each wavelength in its own subdirectory.
    group = "/".join(
        folder
        for folder in record.group.split("/")
        if not re.fullmatch(r"\d+(?:\.\d+)?nm", folder, re.IGNORECASE)
    )
    return record.mirror, record.temp, record.mirror_mm, group, record.configuration


def batches(records):
    groups = defaultdict(list)
    for r in records:
        if r.mirror and r.metrics:
            groups[condition(r)].append(r)
    return groups


@dataclass
class Chart:
    name: str
    ylabel: str
    series: list
    records: list
    trend: bool = True
    intersections: bool = True

    @property
    def xlabel(self):
        return "OFHC Length / mm" if self.trend else "X / mm"


def trend_chart(records, key, intersections=True):
    if len({condition(r) for r in records}) > 1:
        raise ValueError("请选择相同镜号、水温、镜长和载荷组的结果")
    by_wave = defaultdict(list)
    for r in records:
        if r.metrics.get(key) is not None:
            by_wave[r.wave].append(r)
    lines = []
    for wave, rows in sorted(by_wave.items()):
        rows.sort(key=lambda r: r.length)
        if (
            len({r.length for r in rows}) != len(rows)
            or len({r.family for r in rows}) != 1
        ):
            raise ValueError(
                f"{rows[0].mirror} {wave:g} nm 有重复长度或不同载荷，请按来源分开出图"
            )
        lines.append(
            (
                f"{wave:g} nm",
                np.array([r.length for r in rows]),
                # Legacy plots read an openpyxl summary with 16 significant digits.
                np.array([float(f"{r.metrics[key]:.16g}") for r in rows]),
                np.array([bool(r.issue) for r in rows]),
            )
        )
    if not lines:
        raise ValueError("当前范围没有可绘制的数值")
    label, tag = TRENDS[key]
    return Chart(
        f"{records[0].mirror}_{tag}.png",
        label,
        lines,
        records,
        intersections=intersections,
    )


def chart_description(records):
    """Keep image provenance compact, without local directory names or sidecars."""
    windows = {}
    inputs = []
    for r in records:
        detail = dict(
            mirror=r.mirror,
            wavelength_nm=r.wave,
            temperature_c=r.temp,
            **r.bounds,
            span=r.span,
            sigma_mm=r.sigma_mm,
            group=r.beam_group,
            beam_sha256=r.beam_digest,
            heat_sha256=r.heat_digest,
            skip_first=r.skip_first,
        )
        windows[fingerprint(detail)] = detail
        inputs.append((r.file.name, r.digest))
    return json.dumps(
        dict(
            schema="studio-optics-1",
            records=len(inputs),
            inputs_sha256=fingerprint(sorted(inputs)),
            windows=list(windows.values()),
        ),
        ensure_ascii=True,
        separators=(",", ":"),
    )


def render(chart, dpi, fmt="png", limits=None):
    fig, _ = figure(
        chart.series,
        chart.ylabel,
        dpi,
        chart.xlabel,
        chart.trend,
        limits,
        chart.intersections,
    )
    try:
        buf = BytesIO()
        description = chart_description(chart.records)
        if fmt in ("tiff", "tif"):
            options = {"pil_kwargs": {"tiffinfo": {270: description}}}
        else:
            options = {
                "metadata": {"Subject" if fmt == "pdf" else "Description": description}
            }
        fig.savefig(buf, format=fmt, dpi=dpi, bbox_inches="tight", **options)
        return buf.getvalue()
    finally:
        fig.clear()


def save_chart(chart, dest, dpi, limits=None, *, replace=True):
    dest = Path(dest)
    fmt = dest.suffix[1:].lower()
    if fmt not in ("png", "svg", "pdf", "tif", "tiff"):
        raise ValueError("请选择 PNG、SVG、PDF 或 TIFF 文件")
    check_sources(chart.records)
    data = render(chart, dpi, fmt, limits)
    write_image(dest, data, replace=replace)
    return [dest]


def write_image(dest, data, replace=False):
    dest.parent.mkdir(exist_ok=True, parents=True)
    tmp = None
    try:
        with NamedTemporaryFile(dir=dest.parent, delete=False, suffix=".part") as f:
            tmp = Path(f.name)
            f.write(data)
        if replace:
            os.replace(tmp, dest)
        elif os.name == "nt":
            tmp.rename(dest)
        else:
            os.link(tmp, dest)
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)


def four_plan(records, dest, intersections=True, *, direct=False):
    """One original set per comparable group."""
    groups = batches(records)
    if not groups:
        raise ValueError("没有可绘制的镜号和波长")
    counts = Counter(key[0] for key in groups)
    plans = []
    for i, ((mirror, temp, length, *_), rows) in enumerate(groups.items(), 1):
        folder = Path(dest)
        if not direct:
            folder = folder / mirror / "plots"
        elif len(counts) > 1:
            folder /= mirror
        if counts[mirror] > 1:
            folder /= f"{i:02d}_{temp:g}C_{length:g}mm"
        for key in ORIGINAL:
            chart = trend_chart(rows, key, intersections)
            plans.append((folder / chart.name, chart))
    return plans


def save_four(records, dest, dpi, replace=(), intersections=True, *, direct=False):
    plans = four_plan(records, dest, intersections, direct=direct)
    for path, _ in plans:
        if path.exists() and path not in replace:
            raise FileExistsError(f"{path} 已存在，请选择其他保存目录，原图已保留")
    check_sources([r for r in records if r.metrics and r.mirror])
    saved = []
    for path, chart in plans:
        data = render(chart, dpi)
        write_image(path, data, replace=path in replace)
        saved.append(path)
    return saved
