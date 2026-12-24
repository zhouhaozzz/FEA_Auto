from __future__ import annotations

import math
import os
import re
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd


SUMMARY_COLUMNS = [
    "File Name",
    "Height RMS (nm)",
    "Slope RMS (nrad)",
    "PV (nm)",
    "Height RMS remove quadratic (nm)",
    "Slope RMS remove quadratic (nrad)",
    "Radius (km)",
    "Height RMS full length (nm)",
    "Slope RMS full length (nrad)",
    "Rotation (urad)",
    "Footprint (mm)",
]

PATH_FILE_RE = re.compile(
    r"^\d+_M\d+_(?P<wave>\d+(?:\.\d+)?)nm_\d+(?:\.\d+)?_(?P<scan>\d+(?:\.\d+)?)_path\.txt$",
    re.IGNORECASE,
)
SUMMARY_NAME_RE = re.compile(
    r"^\d+_M\d+_(?P<wave>\d+(?:\.\d+)?)nm_\d+(?:\.\d+)?_(?P<scan>\d+(?:\.\d+)?)_path$",
    re.IGNORECASE,
)
EXPORT_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tif", ".tiff", ".webp"}
EXPORT_EXCEL_SUFFIXES = {".xlsx", ".xls", ".xlsm", ".xlsb"}


@dataclass
class MirrorJob:
    mirror_name: str
    source_dir: Path
    output_dir: Path
    path_dir: Path
    face_dir: Path
    path_file_count: int
    face_file_count: int


def _log(log_callback, message):
    if log_callback:
        log_callback(message)


def _format_wave_key(value):
    return f"{float(value):g}nm"


def _to_float(value):
    if value is None:
        return math.nan
    try:
        if pd.isna(value):
            return math.nan
    except TypeError:
        pass
    try:
        return float(value)
    except (TypeError, ValueError):
        return math.nan


def _scan_to_mm(raw_value):
    if math.isnan(raw_value):
        return math.nan
    return raw_value * 1000.0 if abs(raw_value) <= 5 else raw_value


def collect_mirror_files(source_root, output_root, do_copy=True, overwrite_files=True, log_callback=None):
    source_root = Path(source_root)
    output_root = Path(output_root)
    if not source_root.is_dir():
        raise FileNotFoundError(f"Source root not found: {source_root}")

    output_root.mkdir(parents=True, exist_ok=True)
    jobs = []
    for entry in sorted(source_root.iterdir(), key=lambda item: item.name):
        if not entry.is_dir():
            continue
        match = re.match(r"^(M\d+)", entry.name, re.IGNORECASE)
        if not match:
            continue

        mirror_name = match.group(1).upper()
        output_dir = output_root / mirror_name
        path_dir = output_dir / "path"
        face_dir = output_dir / "face"
        path_dir.mkdir(parents=True, exist_ok=True)
        face_dir.mkdir(parents=True, exist_ok=True)

        path_files = sorted(entry.rglob("*_path.txt"))
        face_files = sorted(entry.rglob("*_face.txt"))
        if do_copy:
            _copy_files(path_files, path_dir, overwrite_files)
            _copy_files(face_files, face_dir, overwrite_files)

        jobs.append(
            MirrorJob(
                mirror_name=mirror_name,
                source_dir=entry,
                output_dir=output_dir,
                path_dir=path_dir,
                face_dir=face_dir,
                path_file_count=len(path_files),
                face_file_count=len(face_files),
            )
        )
        _log(log_callback, f"{mirror_name}: collected {len(path_files)} path file(s), {len(face_files)} face file(s).")

    if not jobs:
        _log(log_callback, f"No mirror folders like M1/M2 were found under: {source_root}")
    return jobs


