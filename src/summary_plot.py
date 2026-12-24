"""Shared drawing code for the original four OFHC figures and Studio exports."""

import math
from itertools import pairwise

import numpy as np
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure

FONT = ["Times New Roman", "DejaVu Serif"]

METRIC_DEFS = [
    ("Height RMS (nm)", "Height error RMS / nm", "height_rms"),
    ("Slope RMS (nrad)", "Slope error RMS / nrad", "slope_rms"),
    (
        "Height RMS remove quadratic (nm)",
        "Height error RMS (remove) / nm",
        "height_rms_remove",
    ),
    (
        "Slope RMS remove quadratic (nrad)",
        "Slope error RMS (remove) / nrad",
        "slope_rms_remove",
    ),
]


def _prepare_curve_xy(x_values, y_values):
    x_data = np.asarray(x_values, dtype=float)
    y_data = np.asarray(y_values, dtype=float)
    valid_mask = np.isfinite(x_data) & np.isfinite(y_data)
    x_data = x_data[valid_mask]
    y_data = y_data[valid_mask]
    if x_data.size == 0:
        return x_data, y_data

    order = np.argsort(x_data)
    x_data = x_data[order]
    y_data = y_data[order]

    unique_x = np.unique(x_data)
    if unique_x.size == x_data.size:
        return x_data, y_data

    unique_y = []
    for x_value in unique_x:
        unique_y.append(float(np.mean(y_data[x_data == x_value])))
    return unique_x, np.asarray(unique_y, dtype=float)


def _format_plot_number(value):
    value = float(value)
    abs_value = abs(value)
    if abs_value >= 1000:
        return f"{value:.0f}"
    if abs_value >= 100:
        return f"{value:.1f}"
    if abs_value >= 1:
        return f"{value:.3f}".rstrip("0").rstrip(".")
    return f"{value:.3g}"


def _add_unique_intersection(points, x_value, y_value):
    if not (math.isfinite(x_value) and math.isfinite(y_value)):
        return
    x_tol = max(1e-7, abs(x_value) * 1e-9)
    y_tol = max(1e-7, abs(y_value) * 1e-9)
    for existing_x, existing_y in points:
        if abs(existing_x - x_value) <= x_tol and abs(existing_y - y_value) <= y_tol:
            return
    points.append((float(x_value), float(y_value)))


def find_curve_intersections(x_a, y_a, x_b, y_b):
    x_a, y_a = _prepare_curve_xy(x_a, y_a)
    x_b, y_b = _prepare_curve_xy(x_b, y_b)
    if x_a.size < 2 or x_b.size < 2:
        return []

    start = max(float(x_a[0]), float(x_b[0]))
    stop = min(float(x_a[-1]), float(x_b[-1]))
    if stop <= start:
        return []

    breakpoints = np.concatenate(
        [
            np.asarray([start, stop], dtype=float),
            x_a[(x_a > start) & (x_a < stop)],
            x_b[(x_b > start) & (x_b < stop)],
        ]
    )
    breakpoints = np.unique(breakpoints)
    if breakpoints.size < 2:
        return []

    y_scale = max(float(np.max(np.abs(y_a))), float(np.max(np.abs(y_b))), 1.0)
    tolerance = y_scale * 1e-9
    intersections = []

    for left, right in pairwise(breakpoints):
        if right <= left:
            continue
        y_a_left = float(np.interp(left, x_a, y_a))
        y_b_left = float(np.interp(left, x_b, y_b))
        y_a_right = float(np.interp(right, x_a, y_a))
        y_b_right = float(np.interp(right, x_b, y_b))
        diff_left = y_a_left - y_b_left
        diff_right = y_a_right - y_b_right

        if abs(diff_left) <= tolerance and abs(diff_right) <= tolerance:
            x_hit = (left + right) / 2.0
            y_hit = float(np.interp(x_hit, x_a, y_a))
            _add_unique_intersection(intersections, x_hit, y_hit)
            continue
        if abs(diff_left) <= tolerance:
            _add_unique_intersection(intersections, left, y_a_left)
            continue
        if abs(diff_right) <= tolerance:
            _add_unique_intersection(intersections, right, y_a_right)
            continue
        if diff_left * diff_right > 0:
            continue

        ratio = abs(diff_left) / (abs(diff_left) + abs(diff_right))
        x_hit = left + (right - left) * ratio
        y_hit = float(np.interp(x_hit, x_a, y_a))
        _add_unique_intersection(intersections, x_hit, y_hit)

    return intersections


