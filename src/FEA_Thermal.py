import json
import os
import sys
import time
import itertools
import glob
import re

import numpy as np
from ansys.mechanical.core import App

from solve_checks import check_solution
import read_write as rw

os.environ["KMP_DUPLICATE_LIB_OK"] = "TRUE"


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


def infer_model_type_from_filename(model_path):
    file_name = os.path.splitext(os.path.basename(model_path))[0]
    tokens = file_name.split("_")[1:]
    token_count = len(tokens)
    has_switch = any(str(token).lower() in {"yes", "no"} for token in tokens)

    if has_switch and token_count >= 17:
        return "INGA 1"
    if token_count >= 17:
        return "INGA 3"
    if has_switch:
        return "IN 1"
    return "INGA 1"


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


def import_external_data_with_retry(imported_load, external_data_files, max_retries=4, base_delay_s=1.0):
    last_error = None
    for attempt in range(1, max_retries + 1):
        try:
            imported_load.ImportExternalDataFiles(external_data_files)
            return
        except Exception as exc:
            last_error = exc
            print(f"ImportExternalDataFiles failed {attempt}/{max_retries}: {exc}")
            if attempt < max_retries:
                time.sleep(base_delay_s * attempt)
    raise last_error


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
    return infer_model_type_from_filename(model_path)


def load_task_geometry_order(geometry_path, base_cwd):
    config_data = rw.load_run_config(base_cwd=base_cwd)
    task_geometries = config_data.get("task_geometries") or config_data.get("geometries") or []
    if task_geometries:
        return [os.path.basename(path) for path in task_geometries]
    return [os.path.basename(path) for path in geometry_path]


def load_selected_geometry_names():
    raw_value = os.environ.get("FEA_SELECTED_GEOMETRIES", "").strip()
    if not raw_value:
        return set()
    try:
        values = json.loads(raw_value)
    except Exception:
        return set()
    if not isinstance(values, list):
        return set()
    return {os.path.basename(str(value)) for value in values if str(value).strip()}


def load_selected_case_keys():
    raw_value = os.environ.get("FEA_SELECTED_TEMPERATURE_CASE_KEYS", "").strip()
    if not raw_value:
        return set()
    try:
        values = json.loads(raw_value)
    except Exception:
        return set()
    if not isinstance(values, list):
        return set()

    case_keys = set()
    for entry in values:
        if not isinstance(entry, (list, tuple)) or len(entry) != 5:
            continue
        case_keys.add(build_temperature_case_key(*entry))
    return case_keys


def model_uses_side_convection(model_type):
    return str(model_type).strip() == "INGA 3"


def build_temperature_case_assignments(
    geometry_paths,
    task_geometry_index_map,
    selected_geometry_names,
    selected_case_keys,
    temp_vals,
    temp_pipe_vals,
    conv_center_vals,
    conv_side_vals,
    rank_count,
):
    assignments = []
    rank_count = max(int(rank_count), 1)

    for fallback_index, model_path in enumerate(geometry_paths, start=1):
        geometry_name = os.path.basename(model_path)
        if selected_geometry_names and geometry_name not in selected_geometry_names:
            continue

        stable_geom_index = task_geometry_index_map.get(geometry_name, fallback_index)
        planned_model_type = infer_model_type_from_filename(model_path)
        side_values = conv_side_vals if model_uses_side_convection(planned_model_type) else np.array([0.0])

        for conv_center, conv_side, temp_center, temp_pipe in itertools.product(
            conv_center_vals,
            side_values,
            temp_vals,
            temp_pipe_vals,
        ):
            case_key = build_temperature_case_key(
                stable_geom_index,
                conv_center,
                conv_side,
                temp_center,
                temp_pipe,
            )
            if selected_case_keys and case_key not in selected_case_keys:
                continue

            global_task_index = len(assignments) + 1
            assignments.append(
                {
                    "global_task_index": global_task_index,
                    "assigned_rank": (global_task_index - 1) % rank_count,
                    "model_path": model_path,
                    "geometry_name": geometry_name,
                    "stable_geom_index": stable_geom_index,
                    "case_key": case_key,
                    "conv_center": conv_center,
                    "conv_side": conv_side,
                    "temp_center": temp_center,
                    "temp_pipe": temp_pipe,
                }
            )

    return assignments


