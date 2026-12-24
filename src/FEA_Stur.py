import json
import os
import re
os.environ['KMP_DUPLICATE_LIB_OK'] = 'TRUE'
import shutil
import time
import sys
from ansys.mechanical.core import App
import numpy as np
from solve_checks import check_solution
import read_write as rw #一些辅助函数
import time

# Fix cwd resolution
current_file_dir = os.path.dirname(os.path.abspath(__file__))
if os.path.basename(current_file_dir) == "src":
    cwd = os.path.dirname(current_file_dir)
else:
    cwd = os.getcwd()
cwd_ansys_out = os.path.join(cwd, "out", "Ansys_out", "Deformation")
def get_object_by_name(name):
    result = [x for x in Tree.AllObjects if x.Name == name]
    return result[0] if result else None


def require_object(name, model_path):
    obj = get_object_by_name(name)
    if obj is None:
        raise RuntimeError(f"Missing required object '{name}' in geometry '{os.path.basename(model_path)}'")
    return obj


def detect_runtime_model_type(model_path):
    has_inga = get_object_by_name("Inga (Inga)") is not None
    has_neg = get_object_by_name("OFHC_NEG (OFHC_NEG)") is not None
    has_pos = get_object_by_name("OFHC_POS (OFHC_POS)") is not None

    if has_inga and has_neg and has_pos:
        return "INGA 3"
    if has_inga:
        return "INGA 1"
    if has_neg:
        return "IN 1"
    raise RuntimeError(f"Unable to detect model type for geometry '{os.path.basename(model_path)}'")
#####################################################
def read_path_columns(file_path):
    # The localized header is not necessarily UTF-8. Numeric data is ASCII.
    with open(file_path, 'rb') as file:
        header = next(file, b"")
        if b"\t" not in header:
            raise ValueError(f"Missing ANSYS header: {file_path}")
        rows = np.loadtxt(file, ndmin=2)
    if len(rows) < 3 or rows.shape[1] < 2 or not np.isfinite(rows).all():
        raise ValueError(f"Invalid ANSYS deformation export: {file_path}")
    return rows[:, [0, -1]]


def read_Deformation(rank, output_index_str):
    return read_path_columns(os.path.join(cwd_ansys_out, f"def_out_zw_{rank}_{output_index_str}.txt"))


def read_Deformation_sY(rank):
    return read_path_columns(os.path.join(cwd_ansys_out, f"def_out_hs_{rank}.txt"))


def Deformation_to_dat(filename, data):
    with open(filename, 'w') as file:
        for value in data:
            file.write(f"{value[0]}\t {value[1]}\n")
#####################################################

#cwd_out = os.path.join(cwd, "out", "Deformation")
geometry_path, heat_flux_path, material_path, thermal_script_path, geometry_script_path, stur_script_path = rw.get_all_path(cwd)

geometry_num = len(geometry_path)
rank = int(sys.argv[1])
size = int(sys.argv[2])
colling_type = sys.argv[3]
def_check = int(sys.argv[4])
wavelength = sys.argv[5]
current_heat_number = int(sys.argv[6]) if len(sys.argv) > 6 else None
temperature_input_dir = sys.argv[7] if len(sys.argv) > 7 else None
job_output_root = sys.argv[8] if len(sys.argv) > 8 else os.path.join(cwd, "out")
cwd_ansys_out = os.path.join(job_output_root, "Ansys_out", "Deformation")
deformation_dir = os.path.join(job_output_root, "Deformation")
deformation_all_dir = os.path.join(job_output_root, "Deformation_all")

os.makedirs(cwd_ansys_out, exist_ok=True)
os.makedirs(deformation_dir, exist_ok=True)
os.makedirs(deformation_all_dir, exist_ok=True)


