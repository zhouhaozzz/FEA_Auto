import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import numpy as np
from mpi4py import MPI

import read_write as rw
from geometry import Convention, GeometryParameters

start_time = time.time()
geom_params = GeometryParameters()
conv_params = Convention()

comm = MPI.COMM_WORLD
rank = comm.Get_rank()
size = comm.Get_size()

current_file_dir = os.path.dirname(os.path.abspath(__file__))
if os.path.basename(current_file_dir) == "src":
    cwd = os.path.dirname(current_file_dir)
else:
    cwd = os.getcwd()

runtime_output_root = rw.get_output_root(base_cwd=cwd)

geometry_path, heat_flux_path, material_path, thermal_script_path, geometry_script_path, stur_script_path = rw.get_all_path(cwd)
run_config_data = rw.load_run_config(base_cwd=cwd)
task_geometry_scope = run_config_data.get("task_geometries") or [os.path.basename(path) for path in geometry_path]
task_geometry_scope = [os.path.basename(path) for path in task_geometry_scope]
selected_geometry_scope = [os.path.basename(path) for path in geometry_path]
task_geometry_index_map = {name: index for index, name in enumerate(task_geometry_scope, start=1)}
selected_geometry_indices = [
    task_geometry_index_map.get(name, fallback_index)
    for fallback_index, name in enumerate(selected_geometry_scope, start=1)
]
is_full_geometry_scope_run = (
    len(task_geometry_scope) == len(selected_geometry_scope)
    and set(task_geometry_scope) == set(selected_geometry_scope)
)

TEMPERATURE_FILE_RE = re.compile(
    r"^Temperature_Geom(?P<geom>\d+)_Heat(?P<heat>\d+)_ConvCenter(?P<conv_center>-?\d+(?:\.\d+)?)"
    r"_ConvSide(?P<conv_side>-?\d+(?:\.\d+)?)_temp(?P<temp>-?\d+(?:\.\d+)?)"
    r"_pipe(?P<pipe>-?\d+(?:\.\d+)?)_(?P<task>\d+)\.txt$"
)

if not geometry_path:
    print("Warning: No geometry files selected or found!")
if not heat_flux_path:
    print("Warning: No heat flux files selected or found!")

gp_values = rw.get_geomtry_values(geometry_path)
gemo_check, thermal_check = rw.cal_geometry()
colling_type, heat, frequency, l3, b3, t3, OFHC_L_mid3, OFHC_L_side3, GAP_CU3, dw_length3, kong_height3, kong_length3, notch_depth3, cu_pipe_length3 = rw.read_ini_geom()
task_colling_type = rw.get_task_colling_type(base_cwd=cwd)


def normalize_temperature_value(value):
    return round(float(value), 6)


def build_temperature_case_key(geom_idx, conv_center, conv_side, temp_center, temp_pipe):
    return (
        int(geom_idx),
        normalize_temperature_value(conv_center),
        normalize_temperature_value(conv_side),
        normalize_temperature_value(temp_center),
        normalize_temperature_value(temp_pipe),
    )


def parse_temperature_file(path):
    match = TEMPERATURE_FILE_RE.match(os.path.basename(path))
    if not match:
        return None

    data = match.groupdict()
    return {
        "path": path,
        "name": os.path.basename(path),
        "geom": int(data["geom"]),
        "heat": int(data["heat"]),
        "conv_center": normalize_temperature_value(data["conv_center"]),
        "conv_side": normalize_temperature_value(data["conv_side"]),
        "temp": normalize_temperature_value(data["temp"]),
        "pipe": normalize_temperature_value(data["pipe"]),
        "task": int(data["task"]),
    }



def build_expected_temperature_keys(geometry_indices, temp_vals, temp_pipe_vals, conv_center_vals, conv_side_vals):
    expected_keys = set()
    for geom_idx in geometry_indices:
        for conv_center in conv_center_vals:
            for conv_side in conv_side_vals:
                for temp_center in temp_vals:
                    for temp_pipe in temp_pipe_vals:
                        expected_keys.add(
                            build_temperature_case_key(
                                geom_idx,
                                conv_center,
                                conv_side,
                                temp_center,
                                temp_pipe,
                            )
                        )
    return expected_keys


def gather_temperature_files(output_dir, heat_number, expected_keys=None):
    heat_tag = f"_Heat{heat_number}_"
    temperature_path_all = rw.get_files_from_folder(output_dir, "txt")
    filtered = {}
    for path in temperature_path_all:
        name = os.path.basename(path)
        if "Temperature_" not in name:
            continue
        if heat_tag not in name:
            continue

        metadata = parse_temperature_file(path)
        if metadata is None:
            continue

        case_key = build_temperature_case_key(
            metadata["geom"],
            metadata["conv_center"],
            metadata["conv_side"],
            metadata["temp"],
            metadata["pipe"],
        )
        if expected_keys is not None and case_key not in expected_keys:
            continue

        try:
            if os.path.getsize(path) <= 0:
                continue
            file_mtime = os.path.getmtime(path)
        except OSError:
            continue

        previous = filtered.get(case_key)
        if previous is None or (file_mtime, metadata["task"], metadata["name"]) >= previous[:3]:
            filtered[case_key] = (file_mtime, metadata["task"], metadata["name"], path)

    return [item[3] for item in sorted(filtered.values(), key=lambda item: (item[1], item[2]))]


def has_temperature_png(path):
    file_stem, _ = os.path.splitext(path)
    return os.path.exists(file_stem + ".png")


def filter_complete_temperature_files(temperature_files):
    return [path for path in temperature_files if has_temperature_png(path)]


def get_valid_temperature_files(output_dir, heat_number, expected_keys=None):
    return filter_complete_temperature_files(
        gather_temperature_files(output_dir, heat_number, expected_keys=expected_keys)
    )


def remove_temperature_output_artifacts(entry_path):
    try:
        os.remove(entry_path)
    except OSError:
        pass

    png_path = os.path.splitext(entry_path)[0] + ".png"
    if os.path.exists(png_path):
        try:
            os.remove(png_path)
        except OSError:
            pass


def normalize_temperature_case_keys(case_keys):
    normalized = set()
    for key in case_keys or []:
        if not isinstance(key, (list, tuple)) or len(key) != 5:
            continue
        normalized.add(build_temperature_case_key(*key))
    return normalized


def clear_temperature_outputs_for_heat(output_dir, heat_number, geometry_indices=None, case_keys=None):
    if not os.path.isdir(output_dir):
        return

    geometry_filter = set(int(index) for index in geometry_indices or [])
    case_key_filter = normalize_temperature_case_keys(case_keys)
    for entry in os.listdir(output_dir):
        entry_path = os.path.join(output_dir, entry)
        if not os.path.isfile(entry_path):
            continue
        metadata = parse_temperature_file(entry_path)
        if metadata is None:
            continue
        if metadata["heat"] != heat_number:
            continue
        if geometry_filter and metadata["geom"] not in geometry_filter:
            continue
        if case_key_filter:
            case_key = build_temperature_case_key(
                metadata["geom"],
                metadata["conv_center"],
                metadata["conv_side"],
                metadata["temp"],
                metadata["pipe"],
            )
            if case_key not in case_key_filter:
                continue
        remove_temperature_output_artifacts(entry_path)