def build_runtime_context(runtime_model_type, model_path):
    mirror = require_object("Mirror (Mirror)", model_path)
    cu_mid = require_object("OFHC_MID (OFHC_MID)", model_path)
    optics_face = require_object("optics_face", model_path)
    ns_mirror = require_object("ns_mirror", model_path)

    context = {
        "mirror": mirror,
        "cu_mid": cu_mid,
        "optics_face": optics_face,
        "ns_mirror": ns_mirror,
        "ns_inga": get_object_by_name("ns_inga"),
        "ns_cu": get_object_by_name("ns_cu"),
        "sanre_mid": get_object_by_name("sanre_mid"),
        "sanre_neg": get_object_by_name("sanre_neg"),
        "sanre_pos": get_object_by_name("sanre_pos"),
        "cu_neg": get_object_by_name("OFHC_NEG (OFHC_NEG)"),
        "cu_pos": get_object_by_name("OFHC_POS (OFHC_POS)"),
        "inga": get_object_by_name("Inga (Inga)"),
        "inga_conn_mirror": get_object_by_name("inga_conn_mirror"),
        "mirror_conn_inga": get_object_by_name("mirror_conn_inga"),
        "inga_conn_ofhcn": get_object_by_name("inga_conn_ofhcn"),
        "inga_conn_ofhcm": get_object_by_name("inga_conn_ofhcm"),
        "inga_conn_ofhcp": get_object_by_name("inga_conn_ofhcp"),
        "ofhcn_conn_inga": get_object_by_name("ofhcn_conn_inga"),
        "ofhcm_conn_inga": get_object_by_name("ofhcm_conn_inga"),
        "ofhcp_conn_inga": get_object_by_name("ofhcp_conn_inga"),
        "cu_conn_mirror_neg": get_object_by_name("cu_conn_mirror_neg"),
        "cu_conn_mirror_mid": get_object_by_name("cu_conn_mirror_mid"),
        "mirror_conn_cu_neg": get_object_by_name("mirror_conn_cu_neg"),
        "mirror_conn_cu_mid": get_object_by_name("mirror_conn_cu_mid"),
    }

    required_by_type = {
        "INGA 3": [
            "ns_inga",
            "ns_cu",
            "sanre_mid",
            "sanre_neg",
            "sanre_pos",
            "cu_neg",
            "cu_pos",
            "inga",
            "inga_conn_mirror",
            "mirror_conn_inga",
            "inga_conn_ofhcn",
            "inga_conn_ofhcm",
            "inga_conn_ofhcp",
            "ofhcn_conn_inga",
            "ofhcm_conn_inga",
            "ofhcp_conn_inga",
        ],
        "INGA 1": [
            "ns_inga",
            "ns_cu",
            "sanre_mid",
            "inga",
            "inga_conn_mirror",
            "mirror_conn_inga",
            "inga_conn_ofhcm",
            "ofhcm_conn_inga",
        ],
        "IN 1": [
            "ns_cu",
            "sanre_mid",
            "cu_neg",
            "cu_conn_mirror_neg",
            "cu_conn_mirror_mid",
            "mirror_conn_cu_neg",
            "mirror_conn_cu_mid",
        ],
    }

    missing = [name for name in required_by_type[runtime_model_type] if context.get(name) is None]
    if missing:
        raise RuntimeError(
            f"Geometry '{os.path.basename(model_path)}' is missing required named selections/bodies: {', '.join(missing)}"
        )
    return context


def mesh_size_quantity(value):
    if isinstance(value, (int, float)):
        return Quantity(f"{float(value):g} [mm]")
    text = str(value).strip()
    if "[" in text and "]" in text:
        return Quantity(text)
    return Quantity(f"{text} [mm]")


