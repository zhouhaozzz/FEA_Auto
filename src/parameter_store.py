from __future__ import annotations

import os
from collections import OrderedDict

SRC_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(SRC_DIR)
GEOMETRY_DIR = os.path.join(PROJECT_ROOT, "Geometry")

MODELING_PARAMETER_FILE = os.path.join(SRC_DIR, "parameters_modeling.txt")
SIMULATION_PARAMETER_FILE = os.path.join(SRC_DIR, "parameters_simulation.txt")
MERGED_PARAMETER_FILE = os.path.join(SRC_DIR, "parameters.txt")
LEGACY_MODELING_PARAMETER_FILE = os.path.join(GEOMETRY_DIR, "parameters.txt")

MODELING_PARAMETER_KEYS = [
    "geometry",
    "colling_type",
    "material",
    "model_parallel_workers",
    "l",
    "b",
    "t",
    "OFHC_L_mid",
    "OFHC_L_side",
    "GAP_CU",
    "dw_length",
    "kong_height",
    "kong_length",
    "inga_opt",
    "l_ingac",
    "kuan_ingac",
    "shen_ingac",
    "xiakuan_ingac",
    "r",
    "height_inga",
    "notch_enabled",
    "notch_optics",
    "notch_top_shen",
    "notch_side_shen",
    "notch_t",
    "l_optics",
    "b_optics",
    "kaicao",
    "cao_optics",
    "cao_kuan",
    "cao_height",
]

SIMULATION_PARAMETER_KEYS = [
    "heat_flux",
    "frequency",
    "temperature",
    "conv_center",
    "conv_side",
    "optics_face(mm)",
    "ns_inga(mm)",
    "ns_mirror(mm)",
    "ns_cu(mm)",
    "num_cores",
    "cal_geometry",
    "cal_thermal",
    "post_source_root",
    "post_output_root",
    "post_bundle_output_root",
    "post_thermal_param_file",
]

MODELING_RANGE_KEYS = {
    "l",
    "b",
    "t",
    "OFHC_L_mid",
    "OFHC_L_side",
    "GAP_CU",
    "dw_length",
    "kong_height",
    "kong_length",
    "inga_opt",
    "l_ingac",
    "kuan_ingac",
    "shen_ingac",
    "xiakuan_ingac",
    "r",
    "height_inga",
    "notch_optics",
    "notch_top_shen",
    "notch_side_shen",
    "notch_t",
    "l_optics",
    "b_optics",
}

SIMULATION_RANGE_KEYS = {
    "temperature",
    "conv_center",
    "conv_side",
}

STRING_PARAMETER_KEYS = {
    "geometry",
    "colling_type",
    "material",
    "heat_flux",
    "frequency",
    "kaicao",
    "notch_enabled",
    "cal_geometry",
    "cal_thermal",
    "post_source_root",
    "post_output_root",
    "post_bundle_output_root",
    "post_thermal_param_file",
}

LEGACY_KEY_ALIASES = {
    "geometry1": "geometry",
    "colling_type1": "colling_type",
    "material1": "material",
    "num_cores1": "num_cores",
}

DEPRECATED_PARAMETER_KEYS = {"cu_pipe_length", "temp_pipe"}

AUTO_GEN_NOTICE = "Auto-generated file. Edit parameters_modeling.txt and parameters_simulation.txt instead."
AUTO_GEN_MODELING_NOTICE = "Auto-generated mirror of parameters_modeling.txt for legacy scripts."


def normalize_key(raw_key: str) -> str:
    key = raw_key.strip().strip(":")
    if "->" in key:
        key = key.split("->", 1)[1]
    if "→" in key:
        key = key.split("→", 1)[1]
    return LEGACY_KEY_ALIASES.get(key, key)


def load_raw_parameters(path: str) -> "OrderedDict[str, list[str]]":
    params: "OrderedDict[str, list[str]]" = OrderedDict()
    if not os.path.exists(path):
        return params

    with open(path, "r", encoding="utf-8") as file:
        for line in file:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue

            parts = [part for part in stripped.split(" ") if part]
            if not parts:
                continue

            key = normalize_key(parts[0])
            if key in DEPRECATED_PARAMETER_KEYS:
                continue
            params[key] = parts[1:]

    return params