def build_selected_geometry_index_map(geometry_names, geometry_indices):
    index_map = {}
    for fallback_index, _geometry_name in enumerate(geometry_names, start=1):
        if fallback_index - 1 < len(geometry_indices):
            stable_index = int(geometry_indices[fallback_index - 1])
        else:
            stable_index = fallback_index
        index_map[stable_index] = fallback_index - 1
    return index_map


def group_temperature_files_by_geometry(temperature_files, geometry_names, geometry_indices):
    grouped = [[] for _ in geometry_names]
    geometry_index_map = build_selected_geometry_index_map(geometry_names, geometry_indices)
    for path in temperature_files:
        metadata = parse_temperature_file(path)
        if metadata is None:
            continue
        local_index = geometry_index_map.get(metadata["geom"])
        if local_index is None or local_index < 0 or local_index >= len(grouped):
            continue
        grouped[local_index].append(path)
    mapped_count = sum(len(group) for group in grouped)
    if mapped_count == len(temperature_files) and all(grouped):
        return grouped

    if geometry_names and len(temperature_files) % len(geometry_names) == 0:
        sequential_groups = [[] for _ in geometry_names]
        cases_per_geometry = len(temperature_files) // len(geometry_names)
        for geom_index in range(len(geometry_names)):
            start = geom_index * cases_per_geometry
            end = start + cases_per_geometry
            sequential_groups[geom_index] = list(temperature_files[start:end])
        return sequential_groups
    return grouped


def wait_for_temperature_files(output_dir, heat_number, expected_count, expected_keys=None, timeout_s=12.0, poll_s=0.5):
    deadline = time.time() + timeout_s
    latest = []
    while time.time() < deadline:
        latest = get_valid_temperature_files(output_dir, heat_number, expected_keys=expected_keys)
        if len(latest) >= expected_count:
            break
        time.sleep(poll_s)
    return latest


def collect_temperature_case_keys(temperature_files):
    case_keys = set()
    for path in temperature_files:
        metadata = parse_temperature_file(path)
        if metadata is None:
            continue
        case_keys.add(
            build_temperature_case_key(
                metadata["geom"],
                metadata["conv_center"],
                metadata["conv_side"],
                metadata["temp"],
                metadata["pipe"],
            )
        )
    return case_keys


def temperature_non_geometry_key(metadata):
    return (
        metadata["conv_center"],
        metadata["conv_side"],
        metadata["temp"],
        metadata["pipe"],
    )


def should_accept_raw_temperature_files(raw_complete_paths, expected_keys, expected_count):
    if len(raw_complete_paths) != expected_count or not raw_complete_paths:
        return False

    expected_non_geometry_keys = {
        (key[1], key[2], key[3], key[4])
        for key in expected_keys
    }
    if not expected_non_geometry_keys:
        return False

    raw_non_geometry_keys = set()
    for path in raw_complete_paths:
        metadata = parse_temperature_file(path)
        if metadata is None:
            return False
        raw_non_geometry_keys.add(temperature_non_geometry_key(metadata))
    return raw_non_geometry_keys <= expected_non_geometry_keys


def scan_temperature_result_status(output_dir, heat_number, expected_keys, expected_count):
    raw_complete_paths = get_valid_temperature_files(output_dir, heat_number, expected_keys=None)
    latest_paths = get_valid_temperature_files(output_dir, heat_number, expected_keys=expected_keys)
    if len(latest_paths) < expected_count and should_accept_raw_temperature_files(
        raw_complete_paths,
        expected_keys,
        expected_count,
    ):
        latest_paths = list(raw_complete_paths)
    if len(latest_paths) >= expected_count:
        return latest_paths, [], [], raw_complete_paths

    present_keys = collect_temperature_case_keys(latest_paths)
    missing_keys = sorted(expected_keys - present_keys)
    missing_geometry_indices = sorted({key[0] for key in missing_keys})
    return latest_paths, missing_keys, missing_geometry_indices, raw_complete_paths


def serialize_temperature_case_key(case_key):
    return {
        "geom": int(case_key[0]),
        "conv_center": float(case_key[1]),
        "conv_side": float(case_key[2]),
        "temp": float(case_key[3]),
        "pipe": float(case_key[4]),
    }


def serialize_temperature_metadata(metadata):
    if metadata is None:
        return None
    return {
        "name": metadata["name"],
        "path": metadata["path"],
        "geom": metadata["geom"],
        "heat": metadata["heat"],
        "conv_center": metadata["conv_center"],
        "conv_side": metadata["conv_side"],
        "temp": metadata["temp"],
        "pipe": metadata["pipe"],
        "task": metadata["task"],
    }


def load_temperature_export_records(output_dir, heat_number):
    record_paths = sorted(glob.glob(os.path.join(output_dir, f"temperature_exports_heat{heat_number:02d}_rank*.jsonl")))
    records = []
    for record_path in record_paths:
        try:
            with open(record_path, "r", encoding="utf-8") as file:
                for line in file:
                    stripped = line.strip()
                    if not stripped:
                        continue
                    try:
                        records.append(json.loads(stripped))
                    except json.JSONDecodeError:
                        continue
        except OSError:
            continue
    return records


def write_temperature_match_debug_report(
    output_dir,
    heat_number,
    expected_keys,
    expected_count,
    latest_paths,
    missing_keys,
    raw_complete_paths,
):
    report_path = os.path.join(output_dir, f"temperature_match_debug_heat{heat_number:02d}.json")
    matched_metadata = [serialize_temperature_metadata(parse_temperature_file(path)) for path in latest_paths]
    raw_metadata = [serialize_temperature_metadata(parse_temperature_file(path)) for path in raw_complete_paths]
    report = {
        "heat_number": int(heat_number),
        "task_colling_type": task_colling_type,
        "selected_geometry_scope": list(selected_geometry_scope),
        "task_geometry_scope": list(task_geometry_scope),
        "selected_geometry_indices": [int(index) for index in selected_geometry_indices],
        "expected_count": int(expected_count),
        "matched_count": len(latest_paths),
        "raw_count": len(raw_complete_paths),
        "expected_cases": [serialize_temperature_case_key(key) for key in sorted(expected_keys)],
        "missing_cases": [serialize_temperature_case_key(key) for key in missing_keys],
        "matched_files": [item for item in matched_metadata if item is not None],
        "raw_files": [item for item in raw_metadata if item is not None],
        "export_records": load_temperature_export_records(output_dir, heat_number),
    }
    with open(report_path, "w", encoding="utf-8") as file:
        json.dump(report, file, ensure_ascii=False, indent=2)
    return report_path