def annotate_curve_intersections(ax, curves, max_labels=20):
    intersections = []
    for index_a, curve_a in enumerate(curves):
        for curve_b in curves[index_a + 1 :]:
            for x_value, y_value in find_curve_intersections(
                curve_a["x"], curve_a["y"], curve_b["x"], curve_b["y"]
            ):
                _add_unique_intersection(intersections, x_value, y_value)

    intersections.sort(key=lambda item: (item[0], item[1]))
    for index, (x_value, y_value) in enumerate(intersections[:max_labels]):
        x_offset = 8 if index % 2 == 0 else -58
        y_offset = 8 + (index % 3) * 7
        ax.annotate(
            f"({_format_plot_number(x_value)}, {_format_plot_number(y_value)})",
            xy=(x_value, y_value),
            fontfamily=FONT,
            xytext=(x_offset, y_offset),
            textcoords="offset points",
            fontsize=7.5,
            color="#1F2933",
            arrowprops={
                "arrowstyle": "->",
                "linewidth": 0.5,
                "color": "#5D6673",
                "shrinkA": 0,
                "shrinkB": 0,
            },
            bbox={
                "boxstyle": "round,pad=0.16",
                "facecolor": "white",
                "edgecolor": "#CDD5DF",
                "linewidth": 0.4,
                "alpha": 0.82,
            },
        )
    return len(intersections)


def draw_lines(
    ax, series, y_label, x_label="OFHC Length / mm", trend=True, intersections=True
):
    """Each series contains a legend label, X, Y, and a boolean suspect mask."""
    curves = []
    suspect_points = []
    ax.set_facecolor("white")
    for label, x, y, suspect_mask in series:
        x_values, y_values = _prepare_curve_xy(x, y)
        if not x_values.size:
            continue
        ax.plot(
            x_values,
            y_values,
            "-",
            linewidth=1.2,
            label=label,
            marker="o" if x_values.size == 1 else None,
            markersize=4,
        )
        if trend:
            clean_x, clean_y = _prepare_curve_xy(x[~suspect_mask], y[~suspect_mask])
            curves.append({"x": clean_x, "y": clean_y})
            suspect_points.extend(zip(x[suspect_mask], y[suspect_mask]))
    intersection_count = (
        annotate_curve_intersections(ax, curves) if intersections else 0
    )
    if suspect_points:
        x_suspect = [item[0] for item in suspect_points]
        y_suspect = [item[1] for item in suspect_points]
        ax.scatter(
            x_suspect,
            y_suspect,
            marker="x",
            s=30,
            linewidths=0.9,
            color="#C62828",
            zorder=5,
            label="suspect",
        )
        for index, (x_value, y_value) in enumerate(suspect_points[:8]):
            ax.annotate(
                f"suspect ({_format_plot_number(x_value)}, {_format_plot_number(y_value)})",
                xy=(x_value, y_value),
                fontfamily=FONT,
                xytext=(10, -12 - (index % 2) * 8),
                textcoords="offset points",
                fontsize=7,
                color="#8A1C1C",
                arrowprops={
                    "arrowstyle": "->",
                    "linewidth": 0.45,
                    "color": "#8A1C1C",
                    "shrinkA": 0,
                    "shrinkB": 0,
                },
                bbox={
                    "boxstyle": "round,pad=0.14",
                    "facecolor": "white",
                    "edgecolor": "#E0A0A0",
                    "linewidth": 0.4,
                    "alpha": 0.82,
                },
            )

    ax.set_xlabel(x_label, fontfamily=FONT, fontsize=12)
    ax.set_ylabel(y_label, fontfamily=FONT, fontsize=12)
    ax.grid(True, linestyle="--", alpha=0.1)
    ax.margins(x=0.02, y=0.08)
    for spine in ax.spines.values():
        spine.set_linewidth(1.0)
    ax.tick_params(labelsize=12)
    for axis in (ax.xaxis, ax.yaxis):
        axis.get_offset_text().set_fontfamily(FONT)
        for tick in axis.get_ticklabels():
            tick.set_fontfamily(FONT)
    ax.legend(loc="best", frameon=False, prop={"family": FONT, "size": 11})
    return intersection_count


def figure(
    series,
    y_label,
    dpi=300,
    x_label="OFHC Length / mm",
    trend=True,
    limits=None,
    intersections=True,
):
    fig = Figure(figsize=(7.2, 4.8), dpi=dpi, facecolor="white")
    FigureCanvasAgg(fig)
    ax = fig.add_subplot()
    count = draw_lines(ax, series, y_label, x_label, trend, intersections)
    if limits is not None:
        ax.set_xlim(limits[0])
        ax.set_ylim(limits[1])
    fig.tight_layout()
    return fig, count
