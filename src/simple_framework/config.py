import os

from parameter_store import (
    MERGED_PARAMETER_FILE,
    MODELING_PARAMETER_FILE,
    MODELING_PARAMETER_KEYS,
    MODELING_RANGE_KEYS,
    SIMULATION_PARAMETER_FILE,
    SIMULATION_PARAMETER_KEYS,
    SIMULATION_RANGE_KEYS,
    STRING_PARAMETER_KEYS,
    ensure_parameter_files,
    load_split_parameter_maps,
    sync_parameter_files,
    value_to_tokens,
    write_raw_parameters,
)


class Config:
    def __init__(self, project_root):
        self.project_root = project_root
        self.parameters_file = MERGED_PARAMETER_FILE
        self.reload()

    def reload(self):
        ensure_parameter_files()
        self.modeling_raw, self.simulation_raw = load_split_parameter_maps()
        self.params = {}

        for raw_mapping in (self.modeling_raw, self.simulation_raw):
            for key, tokens in raw_mapping.items():
                self.params[key] = self._parse_value(key, tokens)

    def _parse_value(self, key, tokens):
        if not tokens:
            return None

        if key in STRING_PARAMETER_KEYS:
            return " ".join(tokens)

        if key in MODELING_RANGE_KEYS or key in SIMULATION_RANGE_KEYS:
            try:
                return [float(token) for token in tokens]
            except ValueError:
                return " ".join(tokens)

        if len(tokens) == 1:
            token = tokens[0]
            if token.isdigit():
                return int(token)
            try:
                return float(token)
            except ValueError:
                return token

        try:
            return [float(token) for token in tokens]
        except ValueError:
            return " ".join(tokens)

    def get(self, key, default=None):
        return self.params.get(key, default)

    def set(self, key, value):
        tokens = value_to_tokens(value)

        if key in MODELING_PARAMETER_KEYS:
            if tokens:
                self.modeling_raw[key] = tokens
            else:
                self.modeling_raw.pop(key, None)
        elif key in SIMULATION_PARAMETER_KEYS:
            if tokens:
                self.simulation_raw[key] = tokens
            else:
                self.simulation_raw.pop(key, None)
        else:
            if tokens:
                self.simulation_raw[key] = tokens
            else:
                self.simulation_raw.pop(key, None)

        self.params[key] = value

    def save_modeling_parameters(self):
        write_raw_parameters(MODELING_PARAMETER_FILE, self.modeling_raw, MODELING_PARAMETER_KEYS)
        sync_parameter_files()
        self.reload()

    def save_simulation_parameters(self):
        write_raw_parameters(SIMULATION_PARAMETER_FILE, self.simulation_raw, SIMULATION_PARAMETER_KEYS)
        sync_parameter_files()
        self.reload()

    def save_parameters(self):
        self.save_modeling_parameters()
        self.save_simulation_parameters()

    @property
    def num_cores(self):
        val = self.get("num_cores")
        if val is None:
            return 4
        try:
            return int(val)
        except (TypeError, ValueError):
            return 4

    @property
    def paths(self):
        return {
            "geometry_script": os.path.join(self.project_root, "src", "FEA_Geom.py"),
            "thermal_script": os.path.join(self.project_root, "src", "FEA_Thermal.py"),
            "struct_script": os.path.join(self.project_root, "src", "FEA_Stur.py"),
            "files_dir": os.path.join(self.project_root, "Files"),
            "out_dir": os.path.join(self.project_root, "out"),
            "ansys_out_dir": os.path.join(self.project_root, "out", "Ansys_out"),
            "heatload_dir": os.path.join(self.project_root, "Files", "Heatload"),
            "model_dir": os.path.join(self.project_root, "Files", "Model"),
            "material_path": os.path.join(self.project_root, "Files", "Material", "SYS.engd"),
        }
