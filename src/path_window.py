"""Measured bounds for the longitudinal, straight ANSYS path. Inputs in metres."""

import math
import re

import numpy as np


def validate_header(header, *, allow_pair=False):
    """Mechanical can localize column names, but S, X and units are stable."""
    columns = header.decode("ascii", errors="ignore").lower().strip().split("\t")
    if allow_pair and len(columns) == 2:
        if not columns[0].strip().startswith(("s", "x", "distance")):
            raise ValueError("简表第一列须为距离")
    elif (
        len(columns) < 5
        or not columns[0].strip().startswith("s")
        or not columns[1].strip().startswith("x")
    ):
        raise ValueError("需要 ANSYS 纵向路径 S、X、Y、Z、位移五列")
    for column in columns[:5]:
        for unit in re.findall(r"\(([^)]*)\)|\[([^]]*)\]", column):
            if "".join(unit).strip() != "m":
                raise ValueError("路径与位移单位应为 m，请先转换单位")


def window(s, width_mm):
    if len(s) < 3 or not np.isfinite(s).all() or not np.all(np.diff(s) > 0):
        raise ValueError("路径 S 必须有至少三个有限、严格递增的采样点")
    if width_mm is None:
        return slice(0, len(s))
    if not math.isfinite(width_mm) or width_mm <= 0:
        raise ValueError("光斑宽度必须为有限正数")
    center = s[0] + (s[-1] - s[0]) / 2
    half = width_mm / 2000
    eps = 16 * np.finfo(float).eps * max(1.0, abs(center), half)
    lo = max(0, s.searchsorted(center - half - eps) - 1)
    hi = min(len(s), s.searchsorted(center + half + eps, side="right") + 1)
    if hi - lo < 3:
        raise ValueError("光斑内采样不足，无法计算面形")
    return slice(lo, hi)


def path_bounds(s, x, width_mm, expected_mm=None):
    """S is arc length, X is signed position. Check rounding before using S for slopes."""
    region = window(s, width_mm)
    length = float(s[-1] - s[0])
    if expected_mm is not None and not math.isclose(
        length * 1000, expected_mm, rel_tol=1e-4
    ):
        raise ValueError(
            f"实测镜长 {length * 1000:g} mm 与模型标称 {expected_mm:g} mm 不符"
        )
    a, b = region.start, region.stop - 1
    info = {
        "mirror_mm": length * 1000,
        "center_s_mm": float((s[0] + s[-1]) * 500),
        "start_s_mm": float(s[a] * 1000),
        "end_s_mm": float(s[b] * 1000),
        "points": int(b - a + 1),
        "samples": len(s),
        "center_x_mm": None,
        "start_x_mm": None,
        "end_x_mm": None,
    }
    if x is not None:
        direction = np.sign(x[-1] - x[0])
        # Mechanical text exports round S and X independently to five significant digits.
        if not np.all(np.diff(x) * direction > 0) or not np.allclose(
            (x - x[0]) * direction, s - s[0], rtol=0, atol=length * 1e-4
        ):
            raise ValueError("路径 S 与 X 坐标不一致，请核对纵向路径、长度与单位")
        info.update(
            center_x_mm=float((x[0] + x[-1]) * 500),
            start_x_mm=float(x[a] * 1000),
            end_x_mm=float(x[b] * 1000),
        )
    return info
