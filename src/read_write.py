import os
import numpy as np
import re
from geometry import GeometryParameters
import glob

import os
import itertools
import shutil
import json
from parameter_store import MERGED_PARAMETER_FILE, sync_parameter_files
from simple_framework.model_defs import MODEL_DEFINITIONS

# Fix cwd resolution: find the project root dynamically or relative to this file
# Assumes this file is in src/ and project root is parent of src/
current_file_dir = os.path.dirname(os.path.abspath(__file__))
if os.path.basename(current_file_dir) == "src":
    cwd = os.path.dirname(current_file_dir)
else:
    # Fallback or if running from root directly
    cwd = os.getcwd()


def get_output_root(base_cwd=None):
    root_cwd = base_cwd or cwd
    return os.environ.get("FEA_OUTPUT_ROOT") or os.path.join(root_cwd, "out")


def out_path(*parts, base_cwd=None):
    return os.path.join(get_output_root(base_cwd=base_cwd), *parts)


def load_run_config(base_cwd=None):
    root_cwd = base_cwd or cwd
    run_config_path = os.environ.get("FEA_RUN_CONFIG_PATH") or os.path.join(root_cwd, "run_config.json")
    if not os.path.exists(run_config_path):
        return {}
    try:
        with open(run_config_path, "r", encoding="utf-8") as file:
            return json.load(file)
    except Exception:
        return {}


def get_task_prefix_and_overrides(base_cwd=None):
    config_data = load_run_config(base_cwd=base_cwd)
    prefix = config_data.get("prefix", "")
    overrides = config_data.get("simulation_overrides", {})
    if prefix and isinstance(overrides, dict):
        prefix_override = overrides.get(prefix, {})
        if isinstance(prefix_override, dict):
            return prefix, prefix_override
    return prefix, {}


def get_task_simulation_parameters(base_cwd=None):
    config_data = load_run_config(base_cwd=base_cwd)
    params = config_data.get("simulation_parameters", {})
    if isinstance(params, dict):
        return params
    return {}


def normalize_model_type_value(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (list, tuple)):
        for item in value:
            normalized = normalize_model_type_value(item)
            if normalized:
                return normalized
        return ""
    return str(value).strip()


def infer_model_type_from_file_names(file_names):
    names = list(file_names or [])
    if not names:
        return ""

    file_name = os.path.basename(str(names[0]))
    tokens = os.path.splitext(file_name)[0].split("_")[1:]
    token_count = len(tokens)
    has_switch = any(str(token).lower() in {"yes", "no"} for token in tokens)

    if has_switch and token_count >= 17:
        return "INGA 1"
    if token_count >= 17:
        return "INGA 3"
    if has_switch:
        return "IN 1"
    return "INGA 1"


def get_task_colling_type(base_cwd=None):
    config_data = load_run_config(base_cwd=base_cwd)
    config_value = normalize_model_type_value(
        config_data.get("colling_type") or config_data.get("model_type")
    )
    if config_value:
        return config_value
    task_geometries = config_data.get("task_geometries") or config_data.get("geometries") or []
    inferred_value = infer_model_type_from_file_names(task_geometries)
    if inferred_value:
        return inferred_value
    return normalize_model_type_value(read_ini_geom()[0])


def normalize_snapshot_range_value(value, fallback):
    if value in (None, ""):
        return tuple(fallback)
    if isinstance(value, (list, tuple)):
        if len(value) >= 3:
            return tuple(float(item) for item in value[:3])
        if len(value) == 1:
            scalar = float(value[0])
            return (scalar, scalar, 0.0)
    scalar = float(value)
    return (scalar, scalar, 0.0)


def normalize_snapshot_scalar_value(value, fallback):
    if value in (None, ""):
        return fallback
    if isinstance(value, (list, tuple)):
        if not value:
            return fallback
        value = value[0]
    return value

PARAM_FILE = MERGED_PARAMETER_FILE


def ensure_parameter_file():
    sync_parameter_files()
    return PARAM_FILE

def clean_key(k):
    if "->" in k:
        k = k.split("->", 1)[1]
    return k.strip(':')