def refresh_job_temperature_status(job, output_dir):
    latest_paths, missing_case_keys, missing_geometry_indices, raw_complete_paths = scan_temperature_result_status(
        output_dir,
        job["heat_number"],
        job["expected_temp_keys"],
        job["expected_temp_count"],
    )
    debug_report_path = write_temperature_match_debug_report(
        output_dir,
        job["heat_number"],
        job["expected_temp_keys"],
        job["expected_temp_count"],
        latest_paths,
        missing_case_keys,
        raw_complete_paths,
    )
    job["temperature_path"] = latest_paths
    job["missing_case_keys"] = missing_case_keys
    job["missing_geometry_indices"] = missing_geometry_indices
    job["raw_complete_paths"] = raw_complete_paths
    job["debug_report_path"] = debug_report_path


def format_temperature_status(valid_count, expected_count, raw_count=None):
    raw_count = valid_count if raw_count is None else raw_count
    if raw_count <= valid_count:
        return f"{valid_count}/{expected_count}"
    if raw_count >= expected_count and valid_count == 0:
        return (
            f"{valid_count}/{expected_count}"
            f"（目录中有 {raw_count} 个结果文件，但没有一个匹配当前工况）"
        )
    if raw_count >= expected_count:
        return (
            f"{valid_count}/{expected_count}"
            f"（目录中有 {raw_count} 个结果文件，其中仅 {valid_count} 个匹配当前工况）"
        )
    return f"{valid_count}/{expected_count}（目录中有 {raw_count} 个结果文件）"


def build_missing_heat_signature(heat_jobs):
    signature = []
    for job in heat_jobs:
        if not job.get("missing_case_keys"):
            continue
        signature.append(
            [
                job["heat_index"],
                sorted([list(case_key) for case_key in job["missing_case_keys"]]),
            ]
        )
    return json.dumps(signature, sort_keys=True)


FILE_HASH_CACHE = {}


def truthy_env(name, default=True):
    raw_value = os.environ.get(name)
    if raw_value is None:
        return default
    return str(raw_value).strip().lower() not in {"0", "false", "no", "off"}