def _ordered_keys(mapping: "OrderedDict[str, list[str]]", preferred_order: list[str]) -> list[str]:
    ordered = [key for key in preferred_order if key in mapping]
    ordered.extend(key for key in mapping if key not in ordered)
    return ordered


def write_raw_parameters(
    path: str,
    mapping: "OrderedDict[str, list[str]]",
    preferred_order: list[str],
    notice: str | None = None,
) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)

    lines: list[str] = []
    if notice:
        lines.append(f"# {notice}\n")

    for key in _ordered_keys(mapping, preferred_order):
        tokens = mapping[key]
        value = " ".join(str(token) for token in tokens).strip()
        lines.append(f"{key}: {value}\n" if value else f"{key}:\n")

    with open(path, "w", encoding="utf-8") as file:
        file.writelines(lines)


def value_to_tokens(value) -> list[str]:
    if value is None:
        return []

    if isinstance(value, str):
        return value.split()

    if isinstance(value, (list, tuple)):
        return [format_scalar(item) for item in value]

    return [format_scalar(value)]


def format_scalar(value) -> str:
    if isinstance(value, float):
        return f"{value:.12g}"
    return str(value)


def _select_seed_value(primary, secondary, key: str) -> list[str]:
    if key in primary:
        return list(primary[key])
    if key in secondary:
        return list(secondary[key])
    return []


def _build_seed_mapping(keys: list[str], primary, secondary) -> "OrderedDict[str, list[str]]":
    data: "OrderedDict[str, list[str]]" = OrderedDict()
    for key in keys:
        tokens = _select_seed_value(primary, secondary, key)
        if tokens:
            data[key] = tokens
    return data


def ensure_parameter_files() -> None:
    legacy_modeling = load_raw_parameters(LEGACY_MODELING_PARAMETER_FILE)
    merged_legacy = load_raw_parameters(MERGED_PARAMETER_FILE)

    if not os.path.exists(MODELING_PARAMETER_FILE):
        modeling_seed = _build_seed_mapping(MODELING_PARAMETER_KEYS, legacy_modeling, merged_legacy)
        write_raw_parameters(
            MODELING_PARAMETER_FILE,
            modeling_seed,
            MODELING_PARAMETER_KEYS,
        )

    if not os.path.exists(SIMULATION_PARAMETER_FILE):
        simulation_seed = _build_seed_mapping(SIMULATION_PARAMETER_KEYS, merged_legacy, legacy_modeling)
        write_raw_parameters(
            SIMULATION_PARAMETER_FILE,
            simulation_seed,
            SIMULATION_PARAMETER_KEYS,
        )

    sync_parameter_files()


def load_split_parameter_maps() -> tuple["OrderedDict[str, list[str]]", "OrderedDict[str, list[str]]"]:
    ensure_parameter_files()
    return load_raw_parameters(MODELING_PARAMETER_FILE), load_raw_parameters(SIMULATION_PARAMETER_FILE)


def sync_parameter_files() -> None:
    modeling_params = load_raw_parameters(MODELING_PARAMETER_FILE)
    simulation_params = load_raw_parameters(SIMULATION_PARAMETER_FILE)

    merged: "OrderedDict[str, list[str]]" = OrderedDict()
    for key in MODELING_PARAMETER_KEYS:
        if key in modeling_params:
            merged[key] = modeling_params[key]
    for key in SIMULATION_PARAMETER_KEYS:
        if key in simulation_params:
            merged[key] = simulation_params[key]

    write_raw_parameters(
        MERGED_PARAMETER_FILE,
        merged,
        MODELING_PARAMETER_KEYS + SIMULATION_PARAMETER_KEYS,
        notice=AUTO_GEN_NOTICE,
    )

    if os.path.isdir(GEOMETRY_DIR):
        write_raw_parameters(
            LEGACY_MODELING_PARAMETER_FILE,
            modeling_params,
            MODELING_PARAMETER_KEYS,
            notice=AUTO_GEN_MODELING_NOTICE,
        )
