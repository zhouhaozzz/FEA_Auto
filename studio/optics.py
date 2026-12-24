import math
import re
from pathlib import Path

import numpy as np
from openpyxl import Workbook


def table(path):
    with Path(path).open("rb") as f:
        header = next(f, b"")
        if not header or b"\t" not in header:
            raise ValueError(f"缺少 ANSYS 表头 {path}")
        a = np.loadtxt(f, ndmin=2)
    if a.shape[0] < 3 or a.shape[1] < 5 or not np.isfinite(a).all():
        raise ValueError(f"数据不完整 {path}")
    return a


def level(x, y):
    k = (y[-1] - y[0]) / (x[-1] - x[0])
    return y - y[0] - k * (x - x[0]), k


def metrics(x, y):
    return float(np.std(y, ddof=1) * 1e9), float(
        np.sqrt(np.mean((np.diff(y) / np.diff(x)) ** 2)) * 1e9
    )


def profile(path, foot_mm=None, length_mm=None):
    a = table(path)
    x, y = a[:, 0], a[:, 4]
    if not np.all(np.diff(x) > 0):
        raise ValueError("路径坐标必须严格递增")
    length = length_mm / 1000 if length_mm is not None else x[-1] - x[0]
    if not math.isclose(length, x[-1] - x[0], rel_tol=1e-4):
        raise ValueError("镜长与路径长度不符")
    y, _ = level(x, y)
    full = metrics(x, y)
    if foot_mm is not None:
        if not math.isfinite(foot_mm) or foot_mm <= 0:
            raise ValueError("Footprint 必须为正数")
        half = foot_mm / 2000
        center = x[0] + length / 2
        eps = 16 * np.finfo(float).eps * max(1.0, abs(center), half)
        lo = max(0, x.searchsorted(center - half - eps) - 1)
        hi = min(len(x), x.searchsorted(center + half + eps, side="right") + 1)
        x, y = x[lo:hi], y[lo:hi]
    if len(x) < 3:
        raise ValueError("截取后少于三个采样点")
    y, k = level(x, y)
    p = np.polyfit(x, y, 2)
    residual = y - np.polyval(p, x)
    curvature = abs(2 * p[0])
    radius = (
        float(np.mean((1 + (2 * p[0] * x + p[1]) ** 2) ** 1.5) / curvature / 1e3)
        if curvature > 0
        else None
    )
    h, s = metrics(x, y)
    h2, s2 = metrics(x, residual)
    return (
        dict(
            file=Path(path).stem,
            height_nm=h,
            slope_nrad=s,
            legacy_PV_nm=float(y.max() * 1e9),
            detrended_nm=h2,
            detrended_nrad=s2,
            radius_km=radius,
            full_height_nm=full[0],
            full_slope_nrad=full[1],
            rotation_urad=float(np.arctan(k) * 1e6),
            footprint_mm=float(np.ptp(x) * 1000),
            mirror_mm=float(length * 1000),
            PV_nm=float(np.ptp(y) * 1e9),
        ),
        (x - 0.5 * (a[-1, 0] + a[0, 0])) * 1000,
        y * 1e9,
        residual * 1e9,
    )


def analyze(path, foot_mm=None, length_mm=None):
    return profile(path, foot_mm, length_mm)[0]


def report(paths, output, beams=None, span=6, label=None, length_mm=None):
    rows = []
    for f in sorted(paths):
        foot = None
        if beams:
            wave = re.search(r"(?<![\d.])(\d+(?:\.\d+)?)nm", f.name)
            mirror = re.search(r"(?:^|_)(M\d+)_", f.name)
            match = [
                b
                for b in beams
                if wave
                and float(wave[1]) == b.nm
                and (not mirror or b.label.split()[0] == mirror[1])
                and (
                    b.label == label
                    if label
                    else mirror and b.label.split()[0] == mirror[1]
                )
            ]
            if len(match) != 1:
                raise ValueError(f"{f.name} 无法唯一匹配光斑，请选择分组")
            foot = span * match[0].sx
        rows.append(analyze(f, foot, length_mm))
    if not rows:
        raise ValueError("没有找到 *_path.txt")
    book = Workbook()
    sheet = book.active
    sheet.title = "Optics"
    sheet.append(list(rows[0]))
    for row in rows:
        sheet.append(list(row.values()))
        sheet.cell(sheet.max_row, 1).data_type = "s"
    sheet.freeze_panes = "B2"
    sheet.auto_filter.ref = sheet.dimensions
    for col in sheet.columns:
        sheet.column_dimensions[col[0].column_letter].width = (
            42 if col[0].column == 1 else 22
        )
    with Path(output).open("xb") as stream:
        book.save(stream)
    return rows