#######zhou duqu txt############
def read_ini_temp():
    file_path = ensure_parameter_file()
    a = [0,0,0]
    with open(file_path, 'r', encoding='utf-8') as file:
        for line in file:
            values = [v for v in line.strip().split(' ') if v]
            if len(values) == 0: continue
            key = clean_key(values[0])
            if key == 'temperature':
                a[0] = float(values[1])
                a[1] = float(values[2])
                a[2] = float(values[3])
    return a[0], a[1], a[2]

def read_ini_temp_pipe():
    file_path = ensure_parameter_file()
    a = [0,0,0]
    with open(file_path, 'r', encoding='utf-8') as file:
        for line in file:
            values = [v for v in line.strip().split(' ') if v]
            if len(values) == 0: continue
            key = clean_key(values[0])
            if key == 'temp_pipe':
                a[0] = float(values[1])
                a[1] = float(values[2])
                a[2] = float(values[3])
    return a[0], a[1], a[2]

def read_geometry():
    file_path = ensure_parameter_file()
    a = 'none'
    with open(file_path, 'r', encoding='utf-8') as file:
        for line in file:
            values = [v for v in line.strip().split(' ') if v]
            if len(values) == 0: continue
            key = clean_key(values[0])
            if key == 'geometry' or key == 'geometry1':
                a = values[1]
    return a

def read_Temp(gp, h, conv):
    file_path = out_path("Ansys_out", "Thermal", "Temperature_Geom" + str(gp) + "_Heat" + str(h) + "_Conv" + str(conv) + ".txt")
    data = []

    with open(file_path, 'r') as file:
        for line in file:
            if line[0] == 'N': continue
            values = [v for v in line.strip().split('\t') if v]
            data.append([float(value) for value in values])
    return data

def temp_to_dat(filename, data):
    with open(filename, 'w') as file:
        for value in data:
            file.write(f"{value} \n")

def read_ini_geom_value(gp, value):
    gp[0] = float(value[1])
    gp[1] = float(value[2])
    gp[2] = float(value[3])
    if value[1] == 'y':
       gp[2] = gp[1]
    #print(gp)


def read_ini_geom():
    file_path = ensure_parameter_file()
    geometry = []
    colling_type = []
    heat = []
    frequency = []
    l3 = [0,0,0]
    b3 = [0,0,0]
    t3 = [0,0,0]
    OFHC_L_mid3 = [0,0,0]
    OFHC_L_side3 = [0,0,0]
    GAP_CU3 = [0,0,0]
    dw_length3 = [0,0,0]
    kong_height3 = [0,0,0]
    kong_length3 = [0,0,0]
    notch_depth3 = [0,0,0]
    cu_pipe_length3 = [0,0,0]
    with open(file_path, 'r', encoding='utf-8') as file:
        for line in file:
            values = [v for v in line.strip().split(' ') if v]
            if len(values) == 0: continue
            key = clean_key(values[0])

            if key == 'geometry1' or key == 'geometry':
                geometry = " ".join(values[1:])
            if key == 'colling_type1' or key == 'colling_type':
                colling_type = " ".join(values[1:])
            if key == 'heat_flux':
                heat = geometry + " " + " ".join(values[1:])
            if key == 'frequency':
                frequency = [values[1]]
            if key == 'l':
                read_ini_geom_value(l3, values)
            if key == 'b':
                read_ini_geom_value(b3, values)
            if key == 't':
                read_ini_geom_value(t3, values)
            if key == 'OFHC_L_mid':
                read_ini_geom_value(OFHC_L_mid3, values)
            if key == 'OFHC_L_side':
                read_ini_geom_value(OFHC_L_side3, values)
            if key == 'GAP_CU':
                read_ini_geom_value(GAP_CU3, values)
            if key == 'dw_length':
                read_ini_geom_value(dw_length3, values)
            if key == 'kong_height':
                read_ini_geom_value(kong_height3, values)
            if key == 'kong_length':
                read_ini_geom_value(kong_length3, values)
            if key == 'notch_depth':
                read_ini_geom_value(notch_depth3, values)
            if key == 'cu_pipe_length':
                read_ini_geom_value(cu_pipe_length3, values)
    return colling_type, heat, frequency, l3, b3, t3, OFHC_L_mid3, OFHC_L_side3, GAP_CU3, dw_length3, kong_height3, kong_length3, notch_depth3, cu_pipe_length3