def configure_materials_and_mesh(runtime_model_type, context, mesh_sizes, sizings):
    for sizing in sizings.values():
        if sizing is not None:
            sizing.Suppressed = True

    context["mirror"].Material = "SI"
    context["cu_mid"].Material = "OFHC"

    if runtime_model_type == "INGA 3":
        context["cu_pos"].Material = "OFHC"
        context["cu_neg"].Material = "OFHC"
        context["inga"].Material = "INGA"
        sizings["optics"].Suppressed = False
        sizings["inga"].Suppressed = False
        sizings["mirror"].Suppressed = False
        sizings["cu"].Suppressed = False
        sizings["optics"].Location = context["optics_face"]
        sizings["optics"].ElementSize = mesh_size_quantity(mesh_sizes["optics_face"])
        sizings["optics"].Behavior = SizingBehavior.Hard
        sizings["inga"].Location = context["ns_inga"]
        sizings["inga"].ElementSize = mesh_size_quantity(mesh_sizes["ns_inga"])
        sizings["inga"].Behavior = SizingBehavior.Hard
        sizings["mirror"].Location = context["ns_mirror"]
        sizings["mirror"].ElementSize = mesh_size_quantity(mesh_sizes["ns_mirror"])
        sizings["mirror"].Behavior = SizingBehavior.Hard
        sizings["cu"].Location = context["ns_cu"]
        sizings["cu"].ElementSize = mesh_size_quantity(mesh_sizes["ns_cu"])
        sizings["cu"].Behavior = SizingBehavior.Hard
    elif runtime_model_type == "INGA 1":
        context["inga"].Material = "INGA"
        sizings["optics"].Suppressed = False
        sizings["inga"].Suppressed = False
        sizings["mirror"].Suppressed = False
        sizings["cu"].Suppressed = False
        sizings["optics"].Location = context["optics_face"]
        sizings["optics"].ElementSize = mesh_size_quantity(mesh_sizes["optics_face"])
        sizings["optics"].Behavior = SizingBehavior.Hard
        sizings["inga"].Location = context["ns_inga"]
        sizings["inga"].ElementSize = mesh_size_quantity(mesh_sizes["ns_inga"])
        sizings["inga"].Behavior = SizingBehavior.Hard
        sizings["mirror"].Location = context["ns_mirror"]
        sizings["mirror"].ElementSize = mesh_size_quantity(mesh_sizes["ns_mirror"])
        sizings["mirror"].Behavior = SizingBehavior.Hard
        sizings["cu"].Location = context["ns_cu"]
        sizings["cu"].ElementSize = mesh_size_quantity(mesh_sizes["ns_cu"])
        sizings["cu"].Behavior = SizingBehavior.Hard
    else:
        context["cu_neg"].Material = "OFHC"
        sizings["optics"].Suppressed = False
        sizings["mirror"].Suppressed = False
        sizings["cu"].Suppressed = False
        sizings["optics"].Location = context["optics_face"]
        sizings["optics"].ElementSize = mesh_size_quantity(mesh_sizes["optics_face"])
        sizings["optics"].Behavior = SizingBehavior.Hard
        sizings["mirror"].Location = context["ns_mirror"]
        sizings["mirror"].ElementSize = mesh_size_quantity(mesh_sizes["ns_mirror"])
        sizings["mirror"].Behavior = SizingBehavior.Hard
        sizings["cu"].Location = context["ns_cu"]
        sizings["cu"].ElementSize = mesh_size_quantity(mesh_sizes["ns_cu"])
        sizings["cu"].Behavior = SizingBehavior.Hard


def clear_connection_groups():
    for connection in Model.Connections.Children:
        if connection.DataModelObjectCategory == DataModelObjectCategory.ConnectionGroup:
            connection.Delete()