def file_content_hash(path):
    try:
        stat = os.stat(path)
    except OSError:
        return None

    cache_key = os.path.abspath(path)
    cache_value = FILE_HASH_CACHE.get(cache_key)
    signature = (stat.st_size, stat.st_mtime_ns)
    if cache_value and cache_value[0] == signature:
        return cache_value[1]

    digest = hashlib.md5()
    try:
        with open(path, "rb") as file:
            for chunk in iter(lambda: file.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError:
        return None

    value = digest.hexdigest()
    FILE_HASH_CACHE[cache_key] = (signature, value)
    return value


def temperature_duplicate_check_enabled():
    return truthy_env("FEA_THERMAL_DUPLICATE_HASH_CHECK", True)


def detect_duplicate_temperature_results(heat_jobs):
    if not temperature_duplicate_check_enabled() or len(heat_jobs) < 2:
        return []

    heat_input_hashes = {}
    for job in heat_jobs:
        heat_hash = file_content_hash(job["heat_path"])
        if heat_hash:
            heat_input_hashes[job["heat_number"]] = heat_hash

    entries_by_case = {}
    for job in heat_jobs:
        for path in job.get("temperature_path", []):
            metadata = parse_temperature_file(path)
            if metadata is None:
                continue
            temp_hash = file_content_hash(path)
            if not temp_hash:
                continue
            case_key = build_temperature_case_key(
                metadata["geom"],
                metadata["conv_center"],
                metadata["conv_side"],
                metadata["temp"],
                metadata["pipe"],
            )
            entries_by_case.setdefault(case_key, []).append(
                {
                    "heat_number": int(job["heat_number"]),
                    "heat_file": os.path.basename(job["heat_path"]),
                    "heat_input_hash": heat_input_hashes.get(job["heat_number"], ""),
                    "temperature_hash": temp_hash,
                    "path": path,
                    "file": os.path.basename(path),
                    "geom": int(metadata["geom"]),
                    "conv_center": metadata["conv_center"],
                    "conv_side": metadata["conv_side"],
                    "temp": metadata["temp"],
                    "pipe": metadata["pipe"],
                    "task": int(metadata["task"]),
                }
            )

    duplicates = []
    for case_key, entries in entries_by_case.items():
        entries_by_hash = {}
        for entry in entries:
            entries_by_hash.setdefault(entry["temperature_hash"], []).append(entry)

        for temp_hash, same_hash_entries in entries_by_hash.items():
            heat_numbers = {entry["heat_number"] for entry in same_hash_entries}
            if len(heat_numbers) < 2:
                continue
            input_hashes = {
                entry["heat_input_hash"]
                for entry in same_hash_entries
                if entry.get("heat_input_hash")
            }
            if len(input_hashes) <= 1:
                continue
            duplicates.append(
                {
                    "case_key": list(case_key),
                    "temperature_hash": temp_hash,
                    "entries": sorted(
                        same_hash_entries,
                        key=lambda item: (item["heat_number"], item["file"]),
                    ),
                }
            )

    return duplicates


def write_temperature_duplicate_report(output_dir, duplicates):
    report_path = os.path.join(output_dir, "temperature_duplicate_hash_report.json")
    with open(report_path, "w", encoding="utf-8") as file:
        json.dump(
            {
                "duplicate_group_count": len(duplicates),
                "duplicates": duplicates,
            },
            file,
            ensure_ascii=False,
            indent=2,
        )
    return report_path


def invalidate_duplicate_temperature_results(heat_jobs, output_dir, phase_label):
    duplicates = detect_duplicate_temperature_results(heat_jobs)
    if not duplicates:
        duplicate_report_path = os.path.join(output_dir, "temperature_duplicate_hash_report.json")
        if os.path.exists(duplicate_report_path):
            try:
                os.remove(duplicate_report_path)
            except OSError:
                pass
        return 0

    report_path = write_temperature_duplicate_report(output_dir, duplicates)
    affected_paths = {}
    for duplicate in duplicates:
        for entry in duplicate["entries"]:
            affected_paths[entry["path"]] = entry

    for path in affected_paths:
        remove_temperature_output_artifacts(path)
        FILE_HASH_CACHE.pop(os.path.abspath(path), None)

    affected_heat_numbers = sorted({entry["heat_number"] for entry in affected_paths.values()})
    for job in heat_jobs:
        if job["heat_number"] in affected_heat_numbers:
            refresh_job_temperature_status(job, output_dir)

    sample_labels = []
    for duplicate in duplicates[:8]:
        entries = duplicate["entries"]
        heat_label = "/".join(str(entry["heat_number"]) for entry in entries)
        geom_label = entries[0]["geom"] if entries else duplicate["case_key"][0]
        sample_labels.append(f"Geom{geom_label:03d} heat {heat_label}")
    sample_text = "；".join(sample_labels)
    if len(duplicates) > len(sample_labels):
        sample_text += f"；另 {len(duplicates) - len(sample_labels)} 组"

    print(
        f"【热分析重复校验】{phase_label} 发现 {len(duplicates)} 组跨热载荷温度场完全相同，"
        f"已删除 {len(affected_paths)} 个可疑温度文件并加入补跑。"
        f"样例：{sample_text}。报告：{report_path}",
        flush=True,
    )
    return len(duplicates)


def refresh_all_jobs_and_invalidate_duplicates(heat_jobs, output_dir, phase_label):
    for job in heat_jobs:
        refresh_job_temperature_status(job, output_dir)
    return invalidate_duplicate_temperature_results(heat_jobs, output_dir, phase_label)


def ensure_clean_dir(path):
    if os.path.exists(path):
        shutil.rmtree(path)
    os.makedirs(path)


def normalize_cli_arg(value):
    if isinstance(value, (list, tuple)):
        if not value:
            return ""
        return str(value[0])
    return str(value)


ANSYS_CRASH_EXIT_CODE = 86


def run_ansys_subprocess_with_watchdog(cmd, run_label, poll_s=5.0, check=True, env=None):
    # Legacy MPI entry point. Never react to another session's crash dump.
    with subprocess.Popen(cmd, env=env) as process:
        try:
            code = process.wait()
        finally:
            if process.poll() is None:
                process.kill()
    if code < 0 or code >= 0x80000000:
        code = ANSYS_CRASH_EXIT_CODE
    if check and code:
        raise subprocess.CalledProcessError(code, cmd)
    return code


def abort_if_ansys_crash_return(return_code, context):
    local_crashed = int(return_code == ANSYS_CRASH_EXIT_CODE)
    crashed = comm.allreduce(local_crashed, op=MPI.MAX)
    if not crashed:
        return
    if rank == 0:
        print(
            f"【Ansys崩溃检测】{context} 检测到求解进程异常退出，"
            f"当前 MPI 子任务退出并交给外层队列续跑。退出码 {ANSYS_CRASH_EXIT_CODE}。",
            flush=True,
        )
    raise SystemExit(ANSYS_CRASH_EXIT_CODE)


def stage_temperature_files(stage_root, heat_number, heat_path, temperature_files, geometry_names, geometry_indices):
    heat_name = os.path.splitext(os.path.basename(heat_path))[0]
    stage_dir = os.path.join(stage_root, f"Heat{heat_number:02d}_{heat_name}")
    ensure_clean_dir(stage_dir)
    grouped_source_paths = group_temperature_files_by_geometry(
        temperature_files,
        geometry_names,
        geometry_indices,
    )
    for path in temperature_files:
        target_txt = os.path.join(stage_dir, os.path.basename(path))
        shutil.copy2(path, target_txt)
        png_path = os.path.splitext(path)[0] + ".png"
        if os.path.exists(png_path):
            shutil.copy2(png_path, os.path.join(stage_dir, os.path.basename(png_path)))
    manifest_path = os.path.join(stage_dir, "temperature_manifest.json")
    with open(manifest_path, "w", encoding="utf-8") as file:
        json.dump(
            {
                "geometry_names": [os.path.basename(path) for path in geometry_names],
                "groups": [
                    [os.path.basename(path) for path in group]
                    for group in grouped_source_paths
                ],
            },
            file,
            ensure_ascii=False,
            indent=2,
        )
    return stage_dir


def archive_stage_dir(archive_root, stage_dir):
    archive_dir = os.path.join(archive_root, os.path.basename(stage_dir))
    if os.path.exists(archive_dir):
        shutil.rmtree(archive_dir)
    shutil.move(stage_dir, archive_dir)
    return archive_dir


def clear_structure_outputs(base_dir):
    patterns = [
        os.path.join(base_dir, "GeometryParameters*.txt"),
        os.path.join(base_dir, "Ansys_out", "Deformation", "*"),
        os.path.join(base_dir, "Deformation", "*"),
        os.path.join(base_dir, "Deformation_all", "*"),
    ]
    for pattern in patterns:
        for file_path in glob.glob(pattern):
            if os.path.isfile(file_path):
                os.remove(file_path)


def prepare_job_output_root(base_root, heat_number, heat_path, clean=True):
    heat_name = os.path.splitext(os.path.basename(heat_path))[0]
    job_root = os.path.join(base_root, f"Heat{heat_number:02d}_{heat_name}")
    if clean:
        ensure_clean_dir(job_root)
    else:
        os.makedirs(job_root, exist_ok=True)
    os.makedirs(os.path.join(job_root, "Deformation"), exist_ok=True)
    os.makedirs(os.path.join(job_root, "Deformation_all"), exist_ok=True)
    return job_root


def merge_geometry_parameter_file(target_path, source_path):
    merged_lines = {}
    for path in (target_path, source_path):
        if not os.path.exists(path):
            continue
        with open(path, "r", encoding="utf-8") as file:
            for line in file:
                stripped = line.strip()
                if not stripped:
                    continue
                parts = stripped.split()
                try:
                    index = int(parts[0])
                except (IndexError, ValueError):
                    continue
                merged_lines[index] = line if line.endswith("\n") else line + "\n"

    if not merged_lines:
        return

    os.makedirs(os.path.dirname(target_path), exist_ok=True)
    with open(target_path, "w", encoding="utf-8") as file:
        for index in sorted(merged_lines):
            file.write(merged_lines[index])


def copy_job_result_to_target(mirror_name, frequency, flux, job_output_root):
    target_root = os.path.join(cwd, "out", "def_cache", mirror_name, frequency, flux)
    if is_full_geometry_scope_run and os.path.isdir(target_root):
        shutil.rmtree(target_root, ignore_errors=True)
    os.makedirs(target_root, exist_ok=True)

    source_deformation_all = os.path.join(job_output_root, "Deformation_all")
    if os.path.isdir(source_deformation_all):
        for item in os.listdir(source_deformation_all):
            source_file = os.path.join(source_deformation_all, item)
            if os.path.isfile(source_file):
                shutil.copy2(source_file, os.path.join(target_root, item))

    geometry_parameter_candidates = sorted(glob.glob(os.path.join(job_output_root, "GeometryParameters_*.txt")))
    if geometry_parameter_candidates:
        target_geometry_parameters = os.path.join(target_root, "GeometryParameters.txt")
        for geometry_parameter_file in geometry_parameter_candidates:
            merge_geometry_parameter_file(target_geometry_parameters, geometry_parameter_file)

comm.Barrier()

temp_vals, temp_pipe_vals, conv_center_vals, conv_side_vals = rw.read_temp_conv()
side_case_count = len(conv_side_vals) if task_colling_type == "INGA 3" else 1
temp_num = len(geometry_path) * len(temp_vals) * len(temp_pipe_vals) * len(conv_center_vals) * side_case_count
active_conv_side_vals = conv_side_vals if task_colling_type == "INGA 3" else np.array([0.0])
expected_temperature_keys = build_expected_temperature_keys(
    selected_geometry_indices,
    temp_vals,
    temp_pipe_vals,
    conv_center_vals,
    active_conv_side_vals,
)

comm.Barrier()
geometry_path, heat_flux_path, material_path, thermal_script_path, geometry_script_path, stur_script_path = rw.get_all_path(cwd)
thermal_output_dir = os.path.join(runtime_output_root, "Thermal")
thermal_stage_root = os.path.join(runtime_output_root, "Thermal_stage")
thermal_archive_root = os.path.join(runtime_output_root, "Thermal_archive")
structure_job_root = os.path.join(runtime_output_root, "Structure_jobs")
if rank == 0:
    rw.save_heat_flux_path(heat_flux_path)
    rw.init_out_files()
    ensure_clean_dir(thermal_stage_root)
    ensure_clean_dir(thermal_archive_root)
    ensure_clean_dir(structure_job_root)
comm.Barrier()

heat_jobs = []


def execute_parallel_thermal_pass(
    heat_index,
    current_heat_number,
    expected_temp_count,
    timeout_s=12.0,
    selected_geometries=None,
    selected_case_keys=None,
):
    env = os.environ.copy()
    if selected_geometries:
        env["FEA_SELECTED_GEOMETRIES"] = json.dumps(list(selected_geometries), ensure_ascii=False)
    else:
        env.pop("FEA_SELECTED_GEOMETRIES", None)
    if selected_case_keys:
        env["FEA_SELECTED_TEMPERATURE_CASE_KEYS"] = json.dumps([list(key) for key in selected_case_keys], ensure_ascii=False)
    else:
        env.pop("FEA_SELECTED_TEMPERATURE_CASE_KEYS", None)
    if rank == 0:
        selected_geom_indices = sorted({int(key[0]) for key in (selected_case_keys or [])})
        clear_temperature_outputs_for_heat(
            thermal_output_dir,
            current_heat_number,
            geometry_indices=selected_geom_indices or None,
            case_keys=selected_case_keys,
        )

    thermal_return_code = run_ansys_subprocess_with_watchdog(
        [
            normalize_cli_arg(sys.executable),
            "-u",
            normalize_cli_arg(thermal_script_path),
            normalize_cli_arg(heat_index),
            normalize_cli_arg(rank),
            normalize_cli_arg(size),
            normalize_cli_arg(task_colling_type),
            "0",
        ],
        f"热分析 rank {rank}/{size} heat {current_heat_number}",
        check=False,
        env=env,
    )
    abort_if_ansys_crash_return(thermal_return_code, f"热分析 heat {current_heat_number}")
    comm.Barrier()

    temperature_path = []
    if rank == 0:
        temperature_path = wait_for_temperature_files(
            thermal_output_dir,
            current_heat_number,
            expected_temp_count,
            expected_keys=expected_temperature_keys,
            timeout_s=timeout_s,
        )
    temperature_path = comm.bcast(temperature_path, root=0)
    return thermal_return_code, temperature_path


def execute_serial_thermal_pass(
    heat_index,
    current_heat_number,
    expected_temp_count,
    timeout_s=20.0,
    selected_geometries=None,
    selected_case_keys=None,
):
    thermal_return_code = 0
    if rank == 0:
        selected_geom_indices = sorted({int(key[0]) for key in (selected_case_keys or [])})
        clear_temperature_outputs_for_heat(
            thermal_output_dir,
            current_heat_number,
            geometry_indices=selected_geom_indices or None,
            case_keys=selected_case_keys,
        )
        env = os.environ.copy()
        if selected_geometries:
            env["FEA_SELECTED_GEOMETRIES"] = json.dumps(list(selected_geometries), ensure_ascii=False)
        else:
            env.pop("FEA_SELECTED_GEOMETRIES", None)
        if selected_case_keys:
            env["FEA_SELECTED_TEMPERATURE_CASE_KEYS"] = json.dumps([list(key) for key in selected_case_keys], ensure_ascii=False)
        else:
            env.pop("FEA_SELECTED_TEMPERATURE_CASE_KEYS", None)
        thermal_return_code = run_ansys_subprocess_with_watchdog(
            [
                normalize_cli_arg(sys.executable),
                "-u",
                normalize_cli_arg(thermal_script_path),
                normalize_cli_arg(heat_index),
                "0",
                "1",
                normalize_cli_arg(task_colling_type),
                "0",
            ],
            f"热分析串行 heat {current_heat_number}",
            check=False,
            env=env,
        )
    thermal_return_code = comm.bcast(thermal_return_code, root=0)
    abort_if_ansys_crash_return(thermal_return_code, f"热分析串行 heat {current_heat_number}")
    comm.Barrier()

    temperature_path = []
    if rank == 0:
        temperature_path = wait_for_temperature_files(
            thermal_output_dir,
            current_heat_number,
            expected_temp_count,
            expected_keys=expected_temperature_keys,
            timeout_s=timeout_s,
        )
    temperature_path = comm.bcast(temperature_path, root=0)
    return thermal_return_code, temperature_path


def build_parallel_worker_batches(jobs, total_workers, demand_key="expected_temp_count"):
    total_workers = max(1, int(total_workers))
    batches = []

    def demand_for(job):
        return max(1, min(total_workers, int(job.get(demand_key, 1) or 1)))

    def allocate_batch(batch_jobs):
        if not batch_jobs:
            return []
        demands = [demand_for(job) for job in batch_jobs]
        allocations = [1 for _job in batch_jobs]
        remaining_workers = max(0, total_workers - len(batch_jobs))

        while remaining_workers > 0:
            best_index = None
            best_headroom = 0
            for index, demand in enumerate(demands):
                headroom = demand - allocations[index]
                if headroom > best_headroom:
                    best_headroom = headroom
                    best_index = index
            if best_index is None:
                break
            allocations[best_index] += 1
            remaining_workers -= 1

        return list(zip(batch_jobs, allocations))

    current_jobs = []
    for job in jobs:
        if current_jobs and len(current_jobs) >= total_workers:
            batches.append(allocate_batch(current_jobs))
            current_jobs = []

        current_jobs.append(job)

    if current_jobs:
        batches.append(allocate_batch(current_jobs))

    return batches


def rank_assignment_for_batch(batch, global_rank):
    start_rank = 0
    for job, worker_count in batch:
        end_rank = start_rank + worker_count
        if start_rank <= global_rank < end_rank:
            return job, global_rank - start_rank, worker_count
        start_rank = end_rank
    return None


def run_grouped_thermal_subprocess(
    heat_index,
    local_rank,
    group_size,
    selected_geometries=None,
    selected_case_keys=None,
):
    env = os.environ.copy()
    if selected_geometries:
        env["FEA_SELECTED_GEOMETRIES"] = json.dumps(list(selected_geometries), ensure_ascii=False)
    else:
        env.pop("FEA_SELECTED_GEOMETRIES", None)
    if selected_case_keys:
        env["FEA_SELECTED_TEMPERATURE_CASE_KEYS"] = json.dumps([list(key) for key in selected_case_keys], ensure_ascii=False)
    else:
        env.pop("FEA_SELECTED_TEMPERATURE_CASE_KEYS", None)

    return run_ansys_subprocess_with_watchdog(
        [
            normalize_cli_arg(sys.executable),
            "-u",
            normalize_cli_arg(thermal_script_path),
            normalize_cli_arg(heat_index),
            normalize_cli_arg(local_rank),
            normalize_cli_arg(group_size),
            normalize_cli_arg(task_colling_type),
            "0",
        ],
        f"热分析 rank {local_rank}/{group_size} heat {heat_index + 1}",
        check=False,
        env=env,
    )


def execute_initial_thermal_batches(heat_jobs):
    batches = build_parallel_worker_batches(heat_jobs, size)

    for batch_index, batch in enumerate(batches, start=1):
        if rank == 0:
            summary = ", ".join(
                f"heat {job['heat_number']}:{worker_count} rank(s)"
                for job, worker_count in batch
            )
            print(
                f"Thermal batch {batch_index}/{len(batches)} starting: {summary}.",
                flush=True,
            )
            for job, _worker_count in batch:
                clear_temperature_outputs_for_heat(thermal_output_dir, job["heat_number"])

        comm.Barrier()
        assignment = rank_assignment_for_batch(batch, rank)
        local_result = None
        if assignment is not None:
            job, local_rank, group_size = assignment
            return_code = run_grouped_thermal_subprocess(job["heat_index"], local_rank, group_size)
            local_result = (job["heat_index"], return_code)

        abort_if_ansys_crash_return(
            local_result[1] if local_result is not None else 0,
            f"首轮热分析批次 {batch_index}/{len(batches)}",
        )
        gathered_results = comm.gather(local_result, root=0)
        comm.Barrier()

        if rank == 0:
            return_codes = {}
            for item in gathered_results:
                if item is None:
                    continue
                heat_index, return_code = item
                return_codes.setdefault(heat_index, []).append(return_code)

            for job, _worker_count in batch:
                current_job = {
                    "heat_number": job["heat_number"],
                    "expected_temp_keys": job["expected_temp_keys"],
                    "expected_temp_count": job["expected_temp_count"],
                }
                refresh_job_temperature_status(current_job, thermal_output_dir)
                job["temperature_path"] = current_job["temperature_path"]
                job["missing_case_keys"] = current_job["missing_case_keys"]
                job["missing_geometry_indices"] = current_job["missing_geometry_indices"]
                job["raw_complete_paths"] = current_job["raw_complete_paths"]
                job["debug_report_path"] = current_job["debug_report_path"]

                codes = return_codes.get(job["heat_index"], [])
                thermal_return_code = max(codes) if codes else 0
                print(
                    f"Thermal heat {job['heat_number']}/{len(heat_jobs)} finished with code "
                    f"{thermal_return_code}; valid temperature files "
                    f"{format_temperature_status(len(job['temperature_path']), job['expected_temp_count'], len(job['raw_complete_paths']))}.",
                    flush=True,
                )
                if job["missing_case_keys"]:
                    print(
                        f"Thermal heat {job['heat_number']}/{len(heat_jobs)} diagnostic report: "
                        f"{job['debug_report_path']}",
                        flush=True,
                    )

        comm.Barrier()


if rank == 0:
    print(
        f"【镜子任务开始】几何模型 {len(geometry_path)} 个，热载荷 {len(heat_flux_path)} 个，MPI 进程 {size} 个。",
        flush=True,
    )
    print(
        "【执行模式】热分析按热载荷/模型/工况自适应分配 MPI 进程；热分析完成后，再并行执行结构分析。",
        flush=True,
    )

for heat_index, heat_path in enumerate(heat_flux_path, start=0):
    heat_name, extension = os.path.splitext(os.path.basename(heat_path))
    result = heat_name.split("_")
    wavelength = result[1]
    mirror_name = result[2]
    frequency = result[3]
    current_heat_number = heat_index + 1
    expected_temp_count = len(geometry_path) * len(temp_vals) * len(temp_pipe_vals) * len(conv_center_vals) * side_case_count

    heat_jobs.append(
        {
            "heat_index": heat_index,
            "heat_number": current_heat_number,
            "heat_path": heat_path,
            "wavelength": wavelength,
            "mirror_name": mirror_name,
            "frequency": frequency,
            "stage_dir": "",
            "expected_temp_count": expected_temp_count,
            "expected_temp_keys": expected_temperature_keys,
            "temperature_path": [],
            "missing_case_keys": [],
            "missing_geometry_indices": [],
            "raw_complete_paths": [],
            "debug_report_path": "",
        }
    )

execute_initial_thermal_batches(heat_jobs)

if rank == 0:
    print(
        f"【热分析总检查】首轮热分析已完成，开始按文件名和数量统一检查 {len(heat_jobs)} 个热载荷。",
        flush=True,
    )

try:
    parallel_repair_rounds = max(1, int(os.environ.get("FEA_THERMAL_PARALLEL_REPAIR_ROUNDS", "4")))
except ValueError:
    parallel_repair_rounds = 4
parallel_repair_stall_limit = 2
previous_missing_signature = None
stalled_parallel_repair_rounds = 0
for repair_round in range(1, parallel_repair_rounds + 1):
    missing_heat_indices = None
    stop_parallel_repair = False
    if rank == 0:
        missing_heat_indices = []
        refresh_all_jobs_and_invalidate_duplicates(
            heat_jobs,
            thermal_output_dir,
            f"并行查漏第 {repair_round}/{parallel_repair_rounds} 轮",
        )
        for job in heat_jobs:
            if job["missing_case_keys"]:
                missing_heat_indices.append(job["heat_index"])

        if missing_heat_indices:
            missing_signature = build_missing_heat_signature(heat_jobs)
            if previous_missing_signature is not None and missing_signature == previous_missing_signature:
                stalled_parallel_repair_rounds += 1
            else:
                stalled_parallel_repair_rounds = 0
            previous_missing_signature = missing_signature

            summary_parts = []
            for idx in missing_heat_indices:
                job = heat_jobs[idx]
                valid_count = len(job["temperature_path"])
                raw_count = len(job.get("raw_complete_paths", []))
                if raw_count >= job["expected_temp_count"] and valid_count < job["expected_temp_count"]:
                    summary_parts.append(
                        f"热载荷 {job['heat_number']}/{len(heat_jobs)} 目录中已有 {raw_count} 个结果文件，"
                        f"但仅识别到 {valid_count}/{job['expected_temp_count']} 个匹配当前工况的有效工况"
                    )
                elif raw_count > valid_count:
                    summary_parts.append(
                        f"热载荷 {job['heat_number']}/{len(heat_jobs)} 仅识别到 "
                        f"{valid_count}/{job['expected_temp_count']} 个有效工况"
                        f"（目录中有 {raw_count} 个结果文件）"
                    )
                else:
                    summary_parts.append(
                        f"热载荷 {job['heat_number']}/{len(heat_jobs)} 缺失 "
                        f"{len(job['missing_case_keys'])}/{job['expected_temp_count']} 个工况"
                    )
            summary = "；".join(summary_parts)
            print(
                f"【热分析查漏】第 {repair_round}/{parallel_repair_rounds} 轮检查发现：{summary}。",
                flush=True,
            )
            if stalled_parallel_repair_rounds >= parallel_repair_stall_limit:
                print(
                    f"【热分析查漏】并行补跑连续 {stalled_parallel_repair_rounds} 轮没有新增有效结果，"
                    f"停止并行重试，转入最终串行兜底。",
                    flush=True,
                )
                stop_parallel_repair = True
        else:
            print("【热分析总检查】全部热载荷温度结果齐全。", flush=True)
    missing_heat_indices = comm.bcast(missing_heat_indices, root=0)
    stop_parallel_repair = comm.bcast(stop_parallel_repair, root=0)

    if not missing_heat_indices:
        break
    if stop_parallel_repair:
        break

    for missing_heat_index in missing_heat_indices:
        job = heat_jobs[missing_heat_index]
        missing_geometry_names = [
            task_geometry_scope[index - 1]
            for index in job["missing_geometry_indices"]
            if 1 <= index <= len(task_geometry_scope)
        ]
        missing_case_keys_for_run = job["missing_case_keys"] if rank == 0 else []
        missing_geometry_names = comm.bcast(missing_geometry_names if rank == 0 else [], root=0)
        missing_case_keys_for_run = comm.bcast(missing_case_keys_for_run, root=0)
        if rank == 0:
            missing_geometry_label = ",".join(str(index) for index in job["missing_geometry_indices"]) or "未知"
            valid_count = len(job["temperature_path"])
            raw_count = len(job.get("raw_complete_paths", []))
            if raw_count >= job["expected_temp_count"] and valid_count < job["expected_temp_count"]:
                reason_label = (
                    f"目录中已有 {raw_count} 个结果文件，但仅 {valid_count} 个匹配当前工况"
                )
            else:
                reason_label = f"缺失工况 {len(job['missing_case_keys'])} 个"
            print(
                f"【热分析补跑】热载荷 {job['heat_number']}/{len(heat_jobs)} "
                f"将重建 {reason_label}，涉及几何 {missing_geometry_label}。",
                flush=True,
            )
        thermal_return_code, temperature_path = execute_parallel_thermal_pass(
            job["heat_index"],
            job["heat_number"],
            job["expected_temp_count"],
            timeout_s=20.0,
            selected_geometries=missing_geometry_names,
            selected_case_keys=missing_case_keys_for_run,
        )
        job["temperature_path"] = temperature_path
        if rank == 0:
            raw_complete_paths = get_valid_temperature_files(
                thermal_output_dir,
                job["heat_number"],
                expected_keys=None,
            )
            job["raw_complete_paths"] = raw_complete_paths
            job["debug_report_path"] = write_temperature_match_debug_report(
                thermal_output_dir,
                job["heat_number"],
                job["expected_temp_keys"],
                job["expected_temp_count"],
                temperature_path,
                job["missing_case_keys"],
                raw_complete_paths,
            )
            print(
                f"【热分析补跑检查】热载荷 {job['heat_number']}/{len(heat_jobs)} "
                f"退出码 {thermal_return_code}，有效温度文件 "
                f"{format_temperature_status(len(temperature_path), job['expected_temp_count'], len(raw_complete_paths))}。",
                flush=True,
            )
        comm.Barrier()

remaining_missing_heat_indices = None
if rank == 0:
    remaining_missing_heat_indices = []
    refresh_all_jobs_and_invalidate_duplicates(
        heat_jobs,
        thermal_output_dir,
        "串行兜底前检查",
    )
    for job in heat_jobs:
        if job["missing_case_keys"]:
            remaining_missing_heat_indices.append(job["heat_index"])
remaining_missing_heat_indices = comm.bcast(remaining_missing_heat_indices, root=0)

for missing_heat_index in remaining_missing_heat_indices:
    job = heat_jobs[missing_heat_index]
    missing_geometry_names = [
        task_geometry_scope[index - 1]
        for index in job["missing_geometry_indices"]
        if 1 <= index <= len(task_geometry_scope)
    ]
    if rank == 0:
        missing_geometry_label = ",".join(str(index) for index in job["missing_geometry_indices"]) or "未知"
        valid_count = len(job["temperature_path"])
        raw_count = len(job.get("raw_complete_paths", []))
        if raw_count >= job["expected_temp_count"] and valid_count < job["expected_temp_count"]:
            reason_label = (
                f"目录中已有 {raw_count} 个结果文件，但仅 {valid_count} 个匹配当前工况"
            )
        else:
            reason_label = f"仍缺失 {len(job['missing_case_keys'])} 个工况"
        print(
            f"【热分析串行补跑】热载荷 {job['heat_number']}/{len(heat_jobs)} "
            f"{reason_label}，涉及几何 {missing_geometry_label}。",
            flush=True,
        )
    thermal_return_code, temperature_path = execute_serial_thermal_pass(
        job["heat_index"],
        job["heat_number"],
        job["expected_temp_count"],
        selected_geometries=missing_geometry_names,
        selected_case_keys=job["missing_case_keys"],
    )
    job["temperature_path"] = temperature_path
    if rank == 0:
        raw_complete_paths = get_valid_temperature_files(
            thermal_output_dir,
            job["heat_number"],
            expected_keys=None,
        )
        job["raw_complete_paths"] = raw_complete_paths
        job["debug_report_path"] = write_temperature_match_debug_report(
            thermal_output_dir,
            job["heat_number"],
            job["expected_temp_keys"],
            job["expected_temp_count"],
            temperature_path,
            job["missing_case_keys"],
            raw_complete_paths,
        )
        print(
            f"【热分析串行补跑检查】热载荷 {job['heat_number']}/{len(heat_jobs)} "
            f"退出码 {thermal_return_code}，有效温度文件 "
            f"{format_temperature_status(len(temperature_path), job['expected_temp_count'], len(raw_complete_paths))}。",
            flush=True,
        )
    comm.Barrier()

if rank == 0:
    refresh_all_jobs_and_invalidate_duplicates(
        heat_jobs,
        thermal_output_dir,
        "结构阶段前最终检查",
    )

for job in heat_jobs:
    if rank == 0:
        refresh_job_temperature_status(job, thermal_output_dir)
    job["temperature_path"] = comm.bcast(job["temperature_path"], root=0)
    job["missing_case_keys"] = comm.bcast(job["missing_case_keys"], root=0)
    job["missing_geometry_indices"] = comm.bcast(job["missing_geometry_indices"], root=0)

    if job["missing_case_keys"]:
        raw_count = len(job.get("raw_complete_paths", []))
        debug_report_path = job.get("debug_report_path", "")
        raise RuntimeError(
            f"Incomplete thermal results for heat load: {job['heat_path']} "
            f"(expected {job['expected_temp_count']}, valid {len(job['temperature_path'])}, raw {raw_count}, "
            f"debug_report={debug_report_path})"
        )

    stage_dir = ""
    if rank == 0:
        stage_dir = stage_temperature_files(
            thermal_stage_root,
            job["heat_number"],
            job["heat_path"],
            job["temperature_path"],
            geometry_path,
            selected_geometry_indices,
        )
        print(
            f"【热分析完成】热载荷 {job['heat_number']}/{len(heat_jobs)} 已完成，"
            f"温度文件 {len(job['temperature_path'])}/{job['expected_temp_count']}，已归档到 {os.path.basename(stage_dir)}。",
            flush=True,
        )
    job["stage_dir"] = comm.bcast(stage_dir, root=0)
    comm.Barrier()

if rank == 0:
    print(
        f"【结构阶段开始】全部热分析完成，准备并行执行 {len(heat_jobs)} 个热载荷结构任务。",
        flush=True,
    )
    def run_structure_job(job, worker_count=1, clean_output=True, def_check=1):
        job_start = time.time()
        worker_count = max(1, min(int(worker_count), job["expected_temp_count"]))
        staged_files = get_valid_temperature_files(
            job["stage_dir"],
            job["heat_number"],
            expected_keys=job["expected_temp_keys"],
        )
        if len(staged_files) != job["expected_temp_count"]:
            raise RuntimeError(
                f"Staged thermal files incomplete for heat {job['heat_number']}: "
                f"expected {job['expected_temp_count']}, got {len(staged_files)}"
            )

        job_output_root = prepare_job_output_root(
            structure_job_root,
            job["heat_number"],
            job["heat_path"],
            clean=clean_output,
        )
        print(
            f"【结构启动】热载荷 {job['heat_number']}/{len(heat_jobs)}，"
            f"温度文件 {len(staged_files)}/{job['expected_temp_count']}，worker {worker_count} 个。",
            flush=True,
        )

        def run_structure_rank(local_rank):
            cmd = [
                normalize_cli_arg(sys.executable),
                "-u",
                normalize_cli_arg(stur_script_path),
                normalize_cli_arg(local_rank),
                normalize_cli_arg(worker_count),
                normalize_cli_arg(task_colling_type),
                normalize_cli_arg(def_check),
                normalize_cli_arg(job["wavelength"]),
                normalize_cli_arg(job["heat_number"]),
                normalize_cli_arg(job["stage_dir"]),
                normalize_cli_arg(job_output_root),
            ]
            run_ansys_subprocess_with_watchdog(
                cmd,
                f"结构 rank {local_rank}/{worker_count} heat {job['heat_number']}",
                check=True,
            )

        if worker_count == 1:
            run_structure_rank(0)
        else:
            with ThreadPoolExecutor(max_workers=worker_count) as rank_executor:
                futures = [rank_executor.submit(run_structure_rank, local_rank) for local_rank in range(worker_count)]
                for future in as_completed(futures):
                    future.result()

        copy_job_result_to_target(job["mirror_name"], job["frequency"], job["wavelength"], job_output_root)
        shutil.rmtree(job["stage_dir"], ignore_errors=True)
        shutil.rmtree(job_output_root, ignore_errors=True)
        elapsed_time = time.time() - job_start
        print(
            f"【结构完成】热载荷 {job['heat_number']}/{len(heat_jobs)} 已完成，"
            f"耗时 {elapsed_time:.1f} s。",
            flush=True,
        )
        return job["heat_number"]

    default_structure_workers = max(1, min(size, sum(max(1, job["expected_temp_count"]) for job in heat_jobs) or 1))
    structure_workers = max(
        1,
        min(
            default_structure_workers,
            int(os.environ.get("FEA_STRUCTURE_WORKERS", str(default_structure_workers))),
        ),
    )
    structure_error = None

    def execute_structure_batch(batch_jobs, worker_count, phase_label, clean_output=True, def_check=1):
        if not batch_jobs:
            return []

        failed_runs = []
        future_map = {}
        worker_batches = build_parallel_worker_batches(batch_jobs, worker_count)
        for worker_batch in worker_batches:
            with ThreadPoolExecutor(max_workers=max(1, len(worker_batch))) as executor:
                for job, job_worker_count in worker_batch:
                    future = executor.submit(
                        run_structure_job,
                        job,
                        job_worker_count,
                        clean_output,
                        def_check,
                    )
                    future_map[future] = job
                for future in as_completed(future_map):
                    job = future_map[future]
                    try:
                        future.result()
                    except Exception as exc:
                        failed_runs.append((job, exc))
                        print(
                            f"【结构{phase_label}失败】热载荷 {job['heat_number']}/{len(heat_jobs)}: {exc}",
                            flush=True,
                        )
            future_map.clear()
        return failed_runs

    try:
        print(
            f"【结构阶段配置】计划使用 {structure_workers} 个结构 worker，自适应分配到热载荷/模型/温度文件。",
            flush=True,
        )
        failed_structure_runs = execute_structure_batch(
            heat_jobs,
            structure_workers,
            "并行阶段",
            clean_output=True,
            def_check=1,
        )
        if failed_structure_runs:
            failed_jobs = [job for job, _exc in failed_structure_runs]
            try:
                structure_parallel_repair_rounds = max(
                    1,
                    int(os.environ.get("FEA_STRUCTURE_PARALLEL_REPAIR_ROUNDS", "3")),
                )
            except ValueError:
                structure_parallel_repair_rounds = 3
            print(
                f"【结构补跑】并行阶段失败 {len(failed_jobs)}/{len(heat_jobs)} 个热载荷，"
                f"先进行最多 {structure_parallel_repair_rounds} 轮并行补跑。",
                flush=True,
            )
            for repair_round in range(1, structure_parallel_repair_rounds + 1):
                failed_structure_runs = execute_structure_batch(
                    failed_jobs,
                    structure_workers,
                    f"并行补跑第 {repair_round}/{structure_parallel_repair_rounds} 轮",
                    clean_output=False,
                    def_check=0,
                )
                if not failed_structure_runs:
                    print("【结构补跑检查】失败热载荷已全部并行补跑成功。", flush=True)
                    break
                failed_jobs = [job for job, _exc in failed_structure_runs]
                print(
                    f"【结构补跑检查】并行补跑第 {repair_round}/{structure_parallel_repair_rounds} 轮后，"
                    f"仍有 {len(failed_jobs)} 个热载荷失败。",
                    flush=True,
                )

            if failed_structure_runs:
                failed_jobs = [job for job, _exc in failed_structure_runs]
                print(
                    f"【结构补跑】并行补跑仍失败 {len(failed_jobs)} 个热载荷，开始最终串行兜底。",
                    flush=True,
                )
                failed_structure_runs = execute_structure_batch(
                    failed_jobs,
                    1,
                    "串行兜底补跑阶段",
                    clean_output=False,
                    def_check=0,
                )
            if failed_structure_runs:
                structure_error = "; ".join(
                    f"Structural solve failed for heat load: {job['heat_path']} ({exc})"
                    for job, exc in failed_structure_runs
                )
            else:
                print("【结构补跑检查】失败热载荷已全部补跑成功。", flush=True)
    except Exception as exc:
        structure_error = str(exc)
else:
    structure_error = None

if rank == 0 and not structure_error:
    shutil.rmtree(thermal_stage_root, ignore_errors=True)
    shutil.rmtree(thermal_archive_root, ignore_errors=True)
    shutil.rmtree(structure_job_root, ignore_errors=True)
    init_heat_flux_list = os.path.join(runtime_output_root, "Init HeatFlux List.txt")
    if os.path.exists(init_heat_flux_list):
        os.remove(init_heat_flux_list)
    for folder_name in ("Deformation", "Deformation_all"):
        folder_path = os.path.join(runtime_output_root, folder_name)
        if os.path.isdir(folder_path) and not os.listdir(folder_path):
            os.rmdir(folder_path)

structure_error = comm.bcast(structure_error, root=0)
if structure_error:
    raise RuntimeError(structure_error)