def uses_side_convection(colling_type):
    return colling_type == "INGA 3"

def read_ini_conv():
    file_path = ensure_parameter_file()
    conv_center3 = [0,0,0]
    conv_side3 = [0,0,0]
    with open(file_path, 'r', encoding='utf-8') as file:
        for line in file:
            values = [v for v in line.strip().split(' ') if v]
            if len(values) == 0: continue
            key = clean_key(values[0])
            if key == 'conv_center':
                read_ini_geom_value(conv_center3, values)
            if key == 'conv_side':
                read_ini_geom_value(conv_side3, values)
    return conv_center3, conv_side3

def read_flux():
    file_path = ensure_parameter_file()
    flux = []
    with open(file_path, 'r', encoding='utf-8') as file:
        for line in file:
            values = [v for v in line.strip().split(' ') if v]
            if len(values) == 0: continue
            key = clean_key(values[0])
            if key == 'heat_flux':
                # read_ini_geom_value(conv_center3, values) # Error in original
                pass
            if key == 'conv_side':
                # read_ini_geom_value(conv_side3, values) # Error in original
                pass
    return [], [] # Placeholder

def read_mesh_size():
    task_params = get_task_simulation_parameters()
    file_path = ensure_parameter_file()
    ElementSize_optics_face = 1.0
    ElementSize_ns_inga = 1.0
    ElementSize_ns_mirror = 1.0
    ElementSize_ns_cu = 1.0
    with open(file_path, 'r', encoding='utf-8') as file:
        for line in file:
            values = [v for v in line.strip().split(' ') if v]
            if len(values) == 0: continue
            key = clean_key(values[0])
            if key == 'optics_face(mm)':
                ElementSize_optics_face = values[1] + " [mm]"
            if key == 'ns_inga(mm)':
                ElementSize_ns_inga = values[1] + " [mm]"
            if key == 'ns_mirror(mm)':
                ElementSize_ns_mirror = values[1] + " [mm]"
            if key == 'ns_cu(mm)':
                ElementSize_ns_cu = values[1] + " [mm]"
    ElementSize_optics_face = normalize_snapshot_scalar_value(task_params.get("optics_face(mm)"), ElementSize_optics_face)
    ElementSize_ns_inga = normalize_snapshot_scalar_value(task_params.get("ns_inga(mm)"), ElementSize_ns_inga)
    ElementSize_ns_mirror = normalize_snapshot_scalar_value(task_params.get("ns_mirror(mm)"), ElementSize_ns_mirror)
    ElementSize_ns_cu = normalize_snapshot_scalar_value(task_params.get("ns_cu(mm)"), ElementSize_ns_cu)
    if isinstance(ElementSize_optics_face, (int, float)):
        ElementSize_optics_face = str(ElementSize_optics_face) + " [mm]"
    if isinstance(ElementSize_ns_inga, (int, float)):
        ElementSize_ns_inga = str(ElementSize_ns_inga) + " [mm]"
    if isinstance(ElementSize_ns_mirror, (int, float)):
        ElementSize_ns_mirror = str(ElementSize_ns_mirror) + " [mm]"
    if isinstance(ElementSize_ns_cu, (int, float)):
        ElementSize_ns_cu = str(ElementSize_ns_cu) + " [mm]"
    return ElementSize_optics_face, ElementSize_ns_inga, ElementSize_ns_mirror, ElementSize_ns_cu

def cal_geometry(): #鍒ゆ柇鏄惁鍒涘缓妯″瀷
    check = [0, 0]
    file_path = ensure_parameter_file()
    with open(file_path, 'r', encoding='utf-8') as file:
        for line in file:
            values = [v for v in line.strip().split(' ') if v]
            if len(values) == 0: continue
            key = clean_key(values[0])
            if key == 'cal_geometry':
                if values[1] == 'yes' : check[0] = 1
            if key == 'cal_thermal':
                if values[1] == 'yes' : check[1] = 1
    return check[0], check[1]


def get_ini_index():
    file_path = out_path("index.txt")
    index = 0
    with open(file_path, 'r', encoding='utf-8') as file:
        for line in file:
            values = [v for v in line.strip().split('\t') if v]
            index = int(values[0])
    return index