def configure_contacts(runtime_model_type, context):
    clear_connection_groups()
    conn = Model.Connections

    def _contact(source, target):
        region = conn.AddContactRegion()
        region.SourceLocation = source
        region.TargetLocation = target
        region.ContactType = ContactType.NoSeparation
        region.ThermalConductanceValue = Quantity(150000, "W m^-1 m^-1 C^-1")
        region.AutomaticThermalConductance = False

    if runtime_model_type == "INGA 3":
        _contact(context["inga_conn_mirror"], context["mirror_conn_inga"])
        _contact(context["inga_conn_ofhcn"], context["ofhcn_conn_inga"])
        _contact(context["inga_conn_ofhcm"], context["ofhcm_conn_inga"])
        _contact(context["inga_conn_ofhcp"], context["ofhcp_conn_inga"])
    elif runtime_model_type == "INGA 1":
        _contact(context["inga_conn_mirror"], context["mirror_conn_inga"])
        _contact(context["inga_conn_ofhcm"], context["ofhcm_conn_inga"])
    else:
        _contact(context["cu_conn_mirror_neg"], context["mirror_conn_cu_neg"])
        _contact(context["cu_conn_mirror_mid"], context["mirror_conn_cu_mid"])


def apply_convection(runtime_model_type, context, conv_center, conv_side, temp_center, convections):
    conv1 = convections["conv1"]
    conv2 = convections["conv2"]
    conv3 = convections["conv3"]

    conv1.Location = context["sanre_mid"]
    conv1.FilmCoefficient.Output.SetDiscreteValue(0, Quantity(conv_center, "W m^-1 m^-1 C^-1"))
    conv1.AmbientTemperature.Output.SetDiscreteValue(0, Quantity(temp_center, "C"))

    if runtime_model_type == "INGA 3":
        conv2.Location = context["sanre_neg"]
        conv2.FilmCoefficient.Output.SetDiscreteValue(0, Quantity(conv_side, "W m^-1 m^-1 C^-1"))
        conv2.AmbientTemperature.Output.SetDiscreteValue(0, Quantity(temp_center, "C"))

        conv3.Location = context["sanre_pos"]
        conv3.FilmCoefficient.Output.SetDiscreteValue(0, Quantity(conv_side, "W m^-1 m^-1 C^-1"))
        conv3.AmbientTemperature.Output.SetDiscreteValue(0, Quantity(temp_center, "C"))


def delete_if_present(obj):
    if obj is None:
        return
    try:
        obj.Delete()
    except Exception:
        pass


def rebuild_mesh_controls(runtime_model_type):
    sizings = {
        "optics": MESH.AddSizing(),
        "mirror": MESH.AddSizing(),
        "cu": MESH.AddSizing(),
    }
    if runtime_model_type in {"INGA 1", "INGA 3"}:
        sizings["inga"] = MESH.AddSizing()
    else:
        sizings["inga"] = None
    return sizings


def rebuild_convections(runtime_model_type, analysis):
    convections = {
        "conv1": analysis.AddConvection(),
        "conv2": None,
        "conv3": None,
    }
    if runtime_model_type == "INGA 3":
        convections["conv2"] = analysis.AddConvection()
        convections["conv3"] = analysis.AddConvection()
    return convections


def export_temperature_result(result, analysis, txt_path):
    try:
        result.ExportToTextFile(txt_path)
    except Exception:
        pass

    if os.path.exists(txt_path):
        return True

    Tree.Activate(result)
    Graphics.Camera.SetFit()

    escaped_path = txt_path.replace("\\", "\\\\")
    jscript = f'DS.Script.doExportToTextFile("{escaped_path}");'
    try:
        ExtAPI.Application.ScriptByName("jscript").ExecuteCommand(jscript)
    except Exception:
        pass

    if os.path.exists(txt_path):
        return True

    working_dir_path = os.path.join(analysis.WorkingDir, os.path.basename(txt_path))
    try:
        result.ExportToTextFile(working_dir_path)
    except Exception:
        pass

    if os.path.exists(working_dir_path):
        try:
            os.replace(working_dir_path, txt_path)
        except Exception:
            pass

    for _ in range(20):
        if os.path.exists(txt_path):
            return True
        time.sleep(0.25)

    return os.path.exists(txt_path)