def discover_collected_jobs(output_root):
    output_root = Path(output_root)
    jobs = []
    if not output_root.is_dir():
        return jobs
    for entry in sorted(output_root.iterdir(), key=lambda item: item.name):
        if not entry.is_dir() or not re.match(r"^M\d+", entry.name, re.IGNORECASE):
            continue
        path_dir = entry / "path"
        face_dir = entry / "face"
        jobs.append(
            MirrorJob(
                mirror_name=entry.name.upper(),
                source_dir=entry,
                output_dir=entry,
                path_dir=path_dir,
                face_dir=face_dir,
                path_file_count=len(list(path_dir.glob("*_path.txt"))) if path_dir.is_dir() else 0,
                face_file_count=len(list(face_dir.glob("*_face.txt"))) if face_dir.is_dir() else 0,
            )
        )
    return jobs


def _copy_files(files, target_dir, overwrite_files):
    for source_file in files:
        target_file = target_dir / source_file.name
        if overwrite_files or not target_file.exists():
            shutil.copy2(source_file, target_file)


def _bundle_file_category(file_path):
    suffix = file_path.suffix.lower()
    if suffix in EXPORT_IMAGE_SUFFIXES:
        return "images"
    if suffix in EXPORT_EXCEL_SUFFIXES:
        return "excel"
    return None


def _sanitize_bundle_name(relative_path):
    file_name = relative_path.name
    suffix = Path(file_name).suffix
    stem = Path(file_name).stem
    parent_parts = [part.strip() for part in relative_path.parts[:-1] if str(part).strip()]
    parts = parent_parts + [stem]
    raw_name = "__".join(parts) if parts else stem
    sanitized = re.sub(r'[<>:"/\\|?*]+', "_", raw_name)
    sanitized = re.sub(r"\s+", "_", sanitized).strip("._")
    if not sanitized:
        sanitized = "file"
    return f"{sanitized}{suffix.lower()}"


def _unique_bundle_target_name(relative_path, used_names):
    candidate = _sanitize_bundle_name(relative_path)
    stem = Path(candidate).stem
    suffix = Path(candidate).suffix
    counter = 2
    while candidate.lower() in used_names:
        candidate = f"{stem}_{counter}{suffix}"
        counter += 1
    used_names.add(candidate.lower())
    return candidate


def bundle_postprocess_artifacts(source_root, export_root, log_callback=None):
    source_root = Path(source_root)
    export_root = Path(export_root)
    if not source_root.is_dir():
        raise FileNotFoundError(f"Bundle source root not found: {source_root}")

    export_root.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    bundle_dir = export_root / f"{source_root.name}_bundle_{timestamp}"
    images_dir = bundle_dir / "images"
    excel_dir = bundle_dir / "excel"
    images_dir.mkdir(parents=True, exist_ok=True)
    excel_dir.mkdir(parents=True, exist_ok=True)

    source_root_resolved = source_root.resolve()
    export_root_resolved = export_root.resolve()
    bundle_dir_resolved = bundle_dir.resolve()
    skip_roots = {bundle_dir_resolved}
    if export_root_resolved != source_root_resolved and export_root_resolved.is_relative_to(source_root_resolved):
        skip_roots.add(export_root_resolved)

    used_names = {"images": set(), "excel": set()}
    rows = []
    image_count = 0
    excel_count = 0
    for file_path in sorted(source_root.rglob("*"), key=lambda item: str(item).lower()):
        if not file_path.is_file():
            continue

        resolved_file_path = file_path.resolve()
        if any(resolved_file_path.is_relative_to(skip_root) for skip_root in skip_roots):
            continue

        category = _bundle_file_category(file_path)
        if category is None:
            continue

        relative_path = file_path.relative_to(source_root)
        target_dir = images_dir if category == "images" else excel_dir
        target_name = _unique_bundle_target_name(relative_path, used_names[category])
        target_path = target_dir / target_name
        shutil.copy2(file_path, target_path)

        if category == "images":
            image_count += 1
        else:
            excel_count += 1

        rows.append(
            {
                "Category": category,
                "Source File": str(file_path),
                "Relative Source": str(relative_path),
                "Bundled File": target_name,
                "Bundled Path": str(target_path),
            }
        )

    if not rows:
        shutil.rmtree(bundle_dir, ignore_errors=True)
        _log(log_callback, f"No image or Excel files were found under: {source_root}")
        return {
            "bundle_dir": None,
            "zip_path": None,
            "manifest_path": None,
            "image_count": 0,
            "excel_count": 0,
            "copied_count": 0,
        }

    manifest_path = bundle_dir / "bundle_manifest.xlsx"
    pd.DataFrame(rows).to_excel(manifest_path, index=False, engine="openpyxl")
    zip_path = Path(shutil.make_archive(str(bundle_dir), "zip", root_dir=bundle_dir))
    _log(
        log_callback,
        (
            f"Bundle created: {bundle_dir} "
            f"(images {image_count}, excel {excel_count}, total {len(rows)}); zip: {zip_path}"
        ),
    )
    return {
        "bundle_dir": bundle_dir,
        "zip_path": zip_path,
        "manifest_path": manifest_path,
        "image_count": image_count,
        "excel_count": excel_count,
        "copied_count": len(rows),
    }