def update_index(index):
    file_path = out_path("index.txt")
    with open(file_path, 'w') as file:
        file.write(str(index))

def GeometryParameters_index(index, gp, temp_para, rank):
    file_path = out_path("GeometryParameters_" + str(rank) + ".txt")
    gp_data = GeometryParameters()
    variables = vars(gp_data)
    current_model = get_task_colling_type()
    model_def = MODEL_DEFINITIONS.get(current_model)

    if model_def and len(gp) == len(model_def["args"]) + 1:
        arg_keys = model_def["args"]
    else:
        arg_keys = next(
            (definition["args"] for definition in MODEL_DEFINITIONS.values() if len(gp) == len(definition["args"]) + 1),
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

def get_files_from_folder(folder_path, file_extension):
    """ 鑾峰彇鎸囧畾鏂囦欢澶逛腑鐨勬寚瀹氭墿灞曞悕鐨勬枃浠?"""
    files = glob.glob(os.path.join(folder_path, f"*.{file_extension}"))
    return sorted(files, key=natural_sort_key)

def natural_sort_key(value):
    parts = re.split(r"(\d+(?:\.\d+)?)", os.path.basename(str(value)))
    key = []
    for part in parts:
        if not part:
            continue
        try:
            key.append((0, float(part)))
        except ValueError:
            key.append((1, part.lower()))
    return key

def get_all_path(cwd):
    geometry_folder = os.path.join(cwd, "Files", "Model")  # 瀛樻斁 .agdb 鏂囦欢
    heat_flux_folder = os.path.join(cwd, "Files", "Heatload")  # 瀛樻斁 .txt 鏂囦欢
    geometry_path = get_files_from_folder(geometry_folder, 'pmdb')
    heat_flux_path = get_files_from_folder(heat_flux_folder, 'txt')

    # Check run_config.json for filtering
    run_config_path = os.environ.get("FEA_RUN_CONFIG_PATH") or os.path.join(cwd, "run_config.json")
    if os.path.exists(run_config_path):
        try:
            with open(run_config_path, "r") as f:
                config_data = json.load(f)
                selected_geoms = config_data.get("geometries")
                selected_heats = config_data.get("heat_loads")

                if selected_geoms:
                     geometry_by_name = {os.path.basename(p): p for p in geometry_path}
                     geometry_path = [geometry_by_name[name] for name in selected_geoms if name in geometry_by_name]
                if selected_heats:
                     heat_by_name = {os.path.basename(p): p for p in heat_flux_path}
                     heat_flux_path = [heat_by_name[name] for name in selected_heats if name in heat_by_name]
        except Exception:
            pass

    material_path= os.path.join(cwd, "Files", "Material", "SYS.engd")
    thermal_script_path = os.path.join(cwd, "src",  "FEA_Thermal.py")
    geometry_script_path = os.path.join(cwd, "src",  "FEA_Geom.py")
    stur_script_path = os.path.join(cwd, "src",  "FEA_Stur.py")
    return geometry_path, heat_flux_path, material_path, thermal_script_path, geometry_script_path, stur_script_path

def creat_heatload_file(cwd, mirror_name, frequency):
    source_folder = os.path.join(cwd,"Files", "HeatFlux collect", mirror_name, frequency)
    destination_folder = os.path.join(cwd,"Files", "Heatload")
    # 閬嶅巻婧愭枃浠跺す涓殑鎵€鏈夋枃浠?
    for file_name in os.listdir(source_folder):
        if file_name[-4:] == ".txt":
            # 鎷兼帴鏂囦欢鐨勫畬鏁磋矾寰?
            source_file = os.path.join(source_folder, file_name)
            destination_file = os.path.join(destination_folder, file_name)

            # 濡傛灉鏄枃浠讹紝鎵ц澶嶅埗鎿嶄綔
            if os.path.isfile(source_file):
                shutil.copy(source_file, destination_file)  # 浣跨敤 shutil.copy2() 涔熷彲浠ヤ繚鐣欐枃浠跺厓鏁版嵁

#鍒ゆ柇鏄惁閲嶅璁＄畻鍑犱綍缁撴瀯
def Split_geometry(file_name): #鎷嗗垎鍑犱綍缁撴瀯鍛藉悕
    # Use basename to avoid path separator issues
    base = os.path.basename(file_name)
    values = base.split(".pmdb")[0]
    values = [part for part in values.split('_') if part]
    return values
def get_geomtry_values(geometry_path):
    gp_values = []
    for filename in geometry_path:
        gp_value = Split_geometry(filename)
        gp_values.append(gp_value)
    return gp_values

def frange(start, stop, step):
    while start <=stop:
        yield round(start, 2)  # 淇濊瘉杈撳嚭鐨勫皬鏁板彧鏈変袱浣?
        start += step

def expand_parameter_range(range_values):
    start, end, step = [float(value) for value in range_values]
    if step == 0 or start == end:
        return np.array([start])
    if step < 0:
        raise ValueError(f"Invalid negative step: {step}")
    # Closed interval: include the end point when it lands on the step grid.
    return np.arange(start, end + step / 1000.0, step)

def get_temp_num():
    return len(expand_parameter_range(read_ini_temp()))


def combined_GeometryParameters(size):
    print("所有进程计算完成")
    data = []
    data_num = []
    for r in range(size):
        file_path = out_path(f"GeometryParameters_{r}.txt")
        with open(file_path, 'r', encoding='utf-8') as file:
            for line in file:
                data.append(line)
                values = [v for v in line.strip().split(' ') if v]
                data_num.append(int(values[0]))
    data_cache = data.copy()
    data = [data_cache[i] for i in np.argsort(data_num)]
    if len(data) > 0:
        file_path = out_path("GeometryParameters.txt")
        with open(file_path, 'w') as file:
            for value in data:
                file.write(value)
    else:
        print("No valid data available for merge.")


def display_image(image_name):
    import matplotlib.image as mpimg
    from matplotlib import pyplot as plt
    cwd_out = get_output_root()
    plt.figure(figsize=(16, 9))
    plt.imshow(mpimg.imread(os.path.join(cwd_out, image_name)))
    plt.xticks([])
    plt.yticks([])
    plt.axis("off")
    plt.show()

def get_digit_count(number):
    if number > 0:
        return len(str(number))
    else:
        raise ValueError("Input must be a positive integer")
def delete_gp_txt(folder_path):
    files_to_delete = glob.glob(os.path.join(folder_path, 'GeometryParameters*.txt'))
    for file_path in files_to_delete: os.remove(file_path)
    files_to_delete = glob.glob(os.path.join(folder_path, "Ansys_out", "Deformation", "*"))
    for file_path in files_to_delete: os.remove(file_path)
    files_to_delete = glob.glob(os.path.join(folder_path, "Ansys_out", "Thermal", "*"))
    for file_path in files_to_delete: os.remove(file_path)
    files_to_delete = glob.glob(os.path.join(folder_path, "Deformation", "*"))
    for file_path in files_to_delete: os.remove(file_path)
    files_to_delete = glob.glob(os.path.join(folder_path, "Deformation_all", "*"))
    for file_path in files_to_delete: os.remove(file_path)

def def_to_csv():
    import pandas as pd
    folder_path = out_path("Deformation")
    file_list = [f for f in os.listdir(folder_path) if f.endswith('_zw.txt')]

    matrix_list = []
    for file in file_list:
        file_path = os.path.join(folder_path, file)
        data = np.loadtxt(file_path)
        matrix_list.append(data)
    result_matrix = np.hstack(matrix_list).T
    save_path = out_path("deformation_trans.csv")
    np.savetxt(save_path, result_matrix, delimiter=',')
    print(result_matrix.shape)
    print(f"Saved file to: {save_path}")

    file_list = [f for f in os.listdir(folder_path) if f.endswith('_hs.txt')]
    matrix_list = []
    for file in file_list:
            file_path = os.path.join(folder_path, file)
            data = np.loadtxt(file_path)
            matrix_list.append(data)

    result_matrix = np.hstack(matrix_list).T
    print(result_matrix.shape)
    save_path = out_path("deformation_trans_Y.csv")
    np.savetxt(save_path, result_matrix, delimiter=',')
    print(f"Saved file to: {save_path}")

def cheak_thermal_result():
    geometry_folder = os.path.join(cwd, "Files", "Model")  # 瀛樻斁 .agdb 鏂囦欢
    geometry_path = get_files_from_folder(geometry_folder, 'pmdb')
    temp_vals, _temp_pipe_vals, conv_center_vals, conv_side_vals = read_temp_conv()
    temp_num = (len(geometry_path)) * len(temp_vals) * len(conv_center_vals) * len(conv_side_vals)

    full_temp = set(range(1, temp_num+1))
    output_dir = out_path("Ansys_out", "Thermal")
    temperature_path_all = get_files_from_folder(output_dir, "png")
    # Filter for Temperature files only
    temperature_path = [p for p in temperature_path_all if "Temperature_" in os.path.basename(p)]
    temperature_name = [os.path.basename(path) for path in temperature_path]
    temp_number = []
    for i in temperature_name:
        temp_number.append(int(re.search(r'(\d+).png',i).group(1)))
    temp_number = set(temp_number)
    cal_num = list(full_temp - temp_number)
    if len(cal_num) > 0: check = 1
    else: check = 0

    return check

def read_temp_conv():
    colling_type = get_task_colling_type()
    task_params = get_task_simulation_parameters()
    _prefix, overrides = get_task_prefix_and_overrides()

    temp_center3 = normalize_snapshot_range_value(
        overrides.get("temperature", task_params.get("temperature")),
        read_ini_temp(),
    )
    temp_vals = expand_parameter_range(temp_center3)
    temp_pipe_vals = np.array([0.0])
    conv_center3, conv_side3 = read_ini_conv()
    conv_center3 = normalize_snapshot_range_value(
        overrides.get("conv_center", task_params.get("conv_center")),
        conv_center3,
    )
    conv_side3 = normalize_snapshot_range_value(
        overrides.get("conv_side", task_params.get("conv_side")),
        conv_side3,
    )
    conv_center_vals = expand_parameter_range(conv_center3)
    conv_side_vals = expand_parameter_range(conv_side3) if uses_side_convection(colling_type) else np.array([0.0])
    return temp_vals, temp_pipe_vals, conv_center_vals, conv_side_vals

def check_temp_cal(cwd, temp_num, geometry_path, heat_flux_path, conv_center_vals, conv_side_vals, temp_vals, temp_pipe_vals):
    full_temp = set(range(1, temp_num+1))
    output_dir = out_path("Ansys_out", "Thermal")
    temperature_path_all = get_files_from_folder(output_dir, "txt")
    # Filter for Temperature files only
    temperature_path = [p for p in temperature_path_all if "Temperature_" in os.path.basename(p)]
    temperature_name = [os.path.basename(path) for path in temperature_path]
    temp_number = []
    for i in temperature_name:
        temp_number.append(int(re.search(r'(\d+).txt',i).group(1)))
    temp_number = set(temp_number)
    cal_num = list(full_temp - temp_number)

    count = 1
    para_list = []
    for num1, g in enumerate(geometry_path, start=1):  # num1 瀵瑰簲 geometry_path 涓殑鏂囦欢
        for conv_center, conv_side, temp_center, temp_pipe in itertools.product(conv_center_vals, conv_side_vals, temp_vals, temp_pipe_vals):
            if count in cal_num:
                para_list.append([num1, g, heat_flux_path, conv_center, conv_side, temp_center, temp_pipe, count])
            count += 1
    return para_list

def check_def_cal(cwd, temp_num, geometry_path, temperature_path_reshape):
    full_def = set(range(1, temp_num+1))
    output_dir = out_path("Deformation_all", base_cwd=cwd)
    def_path= get_files_from_folder(output_dir, "txt")
    def_name = [os.path.basename(path) for path in def_path]
    def_number = []
    for i in def_name:
        if i[-5]== 'h':
            def_number.append(int(re.search(r'(\d+)_',i).group(1)))
    def_number = set(def_number)
    cal_num = list(full_def - def_number)

    count = 1
    para_list = []
    for num1, g in enumerate(geometry_path, start=1):  # num1 瀵瑰簲 geometry_path 涓殑鏂囦欢
        for num2, temp_path in enumerate(temperature_path_reshape[num1-1], start=1):
            if count in cal_num:
                para_list.append([num1, g, num2, temp_path, count])
            count += 1
    return para_list

def creat_temp_file(temp_name, cwd, rank):
    filename = out_path("Ansys_out", "Deformation", str(rank)+".txt", base_cwd=cwd)
    shutil.copy(temp_name, filename)
    return filename

def copy_result_to_target(mirror_name, frequency, flux):
    # 鎸囧畾璺緞
    folder_path = out_path("def_cache", mirror_name, frequency, flux)
    if not os.path.exists(folder_path):
        os.makedirs(folder_path)
        print(f"Created folder: {folder_path}")

    # 鑾峰彇 Deformation_all 鏂囦欢澶逛腑鐨勬墍鏈夋枃浠?
    source_deformation_all = out_path("Deformation_all")

    # 閬嶅巻 Deformation_all 鏂囦欢澶逛腑鐨勬瘡涓枃浠讹紝骞跺鍒跺埌鐩爣璺緞
    for item in os.listdir(source_deformation_all):
        source_file = os.path.join(source_deformation_all, item)
        if os.path.isfile(source_file):  # 纭繚鏄枃浠惰€屼笉鏄洰褰?
            shutil.copy(source_file, os.path.join(folder_path, item))  # 澶嶅埗鍒扮洰鏍囨枃浠跺す

    # shutil.copytree(os.path.join(cwd, "out", "Ansys_out"), os.path.join(folder_path, os.path.basename('out/Ansys_out')), dirs_exist_ok=True)
    # shutil.copytree(os.path.join(cwd, "out", "Deformation"), os.path.join(folder_path, os.path.basename('out/Deformation')), dirs_exist_ok=True)
    shutil.copytree(out_path("Deformation_all"), os.path.join(folder_path), dirs_exist_ok=True)
    # shutil.copy(os.path.join(cwd, "out", "deformation_trans.csv"), os.path.join(folder_path, os.path.basename('out/deformation_trans.csv')))
    # shutil.copy(os.path.join(cwd, "out", "deformation_trans_Y.csv"), os.path.join(folder_path, os.path.basename('out/deformation_trans_Y.csv')))
    shutil.copy(out_path("GeometryParameters.txt"), os.path.join(folder_path, os.path.basename('GeometryParameters.txt')))

def init_out_files():
    # Initialize the isolated output workspace for the current run/task.
    os.makedirs(get_output_root(), exist_ok=True)
    folder_path = out_path("Thermal")
    if os.path.exists(folder_path):
        shutil.rmtree(folder_path, ignore_errors=True)
    os.makedirs(folder_path)

    folder_path = out_path("Deformation")
    if os.path.exists(folder_path):
        shutil.rmtree(folder_path, ignore_errors=True)
    os.makedirs(folder_path)

    folder_path = out_path("Deformation_all")
    if os.path.exists(folder_path):
        shutil.rmtree(folder_path, ignore_errors=True)
    os.makedirs(folder_path)



def delete_files_in_folder(folder_path):
    """ 鍒犻櫎鏂囦欢澶逛腑鐨勬墍鏈夋枃浠讹紝浣嗕笉鍒犻櫎瀛愭枃浠跺す """
    # 閬嶅巻鏂囦欢澶逛腑鐨勬墍鏈夋枃浠?
    for file_name in os.listdir(folder_path):
        file_path = os.path.join(folder_path, file_name)

        # 濡傛灉鏄枃浠讹紝鍒犻櫎瀹?
        if os.path.isfile(file_path):
            os.remove(file_path)

def save_heat_flux_path(heat_flux_path):
    filename = out_path("Init HeatFlux List.txt")
    os.makedirs(os.path.dirname(filename), exist_ok=True)
    with open(filename, 'w') as file:
        for flux in heat_flux_path:
            file.write(flux.strip() + "\n")

def read_ini_heat_flux_path():
    heat_flux_path = []
    filename  = out_path("Init HeatFlux List.txt")
    with open(filename, 'r') as file:
        for line in file:
            line = line.strip()
            if line:
                heat_flux_path.append(line)
    return heat_flux_path