def append_temperature_export_record(output_dir, heat_number, rank, record):
    record_path = os.path.join(output_dir, f"temperature_exports_heat{heat_number:02d}_rank{rank}.jsonl")
    payload = dict(record)
    payload["timestamp"] = time.time()
    with open(record_path, "a", encoding="utf-8") as file:
        file.write(json.dumps(payload, ensure_ascii=False) + "\n")


current_file_dir = os.path.dirname(os.path.abspath(__file__))
if os.path.basename(current_file_dir) == "src":
    cwd = os.path.dirname(current_file_dir)
else:
    cwd = os.getcwd()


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

cwd_out = rw.out_path("Thermal", base_cwd=cwd)
geometry_path, heat_flux_path, material_path, thermal_script_path, geometry_script_path, stur_script_path = rw.get_all_path(cwd)
geometry_num = len(geometry_path)
task_geometry_order = load_task_geometry_order(geometry_path, cwd)
task_geometry_count = len(task_geometry_order)
task_geometry_index_map = {name: index for index, name in enumerate(task_geometry_order, start=1)}
selected_geometry_names = load_selected_geometry_names()
selected_case_keys = load_selected_case_keys()

heat_flux_paths = rw.read_ini_heat_flux_path()
heat_flux_index = int(sys.argv[1])
current_heat_flux_path = heat_flux_paths[heat_flux_index]
rank = int(sys.argv[2])
size = int(sys.argv[3])
temp_check = int(sys.argv[5]) if len(sys.argv) > 5 else 0

temp_vals, temp_pipe_vals, conv_center_vals, conv_side_vals = rw.read_temp_conv()
case_assignments = build_temperature_case_assignments(
    geometry_path,
    task_geometry_index_map,
    selected_geometry_names,
    selected_case_keys,
    temp_vals,
    temp_pipe_vals,
    conv_center_vals,
    conv_side_vals,
    size,
)
assigned_cases_by_geometry = {}
for case_info in case_assignments:
    if case_info["assigned_rank"] != rank:
        continue
    assigned_cases_by_geometry.setdefault(case_info["geometry_name"], []).append(case_info)

if rank == 0:
    print(
        f"Thermal heat {heat_flux_index + 1}: dispatching {len(case_assignments)} "
        f"geometry-case task(s) over {max(size, 1)} rank(s)."
    )

if not assigned_cases_by_geometry:
    print(f"Thermal heat {heat_flux_index + 1}: rank {rank}/{max(size, 1)} has no assigned cases.")
    sys.exit(0)

app = create_mechanical_app()

Model.Materials.Import(material_path)

geometry_import_group = Model.GeometryImportGroup
geometry_import = geometry_import_group.AddGeometryImport()
geometry_import_format = Ansys.Mechanical.DataModel.Enums.GeometryImportPreference.Format.Automatic
geometry_import_preferences = Ansys.ACT.Mechanical.Utilities.GeometryImportPreferences()
geometry_import_preferences.ProcessNamedSelections = True

MESH = Model.Mesh
analysis1 = Model.AddSteadyStateThermalAnalysis()
ExtAPI.Application.ActiveUnitSystem = MechanicalUnitSystem.StandardMKS

ST_STA = Model.Analyses[0]
STAT_THERM_SOLN = Model.Analyses[0].Solution
TEMP_Mirror = STAT_THERM_SOLN.AddTemperature()
sizings = {}
convections = {}

time.sleep(rank / 5 + 0.5)
imported_load = ST_STA.AddImportedLoadExternalData()
external_data_files = Ansys.Mechanical.ExternalData.ExternalDataFileCollection()
external_data_files.SaveFilesWithProject = False
external_data_file = Ansys.Mechanical.ExternalData.ExternalDataFile()
external_data_files.Add(external_data_file)
external_data_file.Identifier = "File1"
external_data_file.Description = ""
external_data_file.IsMainFile = True
external_data_file.FilePath = current_heat_flux_path
external_data_file.ImportSettings = Ansys.Mechanical.ExternalData.ImportSettingsFactory.GetSettingsForFormat(
    MechanicalEnums.ExternalData.ImportFormat.Delimited
)
import_settings = external_data_file.ImportSettings
import_settings.SkipRows = 0 if os.getenv("STUDIO_NUMERIC_FLUX") else 1
import_settings.SkipFooter = 0
import_settings.Delimiter = ","
import_settings.AverageCornerNodesToMidsideNodes = False
import_settings.UseColumn(0, MechanicalEnums.ExternalData.VariableType.XCoordinate, "mm", "X Coordinate@A")
import_settings.UseColumn(1, MechanicalEnums.ExternalData.VariableType.YCoordinate, "mm", "Y Coordinate@B")
import_settings.UseColumn(2, MechanicalEnums.ExternalData.VariableType.HeatFlux, "W mm^-2", "Heat Flux@C")
imported_heatflux = imported_load.AddImportedHeatFlux()