def build_footprint_map(thermal_param_file, mirror_name, footprint_scale):
    table = pd.read_excel(thermal_param_file, header=None, engine="openpyxl")
    block_row = None
    for row_idx, value in enumerate(table.iloc[:, 0].tolist()):
        if isinstance(value, str) and value.strip().startswith(mirror_name):
            block_row = row_idx
            break

    if block_row is None:
        raise ValueError(f"Mirror {mirror_name} not found in thermal parameter file.")
    if block_row + 1 >= len(table.index):
        raise ValueError(f"Mirror {mirror_name} footprint row is incomplete.")

    footprint_map = {}
    wave_row = table.iloc[block_row, 2:]
    sigma_row = table.iloc[block_row + 1, 2:]
    for wave_raw, sigma_raw in zip(wave_row, sigma_row):
        wave = _to_float(wave_raw)
        sigma = _to_float(sigma_raw)
        if math.isnan(wave) or math.isnan(sigma):
            continue
        footprint_map[_format_wave_key(wave)] = sigma * float(footprint_scale)
    return footprint_map


def parse_path_file_name(file_name):
    match = PATH_FILE_RE.match(file_name)
    if not match:
        return None
    return {
        "wavelength_nm": float(match.group("wave")),
        "scan_raw": float(match.group("scan")),
        "scan_mm": _scan_to_mm(float(match.group("scan"))),
    }


def read_numeric_matrix(file_path):
    rows = []
    with open(file_path, "r", encoding="utf-8", errors="ignore") as file:
        for line in file:
            tokens = re.split(r"[\s,\t]+", line.strip())
            values = []
            for token in tokens:
                if not token:
                    continue
                try:
                    values.append(float(token))
                except ValueError:
                    continue
            if len(values) >= 2:
                rows.append(values)

    if not rows:
        raise ValueError(f"No numeric data found: {file_path}")

    width = max(len(row) for row in rows)
    rows = [row for row in rows if len(row) == width]
    return np.asarray(rows, dtype=float)


def remove_linear_trend(x_data, y_data):
    slope = (y_data[-1] - y_data[0]) / (x_data[-1] - x_data[0])
    y_detrended = y_data - slope * x_data
    y_detrended = y_detrended - y_detrended[0]
    return y_detrended, slope


def cut_footprint(x_data, y_data, footprint_mm, mirror_length_mm):
    footprint_m = footprint_mm / 1000.0
    mirror_length_m = mirror_length_mm / 1000.0
    if footprint_m >= mirror_length_m:
        return x_data, y_data

    center_x = mirror_length_m / 2.0
    start_x = center_x - footprint_m / 2.0
    end_x = center_x + footprint_m / 2.0
    valid_indices = np.where((x_data >= start_x) & (x_data <= end_x))[0]
    if valid_indices.size == 0:
        return x_data, y_data

    start_idx = max(int(valid_indices[0]) - 1, 0)
    end_idx = min(int(valid_indices[-1]) + 1, len(x_data) - 1)
    return x_data[start_idx : end_idx + 1], y_data[start_idx : end_idx + 1]