def write_current_case_status(stage, rank_value, payload):
    status = dict(payload)
    status.update(
        {
            "stage": stage,
            "rank": int(rank_value),
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
    )
    status_root = os.path.join(cwd, "out", "current_cases")
    os.makedirs(status_root, exist_ok=True)
    safe_stage = re.sub(r"[^A-Za-z0-9_-]+", "_", str(stage))
    status_paths = [
        os.path.join(status_root, f"{safe_stage}_rank{rank_value}.json"),
        os.path.join(cwd, "out", "current_case_status.json"),
    ]
    for status_path in status_paths:
        with open(status_path, "w", encoding="utf-8") as file:
            json.dump(status, file, ensure_ascii=False, indent=2)


def create_temp_file_local(temp_name, rank):
    filename = os.path.join(cwd_ansys_out, f"{rank}.txt")
    shutil.copy(temp_name, filename)
    return filename


def load_task_geometry_order():
    config_data = rw.load_run_config(base_cwd=cwd)
    task_geometries = config_data.get("task_geometries") or config_data.get("geometries") or []
    if task_geometries:
        return [os.path.basename(path) for path in task_geometries]
    return [os.path.basename(path) for path in geometry_path]


def build_geometry_order_map():
    return {name: index for index, name in enumerate(load_task_geometry_order())}


def build_temperature_geometry_index_map():
    return {name: index for index, name in enumerate(load_task_geometry_order(), start=1)}


def stable_output_index(geometry_name, local_case_index, cases_per_geometry, geometry_order_map):
    geometry_offset = geometry_order_map.get(os.path.basename(geometry_name))
    if geometry_offset is None:
        geometry_offset = 0
    return geometry_offset * max(cases_per_geometry, 1) + local_case_index


def geometry_parameters_index_local(index, gp, temp_para, rank):
    file_path = os.path.join(job_output_root, f"GeometryParameters_{rank}.txt")
    from geometry import GeometryParameters
    gp_data = GeometryParameters()
    variables = vars(gp_data)
    current_model = rw.get_task_colling_type()
    model_def = rw.MODEL_DEFINITIONS.get(current_model)

    if model_def and len(gp) == len(model_def["args"]) + 1:
        arg_keys = model_def["args"]
    else:
        arg_keys = next(
            (definition["args"] for definition in rw.MODEL_DEFINITIONS.values() if len(gp) == len(definition["args"]) + 1),
            [],
        )

    geometry_values = gp_data.as_dict()
    for key, value in zip(arg_keys, gp[1:]):
        if key in geometry_values:
            geometry_values[key] = value

    with open(file_path, 'a') as file:
        file.write(index + ' ')
        file.write(gp[0] + ' ')
        for name, value in variables.items():
            file.write(f"{geometry_values.get(name, value)} ")
        file.write(temp_para[1] + ' ')
        file.write(temp_para[2] + ' ')
        file.write(temp_para[3] + ' ')
        file.write(temp_para[4] + ' ')
        file.write(temp_para[5] + ' ')
        file.write(f"\n")


def extract_copper_tube_length(model_path):
    geometry_parts = rw.Split_geometry(model_path)
    inferred_model_type = rw.infer_model_type_from_file_names([model_path])
    model_def = rw.MODEL_DEFINITIONS.get(inferred_model_type, {})
    arg_names = list(model_def.get("args", []))

    if "OFHC_L_mid" in arg_names:
        value_index = arg_names.index("OFHC_L_mid") + 1
        if value_index < len(geometry_parts):
            return geometry_parts[value_index]

    if len(geometry_parts) > 4:
        return geometry_parts[4]
    return ""


def build_deformation_result_name(index_str, mirror_name, wavelength, cooling_water_temp, copper_tube_length, kind):
    return f"{index_str}_{mirror_name}_{wavelength}_{cooling_water_temp}_{copper_tube_length}_{kind}.txt"


def temperature_sort_key(path):
    name = os.path.basename(path)
    nums = re.findall(r'\d+\.\d+|\d+', name)
    geom_idx = int(nums[0]) if len(nums) > 0 else 0
    heat_idx = int(nums[1]) if len(nums) > 1 else 0
    task_idx = int(nums[-1]) if nums else 0
    return (heat_idx, geom_idx, task_idx, name)


TEMPERATURE_FILE_RE = re.compile(
    r"^Temperature_Geom(?P<geom>\d+)_Heat(?P<heat>\d+)_ConvCenter(?P<conv_center>-?\d+(?:\.\d+)?)"
    r"_ConvSide(?P<conv_side>-?\d+(?:\.\d+)?)_temp(?P<temp>-?\d+(?:\.\d+)?)"
    r"_pipe(?P<pipe>-?\d+(?:\.\d+)?)_(?P<task>\d+)\.txt$"
)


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


def parse_temperature_metadata(path):
    name = os.path.basename(path)
    match = TEMPERATURE_FILE_RE.match(name)
    if not match:
        return None

    data = match.groupdict()
    return {
        "path": path,
        "name": name,
        "geom": int(data["geom"]),
        "heat": int(data["heat"]),
        "conv_center": normalize_temperature_value(data["conv_center"]),
        "conv_side": normalize_temperature_value(data["conv_side"]),
        "temp": normalize_temperature_value(data["temp"]),
        "pipe": normalize_temperature_value(data["pipe"]),
        "task": int(data["task"]),
        "sort_key": (
            int(data["geom"]),
            normalize_temperature_value(data["conv_center"]),
            normalize_temperature_value(data["conv_side"]),
            normalize_temperature_value(data["temp"]),
            normalize_temperature_value(data["pipe"]),
            int(data["task"]),
            name,
        ),
    }


def build_expected_temperature_keys(geometry_names):
    temp_vals, temp_pipe_vals, conv_center_vals, conv_side_vals = rw.read_temp_conv()
    geometry_index_map = build_temperature_geometry_index_map()
    expected_keys = set()
    for fallback_index, geometry_name in enumerate(geometry_names, start=1):
        geom_idx = geometry_index_map.get(os.path.basename(geometry_name), fallback_index)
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


def load_staged_temperature_manifest(output_dir):
    manifest_path = os.path.join(output_dir, "temperature_manifest.json")
    if not os.path.exists(manifest_path):
        return None
    try:
        with open(manifest_path, "r", encoding="utf-8") as file:
            data = json.load(file)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    groups = data.get("groups")
    if not isinstance(groups, list):
        return None
    return data


def collect_temperature_groups(output_dir, geometry_names, current_heat_number):
    normalized_geometry_names = [os.path.basename(path) for path in geometry_names]
    geometry_count = len(normalized_geometry_names)
    manifest = load_staged_temperature_manifest(output_dir)
    if manifest is not None:
        manifest_groups = manifest.get("groups", [])
        if len(manifest_groups) != geometry_count:
            raise RuntimeError(
                f"Temperature manifest geometry count mismatch for structural analysis"
                f"{'' if current_heat_number is None else f' (heat {current_heat_number})'}: "
                f"expected {geometry_count}, got {len(manifest_groups)}"
            )

        grouped_records = [[] for _ in range(geometry_count)]
        total_records = 0
        for geom_index, group in enumerate(manifest_groups, start=1):
            if not isinstance(group, list):
                continue
            for file_name in group:
                path = os.path.join(output_dir, str(file_name))
                metadata = parse_temperature_metadata(path)
                if metadata is None:
                    continue
                try:
                    if os.path.getsize(path) <= 0:
                        continue
                except OSError:
                    continue
                grouped_records[geom_index - 1].append(metadata)
            grouped_records[geom_index - 1].sort(key=lambda item: item["sort_key"])
            total_records += len(grouped_records[geom_index - 1])

        if total_records == 0:
            raise RuntimeError(
                f"No valid temperature files found for structural analysis"
                f"{'' if current_heat_number is None else f' (heat {current_heat_number})'}."
            )

        expected_per_geometry = total_records // max(geometry_count, 1)
        for geom_index, group in enumerate(grouped_records, start=1):
            if len(group) != expected_per_geometry:
                raise RuntimeError(
                    f"Geometry {geom_index} has incomplete temperature files for structural analysis"
                    f"{'' if current_heat_number is None else f' (heat {current_heat_number})'}: "
                    f"expected {expected_per_geometry}, got {len(group)}"
                )
        return grouped_records

    geometry_index_map = build_temperature_geometry_index_map()
    selected_geometry_index_map = {}
    for local_index, geometry_name in enumerate(normalized_geometry_names, start=1):
        stable_geom_index = geometry_index_map.get(geometry_name, local_index)
        selected_geometry_index_map[stable_geom_index] = local_index - 1

    expected_keys = build_expected_temperature_keys(normalized_geometry_names)
    selected = {}
    for path in rw.get_files_from_folder(output_dir, "txt"):
        metadata = parse_temperature_metadata(path)
        if metadata is None:
            continue
        if current_heat_number is not None and metadata["heat"] != current_heat_number:
            continue

        case_key = build_temperature_case_key(
            metadata["geom"],
            metadata["conv_center"],
            metadata["conv_side"],
            metadata["temp"],
            metadata["pipe"],
        )
        if case_key not in expected_keys:
            continue

        try:
            if os.path.getsize(path) <= 0:
                continue
            file_mtime = os.path.getmtime(path)
        except OSError:
            continue

        previous = selected.get(case_key)
        if previous is None or (file_mtime, metadata["task"], metadata["name"]) >= previous[:3]:
            selected[case_key] = (file_mtime, metadata["task"], metadata["name"], metadata)

    records = [item[3] for item in selected.values()]
    records.sort(key=lambda item: item["sort_key"])
    if not records:
        raise RuntimeError(
            f"No valid temperature files found for structural analysis"
            f"{'' if current_heat_number is None else f' (heat {current_heat_number})'}."
        )

    expected_total = len(expected_keys)
    if len(records) != expected_total:
        raise RuntimeError(
            f"Temperature file count mismatch for structural analysis"
            f"{'' if current_heat_number is None else f' (heat {current_heat_number})'}: "
            f"expected {expected_total}, got {len(records)}"
        )

    grouped_records = [[] for _ in range(geometry_count)]
    for metadata in records:
        geom_index = selected_geometry_index_map.get(metadata["geom"])
        if geom_index is None or geom_index < 0 or geom_index >= geometry_count:
            continue
        grouped_records[geom_index].append(metadata)

    expected_per_geometry = expected_total // max(geometry_count, 1)
    for geom_index, group in enumerate(grouped_records, start=1):
        if len(group) != expected_per_geometry:
            raise RuntimeError(
                f"Geometry {geom_index} has incomplete temperature files for structural analysis"
                f"{'' if current_heat_number is None else f' (heat {current_heat_number})'}: "
                f"expected {expected_per_geometry}, got {len(group)}"
            )
    return grouped_records


def create_mechanical_app(max_retries=4, base_delay_s=2.0):
    last_error = None
    for attempt in range(1, max_retries + 1):
        try:
            app = App(version=242, private_appdata=True, copy_profile=False) if os.getenv("STUDIO_GROUP") else App()
            app.update_globals(globals())
            return app
        except Exception as exc:
            last_error = exc
            print(f"Mechanical App start failed {attempt}/{max_retries}: {exc}")
            if attempt < max_retries:
                time.sleep(base_delay_s * attempt)
    raise last_error


app = create_mechanical_app()

# Import Material
Model.Materials.Import(material_path)

# Import geometry
geometry_import_group = Model.GeometryImportGroup
geometry_import = geometry_import_group.AddGeometryImport()
geometry_import_format = (Ansys.Mechanical.DataModel.Enums.GeometryImportPreference.Format.Automatic)
geometry_import_preferences = Ansys.ACT.Mechanical.Utilities.GeometryImportPreferences()
geometry_import_preferences.ProcessNamedSelections = True

GEOM = Model.Geometry
MESH = Model.Mesh
NS = Model.NamedSelections
CONN = Model.Connections
MAT = Model.Materials
CS = Model.CoordinateSystems

analysis1 = Model.AddStaticStructuralAnalysis()
# 定义单位为标准的kg,m,s.
ExtAPI.Application.ActiveUnitSystem = MechanicalUnitSystem.StandardMKS

size1=MESH.AddSizing()
size2 =MESH.AddSizing()


gp_values = rw.get_geomtry_values(geometry_path)
l2 = float(gp_values[0][1])/2
b2 = float(gp_values[0][2])/2
task_geometry_offset_map = build_geometry_order_map()


construction_geometry = Model.AddConstructionGeometry()
path1 = construction_geometry.AddPath()
path1.StartXCoordinate = Quantity(-l2, "m")
path1.EndXCoordinate = Quantity(l2, "m")
path1.NumberOfSamplingPoints = 200

path2 = construction_geometry.AddPath()
path2.StartYCoordinate = Quantity(-b2, "m")
path2.EndYCoordinate = Quantity(b2, "m")
path2.NumberOfSamplingPoints = 30

construction_geometry.UpdateAllSolids()

ST_STU = Model.Analyses[0]
solution_path = Model.Analyses[0].Solution
deformation1 = solution_path.AddDirectionalDeformation()
deformation2 = solution_path.AddDirectionalDeformation()
deformation3 = solution_path.AddDirectionalDeformation()

output_dir = rw.out_path("Thermal", base_cwd=cwd)
if temperature_input_dir:
    output_dir = temperature_input_dir
temperature_groups = collect_temperature_groups(output_dir, geometry_path, current_heat_number)
temperature_path = [item["path"] for group in temperature_groups for item in group]
temperature_name = [item["name"] for group in temperature_groups for item in group]
temperature_para = [re.findall(r'\d+\.\d+|\d+', name) for name in temperature_name]
gemo_single_num = len(temperature_groups[0]) if temperature_groups else 0
temperature_path_reshape = np.array(
    [[item["path"] for item in group] for group in temperature_groups],
    dtype=object,
)
temperature_name_reshape = np.array(
    [[item["name"] for item in group] for group in temperature_groups],
    dtype=object,
)
temperature_para_reshape = np.array(
    [[re.findall(r'\d+\.\d+|\d+', item["name"]) for item in group] for group in temperature_groups],
    dtype=object,
)

# 生成完整的文件路径
time.sleep(rank/5)  # 等待1秒

init_temp = create_temp_file_local(temperature_path[0], rank)
imported_load = ST_STU.AddImportedLoadExternalData()
external_data_files = Ansys.Mechanical.ExternalData.ExternalDataFileCollection()
external_data_files.SaveFilesWithProject = False
external_data_file = Ansys.Mechanical.ExternalData.ExternalDataFile()
external_data_files.Add(external_data_file)
external_data_file.Identifier = "File1"
external_data_file.Description = ""
external_data_file.IsMainFile = True
external_data_file.FilePath= init_temp
external_data_file.ImportSettings = Ansys.Mechanical.ExternalData.ImportSettingsFactory.GetSettingsForFormat(MechanicalEnums.ExternalData.ImportFormat.Delimited)
import_settings = external_data_file.ImportSettings
import_settings.SkipRows = 1
import_settings.SkipFooter = 0
import_settings.Delimiter = "\t"
import_settings.AverageCornerNodesToMidsideNodes = False
import_settings.UseColumn(0, MechanicalEnums.ExternalData.VariableType.NodeId, "", "Node ID@A")
import_settings.UseColumn(1, MechanicalEnums.ExternalData.VariableType.XCoordinate, "m", "X Coordinate@B")
import_settings.UseColumn(2, MechanicalEnums.ExternalData.VariableType.YCoordinate, "m", "Y Coordinate@C")
import_settings.UseColumn(3, MechanicalEnums.ExternalData.VariableType.ZCoordinate, "m", "Z Coordinate@D")
import_settings.UseColumn(4, MechanicalEnums.ExternalData.VariableType.Temperature, "C", "Temperature@E")
imported_load.ImportExternalDataFiles(external_data_files)
imported_temp = imported_load.AddImportedBodyTemperature()

# 配置导出图片格式
Graphics.Camera.SetSpecificViewOrientation(ViewOrientationType.Iso)
image_export_format = GraphicsImageExportFormat.PNG
settings_720p = Ansys.Mechanical.Graphics.GraphicsImageExportSettings()
settings_720p.Resolution = GraphicsResolutionType.EnhancedResolution
settings_720p.Background = GraphicsBackgroundType.White
settings_720p.Width = 1920
settings_720p.Height = 1080
settings_720p.CurrentGraphicsDisplay = False

#模型
mpi_index = -1
index = -1
geom_num = len(str(len(geometry_path))) #model 位数
stable_case_total = max(len(task_geometry_offset_map), len(geometry_path)) * max(gemo_single_num, 1)
temp_num = len(str(stable_case_total)) #总 位数
temp_count = len(temperature_path)


def collect_complete_deformation_indices():
    path_indices = set()
    face_indices = set()
    if not os.path.isdir(deformation_all_dir):
        return set()

    for file_name in os.listdir(deformation_all_dir):
        match = re.match(r"^(?P<index>\d+)_.*_(?P<kind>path|face)\.txt$", file_name, re.IGNORECASE)
        if not match:
            continue
        index_value = int(match.group("index"))
        if match.group("kind").lower() == "path":
            path_indices.add(index_value)
        else:
            face_indices.add(index_value)

    return path_indices & face_indices


def build_missing_structure_case_list():
    complete_indices = collect_complete_deformation_indices()
    para_list = []
    for num1, g in enumerate(geometry_path, start=1):
        for num2, temp_path in enumerate(temperature_path_reshape[num1-1], start=1):
            output_index = stable_output_index(g, num2, gemo_single_num, task_geometry_offset_map)
            if output_index not in complete_indices:
                para_list.append([num1, g, num2, temp_path, output_index])
    return para_list

ElementSize_optics_face, ElementSize_ns_inga, ElementSize_ns_mirror, ElementSize_ns_cu = rw.read_mesh_size() #提取网格精度

if (def_check):
    filename = os.path.join(job_output_root, "GeometryParameters_" + str(rank) + ".txt")
    with open(filename, 'a') as file:
        pass
    for num1, g in enumerate(geometry_path, start=1):  # num1 对应 geometry_path 中的文件
        geom_name = os.path.basename(g)
        mirror_name = geom_name.split('_')[0]
        copper_tube_length = extract_copper_tube_length(g)

        if (geometry_num >= size):  #模型数大于进程数则平均分配模型给各个进程
            mpi_index += 1
            if mpi_index % size != rank:  #给进程分配任务
                index += gemo_single_num
                continue
        geometry_import.Import(g, geometry_import_format, geometry_import_preferences)
        runtime_model_type = detect_runtime_model_type(g)
        mirror = require_object("Mirror (Mirror)", g)
        cu_mid = require_object("OFHC_MID (OFHC_MID)", g)
        optics_face = require_object("optics_face", g)
        ns_mirror = require_object("ns_mirror", g)

        if runtime_model_type == "INGA 3":
            cu_pos = require_object("OFHC_POS (OFHC_POS)", g)
            cu_neg = require_object("OFHC_NEG (OFHC_NEG)", g)
            inga = require_object("Inga (Inga)", g)
            mirror.Material = "SI"
            cu_mid.Material = "OFHC"
            cu_pos.Material = "OFHC"
            cu_neg.Material = "OFHC"
            inga.Material = "INGA"

            inga.Suppressed = True
            cu_mid.Suppressed = True
            cu_pos.Suppressed = True
            cu_neg.Suppressed = True
        elif runtime_model_type == "INGA 1":
            inga = require_object("Inga (Inga)", g)
            mirror.Material = "SI"
            cu_mid.Material = "OFHC"
            inga.Material = "INGA"

            inga.Suppressed = True
            cu_mid.Suppressed = True
        elif runtime_model_type == "IN 1":
            cu_neg = require_object("OFHC_NEG (OFHC_NEG)", g)
            mirror.Material = "SI"
            cu_mid.Material = "OFHC"
            cu_neg.Material = "OFHC"

            cu_mid.Suppressed = True
            cu_neg.Suppressed = True
        CONN = Model.Connections
        for connection in CONN.Children:
            if connection.DataModelObjectCategory == DataModelObjectCategory.ConnectionGroup:
                connection.Delete()

        # 定义材料参数
        mirror.Material="SI"

        size1.Location = optics_face
        size1.ElementSize=Quantity(ElementSize_optics_face) #2
        size1.Behavior = SizingBehavior.Hard
        size2.Location = ns_mirror
        size2.ElementSize=Quantity(ElementSize_ns_mirror) #6
        size2.Behavior = SizingBehavior.Hard
        MESH.GenerateMesh()

        deformation1.ScopingMethod = GeometryDefineByType.Path
        deformation1.Path = path1
        deformation1.NormalOrientation = NormalOrientationType.ZAxis
        deformation2.ScopingMethod = GeometryDefineByType.Path
        deformation2.Path = path2
        deformation2.NormalOrientation = NormalOrientationType.ZAxis
        deformation3.ScopingMethod = GeometryDefineByType.Component
        deformation3.Location = optics_face
        deformation3.NormalOrientation = NormalOrientationType.ZAxis

        fileExtension=r".txt"
        for num2, temp_path in enumerate(temperature_path_reshape[num1-1], start=1):
            output_index = stable_output_index(g, num2, gemo_single_num, task_geometry_offset_map)
            output_index_str = f"{output_index:0{temp_num}d}"
            if (geometry_num >= size):  #模型数大于进程数则平均分配模型给各个进程
                index += 1

            if (geometry_num < size):  #模型数进程数则每个进程计算所有模型
                mpi_index += 1
                index += 1
                if mpi_index % size != rank:  #给进程分配任务
                    continue

            external_data_files = Ansys.Mechanical.ExternalData.ExternalDataFileCollection()
            external_data_files.SaveFilesWithProject = False
            external_data_file = Ansys.Mechanical.ExternalData.ExternalDataFile()
            external_data_files.Add(external_data_file)
            external_data_file.Identifier = "File1"
            external_data_file.Description = ""
            external_data_file.IsMainFile = True
            external_data_file.FilePath= str(temp_path)
            external_data_file.ImportSettings = Ansys.Mechanical.ExternalData.ImportSettingsFactory.GetSettingsForFormat(MechanicalEnums.ExternalData.ImportFormat.Delimited)
            import_settings = external_data_file.ImportSettings
            import_settings.SkipRows = 1
            import_settings.SkipFooter = 0
            import_settings.Delimiter = "\t"
            import_settings.AverageCornerNodesToMidsideNodes = False
            import_settings.UseColumn(0, MechanicalEnums.ExternalData.VariableType.NodeId, "", "Node ID@A")
            import_settings.UseColumn(1, MechanicalEnums.ExternalData.VariableType.XCoordinate, "m", "X Coordinate@B")
            import_settings.UseColumn(2, MechanicalEnums.ExternalData.VariableType.YCoordinate, "m", "Y Coordinate@C")
            import_settings.UseColumn(3, MechanicalEnums.ExternalData.VariableType.ZCoordinate, "m", "Z Coordinate@D")
            import_settings.UseColumn(4, MechanicalEnums.ExternalData.VariableType.Temperature, "C", "Temperature@E")
            imported_load.ImportExternalDataFiles(external_data_files)

            imported_temp.Location=ns_mirror
            imported_temp.ImportLoad()

            print(num1,num2)
            print("几何结构："+os.path.basename(g)+", 参数："+os.path.basename(temp_path))
            temp_name = temperature_name_reshape[num1-1][num2-1]
            temp_para = temperature_para_reshape[num1-1][num2-1]
            temp_metadata = parse_temperature_metadata(temp_path)
            if os.getenv("STUDIO_GROUP"):
                current_heat_number = temp_metadata["heat"]
                wavelength = json.loads(os.environ["STUDIO_WAVES"])[current_heat_number - 1]
            cooling_water_temp = str(temp_metadata["temp"]) if temp_metadata is not None else temp_para[-3]
            path_result_name = build_deformation_result_name(
                output_index_str,
                mirror_name,
                wavelength,
                cooling_water_temp,
                copper_tube_length,
                "path",
            )
            face_result_name = build_deformation_result_name(
                output_index_str,
                mirror_name,
                wavelength,
                cooling_water_temp,
                copper_tube_length,
                "face",
            )

            current_status = {
                "heat_number": current_heat_number,
                "wavelength": wavelength,
                "geometry_index": output_index,
                "geometry_name": geom_name,
                "temperature_file": temp_name,
                "worker_count": max(size, 1),
                "model_type": runtime_model_type,
                "conv_center": temp_metadata["conv_center"] if temp_metadata is not None else None,
                "conv_side": temp_metadata["conv_side"] if temp_metadata is not None else None,
                "temperature": temp_metadata["temp"] if temp_metadata is not None else cooling_water_temp,
                "pipe_temperature": temp_metadata["pipe"] if temp_metadata is not None else None,
                "path_result": path_result_name,
                "face_result": face_result_name,
            }
            write_current_case_status("structure", rank, current_status)
            print(
                f"【当前工况】阶段=结构 rank={rank}/{max(size, 1)}；"
                f"热载荷 {current_heat_number}，波长 {wavelength}；"
                f"结果index {output_index_str}，几何 {geom_name}；"
                f"温度文件 {temp_name}。"
            )
            ST_STU.AnalysisSettings.WeakSprings = WeakSpringsType.On
            try:
                solution_path.Solve()
                check_solution(solution_path)
            except Exception as exc:
                raise RuntimeError(
                    f"Structural solve failed before result export: "
                    f"index={output_index_str}, geometry={geom_name}, temp_file={temp_name}: {exc}"
                )

            newFileName = f"S_deformation_mirror"+temp_name.split("Temperature")[1].split(".txt")[0]
            path = os.path.join(cwd_ansys_out,newFileName+".png")
            Tree.Activate(deformation1)
            Graphics.Camera.SetFit()
            if not os.getenv("STUDIO_HEADLESS"):
                Graphics.ExportImage(path, image_export_format, settings_720p)

            results = solution_path.GetChildren(Ansys.Mechanical.DataModel.Enums.DataModelObjectCategory.Result,True)
            result0 = results[0]
            fileName = str(result0.Name)
            path = os.path.join(cwd_ansys_out, f"def_out_zw_{rank}_{output_index_str}.txt")
            result0.ExportToTextFile(path)
            for _ in range(100):
                if os.path.isfile(path) and os.path.getsize(path) > 0:
                    break
                time.sleep(0.05)
            def_data = read_Deformation(rank, output_index_str)
            #Deformation_to_dat(os.path.join(cwd,"out", "Deformation", f"{(index+1):0{temp_num}d}" + "_zw.txt"), def_data)
            Deformation_to_dat(os.path.join(deformation_dir, path_result_name), def_data)
            geometry_parameters_index_local(output_index_str, gp_values[num1-1], temp_para, rank)
            shutil.copyfile(path, os.path.join(deformation_all_dir, path_result_name))
            # result0.ExportToTextFile(os.path.join(cwd, "out", "Deformation_all", f"{wavelength}-{int(float(gp_values[num1-1][4])*1000)}.txt"))

            # result1 = results[1]
            # path = os.path.join(cwd_ansys_out, f"def_out_hs_{rank}.txt")
            # result1.ExportToTextFile(path)
            # def_data = read_Deformation_sY(rank)
            #Deformation_to_dat(os.path.join(cwd,"out", "Deformation", f"{(index+1):0{temp_num}d}_" + temp_para[-3] + "_" + temp_para[-2] + "_hs.txt"), def_data)

            result2 = results[2]
            result2.ExportToTextFile(os.path.join(deformation_all_dir, face_result_name))

            imported_load.ClearGeneratedData()
    #         break
    #     break
            #os.remove(file_path)

else:
    filename = os.path.join(job_output_root, "GeometryParameters_" + str(rank) + ".txt")
    with open(filename, 'a') as file:
        pass
    para_list = build_missing_structure_case_list()

    mpi_index = -1
    for para in para_list:
        mpi_index += 1
        if mpi_index % size != rank:  #给进程分配任务
            continue
        num1 = para[0]
        g = para[1]
        num2 = para[2]
        temp_path = para[3]
        index = para[4]
        print(num1,num2)

        geom_name = os.path.basename(g)
        mirror_name = geom_name.split('_')[0]
        copper_tube_length = extract_copper_tube_length(g)

        geometry_import.Import(g, geometry_import_format, geometry_import_preferences)
        runtime_model_type = detect_runtime_model_type(g)
        mirror = require_object("Mirror (Mirror)", g)
        cu_mid = require_object("OFHC_MID (OFHC_MID)", g)
        optics_face = require_object("optics_face", g)
        ns_mirror = require_object("ns_mirror", g)

        if runtime_model_type == "INGA 3":
            cu_pos = require_object("OFHC_POS (OFHC_POS)", g)
            cu_neg = require_object("OFHC_NEG (OFHC_NEG)", g)
            inga = require_object("Inga (Inga)", g)
            mirror.Material = "SI"
            cu_mid.Material = "OFHC"
            cu_pos.Material = "OFHC"
            cu_neg.Material = "OFHC"
            inga.Material = "INGA"
            inga.Suppressed = True
            cu_mid.Suppressed = True
            cu_pos.Suppressed = True
            cu_neg.Suppressed = True
        elif runtime_model_type == "INGA 1":
            inga = require_object("Inga (Inga)", g)
            mirror.Material = "SI"
            cu_mid.Material = "OFHC"
            inga.Material = "INGA"
            inga.Suppressed = True
            cu_mid.Suppressed = True
        elif runtime_model_type == "IN 1":
            cu_neg = require_object("OFHC_NEG (OFHC_NEG)", g)
            mirror.Material = "SI"
            cu_mid.Material = "OFHC"
            cu_neg.Material = "OFHC"

            cu_mid.Suppressed = True
            cu_neg.Suppressed = True
        CONN = Model.Connections
        for connection in CONN.Children:
            if connection.DataModelObjectCategory == DataModelObjectCategory.ConnectionGroup:
                connection.Delete()
        mirror.Material="SI"
        size1.Location = optics_face
        size1.ElementSize=Quantity(ElementSize_optics_face) #2
        size1.Behavior = SizingBehavior.Hard
        size2.Location = ns_mirror
        size2.ElementSize=Quantity(ElementSize_ns_mirror) #6
        MESH.GenerateMesh()
        deformation1.ScopingMethod = GeometryDefineByType.Path
        deformation1.Path = path1
        deformation1.NormalOrientation = NormalOrientationType.ZAxis
        deformation2.ScopingMethod = GeometryDefineByType.Path
        deformation2.Path = path2
        deformation2.NormalOrientation = NormalOrientationType.ZAxis
        deformation3.ScopingMethod = GeometryDefineByType.Component
        deformation3.Location = optics_face
        deformation3.NormalOrientation = NormalOrientationType.ZAxis
        fileExtension=r".txt"
        external_data_files = Ansys.Mechanical.ExternalData.ExternalDataFileCollection()
        external_data_files.SaveFilesWithProject = False
        external_data_file = Ansys.Mechanical.ExternalData.ExternalDataFile()
        external_data_files.Add(external_data_file)
        external_data_file.Identifier = "File1"
        external_data_file.Description = ""
        external_data_file.IsMainFile = True
        external_data_file.FilePath= str(temp_path)
        external_data_file.ImportSettings = Ansys.Mechanical.ExternalData.ImportSettingsFactory.GetSettingsForFormat(MechanicalEnums.ExternalData.ImportFormat.Delimited)
        import_settings = external_data_file.ImportSettings
        import_settings.SkipRows = 1
        import_settings.SkipFooter = 0
        import_settings.Delimiter = "\t"
        import_settings.AverageCornerNodesToMidsideNodes = False
        import_settings.UseColumn(0, MechanicalEnums.ExternalData.VariableType.NodeId, "", "Node ID@A")
        import_settings.UseColumn(1, MechanicalEnums.ExternalData.VariableType.XCoordinate, "m", "X Coordinate@B")
        import_settings.UseColumn(2, MechanicalEnums.ExternalData.VariableType.YCoordinate, "m", "Y Coordinate@C")
        import_settings.UseColumn(3, MechanicalEnums.ExternalData.VariableType.ZCoordinate, "m", "Z Coordinate@D")
        import_settings.UseColumn(4, MechanicalEnums.ExternalData.VariableType.Temperature, "C", "Temperature@E")
        imported_load.ImportExternalDataFiles(external_data_files)
        imported_temp.Location=ns_mirror
        imported_temp.ImportLoad()
        print(num1,num2)
        print("几何结构："+os.path.basename(g)+", 参数："+os.path.basename(temp_path))
        temp_name = temperature_name_reshape[num1-1][num2-1]
        temp_para = temperature_para_reshape[num1-1][num2-1]
        output_index = stable_output_index(g, num2, gemo_single_num, task_geometry_offset_map)
        output_index_str = f"{output_index:0{temp_num}d}"
        temp_metadata = parse_temperature_metadata(temp_path)
        cooling_water_temp = str(temp_metadata["temp"]) if temp_metadata is not None else temp_para[-3]
        path_result_name = build_deformation_result_name(
            output_index_str,
            mirror_name,
            wavelength,
            cooling_water_temp,
            copper_tube_length,
            "path",
        )
        face_result_name = build_deformation_result_name(
            output_index_str,
            mirror_name,
            wavelength,
            cooling_water_temp,
            copper_tube_length,
            "face",
        )
        current_status = {
            "heat_number": current_heat_number,
            "wavelength": wavelength,
            "geometry_index": output_index,
            "geometry_name": geom_name,
            "temperature_file": temp_name,
            "worker_count": max(size, 1),
            "model_type": runtime_model_type,
            "conv_center": temp_metadata["conv_center"] if temp_metadata is not None else None,
            "conv_side": temp_metadata["conv_side"] if temp_metadata is not None else None,
            "temperature": temp_metadata["temp"] if temp_metadata is not None else cooling_water_temp,
            "pipe_temperature": temp_metadata["pipe"] if temp_metadata is not None else None,
            "path_result": path_result_name,
            "face_result": face_result_name,
        }
        write_current_case_status("structure", rank, current_status)
        print(
            f"【当前工况】阶段=结构补跑 rank={rank}/{max(size, 1)}；"
            f"热载荷 {current_heat_number}，波长 {wavelength}；"
            f"结果index {output_index_str}，几何 {geom_name}；"
            f"温度文件 {temp_name}。"
        )
        ST_STU.AnalysisSettings.WeakSprings = WeakSpringsType.On
        try:
            solution_path.Solve()
        except Exception as exc:
            raise RuntimeError(
                f"Structural repair solve failed before result export: "
                f"index={output_index_str}, geometry={geom_name}, temp_file={temp_name}: {exc}"
            )
        newFileName = f"S_deformation_mirror"+temp_name.split("Temperature")[1].split(".txt")[0]
        path = os.path.join(cwd_ansys_out,newFileName+".png")
        Tree.Activate(deformation1)
        Graphics.Camera.SetFit()
        if not os.getenv("STUDIO_HEADLESS"):
            Graphics.ExportImage(path, image_export_format, settings_720p)
        results = solution_path.GetChildren(Ansys.Mechanical.DataModel.Enums.DataModelObjectCategory.Result,True)
        result0 = results[0]
        fileName = str(result0.Name)
        path = os.path.join(cwd_ansys_out, f"def_out_zw_{rank}_{output_index_str}.txt")
        result0.ExportToTextFile(path)
        def_data = read_Deformation(rank, output_index_str)
        Deformation_to_dat(os.path.join(deformation_dir, output_index_str + "_zw.txt"), def_data)
        geometry_parameters_index_local(output_index_str, gp_values[num1-1], temp_para, rank)
        # result0.ExportToTextFile(os.path.join(cwd,"out", "Deformation_all", f"{(index):0{temp_num}d}" + "_zw.txt"))
        # result0.ExportToTextFile(os.path.join(cwd, "out", "Deformation_all", f"{wavelength}-{int(float(gp_values[num1-1][4])*1000)}.txt"))
        result0.ExportToTextFile(os.path.join(deformation_all_dir, path_result_name))

        result1 = results[1]
        path = os.path.join(cwd_ansys_out, f"def_out_hs_{rank}.txt")
        result1.ExportToTextFile(path)
        def_data = read_Deformation_sY(rank)
        Deformation_to_dat(os.path.join(deformation_dir, output_index_str + "_hs.txt"), def_data)

        result2 = results[2]
        # result2.ExportToTextFile(os.path.join(cwd,"out", "Deformation", f"{(index):0{temp_num}d}" + "_face.txt"))
        result2.ExportToTextFile(os.path.join(deformation_all_dir, face_result_name))

        imported_load.ClearGeneratedData()
# Close the app
app.close()
os.remove(init_temp) #删除临时文件