Graphics.Camera.SetSpecificViewOrientation(ViewOrientationType.Iso)
image_export_format = GraphicsImageExportFormat.PNG
settings_720p = Ansys.Mechanical.Graphics.GraphicsImageExportSettings()
settings_720p.Resolution = GraphicsResolutionType.EnhancedResolution
settings_720p.Background = GraphicsBackgroundType.White
settings_720p.Width = 1920
settings_720p.Height = 1080
settings_720p.CurrentGraphicsDisplay = False

mesh_sizes = {}
mesh_sizes["optics_face"], mesh_sizes["ns_inga"], mesh_sizes["ns_mirror"], mesh_sizes["ns_cu"] = rw.read_mesh_size()
geom_digit = len(str(max(task_geometry_count, 1)))
task_digit = len(str(max(len(case_assignments), 1)))
heat_number = heat_flux_index + 1

if temp_check != 0 and rank == 0:
    print(f"【热分析补跑模式】热载荷 {heat_number} 进入补跑流程。")

for num1, model_path in enumerate(geometry_path, start=1):
    geometry_name = os.path.basename(model_path)
    geometry_cases = assigned_cases_by_geometry.get(geometry_name, [])
    if not geometry_cases:
        continue

    for sizing in sizings.values():
        delete_if_present(sizing)
    for convection in convections.values():
        delete_if_present(convection)

    geometry_import.Import(model_path, geometry_import_format, geometry_import_preferences)
    runtime_model_type = detect_runtime_model_type(model_path)
    sizings = rebuild_mesh_controls(runtime_model_type)
    convections = rebuild_convections(runtime_model_type, analysis1)
    context = build_runtime_context(runtime_model_type, model_path)

    configure_materials_and_mesh(runtime_model_type, context, mesh_sizes, sizings)
    if not os.getenv("STUDIO_SINGLE_MESH"):
        MESH.GenerateMesh()
    configure_contacts(runtime_model_type, context)
    MESH.GenerateMesh()

    Tree.Activate(MESH)
    Graphics.Camera.SetFit()
    if not os.getenv("STUDIO_HEADLESS"):
        Graphics.ExportImage("mesh.png", image_export_format, settings_720p)

    TEMP_Mirror.Location = context["ns_mirror"]
    TEMP_Mirror.ScopingMethod = GeometryDefineByType.Component
    imported_heatflux.Location = context["optics_face"]
    # An accelerated group shares geometry, contact definitions and mesh.
    indices = range(len(heat_flux_paths)) if os.getenv("STUDIO_GROUP") else [heat_flux_index]
    for heat_flux_index in indices:
        heat_number = heat_flux_index + 1
        current_heat_flux_path = heat_flux_paths[heat_flux_index]
        external_data_file.FilePath = current_heat_flux_path
        import_external_data_with_retry(imported_load, external_data_files)
        imported_heatflux.ImportLoad()

        for case_info in geometry_cases:
            stable_geom_index = case_info["stable_geom_index"]
            task_index = case_info["global_task_index"]
            conv_center = case_info["conv_center"]
            conv_side = case_info["conv_side"]
            temp_center = case_info["temp_center"]
            temp_pipe = case_info["temp_pipe"]
            conv_center = int(conv_center)
            conv_side = int(conv_side)
            temp_center = float(f"{float(temp_center):.1f}")
            temp_pipe = float(f"{float(temp_pipe):.1f}")
            apply_convection(runtime_model_type, context, conv_center, conv_side, temp_center, convections)

            current_status = {
                "heat_number": heat_number,
                "heat_total": len(heat_flux_paths),
                "heat_file": os.path.basename(current_heat_flux_path),
                "geometry_index": stable_geom_index,
                "geometry_total": task_geometry_count,
                "geometry_name": geometry_name,
                "task_index": task_index,
                "worker_count": max(size, 1),
                "model_type": runtime_model_type,
                "conv_center": conv_center,
                "conv_side": conv_side,
                "temperature": temp_center,
                "pipe_temperature": temp_pipe,
            }
            write_current_case_status("thermal", rank, current_status)
            print(
                f"【当前工况】阶段=热分析 rank={rank}/{max(size, 1)}；"
                f"热载荷 {heat_number}/{len(heat_flux_paths)} {os.path.basename(current_heat_flux_path)}；"
                f"几何 {stable_geom_index}/{task_geometry_count} {geometry_name}；"
                f"conv_center={conv_center}, conv_side={conv_side}, temp={temp_center}, pipe={temp_pipe}。"
            )
            print(
                f"【热几何开始】热载荷 {heat_number}/{len(heat_flux_paths)}，"
                f"几何 {stable_geom_index}/{task_geometry_count}，类型 {runtime_model_type}。"
            )
            STAT_THERM_SOLN.Solve()
            check_solution(STAT_THERM_SOLN)
            try:
                STAT_THERM_SOLN.EvaluateAllResults()
            except Exception as exc:
                raise RuntimeError("Thermal evaluation failed") from exc
            results = STAT_THERM_SOLN.GetChildren(Ansys.Mechanical.DataModel.Enums.DataModelObjectCategory.Result, True)
            result = results[0]

            result_name = "Temperature"
            file_stem = (
                f"{result_name}_Geom{stable_geom_index:0{geom_digit}d}_Heat{heat_number}_ConvCenter{conv_center}"
                f"_ConvSide{conv_side}_temp{temp_center:.1f}_pipe{temp_pipe:.1f}_{task_index:0{task_digit}d}"
            )
            Tree.Activate(result)
            Graphics.Camera.SetFit()
            txt_path = os.path.join(cwd_out, file_stem + ".txt")
            export_ok = export_temperature_result(result, ST_STA, txt_path)
            if not export_ok:
                if os.getenv("STUDIO_GROUP"):
                    raise RuntimeError("Temperature export failed")
                print(f"【热几何异常】热载荷 {heat_number}，几何 {stable_geom_index}/{task_geometry_count}，温度结果导出失败。")
            Tree.Activate(TEMP_Mirror)
            Graphics.Camera.SetFit()
            png_path = os.path.join(cwd_out, file_stem + ".png")
            if not os.getenv("STUDIO_HEADLESS"):
                Graphics.ExportImage(png_path, image_export_format, settings_720p)
            append_temperature_export_record(
                cwd_out,
                heat_number,
                rank,
                {
                    "heat_number": heat_number,
                    "heat_file": os.path.basename(current_heat_flux_path),
                    "geometry_name": geometry_name,
                    "geometry_path": model_path,
                    "stable_geom_index": stable_geom_index,
                    "runtime_model_type": runtime_model_type,
                    "conv_center": conv_center,
                    "conv_side": conv_side,
                    "temp_center": temp_center,
                    "temp_pipe": temp_pipe,
                    "task_index": task_index,
                    "txt_path": txt_path,
                    "png_path": png_path,
                    "export_ok": bool(export_ok),
                },
            )

            messages = ExtAPI.Application.Messages
            if messages:
                for message in messages:
                    print(f"[{message.Severity}] {message.DisplayString}")
            if export_ok:
                print(f"【热几何完成】热载荷 {heat_number}/{len(heat_flux_paths)}，几何 {stable_geom_index}/{task_geometry_count} 已导出温度结果。")

            STAT_THERM_SOLN.ClearGeneratedData()

        imported_load.ClearGeneratedData()

app.close()