def _rms(values):
    values = np.asarray(values, dtype=float)
    values = values[np.isfinite(values)]
    if values.size == 0:
        return math.nan
    return float(np.sqrt(np.mean(values ** 2)))


def _std(values):
    values = np.asarray(values, dtype=float)
    values = values[np.isfinite(values)]
    if values.size < 2:
        return 0.0
    return float(np.std(values, ddof=1))


def remove_quadratic_trend(x_data, y_data):
    coeffs = np.polyfit(x_data, y_data, 2)
    y_fit = np.polyval(coeffs, x_data)
    y_detrended = y_data - y_fit
    a, b = coeffs[0], coeffs[1]
    y_second = 2.0 * a
    if abs(y_second) < 1e-30:
        return y_detrended, math.inf
    y_prime = 2.0 * a * x_data + b
    radius = np.mean(((1.0 + y_prime ** 2) ** 1.5) / abs(y_second))
    return y_detrended, float(radius)


def process_path_directory(path_dir, thermal_param_file, mirror_length_mm=650.0, footprint_scale=6.0, log_callback=None):
    path_dir = Path(path_dir)
    if not path_dir.is_dir():
        raise FileNotFoundError(f"Path directory not found: {path_dir}")

    mirror_root = path_dir.parent
    mirror_name = mirror_root.name
    footprint_map = build_footprint_map(thermal_param_file, mirror_name, footprint_scale)
    rows = []

    for file_path in sorted(path_dir.glob("*_path.txt")):
        metadata = parse_path_file_name(file_path.name)
        if metadata is None:
            _log(log_callback, f"Skip unrecognized path file name: {file_path.name}")
            continue

        footprint = footprint_map.get(_format_wave_key(metadata["wavelength_nm"]))
        if footprint is None:
            _log(log_callback, f"Skip {file_path.name}: no footprint for {_format_wave_key(metadata['wavelength_nm'])}.")
            continue

        raw_data = read_numeric_matrix(file_path)
        if raw_data.shape[1] >= 5:
            x_full = raw_data[:, 0]
            y_full = raw_data[:, 4]
        else:
            x_full = raw_data[:, 0]
            y_full = raw_data[:, -1]

        valid_mask = np.isfinite(x_full) & np.isfinite(y_full)
        x_full = x_full[valid_mask]
        y_full = y_full[valid_mask]
        if x_full.size < 3:
            _log(log_callback, f"Skip {file_path.name}: too few valid data points.")
            continue

        y_full_detrended, _full_slope = remove_linear_trend(x_full, y_full)
        x_cut, y_cut0 = cut_footprint(x_full, y_full_detrended, footprint, mirror_length_mm)
        if x_cut.size < 3:
            _log(log_callback, f"Skip {file_path.name}: footprint cut has too few data points.")
            continue

        y_cut, cut_slope = remove_linear_trend(x_cut, y_cut0)
        dx_full = np.diff(x_full)
        dx_cut = np.diff(x_cut)
        slope_full = np.divide(np.diff(y_full_detrended), dx_full, out=np.zeros_like(dx_full), where=dx_full != 0)
        slope_cut = np.divide(np.diff(y_cut), dx_cut, out=np.zeros_like(dx_cut), where=dx_cut != 0)
        y_quadratic_removed, radius_m = remove_quadratic_trend(x_cut, y_cut)
        slope_quadratic_removed = np.divide(
            np.diff(y_quadratic_removed),
            dx_cut,
            out=np.zeros_like(dx_cut),
            where=dx_cut != 0,
        )

        rows.append(
            {
                "File Name": file_path.stem,
                "Height RMS (nm)": _std(y_cut) * 1e9,
                "Slope RMS (nrad)": _rms(slope_cut) * 1e9,
                "PV (nm)": (np.max(y_cut) - np.min(y_cut)) * 1e9,
                "Height RMS remove quadratic (nm)": _std(y_quadratic_removed) * 1e9,
                "Slope RMS remove quadratic (nrad)": _rms(slope_quadratic_removed) * 1e9,
                "Radius (km)": radius_m / 1000.0,
                "Height RMS full length (nm)": _std(y_full_detrended) * 1e9,
                "Slope RMS full length (nrad)": _rms(slope_full) * 1e9,
                "Rotation (urad)": math.atan(cut_slope) * 1e6,
                "Footprint (mm)": (x_cut[-1] - x_cut[0]) * 1000.0,
                "_wave": metadata["wavelength_nm"],
                "_scan": metadata["scan_mm"],
            }
        )

    if not rows:
        _log(log_callback, f"No valid postprocess rows generated for {mirror_name}.")
        return None

    rows.sort(key=lambda row: (row["_wave"], row["_scan"]))
    output_excel = mirror_root / f"{mirror_name}_output1.xlsx"
    frame = pd.DataFrame(rows)
    frame = frame[SUMMARY_COLUMNS]
    frame.to_excel(output_excel, index=False, engine="openpyxl")
    _log(log_callback, f"Summary written: {output_excel}")
    return output_excel


def _parse_summary_name(file_name):
    match = SUMMARY_NAME_RE.match(str(file_name))
    if not match:
        return None
    scan_raw = float(match.group("scan"))
    return {
        "wavelength_nm": float(match.group("wave")),
        "scan_mm": _scan_to_mm(scan_raw),
    }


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

    for left, right in zip(breakpoints[:-1], breakpoints[1:]):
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
            for x_value, y_value in find_curve_intersections(curve_a["x"], curve_a["y"], curve_b["x"], curve_b["y"]):
                _add_unique_intersection(intersections, x_value, y_value)

    intersections.sort(key=lambda item: (item[0], item[1]))
    for index, (x_value, y_value) in enumerate(intersections[:max_labels]):
        x_offset = 8 if index % 2 == 0 else -58
        y_offset = 8 + (index % 3) * 7
        ax.annotate(
            f"({_format_plot_number(x_value)}, {_format_plot_number(y_value)})",
            xy=(x_value, y_value),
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


def _local_expected_value(x_prev, y_prev, x_next, y_next, x_value):
    if not all(math.isfinite(value) for value in (x_prev, y_prev, x_next, y_next, x_value)):
        return math.nan
    if abs(x_next - x_prev) < 1e-12:
        return (y_prev + y_next) / 2.0
    ratio = (x_value - x_prev) / (x_next - x_prev)
    return y_prev + (y_next - y_prev) * ratio


def _local_expected_robust(x_values, y_values, index):
    neighbor_values = []
    for offset in (-2, -1, 1, 2):
        neighbor_index = index + offset
        if neighbor_index < 0 or neighbor_index >= len(y_values):
            continue
        value = float(y_values[neighbor_index])
        if math.isfinite(value):
            neighbor_values.append(value)

    if len(neighbor_values) >= 3:
        return float(np.median(neighbor_values))

    if index == 0:
        return _local_expected_value(
            x_values[1],
            y_values[1],
            x_values[2],
            y_values[2],
            x_values[index],
        )
    if index == len(y_values) - 1:
        return _local_expected_value(
            x_values[-3],
            y_values[-3],
            x_values[-2],
            y_values[-2],
            x_values[index],
        )
    return _local_expected_value(
        x_values[index - 1],
        y_values[index - 1],
        x_values[index + 1],
        y_values[index + 1],
        x_values[index],
    )


def _metric_floor(metric_name):
    if "remove quadratic" in metric_name:
        if "Slope" in metric_name:
            return 2.0
        return 0.08
    if "Slope" in metric_name:
        return 8.0
    return 0.35


def detect_summary_anomalies(frame, metric_names=None):
    metric_names = metric_names or [
        "Height RMS (nm)",
        "Slope RMS (nrad)",
        "Height RMS remove quadratic (nm)",
        "Slope RMS remove quadratic (nrad)",
    ]
    metadata = frame["File Name"].apply(_parse_summary_name)
    work = frame.assign(
        _wave=[item["wavelength_nm"] if item else math.nan for item in metadata],
        _scan=[item["scan_mm"] if item else math.nan for item in metadata],
    ).dropna(subset=["_wave", "_scan"])
    anomalies = []

    for metric_name in metric_names:
        if metric_name not in work.columns:
            continue
        for wave in sorted(work["_wave"].dropna().unique()):
            subset = work[work["_wave"] == wave].sort_values("_scan").reset_index(drop=True)
            if len(subset) < 4:
                continue
            x_values = subset["_scan"].to_numpy(dtype=float)
            y_values = subset[metric_name].to_numpy(dtype=float)
            valid_mask = np.isfinite(x_values) & np.isfinite(y_values)
            if valid_mask.sum() < 4:
                continue

            finite_y = y_values[valid_mask]
            local_step = np.diff(finite_y)
            local_step = local_step[np.isfinite(local_step)]
            median_step = float(np.median(np.abs(local_step))) if local_step.size else 0.0
            threshold = max(_metric_floor(metric_name), median_step * 8.0)

            for index in range(len(subset)):
                if not (math.isfinite(x_values[index]) and math.isfinite(y_values[index])):
                    continue
                expected = _local_expected_robust(x_values, y_values, index)
                if not math.isfinite(expected):
                    continue
                deviation = abs(float(y_values[index]) - expected)
                if deviation <= threshold:
                    continue
                anomalies.append(
                    {
                        "File Name": subset.loc[index, "File Name"],
                        "Wave (nm)": float(wave),
                        "OFHC Length (mm)": float(x_values[index]),
                        "Metric": metric_name,
                        "Value": float(y_values[index]),
                        "Local expected": float(expected),
                        "Deviation": float(deviation),
                        "Threshold": float(threshold),
                    }
                )
    return anomalies


def _anomalous_file_names(frame):
    anomalies = detect_summary_anomalies(frame)
    names = {
        str(item["File Name"])
        for item in anomalies
        if item.get("File Name") is not None and str(item["File Name"]).strip()
    }
    return names, anomalies


def write_anomaly_rerun_manifest(summary_file, anomalies, log_callback=None):
    summary_file = Path(summary_file)
    manifest_path = summary_file.with_name(f"{summary_file.stem}_suspect_rerun_manifest.xlsx")
    if not anomalies:
        if manifest_path.exists():
            manifest_path.unlink()
        return None

    grouped = {}
    for item in anomalies:
        file_name = str(item.get("File Name", "")).strip()
        if not file_name:
            continue
        grouped.setdefault(file_name, []).append(item)

    rows = []
    mirror_name = summary_file.parent.name
    path_dir = summary_file.parent / "path"
    face_dir = summary_file.parent / "face"
    for file_name, items in sorted(grouped.items()):
        metadata = _parse_summary_name(file_name)
        path_file = path_dir / f"{file_name}.txt"
        face_name = re.sub(r"_path$", "_face", file_name)
        face_file = face_dir / f"{face_name}.txt"
        worst_ratio = math.nan
        ratios = []
        for item in items:
            threshold = float(item.get("Threshold", math.nan))
            deviation = float(item.get("Deviation", math.nan))
            if math.isfinite(threshold) and threshold > 0 and math.isfinite(deviation):
                ratios.append(deviation / threshold)
        if ratios:
            worst_ratio = max(ratios)
        rows.append(
            {
                "Mirror": mirror_name,
                "File Name": file_name,
                "Wave (nm)": metadata["wavelength_nm"] if metadata else math.nan,
                "OFHC Length (mm)": metadata["scan_mm"] if metadata else math.nan,
                "Warning Metrics": "; ".join(sorted({str(item.get("Metric", "")) for item in items})),
                "Max Deviation/Threshold": worst_ratio,
                "Path File Exists": path_file.is_file(),
                "Path File": str(path_file),
                "Face File Exists": face_file.is_file(),
                "Face File": str(face_file),
                "Recommended Action": "Rerun this case; keep the point if rerun reproduces it.",
            }
        )

    if not rows:
        return None
    pd.DataFrame(rows).to_excel(manifest_path, index=False, engine="openpyxl")
    _log(log_callback, f"异常补跑清单已生成: {manifest_path}（{len(rows)} 个疑似工况）")
    return manifest_path


def write_summary_anomaly_report(summary_file, log_callback=None):
    summary_file = Path(summary_file)
    if not summary_file.is_file():
        return None
    frame = pd.read_excel(summary_file, engine="openpyxl")
    if frame.empty:
        return None
    _excluded_names, anomalies = _anomalous_file_names(frame)
    report_path = summary_file.with_name(f"{summary_file.stem}_anomaly_report.xlsx")
    if not anomalies:
        if report_path.exists():
            report_path.unlink()
        write_anomaly_rerun_manifest(summary_file, [], log_callback=None)
        return None

    report = pd.DataFrame(anomalies)
    report.to_excel(report_path, index=False, engine="openpyxl")
    write_anomaly_rerun_manifest(summary_file, anomalies, log_callback=log_callback)
    _log(
        log_callback,
        f"异常点报告已生成: {report_path}（{len(report)} 条；请补跑确认，主图不会直接删除这些点）",
    )
    return report_path


def plot_summary(summary_file, dpi=300, log_callback=None):
    summary_file = Path(summary_file)
    if not summary_file.is_file():
        raise FileNotFoundError(f"Summary file not found: {summary_file}")

    frame = pd.read_excel(summary_file, engine="openpyxl")
    if frame.empty:
        _log(log_callback, f"Summary file is empty: {summary_file}")
        return []

    suspect_names, anomalies = _anomalous_file_names(frame)
    if suspect_names:
        _log(
            log_callback,
            (
                f"{summary_file.name}: plotting keeps {len(suspect_names)} suspect row(s) marked with red x; "
                f"intersection labels use non-suspect rows until rerun confirms them."
            ),
        )

    metadata = frame["File Name"].apply(_parse_summary_name)
    frame = frame.assign(
        _wave=[item["wavelength_nm"] if item else math.nan for item in metadata],
        _scan=[item["scan_mm"] if item else math.nan for item in metadata],
    )
    frame = frame.dropna(subset=["_wave", "_scan"])
    if frame.empty:
        _log(log_callback, f"No plottable rows found: {summary_file}")
        return []

    mirror_root = summary_file.parent
    mirror_name = mirror_root.name
    plot_dir = mirror_root / "plots"
    plot_dir.mkdir(parents=True, exist_ok=True)

    metric_defs = [
        ("Height RMS (nm)", "Height error RMS / nm", "height_rms"),
        ("Slope RMS (nrad)", "Slope error RMS / nrad", "slope_rms"),
        ("Height RMS remove quadratic (nm)", "Height error RMS (remove) / nm", "height_rms_remove"),
        ("Slope RMS remove quadratic (nrad)", "Slope error RMS (remove) / nrad", "slope_rms_remove"),
    ]

    plt.rcParams.update(
        {
            "font.family": ["Times New Roman", "DejaVu Serif"],
            "axes.linewidth": 1.0,
            "axes.labelsize": 12,
            "xtick.labelsize": 12,
            "ytick.labelsize": 12,
            "legend.fontsize": 11,
        }
    )

    plot_paths = []
    for column_name, y_label, file_tag in metric_defs:
        fig, ax = plt.subplots(figsize=(7.2, 4.8), dpi=dpi)
        curves = []
        suspect_points = []
        for wave in sorted(frame["_wave"].dropna().unique()):
            subset = frame[frame["_wave"] == wave].sort_values("_scan")
            x_values, y_values = _prepare_curve_xy(
                subset["_scan"].to_numpy(),
                subset[column_name].to_numpy(),
            )
            if x_values.size == 0:
                continue
            ax.plot(
                x_values,
                y_values,
                "-",
                linewidth=1.2,
                label=f"{wave:g} nm",
            )
            clean_subset = subset[~subset["File Name"].astype(str).isin(suspect_names)]
            clean_x, clean_y = _prepare_curve_xy(
                clean_subset["_scan"].to_numpy(),
                clean_subset[column_name].to_numpy(),
            )
            curves.append({"wave": wave, "x": clean_x, "y": clean_y})

            suspect_subset = subset[subset["File Name"].astype(str).isin(suspect_names)]
            for _row_index, row in suspect_subset.iterrows():
                x_value = _to_float(row.get("_scan"))
                y_value = _to_float(row.get(column_name))
                if math.isfinite(x_value) and math.isfinite(y_value):
                    suspect_points.append((x_value, y_value))

        intersection_count = annotate_curve_intersections(ax, curves)
        if intersection_count > 20:
            _log(
                log_callback,
                f"{mirror_name} {column_name}: found {intersection_count} intersections, labeled first 20.",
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

        ax.set_xlabel("OFHC Length / mm")
        ax.set_ylabel(y_label)
        ax.grid(True, linestyle="--", alpha=0.1)
        ax.margins(x=0.02, y=0.08)
        for spine in ax.spines.values():
            spine.set_linewidth(1.0)
        ax.legend(loc="best", frameon=False)
        fig.tight_layout()

        save_path = plot_dir / f"{mirror_name}_{file_tag}.png"
        fig.savefig(save_path, dpi=dpi, bbox_inches="tight")
        plt.close(fig)
        plot_paths.append(save_path)
        _log(log_callback, f"Plot written: {save_path}")

    return plot_paths


def run_postprocess_pipeline(
    source_root,
    output_root,
    thermal_param_file,
    mirror_length_mm=650.0,
    footprint_scale=6.0,
    run_collect=True,
    run_process=True,
    run_plot=True,
    overwrite_files=True,
    dpi=300,
    log_callback=None,
):
    source_root = Path(source_root)
    output_root = Path(output_root)
    output_root.mkdir(parents=True, exist_ok=True)

    if run_collect:
        jobs = collect_mirror_files(source_root, output_root, True, overwrite_files, log_callback)
    else:
        jobs = discover_collected_jobs(output_root)

    if run_process and not Path(thermal_param_file).is_file():
        raise FileNotFoundError(f"Thermal parameter file not found: {thermal_param_file}")

    summaries = []
    plots = []
    anomaly_reports = []
    rerun_manifests = []
    for job in jobs:
        _log(log_callback, f"Processing {job.mirror_name}: path={job.path_file_count}, face={job.face_file_count}")
        summary_file = job.output_dir / f"{job.mirror_name}_output1.xlsx"
        if run_process:
            if job.path_file_count == 0:
                _log(log_callback, f"{job.mirror_name}: path folder is empty. Skip processing.")
                continue
            summary_file = process_path_directory(
                job.path_dir,
                thermal_param_file,
                mirror_length_mm,
                footprint_scale,
                log_callback,
            )
        if summary_file and Path(summary_file).is_file():
            summaries.append(Path(summary_file))
            anomaly_report = write_summary_anomaly_report(summary_file, log_callback=log_callback)
            if anomaly_report:
                anomaly_reports.append(Path(anomaly_report))
                manifest_file = Path(summary_file).with_name(f"{Path(summary_file).stem}_suspect_rerun_manifest.xlsx")
                if manifest_file.is_file():
                    rerun_manifests.append(manifest_file)
            if run_plot:
                plots.extend(plot_summary(summary_file, dpi=dpi, log_callback=log_callback))

    return {
        "jobs": jobs,
        "summaries": summaries,
        "plots": plots,
        "anomaly_reports": anomaly_reports,
        "rerun_manifests": rerun_manifests,
    }
