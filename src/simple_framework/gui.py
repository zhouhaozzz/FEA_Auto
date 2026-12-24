import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import tempfile
import traceback
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from tkinter import filedialog, messagebox, scrolledtext, ttk

import pandas as pd

current_dir = os.path.dirname(os.path.abspath(__file__))
project_src = os.path.dirname(current_dir)
if project_src not in sys.path:
    sys.path.append(project_src)
if current_dir not in sys.path:
    sys.path.append(current_dir)

from geometry import GeometryParameters
from parameter_store import MODELING_PARAMETER_KEYS, SIMULATION_PARAMETER_KEYS
from postprocess import bundle_postprocess_artifacts, run_postprocess_pipeline
from simple_framework.config import Config
from simple_framework.model_defs import MODEL_DEFINITIONS
from simple_framework.runner import FEARunner

SIMULATION_RANGE_PARAMS = ["temperature", "conv_center", "conv_side"]
SIMULATION_SINGLE_PARAMS = ["optics_face(mm)", "ns_inga(mm)", "ns_mirror(mm)", "ns_cu(mm)"]
MIRROR_OVERRIDE_PARAMS = ["temperature", "conv_center", "conv_side"]
RESULT_FILE_RE = re.compile(r"^(?P<index>\d+)_.*_(?P<kind>path|face)\.txt$", re.IGNORECASE)
ANSYS_CRASH_EXIT_CODE = 86
DEFAULT_SIMULATION_AUTO_RESTARTS = 1
DEFAULT_SIMULATION_CRASH_AUTO_RESTARTS = 3
DEFAULT_SIMULATION_CRASH_RESTART_DELAY_SECONDS = 5

MODEL_PARAM_GROUPS = [
    ("mirror", "反射镜参数", ["l", "b", "t"]),
    ("copper", "铜管参数", ["OFHC_L_mid", "OFHC_L_side", "GAP_CU"]),
    ("hole", "定位孔参数", ["dw_length", "kong_height", "kong_length"]),
    ("optics", "光学参数", ["l_optics", "b_optics"]),
    ("inga_slot", "铟镓槽参数", ["inga_opt", "l_ingac", "kuan_ingac", "shen_ingac", "xiakuan_ingac", "r", "height_inga"]),
    ("notch_slot", "notch 槽参数", ["notch_enabled", "notch_optics", "notch_top_shen", "notch_side_shen", "notch_t"]),
    ("side_slot", "侧槽参数", ["kaicao", "cao_optics", "cao_kuan", "cao_height"]),
]

REQUIRED_MODEL_PARAMS = {"l", "b", "t", "OFHC_L_mid"}
STRING_ONLY_PARAMS = {"kaicao", "notch_enabled"}
BOOLEAN_CHOICE_PARAMS = {"kaicao", "notch_enabled"}
ALWAYS_VISIBLE_MODEL_PARAMS = {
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
    "kaicao",
    "cao_optics",
    "cao_kuan",
    "cao_height",
}

DEFAULT_MODEL_VALUES = {
    **GeometryParameters().as_dict(),
    "inga_opt": 0.008,
    "notch_enabled": "no",
    "kaicao": "no",
    "cao_optics": 0.031,
    "cao_kuan": 0.007,
    "cao_height": 0.007,
    "geometry": "M1",
}
GEOMETRY_PARAMETER_VALUE_KEYS = list(GeometryParameters().as_dict().keys())

MODEL_MM_PARAMS = {
    key
    for key in MODELING_PARAMETER_KEYS
    if key
    not in {
        "geometry",
        "colling_type",
        "material",
        "model_parallel_workers",
        "kaicao",
        "notch_enabled",
    }
}


class FEAApp:
    LABEL_MAP = {
        "l": "反射镜长度 (l)",
        "b": "反射镜宽度 (b)",
        "t": "反射镜厚度 (t)",
        "OFHC_L_mid": "OFHC 中部长度",
        "OFHC_L_side": "OFHC 两侧长度",
        "GAP_CU": "铜间隙",
        "dw_length": "定位长度",
        "kong_height": "孔高度",
        "kong_length": "孔长度",
        "l_optics": "光学长度",
        "b_optics": "光学宽度",
        "inga_opt": "铟镓槽距光学面距离",
        "l_ingac": "铟镓槽长度",
        "kuan_ingac": "铟镓槽宽度",
        "shen_ingac": "铟镓槽侧深",
        "xiakuan_ingac": "铟镓槽底宽",
        "r": "铟镓槽圆角半径",
        "height_inga": "铟镓槽凸台高度",
        "notch_enabled": "启用 notch 槽",
        "notch_optics": "notch 到光学面距离",
        "notch_top_shen": "notch 上边深度",
        "notch_side_shen": "notch 侧边深度",
        "notch_t": "notch 槽厚度",
        "kaicao": "启用侧槽",
        "cao_optics": "侧槽到光学面距离",
        "cao_kuan": "侧槽宽度",
        "cao_height": "侧槽高度",
        "temperature": "冷却水温度范围 (C)",
        "conv_center": "中间铜管对流范围",
        "conv_side": "侧面铜管对流范围（仅 INGA 3）",
        "optics_face(mm)": "光学面网格 (mm)",
        "ns_inga(mm)": "铟镓网格 (mm)",
        "ns_mirror(mm)": "反射镜网格 (mm)",
        "ns_cu(mm)": "铜管网格 (mm)",
    }

    def model_param_label(self, param):
        label = self.LABEL_MAP.get(param, param)
        if param in MODEL_MM_PARAMS:
            return f"{label} (mm)"
        return label

    def model_internal_to_display(self, param, value):
        return self.scale_model_param_value(param, value, 1000.0)

    def model_display_to_internal(self, param, value):
        return self.scale_model_param_value(param, value, 0.001)

    def scale_model_param_value(self, param, value, factor):
        if param not in MODEL_MM_PARAMS:
            return value
        if value is None:
            return None
        if isinstance(value, list):
            return [self.scale_model_param_value(param, item, factor) for item in value]
        if isinstance(value, tuple):
            return tuple(self.scale_model_param_value(param, item, factor) for item in value)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value) * factor
        return value

    def format_model_display_value(self, param, value):
        return self.format_display_value(self.model_internal_to_display(param, value))

    def __init__(self, root):
        self.root = root
        self.root.title("FEA Auto Framework")
        self.root.geometry("1280x920")
        self.root.minsize(1180, 820)
        self.root.configure(bg="#F3F6FA")

        self.project_root = os.path.dirname(project_src)
        self.config = Config(self.project_root)
        self.mirror_override_path = os.path.join(self.project_root, "src", "mirror_heat_overrides.json")

        self.model_param_vars = {}
        self.sim_param_vars = {}
        self.mirror_override_vars = {}
        self.mirror_overrides = {}
        self.model_group_frames = {}
        self.model_groups = {}
        self.prefix_model_types = {}
        self.heat_loads = []
        self.model_build_queue = []
        self.active_modeling_queue_index = None
        self.run_queue = []
        self.busy_controls = []
        self.current_process = None
        self.active_processes = {}
        self.process_lock = threading.Lock()
        self.stop_requested = threading.Event()
        self.stop_button = None
        self._layout_after_id = None
        self._suspend_model_callbacks = False
        self._applying_modeling_queue_task = False
        self.pending_postprocess_after_suspect_rerun = False

        self.status_var = tk.StringVar(value="Ready")
        self.progress_var = tk.DoubleVar(value=0.0)
        self.hide_default_model_params_var = tk.BooleanVar(value=True)
        self.model_case_summary_var = tk.StringVar(value="预计生成模型数量: 0")
        self.sim_case_summary_var = tk.StringVar(value="当前选择预计工况: 0，队列总工况: 0")
        self.model_parallel_var = tk.StringVar(value=str(self.config.get("model_parallel_workers", self.config.num_cores)))
        default_post_source = os.path.join(self.project_root, "out", "def_cache")
        default_post_output = os.path.join(self.project_root, "out", "postprocess")
        default_post_bundle_output = os.path.join(self.project_root, "out", "postprocess_bundle")
        self.post_source_root_var = tk.StringVar(
            value=str(self.config.get("post_source_root", default_post_source) or default_post_source)
        )
        self.post_output_root_var = tk.StringVar(
            value=str(self.config.get("post_output_root", default_post_output) or default_post_output)
        )
        self.post_bundle_output_root_var = tk.StringVar(
            value=str(
                self.config.get("post_bundle_output_root", default_post_bundle_output) or default_post_bundle_output
            )
        )
        self.post_thermal_param_var = tk.StringVar(
            value=str(self.config.get("post_thermal_param_file", "") or "")
        )
        self.post_mirror_length_var = tk.StringVar(value="650")
        self.post_footprint_scale_var = tk.StringVar(value="6")
        self.post_dpi_var = tk.StringVar(value="300")
        self.post_collect_var = tk.BooleanVar(value=True)
        self.post_process_var = tk.BooleanVar(value=True)
        self.post_plot_var = tk.BooleanVar(value=True)
        self.post_overwrite_var = tk.BooleanVar(value=True)
        self.post_bundle_after_var = tk.BooleanVar(value=True)

        self.override_prefix_var = tk.StringVar(value="")
        self.mirror_override_status_var = tk.StringVar(value="请选择一个镜子前缀后再设置微调。")
        self.setup_styles()
        self.load_mirror_overrides()
        self.setup_ui()
        self.reload_config_from_files(log_message=False)

    @contextmanager
    def suspend_model_callbacks(self):
        previous = self._suspend_model_callbacks
        self._suspend_model_callbacks = True
        try:
            yield
        finally:
            self._suspend_model_callbacks = previous

    def setup_styles(self):
        style = ttk.Style(self.root)
        theme_names = style.theme_names()
        if "vista" in theme_names:
            style.theme_use("vista")
        elif "clam" in theme_names:
            style.theme_use("clam")

        style.configure(".", font=("Segoe UI", 10))
        style.configure("TFrame", background="#F3F6FA")
        style.configure("TLabelframe", padding=12)
        style.configure("TLabelframe.Label", font=("Segoe UI Semibold", 10))
        style.configure("TLabel", background="#F3F6FA")
        style.configure("TNotebook", background="#F3F6FA", borderwidth=0)
        style.configure("TNotebook.Tab", padding=(18, 10), font=("Segoe UI Semibold", 11))
        style.configure("TButton", padding=(12, 7), font=("Segoe UI", 10))
        style.configure("Title.TLabel", font=("Segoe UI Semibold", 16), background="#F3F6FA", foreground="#152033")
        style.configure("Subtitle.TLabel", font=("Segoe UI", 10), background="#F3F6FA", foreground="#5B677A")
        style.configure("Badge.TLabel", font=("Segoe UI Semibold", 10), background="#E8F1FF", foreground="#1456C3")
        style.configure("Hint.TLabel", font=("Segoe UI", 10), background="#FFFFFF", foreground="#516074")
        style.configure("SectionTitle.TLabel", font=("Segoe UI Semibold", 11), background="#FFFFFF", foreground="#152033")
        style.configure("Status.TLabel", font=("Segoe UI Semibold", 10))

    def load_mirror_overrides(self):
        self.mirror_overrides = {}
        if not os.path.exists(self.mirror_override_path):
            return
        try:
            with open(self.mirror_override_path, "r", encoding="utf-8") as file:
                data = json.load(file)
            if isinstance(data, dict):
                for prefix, override in data.items():
                    if isinstance(override, dict):
                        self.mirror_overrides[str(prefix)] = override
        except Exception:
            self.mirror_overrides = {}

    def save_mirror_overrides(self):
        with open(self.mirror_override_path, "w", encoding="utf-8") as file:
            json.dump(self.mirror_overrides, file, ensure_ascii=False, indent=2)

    def create_override_param_fields(self, parent):
        self.mirror_override_vars = {}
        for param in MIRROR_OVERRIDE_PARAMS:
            row = ttk.Frame(parent)
            row.pack(fill=tk.X, pady=3)
            row.columnconfigure(3, weight=1)
            ttk.Label(
                row,
                text=self.LABEL_MAP.get(param, param),
                wraplength=150,
                justify=tk.LEFT,
            ).grid(row=0, column=0, sticky="w", padx=(0, 8))

            enabled_var = tk.BooleanVar(value=False)
            enabled_check = ttk.Checkbutton(
                row,
                text="覆盖",
                variable=enabled_var,
                command=lambda p=param: self.on_override_toggle(p),
            )
            enabled_check.grid(row=0, column=1, sticky="w", padx=(0, 8))

            mode_var = tk.BooleanVar(value=False)
            mode_check = ttk.Checkbutton(
                row,
                text="范围",
                variable=mode_var,
                command=lambda p=param: self.toggle_override_mode(p),
            )
            mode_check.grid(row=0, column=2, sticky="w", padx=(0, 8))

            input_frame = ttk.Frame(row)
            input_frame.grid(row=0, column=3, sticky="ew")

            single_var = tk.StringVar(value="")
            start_var = tk.StringVar(value="")
            end_var = tk.StringVar(value="")
            step_var = tk.StringVar(value="")

            single_frame = ttk.Frame(input_frame)
            single_entry = ttk.Entry(single_frame, textvariable=single_var, width=12)
            single_entry.pack(side=tk.LEFT)

            range_frame = ttk.Frame(input_frame)
            ttk.Label(range_frame, text="Start").pack(side=tk.LEFT)
            start_entry = ttk.Entry(range_frame, textvariable=start_var, width=7)
            start_entry.pack(side=tk.LEFT)
            ttk.Label(range_frame, text="End").pack(side=tk.LEFT, padx=(5, 0))
            end_entry = ttk.Entry(range_frame, textvariable=end_var, width=7)
            end_entry.pack(side=tk.LEFT)
            ttk.Label(range_frame, text="Step").pack(side=tk.LEFT, padx=(5, 0))
            step_entry = ttk.Entry(range_frame, textvariable=step_var, width=7)
            step_entry.pack(side=tk.LEFT)

            single_frame.pack(side=tk.LEFT)
            range_frame.pack_forget()

            self.mirror_override_vars[param] = {
                "row": row,
                "enabled": enabled_var,
                "mode": mode_var,
                "single": single_var,
                "start": start_var,
                "end": end_var,
                "step": step_var,
                "frame_single": single_frame,
                "frame_range": range_frame,
                "single_entry": single_entry,
                "range_entries": [start_entry, end_entry, step_entry],
                "enabled_check": enabled_check,
                "mode_check": mode_check,
            }

    def refresh_override_prefix_options(self):
        prefixes = sorted(self.model_groups.keys(), key=self.natural_sort_key)
        if not hasattr(self, "override_prefix_combo"):
            return
        self.override_prefix_combo["values"] = prefixes
        current = self.override_prefix_var.get()
        if prefixes:
            if current in prefixes:
                self.override_prefix_var.set(current)
            else:
                self.override_prefix_var.set(prefixes[0])
        else:
            self.override_prefix_var.set("")
        self.load_override_values_to_ui()
        self.update_override_status_display()

    def infer_model_type_from_files(self, model_files):
        if not model_files:
            return self.model_var.get() or "IN 1"
        file_name = model_files[0]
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

    def prefix_model_type(self, prefix=None):
        prefix = (prefix or self.override_prefix_var.get() or self.sim_group_var.get() or "").strip()
        if not prefix:
            return self.model_var.get() or "IN 1"
        return self.prefix_model_types.get(prefix, self.model_var.get() or "IN 1")

    def is_override_param_active(self, param, prefix=None):
        if param != "conv_side":
            return True
        return self.prefix_model_type(prefix) == "INGA 3"

    def refresh_override_param_visibility(self, prefix=None):
        current_prefix = prefix or self.override_prefix_var.get().strip()
        for param, data in self.mirror_override_vars.items():
            row = data.get("row")
            if row is None:
                continue
            active = self.is_override_param_active(param, current_prefix)
            if active and not row.winfo_manager():
                row.pack(fill=tk.X, pady=3)
            elif not active and row.winfo_manager():
                row.pack_forget()

    def on_override_prefix_change(self, _event=None):
        self.load_override_values_to_ui()
        self.update_override_status_display()

    def has_mirror_override(self, prefix):
        return bool(self.mirror_overrides.get((prefix or "").strip(), {}))

    def update_override_status_display(self, prefix=None):
        prefix = (prefix or self.override_prefix_var.get() or "").strip()
        if not prefix:
            self.mirror_override_status_var.set("请选择一个镜子前缀后再设置微调。")
            return
        override = self.mirror_overrides.get(prefix, {})
        if not override:
            self.mirror_override_status_var.set(f"{prefix} 当前使用全局热边界参数。")
            return
        labels = [self.LABEL_MAP.get(param, param) for param in MIRROR_OVERRIDE_PARAMS if param in override]
        joined = " / ".join(labels) if labels else "已启用镜子微调"
        self.mirror_override_status_var.set(f"{prefix} 已启用镜子微调: {joined}")

    def format_queue_task_label(self, task):
        label = task["name"]
        if self.has_mirror_override(task.get("prefix", "")):
            label += " [已微调]"
        return label

    def format_modeling_queue_task_label(self, task, index=None):
        return f"{task['prefix']} | {task['model_type']} | {task['combo_count']} models"

    def on_queue_selection_change(self, _event=None):
        selected = self.queue_listbox.curselection()
        if not selected:
            return
        index = selected[0]
        if index >= len(self.run_queue):
            return
        prefix = self.run_queue[index].get("prefix", "")
        if not prefix:
            return
        self.override_prefix_var.set(prefix)
        self.load_override_values_to_ui(prefix)
        self.update_override_status_display(prefix)
        self.refresh_override_param_visibility(prefix)

    def on_override_toggle(self, param):
        data = self.mirror_override_vars.get(param)
        if not data:
            return
        enabled = data["enabled"].get()
        entry_state = tk.NORMAL if enabled else tk.DISABLED
        data["single_entry"].configure(state=entry_state)
        for widget in data["range_entries"]:
            widget.configure(state=entry_state)
        self.toggle_override_mode(param)

    def toggle_override_mode(self, param):
        data = self.mirror_override_vars.get(param)
        if not data:
            return
        if data["enabled"].get() and data["mode"].get():
            data["frame_single"].pack_forget()
            data["frame_range"].pack(side=tk.LEFT)
        else:
            data["frame_range"].pack_forget()
            data["frame_single"].pack(side=tk.LEFT)

    def load_override_values_to_ui(self, prefix=None):
        prefix = prefix or self.override_prefix_var.get().strip()
        override = self.mirror_overrides.get(prefix, {}) if prefix else {}
        for param, data in self.mirror_override_vars.items():
            value = override.get(param)
            if isinstance(value, list) and len(value) >= 3:
                start, end, step = value[:3]
                is_range = not (float(step) == 0 and float(start) == float(end))
                data["enabled"].set(True)
                data["mode"].set(is_range)
                data["single"].set(self.format_display_value(start))
                data["start"].set(self.format_display_value(start))
                data["end"].set(self.format_display_value(end))
                data["step"].set(self.format_display_value(step))
            else:
                data["enabled"].set(False)
                data["mode"].set(False)
                data["single"].set("")
                data["start"].set("")
                data["end"].set("")
                data["step"].set("")
            self.on_override_toggle(param)
        self.refresh_override_param_visibility(prefix)

    def collect_current_override_values(self):
        prefix = self.override_prefix_var.get().strip()
        if not prefix:
            raise ValueError("请先选择要微调的模型前缀。")

        override = {}
        for param, data in self.mirror_override_vars.items():
            if not self.is_override_param_active(param, prefix):
                continue
            if not data["enabled"].get():
                continue
            if data["mode"].get():
                start = float(data["start"].get())
                end = float(data["end"].get())
                step = float(data["step"].get())
                self.validate_range_values(param, start, end, step)
                override[param] = [start, end, step]
            else:
                raw_value = data["single"].get().strip()
                if not raw_value:
                    continue
                parsed = self.parse_numeric_or_string(raw_value)
                override[param] = [parsed, parsed, 0]
        return prefix, override

    def save_current_mirror_override(self):
        try:
            prefix, override = self.collect_current_override_values()
        except ValueError as exc:
            messagebox.showerror("Error", str(exc))
            return

        if override:
            self.mirror_overrides[prefix] = override
            self.append_log(f"已保存镜子微调: {prefix}")
        else:
            self.mirror_overrides.pop(prefix, None)
            self.append_log(f"已清空镜子微调: {prefix}")
        self.save_mirror_overrides()
        self.update_override_status_display(prefix)
        self.update_queue_display()

    def clear_current_mirror_override(self):
        prefix = self.override_prefix_var.get().strip()
        if not prefix:
            return
        self.mirror_overrides.pop(prefix, None)
        self.save_mirror_overrides()
        self.load_override_values_to_ui(prefix)
        self.update_override_status_display(prefix)
        self.update_queue_display()
        self.append_log(f"已移除镜子微调: {prefix}")

    def copy_global_to_current_mirror(self):
        prefix = self.override_prefix_var.get().strip()
        if not prefix:
            messagebox.showwarning("Warning", "请先选择要微调的模型前缀。")
            return

        copied = {}
        try:
            for param in MIRROR_OVERRIDE_PARAMS:
                data = self.sim_param_vars.get(param)
                if not data:
                    continue
                if data["mode"].get():
                    start = float(data["start"].get())
                    end = float(data["end"].get())
                    step = float(data["step"].get())
                    self.validate_range_values(param, start, end, step)
                    copied[param] = [start, end, step]
                else:
                    raw_value = data["single"].get().strip()
                    if not raw_value:
                        continue
                    parsed = self.parse_numeric_or_string(raw_value)
                    copied[param] = [parsed, parsed, 0]
        except ValueError as exc:
            messagebox.showerror("Error", str(exc))
            return

        if not copied:
            messagebox.showwarning("Warning", "当前没有可复制的全局热边界参数。")
            return

        self.mirror_overrides[prefix] = copied
        self.save_mirror_overrides()
        self.load_override_values_to_ui(prefix)
        self.update_override_status_display(prefix)
        self.update_queue_display()
        self.append_log(f"已复制全局热边界参数到镜子微调: {prefix}")

    def setup_ui(self):
        header_frame = ttk.Frame(self.root, padding=(14, 14, 14, 6))
        header_frame.pack(fill=tk.X)

        title_block = ttk.Frame(header_frame)
        title_block.pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Label(title_block, text="FEA Automation Studio", style="Title.TLabel").pack(anchor=tk.W)
        ttk.Label(
            title_block,
            text="建模、热载荷匹配和仿真队列统一在一个界面完成。",
            style="Subtitle.TLabel",
        ).pack(anchor=tk.W, pady=(2, 0))

        badge_block = ttk.Frame(header_frame)
        badge_block.pack(side=tk.RIGHT)
        ttk.Label(badge_block, text="Env: deepnn", style="Badge.TLabel", padding=(10, 6)).pack(side=tk.RIGHT)

        self.main_pane = ttk.Panedwindow(self.root, orient=tk.VERTICAL)
        self.main_pane.pack(fill=tk.BOTH, expand=True, padx=6, pady=(0, 6))

        self.notebook = ttk.Notebook(self.main_pane)
        self.root.bind_all("<MouseWheel>", self.on_global_mousewheel, add="+")
        self.root.bind_all("<Button-4>", self.on_global_mousewheel, add="+")
        self.root.bind_all("<Button-5>", self.on_global_mousewheel, add="+")
        self.main_pane.add(self.notebook, weight=5)

        self.modeling_tab = ttk.Frame(self.notebook, padding="10")
        self.notebook.add(self.modeling_tab, text="建模配置 (Modeling)")
        self.setup_modeling_tab()

        self.simulation_tab = ttk.Frame(self.notebook, padding="10")
        self.notebook.add(self.simulation_tab, text="仿真运行 (Simulation)")
        self.setup_simulation_tab()

        self.postprocess_tab = ttk.Frame(self.notebook, padding="10")
        self.notebook.add(self.postprocess_tab, text="数据后处理 (Post)")
        self.setup_postprocess_tab()

        self.setup_status_panel()
        self.root.bind("<Configure>", self.on_root_configure, add="+")

    def create_primary_button(self, parent, text, command):
        return tk.Button(
            parent,
            text=text,
            command=command,
            bg="#1456C3",
            fg="#FFFFFF",
            activebackground="#0D49A5",
            activeforeground="#FFFFFF",
            disabledforeground="#DCE7F7",
            relief=tk.FLAT,
            bd=0,
            padx=18,
            pady=9,
            font=("Segoe UI Semibold", 10),
            cursor="hand2",
        )

    def setup_modeling_tab(self):
        dashboard = ttk.Panedwindow(self.modeling_tab, orient=tk.HORIZONTAL)
        dashboard.pack(fill=tk.X, pady=5)
        dashboard.configure(height=290)
        self.modeling_dashboard_pane = dashboard

        primary_panel = ttk.Frame(dashboard)
        primary_panel.configure(height=290)
        primary_panel.pack_propagate(False)
        queue_panel = ttk.Frame(dashboard)
        queue_panel.configure(height=290)
        queue_panel.pack_propagate(False)
        dashboard.add(primary_panel, weight=5)
        dashboard.add(queue_panel, weight=5)

        primary_grid = ttk.Frame(primary_panel)
        primary_grid.pack(fill=tk.BOTH, expand=True)
        primary_grid.columnconfigure(0, weight=1)
        primary_grid.rowconfigure(0, weight=3)
        primary_grid.rowconfigure(1, weight=2)

        top_frame = ttk.LabelFrame(primary_grid, text="模型配置", padding="10")
        top_frame.grid(row=0, column=0, sticky="nsew", pady=(0, 8))
        top_frame.columnconfigure(1, weight=3)
        top_frame.columnconfigure(3, weight=2)

        ttk.Label(top_frame, text="模型类型:").grid(row=0, column=0, sticky="w", padx=(4, 8), pady=2)
        self.model_var = tk.StringVar()
        self.model_combo = ttk.Combobox(
            top_frame,
            textvariable=self.model_var,
            values=list(MODEL_DEFINITIONS.keys()),
            state="readonly",
            width=18,
        )
        self.model_combo.grid(row=0, column=1, sticky="ew", padx=(0, 16), pady=2)
        self.model_combo.bind("<<ComboboxSelected>>", self.on_model_change)

        ttk.Label(top_frame, text="模型前缀:").grid(row=0, column=2, sticky="w", padx=(4, 8), pady=2)
        self.prefix_var = tk.StringVar()
        self.prefix_var.trace_add("write", lambda *_args: self.update_modeling_case_summary())
        self.prefix_entry = ttk.Entry(top_frame, textvariable=self.prefix_var, width=16)
        self.prefix_entry.grid(row=0, column=3, sticky="ew", padx=(0, 4), pady=2)

        ttk.Label(top_frame, text="建模并发数:").grid(row=1, column=0, sticky="w", padx=(4, 8), pady=(8, 2))
        self.model_parallel_entry = ttk.Entry(top_frame, textvariable=self.model_parallel_var, width=10)
        self.model_parallel_entry.grid(row=1, column=1, sticky="w", padx=(0, 16), pady=(8, 2))

        control_card = ttk.LabelFrame(primary_grid, text="当前操作", padding="10")
        control_card.grid(row=1, column=0, sticky="nsew")

        control_frame = ttk.Frame(control_card)
        control_frame.pack(fill=tk.X)
        ttk.Checkbutton(
            control_frame,
            text="隐藏未自定义参数",
            variable=self.hide_default_model_params_var,
            command=self.refresh_model_param_visibility,
        ).pack(side=tk.LEFT, padx=(2, 8))
        ttk.Label(
            control_frame,
            text="关闭后将使用脚本默认值，不再写入建模参数文件。",
        ).pack(side=tk.LEFT, padx=(0, 12))

        action_frame = ttk.Frame(control_card)
        action_frame.pack(fill=tk.X, pady=(10, 0))
        action_frame.columnconfigure(2, weight=1)
        reload_btn = ttk.Button(action_frame, text="从参数文件刷新", command=self.reload_config_from_files)
        reload_btn.grid(row=0, column=0, sticky="w", padx=(0, 8))
        save_btn = ttk.Button(action_frame, text="保存建模参数", command=self.save_modeling_config)
        save_btn.grid(row=0, column=1, sticky="w", padx=(0, 12))
        ttk.Label(action_frame, textvariable=self.model_case_summary_var, font=("Segoe UI Semibold", 11)).grid(
            row=0, column=2, sticky="w", padx=(0, 12)
        )
        gen_btn = self.create_primary_button(action_frame, "生成几何", self.run_geometry_generation)
        gen_btn.grid(row=0, column=3, sticky="e")

        queue_frame = ttk.LabelFrame(queue_panel, text="建模队列", padding="8")
        queue_frame.pack(fill=tk.BOTH, expand=True)
        queue_frame.rowconfigure(2, weight=1)
        queue_frame.columnconfigure(0, weight=1)

        queue_toolbar = ttk.Frame(queue_frame)
        queue_toolbar.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        for col in range(3):
            queue_toolbar.columnconfigure(col, weight=1)
        add_model_btn = ttk.Button(queue_toolbar, text="加入建模队列", command=self.add_current_model_to_build_queue)
        add_model_btn.grid(row=0, column=0, sticky="ew", padx=(0, 6), pady=(0, 6))
        update_model_btn = ttk.Button(queue_toolbar, text="更新选中模型", command=self.update_selected_modeling_queue_task)
        update_model_btn.grid(row=0, column=1, sticky="ew", padx=6, pady=(0, 6))
        finish_edit_btn = ttk.Button(queue_toolbar, text="结束编辑", command=self.finish_modeling_queue_edit)
        finish_edit_btn.grid(row=0, column=2, sticky="ew", padx=(6, 0), pady=(0, 6))
        remove_model_btn = ttk.Button(queue_toolbar, text="删除选中模型", command=self.remove_from_modeling_queue)
        remove_model_btn.grid(row=1, column=0, sticky="ew", padx=(0, 6))
        clear_model_btn = ttk.Button(queue_toolbar, text="清空建模队列", command=self.clear_modeling_queue)
        clear_model_btn.grid(row=1, column=1, sticky="ew", padx=6)

        run_model_queue_btn = self.create_primary_button(queue_frame, "批量生成队列", self.run_geometry_batch_queue)
        run_model_queue_btn.grid(row=1, column=0, sticky="ew", pady=(0, 8))

        queue_body = ttk.Frame(queue_frame)
        queue_body.grid(row=2, column=0, sticky="nsew")
        self.modeling_queue_listbox = tk.Listbox(queue_body, height=10, exportselection=False)
        self.modeling_queue_listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.modeling_queue_listbox.bind("<<ListboxSelect>>", self.on_modeling_queue_selection_change)
        modeling_queue_scroll = ttk.Scrollbar(queue_body, orient=tk.VERTICAL, command=self.modeling_queue_listbox.yview)
        modeling_queue_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.modeling_queue_listbox.config(yscrollcommand=modeling_queue_scroll.set)

        content_outer = ttk.LabelFrame(self.modeling_tab, text="建模参数", padding="10")
        content_outer.pack(fill=tk.BOTH, expand=True, pady=5)

        editor_frame = ttk.Frame(content_outer)
        editor_frame.pack(fill=tk.BOTH, expand=True)

        canvas = tk.Canvas(editor_frame, highlightthickness=0, background="#FFFFFF")
        self.modeling_canvas = canvas
        scrollbar = ttk.Scrollbar(editor_frame, orient=tk.VERTICAL, command=canvas.yview)
        self.modeling_groups_container = ttk.Frame(canvas)
        self.modeling_groups_container.bind(
            "<Configure>",
            lambda event: canvas.configure(scrollregion=canvas.bbox("all")),
        )
        self.modeling_canvas_window = canvas.create_window((0, 0), window=self.modeling_groups_container, anchor="nw")
        canvas.bind(
            "<Configure>",
            lambda event: canvas.itemconfigure(self.modeling_canvas_window, width=max(event.width - 4, 100)),
        )
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        self.model_preview_canvas = None

        self.busy_controls.extend(
            [
                reload_btn,
                save_btn,
                gen_btn,
                add_model_btn,
                update_model_btn,
                finish_edit_btn,
                remove_model_btn,
                clear_model_btn,
                run_model_queue_btn,
                self.model_combo,
                self.prefix_entry,
                self.modeling_queue_listbox,
            ]
        )

    def setup_simulation_tab(self):
        config_frame = ttk.LabelFrame(self.simulation_tab, text="仿真配置", padding="10")
        config_frame.pack(fill=tk.X, pady=5)

        ttk.Label(config_frame, text="MPI 进程数:").pack(side=tk.LEFT, padx=5)
        self.num_cores_var = tk.StringVar(value=str(self.config.num_cores))
        num_cores_entry = ttk.Entry(config_frame, textvariable=self.num_cores_var, width=10)
        num_cores_entry.pack(side=tk.LEFT, padx=5)

        save_sim_btn = ttk.Button(config_frame, text="保存仿真参数", command=self.save_simulation_config)
        save_sim_btn.pack(side=tk.LEFT, padx=10)

        reload_btn = ttk.Button(config_frame, text="从参数文件刷新", command=self.reload_config_from_files)
        reload_btn.pack(side=tk.LEFT, padx=5)

        refresh_btn = ttk.Button(config_frame, text="刷新文件列表", command=self.refresh_file_lists)
        refresh_btn.pack(side=tk.RIGHT, padx=5)

        sim_params_frame = ttk.Panedwindow(self.simulation_tab, orient=tk.HORIZONTAL)
        sim_params_frame.pack(fill=tk.X, pady=5)
        self.sim_params_pane = sim_params_frame

        thermal_frame = ttk.LabelFrame(sim_params_frame, text="热边界参数", padding="10")
        self.create_param_fields(thermal_frame, SIMULATION_RANGE_PARAMS, self.sim_param_vars)

        mesh_frame = ttk.LabelFrame(sim_params_frame, text="网格参数", padding="10")
        self.create_param_fields(mesh_frame, SIMULATION_SINGLE_PARAMS, self.sim_param_vars)
        sim_params_frame.add(thermal_frame, weight=3)
        sim_params_frame.add(mesh_frame, weight=2)

        summary_frame = ttk.Frame(self.simulation_tab)
        summary_frame.pack(fill=tk.X, pady=(0, 5))
        ttk.Label(summary_frame, textvariable=self.sim_case_summary_var).pack(anchor=tk.W, padx=4)

        action_frame = ttk.Frame(self.simulation_tab, padding="5")
        action_frame.pack(side=tk.BOTTOM, fill=tk.X, pady=5)
        add_btn = ttk.Button(action_frame, text="加入队列", command=self.add_to_queue)
        add_btn.pack(side=tk.LEFT, padx=20)
        add_all_btn = ttk.Button(action_frame, text="全部模型顺序入队", command=self.add_all_groups_to_queue)
        add_all_btn.pack(side=tk.LEFT, padx=5)
        del_btn = ttk.Button(action_frame, text="删除选中任务", command=self.remove_from_queue)
        del_btn.pack(side=tk.LEFT, padx=5)
        clean_cache_btn = ttk.Button(action_frame, text="一键清理重复结果", command=self.clean_def_cache_duplicates)
        clean_cache_btn.pack(side=tk.LEFT, padx=5)
        run_btn = self.create_primary_button(action_frame, "运行全部任务", self.run_simulation_queue)
        run_btn.pack(side=tk.RIGHT, padx=20)
        stop_btn = ttk.Button(action_frame, text="停止当前任务", command=self.stop_simulation_queue, state=tk.DISABLED)
        stop_btn.pack(side=tk.RIGHT, padx=(0, 8))
        self.stop_button = stop_btn

        selection_frame = ttk.Panedwindow(self.simulation_tab, orient=tk.HORIZONTAL)
        selection_frame.pack(fill=tk.BOTH, expand=True, pady=5)
        self.sim_selection_pane = selection_frame

        col1 = ttk.LabelFrame(selection_frame, text="1. 选择模型组", padding="5")
        ttk.Label(col1, text="模型前缀:").pack(anchor=tk.W, pady=2)
        self.sim_group_var = tk.StringVar()
        self.sim_group_combo = ttk.Combobox(col1, textvariable=self.sim_group_var, state="readonly")
        self.sim_group_combo.pack(fill=tk.X, pady=5)
        self.sim_group_combo.bind("<<ComboboxSelected>>", self.on_sim_group_change)
        ttk.Label(col1, text="包含的模型文件:").pack(anchor=tk.W, pady=(10, 2))
        self.sim_models_listbox = tk.Listbox(col1, height=10)
        self.sim_models_listbox.pack(fill=tk.BOTH, expand=True)

        col2 = ttk.LabelFrame(selection_frame, text="2. 选择热载荷", padding="5")
        ttk.Label(col2, text="匹配的热载荷文件:").pack(anchor=tk.W, pady=2)
        self.sim_heat_listbox = tk.Listbox(col2, selectmode=tk.MULTIPLE, exportselection=False)
        self.sim_heat_listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        heat_scroll = ttk.Scrollbar(col2, orient=tk.VERTICAL, command=self.sim_heat_listbox.yview)
        heat_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.sim_heat_listbox.config(yscrollcommand=heat_scroll.set)
        self.sim_heat_listbox.bind("<<ListboxSelect>>", lambda event: self.update_simulation_case_summary())

        col3 = ttk.LabelFrame(selection_frame, text="3. 运行队列", padding="5")
        self.queue_listbox = tk.Listbox(col3, selectmode=tk.SINGLE)
        self.queue_listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.queue_listbox.bind("<<ListboxSelect>>", self.on_queue_selection_change)
        queue_scroll = ttk.Scrollbar(col3, orient=tk.VERTICAL, command=self.queue_listbox.yview)
        queue_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.queue_listbox.config(yscrollcommand=queue_scroll.set)

        col4 = ttk.LabelFrame(selection_frame, text="4. 单镜子热边界微调", padding="8")
        ttk.Label(
            col4,
            text="未设置的镜子默认沿用上方全局热边界参数。",
            style="Hint.TLabel",
            wraplength=260,
        ).pack(anchor=tk.W, pady=(0, 6))
        prefix_row = ttk.Frame(col4)
        prefix_row.pack(fill=tk.X, pady=(0, 6))
        ttk.Label(prefix_row, text="镜子前缀:").pack(side=tk.LEFT)
        self.override_prefix_combo = ttk.Combobox(col4, textvariable=self.override_prefix_var, state="readonly")
        self.override_prefix_combo.pack(fill=tk.X, pady=(0, 8))
        self.override_prefix_combo.bind("<<ComboboxSelected>>", self.on_override_prefix_change)
        ttk.Label(
            col4,
            textvariable=self.mirror_override_status_var,
            style="Hint.TLabel",
            wraplength=260,
        ).pack(anchor=tk.W, pady=(0, 8))

        override_params_frame = ttk.Frame(col4)
        override_params_frame.pack(fill=tk.BOTH, expand=True)
        self.create_override_param_fields(override_params_frame)

        override_action_row = ttk.Frame(col4)
        override_action_row.pack(fill=tk.X, pady=(8, 0))
        override_action_row.columnconfigure(0, weight=1)
        override_action_row.columnconfigure(1, weight=1)

        ttk.Button(
            override_action_row,
            text="保存当前镜子微调",
            command=self.save_current_mirror_override,
        ).grid(row=0, column=0, sticky="ew", padx=(0, 4), pady=(0, 6))
        ttk.Button(
            override_action_row,
            text="清除当前镜子微调",
            command=self.clear_current_mirror_override,
        ).grid(row=0, column=1, sticky="ew", padx=(4, 0), pady=(0, 6))
        ttk.Button(
            override_action_row,
            text="从全局复制到当前镜子",
            command=self.copy_global_to_current_mirror,
        ).grid(row=1, column=0, columnspan=2, sticky="ew")
        selection_frame.add(col1, weight=2)
        selection_frame.add(col2, weight=2)
        selection_frame.add(col3, weight=1)
        selection_frame.add(col4, weight=3)

        self.busy_controls.extend(
            [
                num_cores_entry,
                save_sim_btn,
                reload_btn,
                refresh_btn,
                self.sim_group_combo,
                add_btn,
                add_all_btn,
                del_btn,
                clean_cache_btn,
                run_btn,
                self.override_prefix_combo,
            ]
        )
        self.refresh_override_prefix_options()
        self.refresh_simulation_param_visibility()
        self.simulation_tab.bind("<Configure>", self.on_simulation_tab_configure, add="+")
        self.root.after(50, self.refresh_responsive_layout)

    def setup_postprocess_tab(self):
        outer = ttk.Frame(self.postprocess_tab)
        outer.pack(fill=tk.BOTH, expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(1, weight=1)

        settings = ttk.LabelFrame(outer, text="后处理配置", padding="10")
        settings.grid(row=0, column=0, sticky="ew")
        settings.columnconfigure(1, weight=1)

        controls = []

        def add_path_row(row, label, variable, browse_command):
            ttk.Label(settings, text=label).grid(row=row, column=0, sticky="w", padx=(0, 8), pady=4)
            entry = ttk.Entry(settings, textvariable=variable)
            entry.grid(row=row, column=1, sticky="ew", pady=4)
            button = ttk.Button(settings, text="浏览", command=browse_command)
            button.grid(row=row, column=2, sticky="ew", padx=(8, 0), pady=4)
            controls.extend([entry, button])

        add_path_row(0, "源目录", self.post_source_root_var, self.browse_post_source_root)
        add_path_row(1, "输出目录", self.post_output_root_var, self.browse_post_output_root)
        add_path_row(2, "热参数 Excel", self.post_thermal_param_var, self.browse_post_thermal_param)
        add_path_row(3, "打包目录", self.post_bundle_output_root_var, self.browse_post_bundle_output_root)

        numeric_row = ttk.Frame(settings)
        numeric_row.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(8, 2))
        for col in range(6):
            numeric_row.columnconfigure(col, weight=1)

        ttk.Label(numeric_row, text="镜长 mm").grid(row=0, column=0, sticky="w")
        mirror_entry = ttk.Entry(numeric_row, textvariable=self.post_mirror_length_var, width=10)
        mirror_entry.grid(row=0, column=1, sticky="ew", padx=(6, 18))
        ttk.Label(numeric_row, text="Footprint scale").grid(row=0, column=2, sticky="w")
        scale_entry = ttk.Entry(numeric_row, textvariable=self.post_footprint_scale_var, width=10)
        scale_entry.grid(row=0, column=3, sticky="ew", padx=(6, 18))
        ttk.Label(numeric_row, text="DPI").grid(row=0, column=4, sticky="w")
        dpi_entry = ttk.Entry(numeric_row, textvariable=self.post_dpi_var, width=10)
        dpi_entry.grid(row=0, column=5, sticky="ew", padx=(6, 0))
        controls.extend([mirror_entry, scale_entry, dpi_entry])

        option_row = ttk.Frame(settings)
        option_row.grid(row=5, column=0, columnspan=3, sticky="ew", pady=(8, 2))
        collect_check = ttk.Checkbutton(option_row, text="收集文件", variable=self.post_collect_var)
        process_check = ttk.Checkbutton(option_row, text="统计指标", variable=self.post_process_var)
        plot_check = ttk.Checkbutton(option_row, text="生成图", variable=self.post_plot_var)
        overwrite_check = ttk.Checkbutton(option_row, text="覆盖已收集文件", variable=self.post_overwrite_var)
        bundle_check = ttk.Checkbutton(option_row, text="后处理后整理图片和 Excel 并压缩", variable=self.post_bundle_after_var)
        collect_check.pack(side=tk.LEFT, padx=(0, 16))
        process_check.pack(side=tk.LEFT, padx=(0, 16))
        plot_check.pack(side=tk.LEFT, padx=(0, 16))
        overwrite_check.pack(side=tk.LEFT, padx=(0, 16))
        bundle_check.pack(side=tk.LEFT)
        controls.extend([collect_check, process_check, plot_check, overwrite_check, bundle_check])

        action_row = ttk.Frame(settings)
        action_row.grid(row=6, column=0, columnspan=3, sticky="ew", pady=(10, 0))
        for column in range(5):
            action_row.columnconfigure(column, weight=1)
        run_btn = self.create_primary_button(action_row, "运行后处理", self.run_postprocess)
        run_btn.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        bundle_btn = ttk.Button(action_row, text="整理图片/Excel", command=self.bundle_postprocess_outputs)
        bundle_btn.grid(row=0, column=1, sticky="ew", padx=(0, 8))
        rerun_btn = ttk.Button(action_row, text="补跑疑似点", command=self.rerun_postprocess_suspects)
        rerun_btn.grid(row=0, column=2, sticky="ew", padx=(0, 8))
        open_btn = ttk.Button(action_row, text="打开输出目录", command=self.open_post_output_folder)
        open_btn.grid(row=0, column=3, sticky="ew", padx=(0, 8))
        open_bundle_btn = ttk.Button(action_row, text="打开打包目录", command=self.open_post_bundle_folder)
        open_bundle_btn.grid(row=0, column=4, sticky="ew")
        controls.extend([run_btn, bundle_btn, rerun_btn, open_btn, open_bundle_btn])

        result_panel = ttk.LabelFrame(outer, text="输出", padding="10")
        result_panel.grid(row=1, column=0, sticky="nsew", pady=(10, 0))
        result_panel.columnconfigure(0, weight=1)
        result_panel.rowconfigure(0, weight=1)
        self.postprocess_output_text = scrolledtext.ScrolledText(result_panel, height=12, state=tk.DISABLED)
        self.postprocess_output_text.grid(row=0, column=0, sticky="nsew")

        self.busy_controls.extend(controls)

    def save_postprocess_path_settings(self):
        try:
            self.config.reload()
            self.config.set("post_source_root", self.post_source_root_var.get().strip())
            self.config.set("post_output_root", self.post_output_root_var.get().strip())
            self.config.set("post_bundle_output_root", self.post_bundle_output_root_var.get().strip())
            self.config.set("post_thermal_param_file", self.post_thermal_param_var.get().strip())
            self.config.save_simulation_parameters()
            return True
        except Exception as exc:
            self.append_log(f"保存后处理路径失败: {exc}")
            return False

    def browse_post_source_root(self):
        path = filedialog.askdirectory(initialdir=self.post_source_root_var.get() or self.project_root)
        if path:
            self.post_source_root_var.set(path)
            self.save_postprocess_path_settings()

    def browse_post_output_root(self):
        path = filedialog.askdirectory(initialdir=self.post_output_root_var.get() or self.project_root)
        if path:
            self.post_output_root_var.set(path)
            self.save_postprocess_path_settings()

    def browse_post_bundle_output_root(self):
        path = filedialog.askdirectory(initialdir=self.post_bundle_output_root_var.get() or self.project_root)
        if path:
            self.post_bundle_output_root_var.set(path)
            self.save_postprocess_path_settings()

    def browse_post_thermal_param(self):
        current_path = self.post_thermal_param_var.get().strip()
        if current_path and os.path.exists(current_path):
            initial_dir = os.path.dirname(current_path)
        else:
            initial_dir = self.post_source_root_var.get().strip() or self.project_root
        path = filedialog.askopenfilename(
            initialdir=initial_dir,
            filetypes=[("Excel files", "*.xlsx *.xls"), ("All files", "*.*")],
        )
        if path:
            self.post_thermal_param_var.set(path)
            self.save_postprocess_path_settings()

    def append_post_output(self, message):
        def _append():
            self.postprocess_output_text.configure(state=tk.NORMAL)
            self.postprocess_output_text.insert(tk.END, f"{message}\n")
            self.postprocess_output_text.see(tk.END)
            self.postprocess_output_text.configure(state=tk.DISABLED)

        self.root.after(0, _append)

    def open_post_output_folder(self):
        output_root = self.post_output_root_var.get().strip()
        if not output_root:
            return
        os.makedirs(output_root, exist_ok=True)
        os.startfile(output_root)

    def open_post_bundle_folder(self):
        bundle_root = self.post_bundle_output_root_var.get().strip()
        if not bundle_root:
            return
        os.makedirs(bundle_root, exist_ok=True)
        os.startfile(bundle_root)

    def format_wave_label(self, value):
        if value is None:
            return ""
        try:
            if pd.isna(value):
                return ""
        except TypeError:
            pass
        text = str(value).strip()
        if not text:
            return ""
        if text.lower().endswith("nm"):
            number_text = text[:-2].strip()
        else:
            number_text = text
        try:
            number = float(number_text)
            return f"{number:g}nm"
        except ValueError:
            return text

    def parse_suspect_result_name(self, file_name):
        match = re.match(
            r"^(?P<index>\d+)_(?P<prefix>M\d+)_(?P<wave>\d+(?:\.\d+)?)nm_.*_(?P<scan>\d+(?:\.\d+)?)_path$",
            str(file_name),
            re.IGNORECASE,
        )
        if not match:
            return None
        scan_raw = float(match.group("scan"))
        scan_mm = scan_raw * 1000.0 if abs(scan_raw) <= 5 else scan_raw
        return {
            "result_index": int(match.group("index")),
            "prefix": match.group("prefix").upper(),
            "wave_label": f"{float(match.group('wave')):g}nm",
            "scan_mm": scan_mm,
        }

    def find_geometry_for_ofhc_mm(self, prefix, ofhc_mm):
        target_m = float(ofhc_mm) / 1000.0
        candidates = self.model_groups.get(prefix, [])
        for geometry_name in candidates:
            ofhc_m = self.geometry_ofhc_length(geometry_name)
            if ofhc_m is None:
                continue
            if abs(ofhc_m - target_m) <= 5e-7:
                return geometry_name
        return None

    def find_heat_loads_for_wave(self, prefix, wave_label):
        matched = []
        for heat_file in self.heat_loads:
            if self.extract_heatload_prefix(heat_file).upper() != prefix.upper():
                continue
            try:
                metadata = self.parse_heat_load_metadata(heat_file)
            except ValueError:
                continue
            if metadata["wavelength"].lower() == wave_label.lower():
                matched.append(heat_file)
        return matched

    def remove_def_cache_result_index(self, heat_file, result_index):
        metadata = self.parse_heat_load_metadata(heat_file)
        target_root = os.path.join(
            self.project_root,
            "out",
            "def_cache",
            metadata["mirror_name"],
            metadata["frequency"],
            metadata["wavelength"],
        )
        counts = {"files": 0, "geometry_rows": 0}
        if not os.path.isdir(target_root):
            return counts

        backup_root = os.path.join(
            self.project_root,
            "out",
            "suspect_rerun_backup",
            time.strftime("%Y%m%d_%H%M%S"),
            metadata["mirror_name"],
            metadata["frequency"],
            metadata["wavelength"],
            f"{int(result_index):03d}",
        )

        for entry in list(os.listdir(target_root)):
            match = RESULT_FILE_RE.match(entry)
            if not match or int(match.group("index")) != int(result_index):
                continue
            entry_path = os.path.join(target_root, entry)
            if os.path.isfile(entry_path):
                os.makedirs(backup_root, exist_ok=True)
                shutil.copy2(entry_path, os.path.join(backup_root, entry))
                os.remove(entry_path)
                counts["files"] += 1

        gp_path = os.path.join(target_root, "GeometryParameters.txt")
        if os.path.isfile(gp_path):
            retained_lines = []
            removed_lines = []
            removed_rows = 0
            with open(gp_path, "r", encoding="utf-8") as file:
                for line in file:
                    parts = line.strip().split()
                    try:
                        line_index = int(parts[0])
                    except (IndexError, ValueError):
                        retained_lines.append(line)
                        continue
                    if line_index == int(result_index):
                        removed_lines.append(line)
                        removed_rows += 1
                        continue
                    retained_lines.append(line)
            if removed_rows:
                os.makedirs(backup_root, exist_ok=True)
                with open(os.path.join(backup_root, "GeometryParameters_removed.txt"), "w", encoding="utf-8") as file:
                    file.writelines(removed_lines)
                with open(gp_path, "w", encoding="utf-8") as file:
                    file.writelines(retained_lines)
                counts["geometry_rows"] += removed_rows
        return counts

    def build_postprocess_suspect_rerun_tasks(self):
        output_root = self.post_output_root_var.get().strip()
        if not output_root or not os.path.isdir(output_root):
            raise ValueError("后处理输出目录不存在。")

        self.refresh_file_lists()
        manifest_paths = sorted(
            [
                os.path.join(root, name)
                for root, _dirs, files in os.walk(output_root)
                for name in files
                if name.endswith("_suspect_rerun_manifest.xlsx")
            ],
            key=self.natural_sort_key,
        )
        if not manifest_paths:
            return [], [], {"files": 0, "geometry_rows": 0}

        grouped = {}
        errors = []
        cleanup_seen = set()
        cleanup_counts = {"files": 0, "geometry_rows": 0}

        for manifest_path in manifest_paths:
            summary_path = manifest_path.replace("_suspect_rerun_manifest.xlsx", ".xlsx")
            if os.path.isfile(summary_path) and os.path.getmtime(manifest_path) < os.path.getmtime(summary_path):
                try:
                    os.remove(manifest_path)
                except OSError:
                    pass
                stale_report_path = summary_path.replace(".xlsx", "_anomaly_report.xlsx")
                if os.path.isfile(stale_report_path) and os.path.getmtime(stale_report_path) < os.path.getmtime(summary_path):
                    try:
                        os.remove(stale_report_path)
                    except OSError:
                        pass
                continue
            try:
                frame = pd.read_excel(manifest_path, engine="openpyxl")
            except Exception as exc:
                errors.append(f"{os.path.basename(manifest_path)} 读取失败: {exc}")
                continue
            for row_index, row in frame.iterrows():
                file_name = str(row.get("File Name", "")).strip()
                parsed = self.parse_suspect_result_name(file_name)
                if not parsed:
                    errors.append(f"{os.path.basename(manifest_path)} 第 {row_index + 2} 行文件名无法解析: {file_name}")
                    continue

                prefix = str(row.get("Mirror", "") or parsed["prefix"]).strip().split()[0].upper()
                wave_label = self.format_wave_label(row.get("Wave (nm)")) or parsed["wave_label"]
                try:
                    ofhc_mm = float(row.get("OFHC Length (mm)"))
                except (TypeError, ValueError):
                    ofhc_mm = parsed["scan_mm"]

                geometry_name = self.find_geometry_for_ofhc_mm(prefix, ofhc_mm)
                if not geometry_name:
                    errors.append(f"{prefix} {ofhc_mm:g} mm 未找到对应几何模型。")
                    continue

                heat_loads = self.find_heat_loads_for_wave(prefix, wave_label)
                if not heat_loads:
                    errors.append(f"{prefix} {wave_label} 未找到对应热载荷文件。")
                    continue

                for heat_file in heat_loads:
                    cleanup_key = (heat_file, parsed["result_index"])
                    if cleanup_key not in cleanup_seen:
                        cleanup_seen.add(cleanup_key)
                        counts = self.remove_def_cache_result_index(heat_file, parsed["result_index"])
                        cleanup_counts["files"] += counts["files"]
                        cleanup_counts["geometry_rows"] += counts["geometry_rows"]
                    group_key = (prefix, heat_file)
                    group = grouped.setdefault(
                        group_key,
                        {
                            "prefix": prefix,
                            "heat_file": heat_file,
                            "geometries": set(),
                        },
                    )
                    group["geometries"].add(geometry_name)

        tasks = []
        for (prefix, heat_file), group in sorted(grouped.items(), key=lambda item: (item[0][0], self.natural_sort_key(item[0][1]))):
            full_geometries = list(self.model_groups.get(prefix, []))
            selected_geometries = [name for name in full_geometries if name in group["geometries"]]
            if not selected_geometries:
                continue
            tasks.append(
                {
                    "name": f"{prefix} 疑似点补跑 {os.path.basename(heat_file)} ({len(selected_geometries)} geoms)",
                    "prefix": prefix,
                    "colling_type": self.prefix_model_type(prefix),
                    "geometries": selected_geometries,
                    "task_geometries": full_geometries,
                    "heat_loads": [heat_file],
                    "simulation_override": json.loads(json.dumps(self.mirror_overrides.get(prefix, {}))),
                }
            )

        return tasks, errors, cleanup_counts

    def rerun_postprocess_suspects(self):
        try:
            tasks, errors, cleanup_counts = self.build_postprocess_suspect_rerun_tasks()
        except Exception as exc:
            messagebox.showerror("Error", f"生成疑似点补跑任务失败: {exc}")
            return

        if errors:
            for error in errors:
                self.append_log(f"疑似点补跑清单警告: {error}")
                self.append_post_output(f"疑似点补跑清单警告: {error}")

        if not tasks:
            messagebox.showwarning("Warning", "没有找到可补跑的疑似点。请先运行后处理生成补跑清单。")
            return

        existing_count = len(self.run_queue)
        added_count = 0
        for task in tasks:
            if self.queue_contains(task):
                continue
            self.run_queue.append(task)
            added_count += 1

        self.update_queue_display()
        self.notebook.select(self.simulation_tab)
        self.append_log(
            f"已生成疑似点补跑任务 {len(tasks)} 个，新增入队 {added_count} 个；"
            f"已删除旧 def_cache path/face {cleanup_counts['files']} 个、GeometryParameters 行 {cleanup_counts['geometry_rows']} 行。"
        )

        if added_count == 0:
            messagebox.showinfo("Info", "疑似点补跑任务已在仿真队列中。")
            return

        should_run = existing_count == 0
        if existing_count:
            should_run = messagebox.askyesno(
                "补跑疑似点",
                f"当前仿真队列已有 {existing_count} 个任务，已追加 {added_count} 个补跑任务。\n是否现在运行整个队列？",
            )
        if should_run:
            self.pending_postprocess_after_suspect_rerun = True
            self.run_simulation_queue()
        else:
            messagebox.showinfo("Info", "疑似点补跑任务已加入仿真队列，可手动点击“运行全部任务”。")

    def run_postprocess_bundle(self, log_callback, show_empty_log=True):
        result = bundle_postprocess_artifacts(
            source_root=self.post_output_root_var.get().strip(),
            export_root=self.post_bundle_output_root_var.get().strip(),
            log_callback=log_callback,
        )
        if result["copied_count"] == 0 and show_empty_log:
            log_callback("No images or Excel files were found to bundle.")
        return result

    def bundle_postprocess_outputs(self):
        if not self.post_output_root_var.get().strip():
            messagebox.showwarning("Warning", "请先设置后处理输出目录。")
            return
        if not self.post_bundle_output_root_var.get().strip():
            messagebox.showwarning("Warning", "请先设置打包输出目录。")
            return

        self.save_postprocess_path_settings()
        self.set_busy(True)
        self.set_progress(0)
        self.set_status("Bundling postprocess outputs...")
        self.append_log("开始整理图片和 Excel。")
        self.append_post_output("开始整理图片和 Excel。")
        threading.Thread(
            target=self._bundle_postprocess_outputs_thread,
            daemon=True,
        ).start()

    def _bundle_postprocess_outputs_thread(self):
        success = False

        def log_both(message):
            self.append_log(message)
            self.append_post_output(message)

        try:
            result = self.run_postprocess_bundle(log_both)
            self.set_status("Bundle completed.")
            self.set_progress(100)
            success = True
            if result["copied_count"] == 0:
                self.root.after(0, lambda: messagebox.showinfo("Done", "未找到可整理的图片或 Excel 文件。"))
            else:
                self.root.after(
                    0,
                    lambda path=str(result["zip_path"]): messagebox.showinfo(
                        "Done",
                        f"整理完成，压缩包已生成：\n{path}",
                    ),
                )
        except Exception as exc:
            log_both(f"整理图片和 Excel 失败: {exc}")
            self.set_status("Bundle failed.")
            self.root.after(0, lambda msg=str(exc): messagebox.showerror("Error", msg))
        finally:
            if not success:
                self.set_progress(0)
            self.set_busy(False)

    def run_postprocess(self):
        try:
            mirror_length = float(self.post_mirror_length_var.get())
            footprint_scale = float(self.post_footprint_scale_var.get())
            dpi = int(float(self.post_dpi_var.get()))
        except ValueError:
            messagebox.showerror("Error", "镜长、Footprint scale 和 DPI 必须是数字。")
            return

        if not any([self.post_collect_var.get(), self.post_process_var.get(), self.post_plot_var.get()]):
            messagebox.showwarning("Warning", "至少选择一个后处理步骤。")
            return

        if self.post_process_var.get() and not self.post_thermal_param_var.get().strip():
            messagebox.showwarning("Warning", "统计指标需要选择热参数 Excel。")
            return

        self.save_postprocess_path_settings()
        self.set_busy(True)
        self.set_progress(0)
        self.set_status("Running postprocess...")
        self.append_log("开始数据后处理。")
        self.append_post_output("开始数据后处理。")
        threading.Thread(
            target=self._run_postprocess_thread,
            args=(mirror_length, footprint_scale, dpi),
            daemon=True,
        ).start()

    def _run_postprocess_thread_legacy(self, mirror_length, footprint_scale, dpi):
        success = False

        def log_both(message):
            self.append_log(message)
            self.append_post_output(message)

        try:
            result = run_postprocess_pipeline(
                source_root=self.post_source_root_var.get().strip(),
                output_root=self.post_output_root_var.get().strip(),
                thermal_param_file=self.post_thermal_param_var.get().strip(),
                mirror_length_mm=mirror_length,
                footprint_scale=footprint_scale,
                run_collect=self.post_collect_var.get(),
                run_process=self.post_process_var.get(),
                run_plot=self.post_plot_var.get(),
                overwrite_files=self.post_overwrite_var.get(),
                dpi=dpi,
                log_callback=log_both,
            )
            summary_count = len(result["summaries"])
            plot_count = len(result["plots"])
            anomaly_count = len(result.get("anomaly_reports", []))
            manifest_count = len(result.get("rerun_manifests", []))
            log_both(
                f"后处理完成：summary {summary_count} 个，plot {plot_count} 张，"
                f"异常报告 {anomaly_count} 个，补跑清单 {manifest_count} 个。"
            )
            bundle_result = None
            if self.post_bundle_after_var.get():
                self.set_status("Bundling postprocess outputs...")
                bundle_result = self.run_postprocess_bundle(log_both, show_empty_log=False)
                if bundle_result["copied_count"] == 0:
                    log_both("No images or Excel files were found to bundle after postprocess.")
            self.set_status("Postprocess completed.")
            self.set_progress(100)
            success = True
            self.root.after(0, lambda: messagebox.showinfo("Done", "数据后处理完成。"))
        except Exception as exc:
            log_both(f"数据后处理失败: {exc}")
            self.set_status("Postprocess failed.")
            self.root.after(0, lambda msg=str(exc): messagebox.showerror("Error", msg))
        finally:
            if not success:
                self.set_progress(0)
            self.set_busy(False)

    def _run_postprocess_thread(self, mirror_length, footprint_scale, dpi):
        success = False

        def log_both(message):
            self.append_log(message)
            self.append_post_output(message)

        try:
            result = run_postprocess_pipeline(
                source_root=self.post_source_root_var.get().strip(),
                output_root=self.post_output_root_var.get().strip(),
                thermal_param_file=self.post_thermal_param_var.get().strip(),
                mirror_length_mm=mirror_length,
                footprint_scale=footprint_scale,
                run_collect=self.post_collect_var.get(),
                run_process=self.post_process_var.get(),
                run_plot=self.post_plot_var.get(),
                overwrite_files=self.post_overwrite_var.get(),
                dpi=dpi,
                log_callback=log_both,
            )
            summary_count = len(result["summaries"])
            plot_count = len(result["plots"])
            anomaly_count = len(result.get("anomaly_reports", []))
            manifest_count = len(result.get("rerun_manifests", []))
            log_both(
                f"后处理完成：summary {summary_count} 个，plot {plot_count} 张，"
                f"异常报告 {anomaly_count} 个，补跑清单 {manifest_count} 个。"
            )

            bundle_result = None
            if self.post_bundle_after_var.get():
                self.set_status("Bundling postprocess outputs...")
                bundle_result = self.run_postprocess_bundle(log_both, show_empty_log=False)
                if bundle_result["copied_count"] == 0:
                    log_both("No images or Excel files were found to bundle after postprocess.")

            self.set_status("Postprocess completed.")
            self.set_progress(100)
            success = True
            if bundle_result and bundle_result["copied_count"] > 0:
                self.root.after(
                    0,
                    lambda path=str(bundle_result["zip_path"]): messagebox.showinfo(
                        "Done",
                        f"数据后处理完成，并已生成打包压缩文件：\n{path}",
                    ),
                )
            else:
                self.root.after(0, lambda: messagebox.showinfo("Done", "数据后处理完成。"))
        except Exception as exc:
            log_both(f"数据后处理失败: {exc}")
            self.set_status("Postprocess failed.")
            self.root.after(0, lambda msg=str(exc): messagebox.showerror("Error", msg))
        finally:
            if not success:
                self.set_progress(0)
            self.set_busy(False)

    def setup_status_panel(self):
        status_frame = ttk.Frame(self.main_pane, padding=(8, 0, 8, 8))
        self.main_pane.add(status_frame, weight=1)
        self.status_panel = status_frame

        header = ttk.Frame(status_frame)
        header.pack(fill=tk.X, pady=(0, 5))
        ttk.Label(header, textvariable=self.status_var, style="Status.TLabel").pack(side=tk.LEFT)
        ttk.Progressbar(
            header,
            variable=self.progress_var,
            maximum=100,
            mode="determinate",
            length=260,
        ).pack(side=tk.RIGHT)

        log_frame = ttk.LabelFrame(status_frame, text="运行日志", padding="6")
        log_frame.pack(fill=tk.BOTH, expand=True)
        log_frame.pack_propagate(False)
        self.log_text = scrolledtext.ScrolledText(log_frame, height=10, state=tk.DISABLED)
        self.log_text.pack(fill=tk.BOTH, expand=True)

    def on_global_mousewheel(self, event):
        if not hasattr(self, "notebook") or not hasattr(self, "modeling_canvas"):
            return
        if self.notebook.select() != str(self.modeling_tab):
            return
        if not self.is_widget_descendant(event.widget, self.modeling_tab):
            return

        if event.delta:
            steps = int(-event.delta / 120)
            if steps == 0:
                steps = -1 if event.delta > 0 else 1
        elif getattr(event, "num", None) == 4:
            steps = -1
        elif getattr(event, "num", None) == 5:
            steps = 1
        else:
            return

        self.modeling_canvas.yview_scroll(steps, "units")
        return "break"

    def on_root_configure(self, _event=None):
        self.schedule_layout_refresh()

    def on_simulation_tab_configure(self, _event=None):
        self.schedule_layout_refresh()

    def schedule_layout_refresh(self):
        if self._layout_after_id is not None:
            try:
                self.root.after_cancel(self._layout_after_id)
            except tk.TclError:
                pass
        self._layout_after_id = self.root.after(60, self.refresh_responsive_layout)

    def refresh_responsive_layout(self):
        self._layout_after_id = None

        try:
            if hasattr(self, "modeling_dashboard_pane"):
                width = self.modeling_dashboard_pane.winfo_width()
                if width > 500:
                    queue_width = max(420, min(620, int(width * 0.34)))
                    self.modeling_dashboard_pane.sashpos(0, max(520, width - queue_width))
        except tk.TclError:
            pass

        try:
            if hasattr(self, "sim_params_pane"):
                width = self.sim_params_pane.winfo_width()
                if width > 200:
                    if width >= 1600:
                        split = int(width * 0.63)
                    elif width >= 1280:
                        split = int(width * 0.60)
                    else:
                        split = int(width * 0.57)
                    self.sim_params_pane.sashpos(0, max(420, min(split, width - 320)))
        except tk.TclError:
            pass

        try:
            if hasattr(self, "sim_selection_pane"):
                width = self.sim_selection_pane.winfo_width()
                if width > 400:
                    if width >= 1700:
                        ratios = (0.22, 0.22, 0.14, 0.42)
                    elif width >= 1450:
                        ratios = (0.21, 0.21, 0.14, 0.44)
                    else:
                        ratios = (0.19, 0.20, 0.12, 0.49)
                    w1 = max(280, int(width * ratios[0]))
                    w2 = max(300, int(width * ratios[1]))
                    w3 = max(220, int(width * ratios[2]))
                    pos1 = w1
                    pos2 = min(width - 520, w1 + w2)
                    pos3 = min(width - 320, w1 + w2 + w3)
                    self.sim_selection_pane.sashpos(0, pos1)
                    self.sim_selection_pane.sashpos(1, pos2)
                    self.sim_selection_pane.sashpos(2, pos3)
        except tk.TclError:
            pass

        try:
            height = self.main_pane.winfo_height()
            if height > 240:
                status_height = max(200, min(300, int(height * 0.24)))
                notebook_height = max(540, height - status_height)
                self.main_pane.sashpos(0, notebook_height)
                if hasattr(self, "status_panel"):
                    self.status_panel.configure(height=status_height)
        except tk.TclError:
            pass

        try:
            desired_columns = self.get_modeling_group_column_count()
            if getattr(self, "_active_modeling_group_columns", None) != desired_columns:
                self.rebuild_modeling_groups()
        except tk.TclError:
            pass

    def is_widget_descendant(self, widget, ancestor):
        current = widget
        while current is not None:
            if current == ancestor:
                return True
            current = getattr(current, "master", None)
        return False

    def rebuild_modeling_groups(self):
        for widget in self.modeling_groups_container.winfo_children():
            widget.destroy()

        self.model_param_vars = {}
        self.model_group_frames = {}
        column_count = self.get_modeling_group_column_count()
        self._active_modeling_group_columns = column_count

        if column_count == 1:
            column_hosts = [ttk.Frame(self.modeling_groups_container)]
            column_hosts[0].pack(fill=tk.BOTH, expand=True)
        else:
            columns_shell = ttk.Frame(self.modeling_groups_container)
            columns_shell.pack(fill=tk.BOTH, expand=True)
            columns_shell.columnconfigure(0, weight=3)
            columns_shell.columnconfigure(1, weight=2)
            left_host = ttk.Frame(columns_shell)
            right_host = ttk.Frame(columns_shell)
            left_host.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
            right_host.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
            column_hosts = [left_host, right_host]
        preferred_columns = {
            "mirror": 0,
            "copper": 0,
            "optics": 0,
            "hole": 1,
            "inga_slot": 1,
            "side_slot": 1,
            "notch_slot": 1,
        }
        column_loads = [0 for _ in column_hosts]

        active_args = self.current_model_ui_args()
        for group_key, group_title, group_params in MODEL_PARAM_GROUPS:
            visible_params = [param for param in group_params if param in active_args]
            if not visible_params:
                continue

            if len(column_hosts) == 1:
                target_index = 0
            else:
                target_index = preferred_columns.get(group_key, 0)
                if target_index >= len(column_hosts):
                    target_index = column_loads.index(min(column_loads))
            frame = ttk.LabelFrame(column_hosts[target_index], text=self.get_group_title(group_key, group_title), padding="10")
            frame.pack(fill=tk.X, pady=(0, 8), anchor="n")
            self.model_group_frames[group_key] = frame
            column_loads[target_index] += max(1, len(visible_params))

            for param in visible_params:
                self.create_model_param_row(frame, param)
        self.update_model_preview()

    def get_modeling_group_column_count(self):
        width = 0
        try:
            if hasattr(self, "modeling_canvas"):
                width = self.modeling_canvas.winfo_width()
            if width <= 1:
                width = self.modeling_tab.winfo_width()
        except tk.TclError:
            width = 0
        return 2 if width >= 1320 else 1

    def get_group_title(self, group_key, default_title):
        model_name = self.model_var.get()
        if group_key == "inga_slot":
            return "铟镓槽参数"
        if group_key == "notch_slot":
            return "notch 槽参数"
        if group_key == "side_slot":
            return "IN 1 侧槽参数" if model_name == "IN 1" else default_title
        return default_title

    def create_model_param_row(self, parent, param):
        allow_range = self.param_supports_range(param)
        is_boolean_choice = param in BOOLEAN_CHOICE_PARAMS
        customizable = param not in REQUIRED_MODEL_PARAMS
        default_value = DEFAULT_MODEL_VALUES.get(param, "")

        row = ttk.Frame(parent)
        row.pack(fill=tk.X, pady=3)
        ttk.Label(row, text=self.model_param_label(param), width=24).pack(side=tk.LEFT)

        custom_var = tk.BooleanVar(value=(param in {"kaicao", "notch_enabled"}) or not customizable)
        custom_check = None
        if customizable:
            custom_check = ttk.Checkbutton(
                row,
                text="自定义",
                variable=custom_var,
                command=lambda p=param: self.on_model_custom_toggle(p),
            )
            custom_check.pack(side=tk.LEFT, padx=(0, 8))
        else:
            ttk.Label(row, text="必填", width=6).pack(side=tk.LEFT, padx=(0, 8))

        mode_var = tk.BooleanVar(value=False)
        mode_check = None
        if allow_range:
            mode_check = ttk.Checkbutton(
                row,
                text="范围",
                variable=mode_var,
                command=lambda p=param: self.toggle_param_mode(self.model_param_vars, p),
            )
            mode_check.pack(side=tk.LEFT, padx=(0, 8))
        else:
            ttk.Label(row, text="", width=6).pack(side=tk.LEFT, padx=(0, 8))

        input_frame = ttk.Frame(row)
        input_frame.pack(side=tk.LEFT, fill=tk.X, expand=True)

        single_var = tk.StringVar(value="")
        start_var = tk.StringVar(value="")
        end_var = tk.StringVar(value="")
        step_var = tk.StringVar(value="")

        single_frame = ttk.Frame(input_frame)
        if is_boolean_choice:
            single_entry = ttk.Combobox(single_frame, textvariable=single_var, values=("yes", "no"), state="readonly", width=8)
        else:
            single_entry = ttk.Entry(single_frame, textvariable=single_var, width=12)
        single_entry.pack(side=tk.LEFT)

        range_frame = ttk.Frame(input_frame)
        ttk.Label(range_frame, text="Start").pack(side=tk.LEFT)
        start_entry = ttk.Entry(range_frame, textvariable=start_var, width=7)
        start_entry.pack(side=tk.LEFT)
        ttk.Label(range_frame, text="End").pack(side=tk.LEFT, padx=(6, 0))
        end_entry = ttk.Entry(range_frame, textvariable=end_var, width=7)
        end_entry.pack(side=tk.LEFT)
        ttk.Label(range_frame, text="Step").pack(side=tk.LEFT, padx=(6, 0))
        step_entry = ttk.Entry(range_frame, textvariable=step_var, width=7)
        step_entry.pack(side=tk.LEFT)

        single_frame.pack(side=tk.LEFT)
        range_frame.pack_forget()

        self.model_param_vars[param] = {
            "param": param,
            "row": row,
            "allow_range": allow_range,
            "customizable": customizable,
            "custom": custom_var,
            "custom_check": custom_check,
            "mode": mode_var,
            "mode_check": mode_check,
            "single": single_var,
            "start": start_var,
            "end": end_var,
            "step": step_var,
            "frame_single": single_frame,
            "frame_range": range_frame,
            "single_entry": single_entry,
            "range_entries": [start_entry, end_entry, step_entry],
            "default_value": default_value,
            "is_boolean_choice": is_boolean_choice,
        }

        callback = lambda *_args, p=param: self.on_model_param_value_change(p)
        for variable in (custom_var, mode_var, single_var, start_var, end_var, step_var):
            variable.trace_add("write", callback)

    def create_param_fields(self, parent, params, target_dict):
        for widget in parent.winfo_children():
            widget.destroy()

        for param in params:
            allow_range = self.param_supports_range(param)
            row = ttk.Frame(parent)
            row.pack(fill=tk.X, pady=3)
            row.columnconfigure(2, weight=1)
            ttk.Label(
                row,
                text=self.LABEL_MAP.get(param, param),
                wraplength=220,
                justify=tk.LEFT,
            ).grid(row=0, column=0, sticky="w", padx=(0, 8))

            mode_var = tk.BooleanVar(value=False)
            single_var = tk.StringVar(value="")
            start_var = tk.StringVar(value="")
            end_var = tk.StringVar(value="")
            step_var = tk.StringVar(value="")

            target_dict[param] = {
                "row": row,
                "allow_range": allow_range,
                "mode": mode_var,
                "single": single_var,
                "start": start_var,
                "end": end_var,
                "step": step_var,
            }

            if target_dict is self.sim_param_vars:
                callback = lambda *_args: self.update_simulation_case_summary()
                for variable in (mode_var, single_var, start_var, end_var, step_var):
                    variable.trace_add("write", callback)

            if allow_range:
                ttk.Checkbutton(
                    row,
                    text="范围",
                    variable=mode_var,
                    command=lambda p=param, store=target_dict: self.toggle_param_mode(store, p),
                ).grid(row=0, column=1, sticky="w", padx=(0, 8))
            else:
                ttk.Label(row, text="").grid(row=0, column=1, sticky="w", padx=(0, 8))

            input_frame = ttk.Frame(row)
            input_frame.grid(row=0, column=2, sticky="ew")

            single_frame = ttk.Frame(input_frame)
            ttk.Entry(single_frame, textvariable=single_var, width=12).pack(side=tk.LEFT)
            target_dict[param]["frame_single"] = single_frame

            range_frame = ttk.Frame(input_frame)
            ttk.Label(range_frame, text="Start").pack(side=tk.LEFT)
            ttk.Entry(range_frame, textvariable=start_var, width=7).pack(side=tk.LEFT)
            ttk.Label(range_frame, text="End").pack(side=tk.LEFT, padx=(5, 0))
            ttk.Entry(range_frame, textvariable=end_var, width=7).pack(side=tk.LEFT)
            ttk.Label(range_frame, text="Step").pack(side=tk.LEFT, padx=(5, 0))
            ttk.Entry(range_frame, textvariable=step_var, width=7).pack(side=tk.LEFT)
            target_dict[param]["frame_range"] = range_frame

            single_frame.pack(side=tk.LEFT)
            range_frame.pack_forget()

    def param_supports_range(self, param):
        return param not in STRING_ONLY_PARAMS and param not in SIMULATION_SINGLE_PARAMS

    def current_model_definition(self):
        return MODEL_DEFINITIONS.get(self.model_var.get(), {})

    def current_model_ui_args(self):
        model_def = self.current_model_definition()
        return model_def.get("ui_args", model_def.get("args", []))

    def model_definition_for_type(self, model_type):
        return MODEL_DEFINITIONS.get(model_type, {})

    def current_simulation_model_type(self):
        prefix = (self.sim_group_var.get() or self.override_prefix_var.get()).strip() if hasattr(self, "sim_group_var") else ""
        return self.prefix_model_type(prefix)

    def is_simulation_param_active(self, param):
        model_def = self.model_definition_for_type(self.current_simulation_model_type())
        if param == "conv_side":
            return bool(model_def.get("uses_side_convection"))
        if param == "ns_inga(mm)":
            return bool(model_def.get("uses_inga_mesh"))
        return True

    def refresh_simulation_param_visibility(self):
        for param, data in self.sim_param_vars.items():
            row = data.get("row")
            if row is None:
                continue
            active = self.is_simulation_param_active(param)
            if active and not row.winfo_manager():
                row.pack(fill=tk.X, pady=3)
            elif not active and row.winfo_manager():
                row.pack_forget()
        self.update_simulation_case_summary()

    def toggle_param_mode(self, store, param):
        if param not in store:
            return
        data = store[param]
        if not data["allow_range"]:
            return
        if data["mode"].get():
            data["frame_single"].pack_forget()
            data["frame_range"].pack(side=tk.LEFT)
        else:
            data["frame_range"].pack_forget()
            data["frame_single"].pack(side=tk.LEFT)
        if store is self.sim_param_vars:
            self.update_simulation_case_summary()

    def on_model_custom_toggle(self, param):
        if self._suspend_model_callbacks:
            return
        self.apply_model_row_state(param)
        self.update_dependent_model_defaults()
        self.refresh_model_param_visibility()
        self.update_modeling_case_summary()

    def on_model_param_value_change(self, param):
        if self._suspend_model_callbacks:
            return
        if param in {"l", "b", "l_optics", "b_optics"}:
            self.update_dependent_model_defaults()
        self.update_modeling_case_summary()

    def apply_model_row_state(self, param):
        data = self.model_param_vars[param]
        custom_enabled = True if not data["customizable"] else data["custom"].get()
        if data.get("is_boolean_choice"):
            entry_state = "readonly" if custom_enabled else tk.DISABLED
        else:
            entry_state = tk.NORMAL if custom_enabled else tk.DISABLED
        data["single_entry"].configure(state=entry_state)
        for widget in data["range_entries"]:
            widget.configure(state=entry_state)

        if data["mode_check"] is not None:
            data["mode_check"].configure(state=tk.NORMAL if custom_enabled else tk.DISABLED)

        if not custom_enabled:
            self.apply_default_value_to_model_param(param)
            data["mode"].set(False)

        self.toggle_param_mode(self.model_param_vars, param)

    def compute_optics_default(self, param):
        if param == "l_optics":
            mirror_length = max(float(self.get_model_param_value("l", DEFAULT_MODEL_VALUES["l"])), 0.001)
            return max(mirror_length - 0.02, 0.001)
        if param == "b_optics":
            mirror_width = max(float(self.get_model_param_value("b", DEFAULT_MODEL_VALUES["b"])), 0.001)
            return max(mirror_width - 0.002, 0.001)
        return DEFAULT_MODEL_VALUES.get(param, "")

    def get_model_default_value(self, param):
        if param in {"l_optics", "b_optics"}:
            return self.compute_optics_default(param)
        return DEFAULT_MODEL_VALUES.get(param, "")

    def update_dependent_model_defaults(self):
        with self.suspend_model_callbacks():
            for param in ("l_optics", "b_optics"):
                data = self.model_param_vars.get(param)
                if not data:
                    continue
                data["default_value"] = self.get_model_default_value(param)
                if data["customizable"] and not data["custom"].get():
                    self.apply_default_value_to_model_param(param)

    def apply_default_value_to_model_param(self, param):
        data = self.model_param_vars[param]
        default_value = self.get_model_default_value(param)
        data["default_value"] = default_value
        if data["allow_range"]:
            display = self.format_model_display_value(param, default_value)
            data["single"].set(display)
            data["start"].set(display)
            data["end"].set(display)
            data["step"].set("0")
        else:
            data["single"].set(self.format_model_display_value(param, default_value))

    def refresh_model_param_visibility(self):
        hide_defaults = self.hide_default_model_params_var.get()
        for data in self.model_param_vars.values():
            row = data["row"]
            param = data.get("param")
            should_hide = (
                data["customizable"]
                and (not data["custom"].get())
                and hide_defaults
                and param not in ALWAYS_VISIBLE_MODEL_PARAMS
            )
            if should_hide:
                row.pack_forget()
            elif not row.winfo_manager():
                row.pack(fill=tk.X, pady=3)

    def on_model_change(self, event=None):
        if not self.model_var.get():
            return
        with self.suspend_model_callbacks():
            self.rebuild_modeling_groups()
            self.update_model_param_values_from_config()
            self.update_dependent_model_defaults()
        self.refresh_model_param_visibility()
        self.update_modeling_case_summary()
        self.refresh_simulation_param_visibility()

    def reload_config_from_files(self, log_message=True):
        self.config.reload()

        selected_model = self.config.get("colling_type", list(MODEL_DEFINITIONS.keys())[0])
        if selected_model not in MODEL_DEFINITIONS:
            selected_model = list(MODEL_DEFINITIONS.keys())[0]

        with self.suspend_model_callbacks():
            self.model_combo.set(selected_model)
            self.prefix_var.set(str(self.config.get("geometry", DEFAULT_MODEL_VALUES["geometry"])))
            self.model_parallel_var.set(str(self.config.get("model_parallel_workers", self.config.num_cores)))
            self.on_model_change()
        self.update_param_values_from_config(self.sim_param_vars)
        self.num_cores_var.set(str(self.config.num_cores))
        self.post_source_root_var.set(
            str(self.config.get("post_source_root", self.post_source_root_var.get()) or self.post_source_root_var.get())
        )
        self.post_output_root_var.set(
            str(self.config.get("post_output_root", self.post_output_root_var.get()) or self.post_output_root_var.get())
        )
        self.post_bundle_output_root_var.set(
            str(
                self.config.get("post_bundle_output_root", self.post_bundle_output_root_var.get())
                or self.post_bundle_output_root_var.get()
            )
        )
        self.post_thermal_param_var.set(
            str(
                self.config.get("post_thermal_param_file", self.post_thermal_param_var.get())
                or self.post_thermal_param_var.get()
            )
        )
        self.refresh_file_lists()
        self.update_modeling_case_summary()
        self.update_simulation_case_summary()

        if log_message:
            self.append_log("已从参数文件刷新界面。")
            self.set_status("Parameters reloaded.")

    def estimate_model_combo_count(self):
        total = 1
        for param, data in self.model_param_vars.items():
            if data["customizable"] and not data["custom"].get():
                continue

            if data["allow_range"] and data["mode"].get():
                start = float(data["start"].get())
                end = float(data["end"].get())
                step = float(data["step"].get())
                self.validate_range_values(param, start, end, step)
                total *= self.estimate_range_count(start, end, step)
            else:
                raw_value = data["single"].get().strip()
                if not raw_value and not (data["customizable"] and not data["custom"].get()):
                    return 0
        return total

    def update_modeling_case_summary(self):
        try:
            total = self.estimate_model_combo_count()
            self.model_case_summary_var.set(f"预计生成模型数量: {total}")
        except ValueError:
            self.model_case_summary_var.set("预计生成模型数量: 参数未填写完整")
        self.update_model_preview()

    def get_model_param_value(self, param, fallback=None):
        if param in self.model_param_vars:
            data = self.model_param_vars[param]
            if data["customizable"] and not data["custom"].get():
                return self.get_model_default_value(param)
            raw_value = data["start"].get().strip() if data["allow_range"] and data["mode"].get() else data["single"].get().strip()
            if raw_value:
                return self.model_display_to_internal(param, self.parse_numeric_or_string(raw_value))
            return self.get_model_default_value(param)
        if fallback is not None:
            return fallback
        return self.get_model_default_value(param)

    def update_model_preview(self):
        if not getattr(self, "model_preview_canvas", None):
            return

        canvas = self.model_preview_canvas
        canvas.delete("all")
        canvas.update_idletasks()
        width = max(int(canvas.winfo_width()), int(canvas.cget("width")))
        height = max(int(canvas.winfo_height()), int(canvas.cget("height")))
        model_def = self.current_model_definition()
        preview = model_def.get("preview", {})
        model_name = self.model_var.get() or "-"

        mirror_length = max(float(self.get_model_param_value("l", 1.0)), 0.001)
        mirror_width = max(float(self.get_model_param_value("b", 0.05)), 0.001)
        mirror_thickness = max(float(self.get_model_param_value("t", 0.03)), 0.001)
        optics_length = float(self.get_model_param_value("l_optics", max(mirror_length - 0.02, 0.001)))
        optics_width = max(float(self.get_model_param_value("b_optics", max(mirror_width - 0.002, 0.001))), 0.001)
        optics_ratio = max(0.3, min(0.92, optics_length / mirror_length))
        optics_width_ratio = max(0.16, min(0.72, optics_width / mirror_width))
        side_slot_enabled = str(self.get_model_param_value("kaicao", "no")).lower() == "yes"
        notch_enabled = str(self.get_model_param_value("notch_enabled", "no")).lower() == "yes"
        has_inga_slot = any(key in self.current_model_ui_args() for key in ("inga_opt", "l_ingac", "kuan_ingac"))

        canvas.create_rectangle(1, 1, width - 1, height - 1, outline="#D9D9D9")

        margin = 16
        gap = 20
        panel_width = (width - margin * 2 - gap) / 2
        left_x0 = margin
        left_x1 = left_x0 + panel_width
        right_x0 = left_x1 + gap
        right_x1 = width - margin
        panel_y0 = 34
        panel_y1 = height - 28

        canvas.create_text(left_x0 + 2, 12, text="平面示意", anchor="nw", fill="#000000", font=("Segoe UI", 9, "bold"))
        canvas.create_text(right_x0 + 2, 12, text="侧视截面", anchor="nw", fill="#000000", font=("Segoe UI", 9, "bold"))

        def draw_rect(x0, y0, x1, y1, dashed=False):
            canvas.create_rectangle(x0, y0, x1, y1, outline="#000000", width=2 if not dashed else 1)

        def draw_inner_dashed(x0, y0, x1, y1):
            inner_w = (x1 - x0) * optics_ratio
            inner_h = (y1 - y0) * max(0.24, min(0.52, optics_width_ratio + 0.18))
            inner_x0 = x0 + ((x1 - x0) - inner_w) / 2
            inner_y0 = y0 + ((y1 - y0) - inner_h) / 2
            draw_rect(inner_x0, inner_y0, inner_x0 + inner_w, inner_y0 + inner_h, dashed=True)

        def draw_plan_view():
            avail_w = left_x1 - left_x0 - 48
            avail_h = panel_y1 - panel_y0 - 72
            body_ratio = mirror_length / mirror_width
            body_w = avail_w
            body_h = max(48, body_w / body_ratio)
            if body_h > avail_h:
                body_h = avail_h
                body_w = min(avail_w, body_h * body_ratio)

            body_x0 = left_x0 + 24 + (avail_w - body_w) / 2
            body_x1 = body_x0 + body_w
            body_y0 = panel_y0 + 38 + (avail_h - body_h) / 2
            body_y1 = body_y0 + body_h
            draw_rect(body_x0, body_y0, body_x1, body_y1)
            draw_inner_dashed(body_x0, body_y0, body_x1, body_y1)

            if model_name == "IN 1":
                tab_w = (body_x1 - body_x0) * 0.34
                tab_x0 = body_x0 + ((body_x1 - body_x0) - tab_w) / 2
                draw_rect(tab_x0, body_y0 - 24, tab_x0 + tab_w, body_y0)
                draw_rect(tab_x0, body_y1, tab_x0 + tab_w, body_y1 + 24)
            elif model_name == "INGA 1":
                tab_w = (body_x1 - body_x0) * 0.34
                tab_x0 = body_x0 + ((body_x1 - body_x0) - tab_w) / 2
                draw_rect(tab_x0, body_y0 - 24, tab_x0 + tab_w, body_y0)
            else:
                tab_w = (body_x1 - body_x0) * 0.12
                tab_gap = (body_x1 - body_x0 - 3 * tab_w) / 4
                for idx in range(3):
                    tab_x0 = body_x0 + tab_gap * (idx + 1) + tab_w * idx
                    draw_rect(tab_x0, body_y0 - 20, tab_x0 + tab_w, body_y0)

        def draw_section_shape(x0, y0, x1, y1, with_mouths=False):
            if not with_mouths:
                draw_rect(x0, y0, x1, y1)
                return
            mouth_depth = (x1 - x0) * 0.18
            top_flange_h = (y1 - y0) * 0.16
            neck_h = (y1 - y0) * 0.2
            mid_y0 = y0 + top_flange_h
            mid_y1 = mid_y0 + neck_h
            draw_rect(x0, y0, x1, mid_y0)
            draw_rect(x0 + mouth_depth, mid_y0, x1 - mouth_depth, mid_y1)
            draw_rect(x0, mid_y1, x1, y1)

        def draw_section_view():
            avail_w = right_x1 - right_x0 - 40
            avail_h = panel_y1 - panel_y0 - 72
            body_ratio = mirror_width / mirror_thickness
            shape_w = min(avail_w, avail_h * body_ratio)
            shape_h = max(56, shape_w / body_ratio)
            if shape_h > avail_h:
                shape_h = avail_h
                shape_w = max(56, shape_h * body_ratio)

            shape_x0 = right_x0 + 20 + (avail_w - shape_w) / 2
            shape_y0 = panel_y0 + 38 + (avail_h - shape_h) / 2
            shape_x1 = shape_x0 + shape_w
            shape_y1 = shape_y0 + shape_h

            with_mouths = has_inga_slot or notch_enabled or side_slot_enabled
            draw_section_shape(shape_x0, shape_y0, shape_x1, shape_y1, with_mouths=with_mouths)

            if with_mouths:
                top_cut_y0 = shape_y0 + 16
                top_cut_y1 = top_cut_y0 + 12

        draw_plan_view()
        draw_section_view()
        canvas.create_text(width / 2, height - 8, text=model_name, fill="#000000", font=("Segoe UI", 9, "bold"))

    def update_model_param_values_from_config(self):
        with self.suspend_model_callbacks():
            for param, data in self.model_param_vars.items():
                value = self.config.get(param)
                if value is None:
                    if data["customizable"]:
                        data["custom"].set(param in {"kaicao", "notch_enabled"})
                    self.apply_default_value_to_model_param(param)
                    self.apply_model_row_state(param)
                    continue

                if data["customizable"]:
                    data["custom"].set(True)

                if data["allow_range"] and isinstance(value, list) and len(value) >= 3:
                    start, end, step = value[:3]
                    is_range = not (float(step) == 0 and float(start) == float(end))
                    data["mode"].set(is_range)
                    data["start"].set(self.format_model_display_value(param, start))
                    data["end"].set(self.format_model_display_value(param, end))
                    data["step"].set(self.format_model_display_value(param, step))
                    data["single"].set(self.format_model_display_value(param, start))
                elif isinstance(value, list) and value:
                    data["mode"].set(False)
                    data["single"].set(self.format_model_display_value(param, value[0]))
                else:
                    data["mode"].set(False)
                    data["single"].set(self.format_model_display_value(param, value))

                self.apply_model_row_state(param)

    def update_param_values_from_config(self, store):
        for param, data in store.items():
            value = self.config.get(param)
            if value is None:
                continue

            if data["allow_range"] and isinstance(value, list) and len(value) >= 3:
                start, end, step = value[:3]
                is_range = not (float(step) == 0 and float(start) == float(end))
                data["mode"].set(is_range)
                data["start"].set(self.format_display_value(start))
                data["end"].set(self.format_display_value(end))
                data["step"].set(self.format_display_value(step))
                data["single"].set(self.format_display_value(start))
            elif isinstance(value, list) and value:
                data["mode"].set(False)
                data["single"].set(self.format_display_value(value[0]))
            else:
                data["mode"].set(False)
                data["single"].set(self.format_display_value(value))

            self.toggle_param_mode(store, param)

    def collect_simulation_values(self):
        collected = {}
        for param, data in self.sim_param_vars.items():
            if not self.is_simulation_param_active(param):
                continue
            if data["allow_range"] and data["mode"].get():
                start = float(data["start"].get())
                end = float(data["end"].get())
                step = float(data["step"].get())
                self.validate_range_values(param, start, end, step)
                collected[param] = [start, end, step]
                continue

            raw_value = data["single"].get().strip()
            if not raw_value:
                continue

            if data["allow_range"]:
                parsed = self.parse_numeric_or_string(raw_value)
                collected[param] = [parsed, parsed, 0]
            else:
                collected[param] = self.parse_numeric_or_string(raw_value)
        return collected

    def build_simulation_parameter_snapshot(self):
        snapshot = {}
        for key in SIMULATION_RANGE_PARAMS + SIMULATION_SINGLE_PARAMS:
            value = self.config.get(key)
            if value is None:
                continue
            snapshot[key] = json.loads(json.dumps(value))
        snapshot["num_cores"] = self.config.num_cores
        return snapshot

    def save_modeling_config(self, show_message=True):
        self.config.reload()
        self.config.set("colling_type", self.model_var.get())
        self.config.set("geometry", self.prefix_var.get().strip())
        active_args = set(self.current_model_ui_args())

        try:
            model_parallel_workers = max(1, int(self.model_parallel_var.get()))
            self.config.set("model_parallel_workers", model_parallel_workers)

            for param, data in self.model_param_vars.items():
                if data["customizable"] and not data["custom"].get():
                    self.config.set(param, None)
                    continue

                if data["allow_range"] and data["mode"].get():
                    start = float(data["start"].get())
                    end = float(data["end"].get())
                    step = float(data["step"].get())
                    self.validate_range_values(param, start, end, step)
                    value = self.model_display_to_internal(param, [start, end, step])
                else:
                    raw_value = data["single"].get().strip()
                    parsed_value = self.parse_numeric_or_string(raw_value)
                    parsed_value = self.model_display_to_internal(param, parsed_value)
                    if data["allow_range"]:
                        value = [parsed_value, parsed_value, 0]
                    else:
                        value = parsed_value
                self.config.set(param, value)

            for key in MODELING_PARAMETER_KEYS:
                if key in {"geometry", "colling_type", "material", "model_parallel_workers"}:
                    continue
                if key not in active_args:
                    self.config.set(key, None)

            self.config.save_modeling_parameters()
        except ValueError as exc:
            messagebox.showerror("Error", f"建模参数有误: {exc}")
            return False

        self.append_log("建模参数已保存。")
        self.set_status("Modeling parameters saved.")
        if show_message:
            messagebox.showinfo("Success", "建模参数已保存。")
        return True

    def save_simulation_config(self, show_message=True):
        self.config.reload()
        try:
            self.config.set("num_cores", int(self.num_cores_var.get()))
            for key in SIMULATION_PARAMETER_KEYS:
                if key != "num_cores" and not self.is_simulation_param_active(key):
                    self.config.set(key, None)
            for key, value in self.collect_simulation_values().items():
                self.config.set(key, value)
            self.config.save_simulation_parameters()
        except ValueError as exc:
            messagebox.showerror("Error", f"仿真参数有误: {exc}")
            return False

        self.append_log("仿真参数已保存。")
        self.set_status("Simulation parameters saved.")
        if show_message:
            messagebox.showinfo("Success", "仿真参数已保存。")
        return True

    def refresh_file_lists(self):
        self.model_groups = {}
        self.prefix_model_types = {}
        model_dir = os.path.join(self.project_root, "Files", "Model")
        if os.path.exists(model_dir):
            for file_name in sorted(os.listdir(model_dir), key=self.natural_sort_key):
                if file_name.endswith(".pmdb"):
                    prefix = self.extract_model_prefix(file_name)
                    self.model_groups.setdefault(prefix, []).append(file_name)
        for prefix, files in self.model_groups.items():
            self.prefix_model_types[prefix] = self.infer_model_type_from_files(files)

        prefixes = sorted(self.model_groups.keys(), key=self.natural_sort_key)
        self.sim_group_combo["values"] = prefixes
        if prefixes:
            current = self.sim_group_var.get()
            if current in prefixes:
                self.sim_group_combo.set(current)
            else:
                self.sim_group_combo.current(0)
        else:
            self.sim_group_var.set("")

        heat_dir = os.path.join(self.project_root, "Files", "Heatload")
        self.heat_loads = []
        if os.path.exists(heat_dir):
            self.heat_loads = sorted(
                [name for name in os.listdir(heat_dir) if name.endswith(".txt")],
                key=self.natural_sort_key,
            )

        self.on_sim_group_change()
        self.refresh_override_prefix_options()

    def extract_model_prefix(self, filename):
        return filename.split("_")[0]

    def extract_heatload_prefix(self, filename):
        base_name = os.path.splitext(filename)[0]
        parts = base_name.split("_")
        if len(parts) >= 3:
            return parts[2].split(" ")[0]
        return ""

    def on_sim_group_change(self, event=None):
        prefix = self.sim_group_var.get()
        self.sim_models_listbox.delete(0, tk.END)
        for model_file in self.model_groups.get(prefix, []):
            self.sim_models_listbox.insert(tk.END, model_file)

        self.sim_heat_listbox.delete(0, tk.END)
        for heat_file in self.heat_loads:
            if not prefix or self.extract_heatload_prefix(heat_file) == prefix:
                self.sim_heat_listbox.insert(tk.END, heat_file)
        self.refresh_simulation_param_visibility()
        self.refresh_override_param_visibility(prefix)
        self.update_override_status_display(self.override_prefix_var.get().strip() or prefix)
        self.update_simulation_case_summary()

    def natural_sort_key(self, value):
        parts = re.split(r"(\d+(?:\.\d+)?)", str(value))
        key = []
        for part in parts:
            if not part:
                continue
            try:
                key.append((0, float(part)))
            except ValueError:
                key.append((1, part.lower()))
        return key

    def get_selected_heat_loads(self):
        return [self.sim_heat_listbox.get(index) for index in self.sim_heat_listbox.curselection()]

    def build_queue_task(self, prefix, heat_loads=None):
        if not prefix:
            raise ValueError("请先选择模型前缀。")

        associated_models = self.model_groups.get(prefix, [])
        if not associated_models:
            raise ValueError(f"未找到前缀 {prefix} 对应的模型。")

        selected_heats = heat_loads
        if selected_heats is None:
            selected_heats = [name for name in self.heat_loads if self.extract_heatload_prefix(name) == prefix]

        selected_heats = list(selected_heats)
        if not selected_heats:
            raise ValueError(f"前缀 {prefix} 未匹配到热载荷文件。")

        return {
            "name": f"{prefix} ({len(selected_heats)} loads)",
            "prefix": prefix,
            "colling_type": self.prefix_model_type(prefix),
            "geometries": associated_models,
            "task_geometries": list(associated_models),
            "heat_loads": selected_heats,
            "simulation_override": json.loads(json.dumps(self.mirror_overrides.get(prefix, {}))),
        }

    def clone_simulation_parameter_snapshot(self, snapshot=None):
        source = self.build_simulation_parameter_snapshot() if snapshot is None else snapshot
        return json.loads(json.dumps(source))

    def parse_heat_load_metadata(self, heat_file):
        base_name = os.path.splitext(os.path.basename(heat_file))[0]
        parts = base_name.split("_")
        if len(parts) < 4:
            raise ValueError(f"Invalid heat load filename: {heat_file}")
        return {
            "file": heat_file,
            "basename": os.path.basename(heat_file),
            "wavelength": parts[1],
            "mirror_name": parts[2],
            "frequency": parts[3],
        }

    def task_geometry_order(self, task):
        task_geometries = task.get("task_geometries") or task.get("geometries") or []
        return list(task_geometries)

    def geometry_ofhc_length(self, geometry_name):
        base_name = os.path.splitext(os.path.basename(geometry_name))[0]
        parts = base_name.split("_")
        if len(parts) < 2:
            return None
        model_type = self.prefix_model_type(parts[0])
        model_def = self.model_definition_for_type(model_type)
        arg_keys = model_def.get("args", [])
        if "OFHC_L_mid" not in arg_keys:
            return None
        arg_index = arg_keys.index("OFHC_L_mid")
        arg_values = parts[1:]
        if arg_index >= len(arg_values):
            return None
        try:
            return float(arg_values[arg_index])
        except ValueError:
            return None

    def expected_ofhc_for_result_index(self, geometry_order, combo_count, result_index):
        geometry_idx = (int(result_index) - 1) // max(int(combo_count), 1)
        if geometry_idx < 0 or geometry_idx >= len(geometry_order):
            return None
        return self.geometry_ofhc_length(geometry_order[geometry_idx])

    def result_file_matches_expected_geometry(self, file_name, result_index, geometry_order, combo_count):
        expected_ofhc = self.expected_ofhc_for_result_index(geometry_order, combo_count, result_index)
        if expected_ofhc is None:
            return True
        actual_ofhc = self.result_file_ofhc_length(file_name)
        if actual_ofhc is None:
            return True
        return abs(actual_ofhc - expected_ofhc) <= 1e-9

    def geometry_parameter_line_matches_expected_geometry(self, parts, result_index, geometry_order, combo_count):
        expected_ofhc = self.expected_ofhc_for_result_index(geometry_order, combo_count, result_index)
        if expected_ofhc is None or "OFHC_L_mid" not in GEOMETRY_PARAMETER_VALUE_KEYS:
            return True
        actual_ofhc = self.geometry_parameter_ofhc_length(parts)
        if actual_ofhc is None:
            return True
        return abs(actual_ofhc - expected_ofhc) <= 1e-9

    def result_file_ofhc_length(self, file_name):
        parts = os.path.splitext(os.path.basename(file_name))[0].split("_")
        if len(parts) < 2:
            return None
        try:
            return float(parts[-2])
        except ValueError:
            return None

    def geometry_parameter_ofhc_length(self, parts):
        if "OFHC_L_mid" not in GEOMETRY_PARAMETER_VALUE_KEYS:
            return None
        value_index = 2 + GEOMETRY_PARAMETER_VALUE_KEYS.index("OFHC_L_mid")
        if value_index >= len(parts):
            return None
        try:
            return float(parts[value_index])
        except ValueError:
            return None

    def normalized_length_key(self, value):
        return round(float(value), 12)

    def build_ofhc_index_map(self, geometry_order):
        index_map = {}
        for geometry_index, geometry_name in enumerate(geometry_order):
            ofhc_length = self.geometry_ofhc_length(geometry_name)
            if ofhc_length is None:
                continue
            index_map.setdefault(self.normalized_length_key(ofhc_length), geometry_index)
        return index_map

    def expected_index_for_actual_ofhc(self, ofhc_index_map, combo_count, result_index, actual_ofhc):
        geometry_index = ofhc_index_map.get(self.normalized_length_key(actual_ofhc))
        if geometry_index is None:
            return None
        case_offset = (int(result_index) - 1) % max(int(combo_count), 1)
        return geometry_index * max(int(combo_count), 1) + case_offset + 1

    def replace_result_file_index(self, file_name, target_index, width):
        return re.sub(r"^\d+", f"{target_index:0{width}d}", file_name, count=1)

    def reindex_task_def_cache_results(self, task):
        geometry_order = self.task_geometry_order(task)
        combo_count = self.estimate_simulation_combo_count_for(
            prefix=task.get("prefix", ""),
            override=task.get("simulation_override", {}),
        )
        if combo_count <= 0:
            raise ValueError(
                f"Unable to determine expected simulation case count for task: "
                f"{task.get('name', task.get('prefix', ''))}"
            )

        expected_case_total = len(geometry_order) * combo_count
        ofhc_index_map = self.build_ofhc_index_map(geometry_order)
        counts = {
            "result_files_reindexed": 0,
            "result_file_duplicates_removed": 0,
            "result_file_reindex_failed": 0,
            "geometry_parameter_rows_reindexed": 0,
            "geometry_parameter_duplicates_removed": 0,
            "geometry_parameter_files_reindexed": 0,
        }

        seen_roots = set()
        for heat_file in task.get("heat_loads", []):
            metadata = self.parse_heat_load_metadata(heat_file)
            target_root = os.path.join(
                self.project_root,
                "out",
                "def_cache",
                metadata["mirror_name"],
                metadata["frequency"],
                metadata["wavelength"],
            )
            if target_root in seen_roots or not os.path.isdir(target_root):
                continue
            seen_roots.add(target_root)

            result_counts = self.reindex_result_files_for_target(
                target_root,
                geometry_order,
                combo_count,
                expected_case_total,
                ofhc_index_map,
            )
            gp_counts = self.reindex_geometry_parameters_for_target(
                target_root,
                combo_count,
                expected_case_total,
                ofhc_index_map,
            )
            for key, value in result_counts.items():
                counts[key] += value
            for key, value in gp_counts.items():
                counts[key] += value
        return counts

    def reindex_result_files_for_target(self, target_root, geometry_order, combo_count, expected_case_total, ofhc_index_map):
        counts = {
            "result_files_reindexed": 0,
            "result_file_duplicates_removed": 0,
            "result_file_reindex_failed": 0,
        }
        width = len(str(max(expected_case_total, 1)))
        move_plan = []
        temp_prefix = f".__dedupe_tmp_{os.getpid()}_"

        for entry in sorted(os.listdir(target_root), key=self.natural_sort_key):
            match = RESULT_FILE_RE.match(entry)
            if not match:
                continue
            actual_ofhc = self.result_file_ofhc_length(entry)
            if actual_ofhc is None:
                continue
            target_index = self.expected_index_for_actual_ofhc(
                ofhc_index_map,
                combo_count,
                int(match.group("index")),
                actual_ofhc,
            )
            if target_index is None or target_index < 1 or target_index > expected_case_total:
                continue
            target_name = self.replace_result_file_index(entry, target_index, width)
            if target_name == entry:
                continue
            source_path = os.path.join(target_root, entry)
            temp_path = os.path.join(target_root, f"{temp_prefix}{time.time_ns()}_{entry}")
            target_path = os.path.join(target_root, target_name)
            move_plan.append((source_path, temp_path, target_path, target_index))

        moved = []
        for source_path, temp_path, target_path, target_index in move_plan:
            if not os.path.exists(source_path):
                continue
            try:
                os.replace(source_path, temp_path)
                moved.append((temp_path, target_path, target_index))
            except OSError:
                counts["result_file_reindex_failed"] += 1

        for temp_path, target_path, target_index in moved:
            try:
                if os.path.exists(target_path):
                    target_name = os.path.basename(target_path)
                    if self.result_file_matches_expected_geometry(
                        target_name,
                        target_index,
                        geometry_order,
                        combo_count,
                    ):
                        os.remove(temp_path)
                        counts["result_file_duplicates_removed"] += 1
                        continue
                    os.remove(target_path)
                os.replace(temp_path, target_path)
                counts["result_files_reindexed"] += 1
            except OSError:
                counts["result_file_reindex_failed"] += 1
                try:
                    if os.path.exists(temp_path):
                        os.remove(temp_path)
                except OSError:
                    pass

        return counts

    def reindex_geometry_parameters_for_target(self, target_root, combo_count, expected_case_total, ofhc_index_map):
        counts = {
            "geometry_parameter_rows_reindexed": 0,
            "geometry_parameter_duplicates_removed": 0,
            "geometry_parameter_files_reindexed": 0,
        }
        entry_path = os.path.join(target_root, "GeometryParameters.txt")
        if not os.path.isfile(entry_path):
            return counts

        width = len(str(max(expected_case_total, 1)))
        retained_non_data_lines = []
        rows_by_index = {}
        changed = False

        with open(entry_path, "r", encoding="utf-8") as file:
            for line in file:
                parts = line.strip().split()
                try:
                    old_index = int(parts[0])
                except (IndexError, ValueError):
                    retained_non_data_lines.append(line)
                    continue

                target_index = old_index
                actual_ofhc = self.geometry_parameter_ofhc_length(parts)
                if actual_ofhc is not None:
                    mapped_index = self.expected_index_for_actual_ofhc(
                        ofhc_index_map,
                        combo_count,
                        old_index,
                        actual_ofhc,
                    )
                    if mapped_index is not None:
                        target_index = mapped_index

                if target_index != old_index:
                    parts[0] = f"{target_index:0{width}d}"
                    line = " ".join(parts) + " \n"
                    counts["geometry_parameter_rows_reindexed"] += 1
                    changed = True

                if target_index in rows_by_index:
                    counts["geometry_parameter_duplicates_removed"] += 1
                    changed = True
                    continue
                rows_by_index[target_index] = line

        if changed:
            with open(entry_path, "w", encoding="utf-8") as file:
                file.writelines(retained_non_data_lines)
                for index in sorted(rows_by_index):
                    file.write(rows_by_index[index])
            counts["geometry_parameter_files_reindexed"] += 1

        return counts

    def scan_task_missing_results(self, task):
        geometry_order = self.task_geometry_order(task)
        combo_count = self.estimate_simulation_combo_count_for(
            prefix=task.get("prefix", ""),
            override=task.get("simulation_override", {}),
        )
        if combo_count <= 0:
            raise ValueError(
                f"Unable to determine expected simulation case count for task: "
                f"{task.get('name', task.get('prefix', ''))}"
            )

        expected_case_total = len(geometry_order) * combo_count
        expected_indices = set(range(1, expected_case_total + 1))
        scan = {
            "combo_count": combo_count,
            "expected_case_total": expected_case_total,
            "missing": {},
            "has_existing_results": False,
            "completed_heat_files": 0,
            "partial_heat_files": 0,
            "stale_result_files_removed": 0,
            "stale_result_files_failed": 0,
            "geometry_parameter_rows_removed": 0,
            "geometry_parameter_files_rewritten": 0,
        }

        for heat_file in task.get("heat_loads", []):
            metadata = self.parse_heat_load_metadata(heat_file)
            target_root = os.path.join(
                self.project_root,
                "out",
                "def_cache",
                metadata["mirror_name"],
                metadata["frequency"],
                metadata["wavelength"],
            )

            path_indices = set()
            face_indices = set()
            gp_indices = set()
            seen_result_keys = set()
            stale_result_paths = []
            if os.path.isdir(target_root):
                for entry in sorted(os.listdir(target_root), key=self.natural_sort_key):
                    entry_path = os.path.join(target_root, entry)
                    if not os.path.isfile(entry_path):
                        continue

                    match = RESULT_FILE_RE.match(entry)
                    if match:
                        index = int(match.group("index"))
                        kind = match.group("kind").lower()
                        if index not in expected_indices:
                            stale_result_paths.append(entry_path)
                            continue
                        result_key = (index, kind)
                        if result_key in seen_result_keys:
                            stale_result_paths.append(entry_path)
                            continue
                        if not self.result_file_matches_expected_geometry(entry, index, geometry_order, combo_count):
                            stale_result_paths.append(entry_path)
                            continue
                        seen_result_keys.add(result_key)
                        if kind == "path":
                            path_indices.add(index)
                        else:
                            face_indices.add(index)
                        continue

                    if entry == "GeometryParameters.txt":
                        retained_lines = []
                        rewrite_geometry_parameters = False
                        removed_rows = 0
                        seen_gp_indices = set()
                        with open(entry_path, "r", encoding="utf-8") as file:
                            for line in file:
                                parts = line.strip().split()
                                try:
                                    index = int(parts[0])
                                except (IndexError, ValueError):
                                    retained_lines.append(line)
                                    continue
                                if index in expected_indices:
                                    if not self.geometry_parameter_line_matches_expected_geometry(
                                        parts,
                                        index,
                                        geometry_order,
                                        combo_count,
                                    ):
                                        rewrite_geometry_parameters = True
                                        removed_rows += 1
                                        continue
                                    if index in seen_gp_indices:
                                        rewrite_geometry_parameters = True
                                        removed_rows += 1
                                        continue
                                    seen_gp_indices.add(index)
                                    gp_indices.add(index)
                                    retained_lines.append(line)
                                else:
                                    rewrite_geometry_parameters = True
                                    removed_rows += 1
                        if rewrite_geometry_parameters:
                            with open(entry_path, "w", encoding="utf-8") as file:
                                file.writelines(retained_lines)
                            scan["geometry_parameter_rows_removed"] += removed_rows
                            scan["geometry_parameter_files_rewritten"] += 1

                for stale_path in stale_result_paths:
                    try:
                        os.remove(stale_path)
                        scan["stale_result_files_removed"] += 1
                    except OSError:
                        scan["stale_result_files_failed"] += 1

            completed_indices = expected_indices & path_indices & face_indices & gp_indices
            if completed_indices:
                scan["has_existing_results"] = True
            missing_indices = sorted(expected_indices - completed_indices)
            if not missing_indices:
                scan["completed_heat_files"] += 1
                continue
            if completed_indices:
                scan["partial_heat_files"] += 1

            missing_geometries = []
            seen = set()
            for index in missing_indices:
                geometry_idx = (index - 1) // combo_count
                if geometry_idx < 0 or geometry_idx >= len(geometry_order):
                    continue
                geometry_name = geometry_order[geometry_idx]
                if geometry_name in seen:
                    continue
                seen.add(geometry_name)
                missing_geometries.append(geometry_name)

            scan["missing"][heat_file] = {
                "metadata": metadata,
                "target_root": target_root,
                "missing_indices": missing_indices,
                "missing_geometries": missing_geometries,
            }

        return scan

    def format_missing_scan_summary(self, task, scan):
        if not scan.get("missing"):
            return f"{task['prefix']}: expected results complete."

        parts = []
        for heat_file, info in scan["missing"].items():
            parts.append(
                f"{os.path.basename(heat_file)} missing {len(info['missing_indices'])}/"
                f"{scan['expected_case_total']} cases, {len(info['missing_geometries'])} geometries"
            )
        return f"{task['prefix']} missing results: " + "; ".join(parts)

    def count_missing_scan_cases(self, scan):
        return sum(len(info.get("missing_indices", [])) for info in scan.get("missing", {}).values())

    def missing_scan_signature(self, scan):
        return tuple(
            (
                os.path.basename(heat_file),
                tuple(info.get("missing_indices", [])),
            )
            for heat_file, info in sorted(
                scan.get("missing", {}).items(),
                key=lambda item: os.path.basename(item[0]),
            )
        )

    def build_repair_subtasks(self, task, scan):
        repair_tasks = []
        full_geometry_order = self.task_geometry_order(task)
        for heat_file, info in scan.get("missing", {}).items():
            if not info["missing_geometries"]:
                continue
            repair_tasks.append(
                {
                    "name": f"{task['prefix']} repair {os.path.basename(heat_file)} ({len(info['missing_geometries'])} geoms)",
                    "prefix": task["prefix"],
                    "colling_type": task.get("colling_type") or self.prefix_model_type(task["prefix"]),
                    "geometries": list(info["missing_geometries"]),
                    "task_geometries": list(full_geometry_order),
                    "heat_loads": [heat_file],
                    "simulation_parameters": self.clone_simulation_parameter_snapshot(
                        task.get("simulation_parameters")
                    ),
                    "simulation_override": json.loads(json.dumps(task.get("simulation_override", {}))),
                }
            )
        return repair_tasks

    def task_signature(self, task):
        return (
            task.get("prefix", ""),
            tuple(task.get("geometries", [])),
            tuple(task.get("heat_loads", [])),
        )

    def queue_contains(self, task):
        signature = self.task_signature(task)
        return any(self.task_signature(existing) == signature for existing in self.run_queue)

    def estimate_range_count(self, start, end, step):
        if start == end:
            return 1
        span = end - start
        # Use the same closed-interval rule as the runtime generator.
        return max(1, math.floor((span / step) + 1e-9) + 1)

    def estimate_simulation_combo_count_for(self, prefix=None, override=None):
        model_def = self.model_definition_for_type(self.prefix_model_type(prefix))
        total = 1
        override = override or {}

        for param in SIMULATION_RANGE_PARAMS:
            if param == "conv_side" and not bool(model_def.get("uses_side_convection")):
                continue

            if param in override:
                raw_value = override.get(param)
                if isinstance(raw_value, list) and len(raw_value) >= 3:
                    start, end, step = [float(value) for value in raw_value[:3]]
                    self.validate_range_values(param, start, end, step)
                    total *= self.estimate_range_count(start, end, step)
                elif raw_value in (None, ""):
                    return 0
                else:
                    total *= 1
                continue

            data = self.sim_param_vars.get(param)
            if not data:
                continue

            if data["mode"].get():
                start = float(data["start"].get())
                end = float(data["end"].get())
                step = float(data["step"].get())
                self.validate_range_values(param, start, end, step)
                total *= self.estimate_range_count(start, end, step)
            else:
                raw_value = data["single"].get().strip()
                if not raw_value:
                    persisted_value = self.config.get(param)
                    if data["allow_range"] and isinstance(persisted_value, list) and len(persisted_value) >= 3:
                        start, end, step = [float(value) for value in persisted_value[:3]]
                        self.validate_range_values(param, start, end, step)
                        total *= self.estimate_range_count(start, end, step)
                        continue
                    if data["allow_range"] and persisted_value not in (None, ""):
                        total *= 1
                        continue
                    if param == "conv_side" and bool(model_def.get("uses_side_convection")):
                        total *= 1
                        continue
                    return 0
                total *= 1
        return total

    def estimate_simulation_combo_count(self):
        return self.estimate_simulation_combo_count_for()

    def estimate_task_case_count(self, task):
        combo_count = self.estimate_simulation_combo_count_for(
            prefix=task.get("prefix", ""),
            override=task.get("simulation_override", {}),
        )
        if combo_count <= 0:
            return 0
        return combo_count * len(task.get("geometries", [])) * len(task.get("heat_loads", []))

    def build_worker_batches(self, entries, total_workers, demand_func, conflict_key_func=None):
        total_workers = max(1, int(total_workers))
        batches = []

        for entry in entries:
            demand = max(1, min(total_workers, int(demand_func(entry) or 1)))
            batches.append([(entry, demand)])

        return batches

    def update_simulation_case_summary(self):
        try:
            prefix = self.sim_group_var.get()
            model_count = len(self.model_groups.get(prefix, []))
            selected_heats = self.get_selected_heat_loads()
            if selected_heats:
                heat_count = len(selected_heats)
            else:
                heat_count = len(
                    [name for name in self.heat_loads if not prefix or self.extract_heatload_prefix(name) == prefix]
                )
            combo_count = self.estimate_simulation_combo_count_for(prefix=prefix)
            current_total = combo_count * model_count * heat_count if prefix and heat_count else 0
            queue_total = sum(self.estimate_task_case_count(task) for task in self.run_queue)

            self.sim_case_summary_var.set(
                f"当前选择预计工况: {current_total}（每个模型-热载荷组合 {combo_count} 组），队列总工况: {queue_total}"
            )
        except ValueError:
            self.sim_case_summary_var.set("当前选择预计工况: 参数未填写完整，队列总工况: --")

    def collect_current_modeling_values(self):
        prefix = self.prefix_var.get().strip()
        model_type = self.model_var.get().strip()
        if not prefix:
            raise ValueError("请先填写模型前缀。")
        if not model_type:
            raise ValueError("请先选择模型类型。")

        active_args = set(self.current_model_ui_args())
        values = {}
        for param, data in self.model_param_vars.items():
            if param not in active_args:
                continue
            if data["customizable"] and not data["custom"].get():
                continue

            if data["allow_range"] and data["mode"].get():
                start = float(data["start"].get())
                end = float(data["end"].get())
                step = float(data["step"].get())
                self.validate_range_values(param, start, end, step)
                values[param] = self.model_display_to_internal(param, [start, end, step])
            else:
                raw_value = data["single"].get().strip()
                parsed_value = self.parse_numeric_or_string(raw_value)
                parsed_value = self.model_display_to_internal(param, parsed_value)
                if data["allow_range"]:
                    values[param] = [parsed_value, parsed_value, 0]
                else:
                    values[param] = parsed_value

        return {
            "prefix": prefix,
            "model_type": model_type,
            "parameters": values,
            "combo_count": self.estimate_model_combo_count(),
        }

    def build_modeling_queue_task(self):
        task = self.collect_current_modeling_values()
        if task["combo_count"] <= 0:
            raise ValueError("当前建模参数不完整，无法加入建模队列。")
        task["name"] = f"{task['prefix']} ({task['combo_count']} models)"
        return task

    def modeling_task_signature(self, task):
        return (
            task.get("prefix", ""),
            task.get("model_type", ""),
            json.dumps(task.get("parameters", {}), ensure_ascii=False, sort_keys=True),
        )

    def modeling_queue_contains(self, task):
        signature = self.modeling_task_signature(task)
        return any(self.modeling_task_signature(existing) == signature for existing in self.model_build_queue)

    def add_current_model_to_build_queue(self):
        try:
            task = self.build_modeling_queue_task()
        except ValueError as exc:
            messagebox.showerror("Error", str(exc))
            return

        if self.modeling_queue_contains(task):
            messagebox.showinfo("Info", f"{task['prefix']} 已在建模队列中。")
            return

        self.model_build_queue.append(task)
        self.update_modeling_queue_display()
        self.finish_modeling_queue_edit(log_message=False)
        self.append_log(f"已加入建模队列: {task['prefix']} ({task['model_type']}, {task['combo_count']} models)")

    def update_selected_modeling_queue_task(self):
        selected = self.modeling_queue_listbox.curselection()
        if not selected:
            messagebox.showinfo("Info", "请先在建模队列中选择一条任务。")
            return

        index = selected[0]
        if index >= len(self.model_build_queue):
            return

        try:
            task = self.build_modeling_queue_task()
        except ValueError as exc:
            messagebox.showerror("Error", str(exc))
            return

        self.model_build_queue[index] = task
        self.active_modeling_queue_index = index
        self.update_modeling_queue_display()
        self.append_log(f"已更新建模任务: {task['prefix']} ({task['model_type']}, {task['combo_count']} models)")

    def finish_modeling_queue_edit(self, log_message=True):
        self.active_modeling_queue_index = None
        if getattr(self, "modeling_queue_listbox", None):
            self.modeling_queue_listbox.selection_clear(0, tk.END)
        self.update_modeling_queue_display()
        if log_message:
            self.append_log("已结束建模队列编辑，可继续新建任务。")

    def remove_from_modeling_queue(self):
        selected = self.modeling_queue_listbox.curselection()
        if not selected:
            return
        index = selected[0]
        removed = self.model_build_queue.pop(index)
        if self.active_modeling_queue_index is not None:
            if self.active_modeling_queue_index == index:
                self.active_modeling_queue_index = None
            elif self.active_modeling_queue_index > index:
                self.active_modeling_queue_index -= 1
        self.update_modeling_queue_display()
        self.append_log(f"已移除建模任务: {removed['prefix']} ({removed['model_type']})")

    def clear_modeling_queue(self):
        if not self.model_build_queue:
            return
        count = len(self.model_build_queue)
        self.model_build_queue.clear()
        self.active_modeling_queue_index = None
        self.update_modeling_queue_display()
        self.append_log(f"已清空建模队列，共移除 {count} 个任务。")

    def update_modeling_queue_display(self):
        self.modeling_queue_listbox.delete(0, tk.END)
        for index, task in enumerate(self.model_build_queue):
            self.modeling_queue_listbox.insert(tk.END, self.format_modeling_queue_task_label(task, index))
        if self.model_build_queue and self.active_modeling_queue_index is not None:
            index = min(self.active_modeling_queue_index, len(self.model_build_queue) - 1)
            self.modeling_queue_listbox.selection_set(index)
            self.active_modeling_queue_index = index

    def on_modeling_queue_selection_change(self, _event=None):
        selected = self.modeling_queue_listbox.curselection()
        if not selected:
            self.active_modeling_queue_index = None
            return
        index = selected[0]
        if index >= len(self.model_build_queue):
            self.active_modeling_queue_index = None
            return
        self.active_modeling_queue_index = index
        self.apply_modeling_task_to_ui(self.model_build_queue[index])

    def apply_modeling_task_to_ui(self, task):
        self._applying_modeling_queue_task = True
        try:
            with self.suspend_model_callbacks():
                self.model_var.set(task["model_type"])
                self.prefix_var.set(task["prefix"])
                self.rebuild_modeling_groups()

                active_args = set(self.current_model_ui_args())
                task_params = task.get("parameters", {})
                for param, data in self.model_param_vars.items():
                    if param not in active_args:
                        continue

                    has_value = param in task_params
                    value = task_params.get(param)
                    if data["customizable"]:
                        data["custom"].set(has_value)

                    if has_value:
                        if data["allow_range"] and isinstance(value, list) and len(value) >= 3:
                            start, end, step = value[:3]
                            is_range = not (float(step) == 0 and float(start) == float(end))
                            data["mode"].set(is_range)
                            data["single"].set(self.format_model_display_value(param, start))
                            data["start"].set(self.format_model_display_value(param, start))
                            data["end"].set(self.format_model_display_value(param, end))
                            data["step"].set(self.format_model_display_value(param, step))
                        elif isinstance(value, list) and value:
                            data["mode"].set(False)
                            data["single"].set(self.format_model_display_value(param, value[0]))
                        else:
                            data["mode"].set(False)
                            data["single"].set(self.format_model_display_value(param, value))
                    else:
                        self.apply_default_value_to_model_param(param)
                        if data["customizable"]:
                            data["mode"].set(False)

                    self.apply_model_row_state(param)

            self.refresh_model_param_visibility()
            self.update_modeling_case_summary()
        finally:
            self._applying_modeling_queue_task = False

    def apply_modeling_task_snapshot_to_config(self, task):
        self.config.reload()
        self.config.set("colling_type", task["model_type"])
        self.config.set("geometry", task["prefix"])
        model_def = self.model_definition_for_type(task["model_type"])
        active_args = set(model_def.get("ui_args", model_def.get("args", [])))
        task_params = task.get("parameters", {})

        for key in MODELING_PARAMETER_KEYS:
            if key in {"geometry", "colling_type", "material", "model_parallel_workers"}:
                continue
            if key in active_args and key in task_params:
                self.config.set(key, task_params[key])
            else:
                self.config.set(key, None)

        self.config.save_modeling_parameters()

    def add_to_queue(self):
        selected_heats = self.get_selected_heat_loads()
        if not selected_heats:
            messagebox.showwarning("Warning", "请至少选择一个热载荷文件。")
            return

        try:
            task = self.build_queue_task(self.sim_group_var.get(), selected_heats)
        except ValueError as exc:
            messagebox.showerror("Error", str(exc))
            return

        if self.queue_contains(task):
            messagebox.showinfo("Info", f"{task['name']} 已在队列中。")
            return

        self.run_queue.append(task)
        self.update_queue_display()
        self.append_log(f"已加入队列: {task['name']}")

    def add_all_groups_to_queue(self):
        prefixes = sorted(self.model_groups.keys(), key=self.natural_sort_key)
        if not prefixes:
            messagebox.showwarning("Warning", "当前没有可加入队列的模型组。")
            return

        added_count = 0
        skipped = []
        for prefix in prefixes:
            try:
                task = self.build_queue_task(prefix)
            except ValueError as exc:
                skipped.append(str(exc))
                continue

            if self.queue_contains(task):
                continue

            self.run_queue.append(task)
            added_count += 1

        self.update_queue_display()
        if added_count:
            self.append_log(f"已按顺序加入 {added_count} 个模型组任务。")
        if skipped:
            self.append_log("以下模型组未加入队列: " + "，".join(skipped))
        if not added_count:
            messagebox.showinfo("Info", "没有新增任务，可能都已在队列中。")

    def clone_queue_task(self, task):
        cloned = dict(task)
        cloned["geometries"] = list(task.get("geometries", []))
        cloned["task_geometries"] = list(task.get("task_geometries") or task.get("geometries", []))
        cloned["heat_loads"] = list(task.get("heat_loads", []))
        cloned["simulation_override"] = json.loads(json.dumps(task.get("simulation_override", {})))
        if "simulation_parameters" in task:
            cloned["simulation_parameters"] = self.clone_simulation_parameter_snapshot(
                task.get("simulation_parameters")
            )
        return cloned

    def collect_def_cache_cleanup_tasks(self):
        self.refresh_file_lists()
        if self.run_queue:
            return [self.clone_queue_task(task) for task in self.run_queue], "当前运行队列", []

        tasks = []
        skipped = []
        for prefix in sorted(self.model_groups.keys(), key=self.natural_sort_key):
            try:
                task = self.build_queue_task(prefix)
            except ValueError as exc:
                skipped.append(f"{prefix}: {exc}")
                continue
            task["simulation_parameters"] = self.clone_simulation_parameter_snapshot()
            tasks.append(self.clone_queue_task(task))
        return tasks, "全部模型组", skipped

    def clean_def_cache_duplicates(self):
        try:
            tasks, scope, skipped = self.collect_def_cache_cleanup_tasks()
        except Exception as exc:
            messagebox.showerror("Error", f"准备清理任务失败: {exc}")
            return

        if not tasks:
            detail = "\n".join(skipped[:5])
            message = "没有找到可清理的 def_cache 任务。"
            if detail:
                message += "\n" + detail
            messagebox.showwarning("Warning", message)
            return

        if skipped:
            self.append_log("以下模型组跳过 def_cache 清理: " + "；".join(skipped))

        self.set_busy(True)
        self.set_progress(0)
        self.set_status("Cleaning def_cache...")
        self.append_log(f"开始一键清理 def_cache（范围：{scope}，任务 {len(tasks)} 个）。")
        threading.Thread(
            target=self._clean_def_cache_duplicates_thread,
            args=(tasks, scope),
            daemon=True,
        ).start()

    def _clean_def_cache_duplicates_thread(self, tasks, scope):
        totals = {
            "result_files_reindexed": 0,
            "result_file_duplicates_removed": 0,
            "result_file_reindex_failed": 0,
            "geometry_parameter_rows_reindexed": 0,
            "geometry_parameter_duplicates_removed": 0,
            "geometry_parameter_files_reindexed": 0,
            "stale_result_files_removed": 0,
            "stale_result_files_failed": 0,
            "geometry_parameter_rows_removed": 0,
            "geometry_parameter_files_rewritten": 0,
            "missing_cases": 0,
        }
        errors = []

        try:
            for index, task in enumerate(tasks, start=1):
                try:
                    reindex_counts = self.reindex_task_def_cache_results(task)
                    for key in (
                        "result_files_reindexed",
                        "result_file_duplicates_removed",
                        "result_file_reindex_failed",
                        "geometry_parameter_rows_reindexed",
                        "geometry_parameter_duplicates_removed",
                        "geometry_parameter_files_reindexed",
                    ):
                        totals[key] += int(reindex_counts.get(key, 0) or 0)
                    scan = self.scan_task_missing_results(task)
                    for key in (
                        "stale_result_files_removed",
                        "stale_result_files_failed",
                        "geometry_parameter_rows_removed",
                        "geometry_parameter_files_rewritten",
                    ):
                        totals[key] += int(scan.get(key, 0) or 0)
                    missing_cases = self.count_missing_scan_cases(scan)
                    totals["missing_cases"] += missing_cases
                    self.append_log(
                        f"[{task['prefix']}] def_cache 清理完成："
                        f"归位结果 {reindex_counts.get('result_files_reindexed', 0)} 个，"
                        f"删除错位/重复结果 {scan.get('stale_result_files_removed', 0)} 个，"
                        f"归位 GeometryParameters 行 {reindex_counts.get('geometry_parameter_rows_reindexed', 0)} 行，"
                        f"移除 GeometryParameters 行 {scan.get('geometry_parameter_rows_removed', 0)} 行，"
                        f"当前缺失 {missing_cases} 个工况。"
                    )
                except Exception as exc:
                    errors.append(f"{task.get('prefix', task.get('name', index))}: {exc}")
                    self.append_log(f"[{task.get('prefix', task.get('name', index))}] def_cache 清理失败: {exc}")
                finally:
                    self.set_progress((index / max(len(tasks), 1)) * 100)

            summary = (
                f"清理范围：{scope}\n"
                f"归位错号 path/face 文件：{totals['result_files_reindexed']} 个\n"
                f"删除已归位后的重复 path/face 文件：{totals['result_file_duplicates_removed']} 个\n"
                f"删除错位/重复 path/face 文件：{totals['stale_result_files_removed']} 个\n"
                f"归位 GeometryParameters 行：{totals['geometry_parameter_rows_reindexed']} 行\n"
                f"删除已归位后的重复 GeometryParameters 行：{totals['geometry_parameter_duplicates_removed']} 行\n"
                f"移除 GeometryParameters 错位/重复行：{totals['geometry_parameter_rows_removed']} 行\n"
                f"重写 GeometryParameters 文件：{totals['geometry_parameter_files_rewritten']} 个\n"
                f"清理后仍缺失工况：{totals['missing_cases']} 个"
            )
            if totals["result_file_reindex_failed"]:
                summary += f"\n归位失败文件：{totals['result_file_reindex_failed']} 个"
            if totals["stale_result_files_failed"]:
                summary += f"\n删除失败文件：{totals['stale_result_files_failed']} 个"

            if errors:
                self.set_status("def_cache cleanup finished with errors.")
                self.append_log("def_cache 清理完成，但存在失败任务: " + "；".join(errors))
                self.root.after(
                    0,
                    lambda msg=summary, count=len(errors): messagebox.showerror(
                        "Error",
                        f"清理完成，但有 {count} 个任务失败，详见日志。\n\n{msg}",
                    ),
                )
            else:
                self.set_status("def_cache cleanup completed.")
                self.append_log(summary.replace("\n", "；"))
                self.root.after(0, lambda msg=summary: messagebox.showinfo("Done", msg))
        finally:
            self.set_busy(False)

    def remove_from_queue(self):
        selected = self.queue_listbox.curselection()
        if not selected:
            return
        index = selected[0]
        removed = self.run_queue.pop(index)
        self.update_queue_display()
        self.append_log(f"已移除队列任务: {removed['name']}")

    def update_queue_display(self):
        selected = self.queue_listbox.curselection()
        self.queue_listbox.delete(0, tk.END)
        for task in self.run_queue:
            self.queue_listbox.insert(tk.END, self.format_queue_task_label(task))
        if self.run_queue and selected:
            index = min(selected[0], len(self.run_queue) - 1)
            self.queue_listbox.selection_set(index)
        self.update_simulation_case_summary()

    def run_geometry_generation(self):
        if not self.save_modeling_config(show_message=False):
            return

        try:
            model_parallel_workers = max(1, int(self.model_parallel_var.get()))
        except ValueError:
            messagebox.showerror("Error", "建模并发数必须是大于等于 1 的整数。")
            return

        self.set_busy(True)
        self.set_progress(0)
        self.set_status(f"Generating geometry ({model_parallel_workers} workers)...")
        self.append_log(f"开始生成几何。建模并发数: {model_parallel_workers}")
        threading.Thread(target=self._run_geom_thread, args=(model_parallel_workers,), daemon=True).start()

    def run_geometry_batch_queue(self):
        if not self.model_build_queue:
            messagebox.showwarning("Warning", "建模队列为空。")
            return
        try:
            model_parallel_workers = max(1, int(self.model_parallel_var.get()))
        except ValueError:
            messagebox.showerror("Error", "建模并发数必须是大于等于 1 的整数。")
            return

        self.set_busy(True)
        self.set_progress(0)
        self.set_status("Running modeling queue...")
        self.append_log(f"开始运行建模队列，共 {len(self.model_build_queue)} 个任务。建模并发数: {model_parallel_workers}")
        threading.Thread(target=self._run_modeling_queue_thread, args=(model_parallel_workers,), daemon=True).start()

    def _run_geom_thread(self, model_parallel_workers):
        try:
            runner = FEARunner()
            runner.run_geometry_generation(
                log_callback=self.append_log,
                progress_callback=self.update_geometry_progress,
                max_workers_override=model_parallel_workers,
            )
            self.root.after(0, lambda: messagebox.showinfo("Done", "几何生成完成。"))
            self.root.after(0, self.refresh_file_lists)
            self.set_status("Geometry generation completed.")
            self.set_progress(100)
        except Exception as exc:
            self.root.after(0, lambda msg=str(exc): messagebox.showerror("Error", msg))
            self.append_log(f"几何生成失败: {exc}")
            self.set_status("Geometry generation failed.")
        finally:
            self.set_busy(False)

    def _run_modeling_queue_thread(self, model_parallel_workers):
        total_tasks = len(self.model_build_queue)
        success = False
        try:
            completed_tasks = 0
            queue_entries = list(enumerate(list(self.model_build_queue), start=1))
            queue_batches = self.build_worker_batches(
                queue_entries,
                model_parallel_workers,
                lambda entry: entry[1].get("combo_count", 1),
            )

            def run_modeling_task(index, task, worker_count):
                self.append_log(
                    f"开始建模任务 {index}/{total_tasks}: {task['prefix']} "
                    f"({task['model_type']}, {task['combo_count']} models, {worker_count} workers)"
                )
                runner = FEARunner()
                runner.run_geometry_generation(
                    log_callback=self.append_log,
                    progress_callback=lambda completed, total, description, task_index=index - 1: self.update_geometry_queue_progress(
                        task_index,
                        total_tasks,
                        completed,
                        total,
                        description,
                    ),
                    max_workers_override=worker_count,
                    model_name=task["model_type"],
                    config_values=task.get("parameters", {}),
                    geometry_prefix=task["prefix"],
                )
                return index, task

            for batch_number, batch in enumerate(queue_batches, start=1):
                batch_summary = ", ".join(
                    f"{task['prefix']}:{worker_count}"
                    for (index, task), worker_count in batch
                )
                self.append_log(f"启动建模并行批次 {batch_number}/{len(queue_batches)}: {batch_summary}")
                with ThreadPoolExecutor(max_workers=max(1, len(batch))) as executor:
                    future_map = {
                        executor.submit(run_modeling_task, index, task, worker_count): (index, task)
                        for (index, task), worker_count in batch
                    }
                    for future in as_completed(future_map):
                        index, task = future.result()
                        completed_tasks += 1
                        self.append_log(f"建模任务完成 {completed_tasks}/{total_tasks}: {task['prefix']}")
                        self.root.after(0, self.refresh_file_lists)

            success = True
            self.set_status("Modeling queue completed.")
            self.set_progress(100)
            self.root.after(0, lambda: messagebox.showinfo("Done", "建模队列已完成。"))
        except Exception as exc:
            self.append_log(f"建模队列失败: {exc}")
            self.set_status("Modeling queue failed.")
            self.root.after(0, lambda msg=str(exc): messagebox.showerror("Error", msg))
        finally:
            self.root.after(0, lambda ok=success: self.finalize_modeling_queue(ok))

    def update_geometry_progress(self, completed, total, description):
        percent = 100 if total <= 0 else (completed / total) * 100
        self.set_progress(percent)
        self.set_status(f"{description} ({completed}/{total})")

    def update_geometry_queue_progress(self, task_index, total_tasks, completed, total, description):
        task_progress = 1.0 if total <= 0 else (completed / total)
        overall = ((task_index + task_progress) / max(total_tasks, 1)) * 100
        self.set_progress(overall)
        self.set_status(f"Building queue task {task_index + 1}/{total_tasks}: {description}")

    def finalize_modeling_queue(self, success):
        if success:
            self.model_build_queue.clear()
            self.update_modeling_queue_display()
            self.append_log("建模队列已结束，可继续添加新任务并再次运行。")
        self.refresh_file_lists()
        self.set_busy(False)

    def run_simulation_queue(self):
        if not self.run_queue:
            messagebox.showwarning("Warning", "运行队列为空。")
            return
        if not self.save_simulation_config(show_message=False):
            return

        queue_snapshot = self.clone_simulation_parameter_snapshot()
        for task in self.run_queue:
            task["simulation_parameters"] = self.clone_simulation_parameter_snapshot(queue_snapshot)

        self.stop_requested.clear()
        self.set_busy(True)
        self.set_progress(0)
        self.set_status("Running simulation queue...")
        self.append_log("开始运行仿真队列。")
        threading.Thread(target=self._run_queue_thread, daemon=True).start()

    def stop_simulation_queue(self):
        with self.process_lock:
            has_active = bool(self.active_processes) or self.current_process is not None
        if not has_active:
            return
        self.stop_requested.set()
        self.append_log("已请求停止所有仿真任务，正在中断子进程。")
        self.set_status("Stopping simulation queue...")
        with self.process_lock:
            processes = list(self.active_processes.values())
            if self.current_process is not None and self.current_process not in processes:
                processes.append(self.current_process)
        for process in processes:
            self.terminate_process_tree(process)

    def terminate_process_tree(self, process):
        try:
            if process.poll() is None:
                import psutil
                children = psutil.Process(process.pid).children(recursive=True)
                if process.poll() is None:
                    process.terminate()
                    for child in reversed(children):
                        try:
                            child.terminate()
                        except psutil.NoSuchProcess:
                            pass
        except Exception as exc:
            self.append_log(f"停止进程树时出现异常: {exc}")

    def _run_queue_thread(self):
        total_tasks = len(self.run_queue)
        success = False
        stopped = False
        runtime_dir = tempfile.mkdtemp(prefix="fea_queue_", dir=os.path.join(self.project_root, "out"))

        try:
            requested_ranks = max(1, int(self.num_cores_var.get()))
            try:
                auto_restart_limit = max(
                    0,
                    int(os.environ.get("FEA_SIM_AUTO_RESTARTS", str(DEFAULT_SIMULATION_AUTO_RESTARTS))),
                )
            except ValueError:
                auto_restart_limit = DEFAULT_SIMULATION_AUTO_RESTARTS
            try:
                crash_auto_restart_limit = max(
                    0,
                    int(
                        os.environ.get(
                            "FEA_SIM_CRASH_AUTO_RESTARTS",
                            str(DEFAULT_SIMULATION_CRASH_AUTO_RESTARTS),
                        )
                    ),
                )
            except ValueError:
                crash_auto_restart_limit = DEFAULT_SIMULATION_CRASH_AUTO_RESTARTS
            try:
                crash_restart_delay = max(
                    0.0,
                    float(
                        os.environ.get(
                            "FEA_SIM_CRASH_RESTART_DELAY",
                            str(DEFAULT_SIMULATION_CRASH_RESTART_DELAY_SECONDS),
                        )
                    ),
                )
            except ValueError:
                crash_restart_delay = DEFAULT_SIMULATION_CRASH_RESTART_DELAY_SECONDS
            self.append_log(f"队列启动: {total_tasks} 个任务，总 MPI 进程预算 {requested_ranks}。")
            if crash_auto_restart_limit:
                self.append_log(
                    f"Ansys 弹窗/崩溃后将自动续跑，最多 {crash_auto_restart_limit} 次，"
                    f"每次间隔 {crash_restart_delay:g} 秒。"
                )
            self.set_status(f"Running simulation queue ({total_tasks} tasks)...")

            completed = 0

            def run_task(index, task, rank_count):
                safe_index = re.sub(r"[^A-Za-z0-9_-]", "_", str(index))
                config_path = os.path.join(runtime_dir, f"run_config_{safe_index}.json")
                with open(config_path, "w", encoding="utf-8") as file:
                    current_override = task.get("simulation_override", {})
                    current_snapshot = self.clone_simulation_parameter_snapshot(
                        task.get("simulation_parameters")
                    )
                    json.dump(
                        {
                            "prefix": task["prefix"],
                            "colling_type": task.get("colling_type") or self.prefix_model_type(task["prefix"]),
                            "geometries": task["geometries"],
                            "task_geometries": task.get("task_geometries") or task.get("geometries", []),
                            "heat_loads": task["heat_loads"],
                            "simulation_parameters": current_snapshot,
                            "simulation_overrides": {
                                task["prefix"]: current_override
                            },
                        },
                        file,
                        ensure_ascii=False,
                        indent=2,
                    )

                self.append_log(f"启动任务 {index}/{total_tasks}: {task['name']} ({rank_count} MPI ranks)")
                env = os.environ.copy()
                env["FEA_RUN_CONFIG_PATH"] = config_path
                env["FEA_OUTPUT_ROOT"] = os.path.join(
                    self.project_root,
                    "out",
                    "task_runs",
                    task["prefix"],
                )
                shutil.rmtree(env["FEA_OUTPUT_ROOT"], ignore_errors=True)
                os.makedirs(env["FEA_OUTPUT_ROOT"], exist_ok=True)
                cmd = ["mpiexec", "-n", str(rank_count), sys.executable, "-u", os.path.join("src", "main.py")]
                process = subprocess.Popen(
                    cmd,
                    cwd=self.project_root,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                    env=env,
                )
                with self.process_lock:
                    self.active_processes[index] = process
                    self.current_process = process

                try:
                    if process.stdout:
                        while True:
                            if self.stop_requested.is_set():
                                self.terminate_process_tree(process)
                                return index, task, -999

                            line = process.stdout.readline()
                            if line:
                                line = line.rstrip()
                                if line:
                                    if self.should_hide_subprocess_line(line):
                                        continue
                                    self.append_log(f"[{task['prefix']}] {line}")
                                continue

                            if process.poll() is not None:
                                break
                            time.sleep(0.1)

                    return_code = process.wait()
                    return index, task, return_code
                finally:
                    with self.process_lock:
                        self.active_processes.pop(index, None)
                        if self.current_process is process:
                            self.current_process = None
                    if os.path.exists(config_path):
                        os.remove(config_path)

            repair_pass_limit = 3

            def run_task_with_reconciliation(index, task, rank_count):
                base_task = dict(task)
                base_task["task_geometries"] = self.task_geometry_order(task)
                base_task["simulation_parameters"] = self.clone_simulation_parameter_snapshot(
                    task.get("simulation_parameters")
                )

                initial_scan = self.scan_task_missing_results(base_task)
                if not initial_scan["missing"]:
                    self.append_log(f"[{task['prefix']}] 检测到 def_cache 结果已完整，跳过当前任务。")
                    return index, task, 0

                run_full_task = not initial_scan["has_existing_results"]
                return_code = 0
                last_nonzero_code = 0
                scan = None

                if run_full_task:
                    _, _, return_code = run_task(index, base_task, rank_count)
                    if return_code == -999:
                        return index, task, -999
                    last_nonzero_code = return_code if return_code != 0 else 0
                    if return_code != 0:
                        if return_code == ANSYS_CRASH_EXIT_CODE:
                            self.append_log(
                                f"[{task['prefix']}] 检测到 Ansys 弹窗/崩溃，当前子任务失败，交给队列自动续跑。"
                            )
                            return index, task, return_code
                        self.append_log(
                            f"[{task['prefix']}] Initial run exited with code {return_code}; "
                            f"stopping automatic repair to avoid re-running thermal analysis after a downstream failure."
                        )
                        return index, task, return_code
                else:
                    existing_mode = "部分已完成" if initial_scan["partial_heat_files"] else "已存在部分结果"
                    self.append_log(
                        f"[{task['prefix']}] 检测到 def_cache {existing_mode}，跳过完整初跑，仅补齐缺失结果。"
                    )
                    scan = initial_scan

                for repair_round in range(0, repair_pass_limit + 1):
                    if scan is None:
                        scan = self.scan_task_missing_results(base_task)
                    if not scan["missing"]:
                        if repair_round > 0 or return_code != 0 or not run_full_task:
                            self.append_log(f"[{task['prefix']}] {self.format_missing_scan_summary(base_task, scan)}")
                        return index, task, 0

                    if repair_round >= repair_pass_limit:
                        break

                    self.append_log(f"[{task['prefix']}] {self.format_missing_scan_summary(base_task, scan)}")
                    missing_before = self.count_missing_scan_cases(scan)
                    signature_before = self.missing_scan_signature(scan)
                    repair_tasks = self.build_repair_subtasks(base_task, scan)
                    if not repair_tasks:
                        break

                    for repair_index, repair_task in enumerate(repair_tasks, start=1):
                        if self.stop_requested.is_set():
                            return index, task, -999
                        repair_slot = f"{index}_repair_{repair_round + 1}_{repair_index}"
                        _, _, repair_code = run_task(repair_slot, repair_task, rank_count)
                        if repair_code == -999:
                            return index, task, -999
                        if repair_code != 0:
                            last_nonzero_code = repair_code
                            if repair_code == ANSYS_CRASH_EXIT_CODE:
                                self.append_log(
                                    f"[{task['prefix']}] 补跑时检测到 Ansys 弹窗/崩溃，交给队列自动续跑。"
                                )
                                return index, task, repair_code
                            self.append_log(
                                f"[{task['prefix']}] Repair task exited with code {repair_code}; "
                                f"stopping further automatic repair."
                            )
                            return index, task, repair_code
                    next_scan = self.scan_task_missing_results(base_task)
                    if not next_scan["missing"]:
                        self.append_log(f"[{task['prefix']}] {self.format_missing_scan_summary(base_task, next_scan)}")
                        return index, task, 0

                    missing_after = self.count_missing_scan_cases(next_scan)
                    signature_after = self.missing_scan_signature(next_scan)
                    if missing_after >= missing_before or signature_after == signature_before:
                        self.append_log(
                            f"[{task['prefix']}] def_cache 补跑没有新增结果"
                            f"（仍缺 {missing_after} 个工况），已停止自动补跑，避免重复运行。"
                        )
                        self.append_log(f"[{task['prefix']}] {self.format_missing_scan_summary(base_task, next_scan)}")
                        return index, task, last_nonzero_code or 1

                    self.append_log(
                        f"[{task['prefix']}] def_cache 补跑进展："
                        f"本轮补齐 {missing_before - missing_after} 个工况，仍缺 {missing_after} 个。"
                    )
                    scan = next_scan

                final_scan = self.scan_task_missing_results(base_task)
                self.append_log(f"[{task['prefix']}] {self.format_missing_scan_summary(base_task, final_scan)}")
                return index, task, last_nonzero_code or 1

            queue_entries = list(enumerate(list(self.run_queue), start=1))
            queue_batches = self.build_worker_batches(
                queue_entries,
                requested_ranks,
                lambda entry: self.estimate_task_case_count(entry[1]),
                lambda entry: entry[1].get("prefix", ""),
            )

            for batch_number, batch in enumerate(queue_batches, start=1):
                if self.stop_requested.is_set():
                    stopped = True
                    break

                batch_summary = ", ".join(
                    f"{task['prefix']}:{rank_count}"
                    for (index, task), rank_count in batch
                )
                self.append_log(f"启动仿真并行批次 {batch_number}/{len(queue_batches)}: {batch_summary}")

                with ThreadPoolExecutor(max_workers=max(1, len(batch))) as executor:
                    future_map = {
                        executor.submit(run_task_with_reconciliation, index, task, rank_count): (index, task, rank_count)
                        for (index, task), rank_count in batch
                    }
                    for future in as_completed(future_map):
                        index, task, rank_count = future_map[future]
                        index, task, return_code = future.result()
                        if return_code == -999:
                            stopped = True
                            break
                        if return_code != 0:
                            final_code = return_code
                            restart_limit = (
                                crash_auto_restart_limit
                                if final_code == ANSYS_CRASH_EXIT_CODE
                                else auto_restart_limit
                            )
                            if restart_limit > 0:
                                for restart_index in range(1, restart_limit + 1):
                                    is_crash_restart = final_code == ANSYS_CRASH_EXIT_CODE
                                    if is_crash_restart and crash_restart_delay > 0:
                                        self.append_log(
                                            f"[{task['prefix']}] Ansys 弹窗/崩溃 exit code {final_code}，"
                                            f"{crash_restart_delay:g} 秒后自动续跑第 {restart_index}/{restart_limit} 次；"
                                            f"将重新扫描 def_cache 并只补缺失结果。"
                                        )
                                        time.sleep(crash_restart_delay)
                                    else:
                                        self.append_log(
                                            f"[{task['prefix']}] 任务失败 exit code {final_code}，"
                                            f"自动重启第 {restart_index}/{restart_limit} 次；"
                                            f"将重新扫描 def_cache 并只补缺失结果。"
                                        )
                                    _, _, final_code = run_task_with_reconciliation(
                                        f"{index}_restart_{restart_index}",
                                        task,
                                        rank_count,
                                    )
                                    if final_code == -999:
                                        stopped = True
                                        break
                                    if final_code == 0:
                                        self.append_log(
                                            f"[{task['prefix']}] 自动续跑第 {restart_index}/{restart_limit} 次成功。"
                                        )
                                        break
                                    if final_code == ANSYS_CRASH_EXIT_CODE and restart_index < restart_limit:
                                        continue
                            if stopped:
                                break
                            if final_code != 0:
                                raise RuntimeError(f"Task failed: {task['name']} (exit code {final_code})")
                        completed += 1
                        self.set_progress((completed / total_tasks) * 100)
                        self.append_log(f"任务完成 {completed}/{total_tasks}: {task['name']}")

                if stopped:
                    break

            if stopped or self.stop_requested.is_set():
                self.append_log("仿真队列已被用户中断。")
                self.set_status("Simulation queue stopped.")
                return

            self.root.after(0, lambda: messagebox.showinfo("Done", "全部仿真任务完成。"))
            self.set_status("Simulation queue completed.")
            self.set_progress(100)
            success = True
        except Exception as exc:
            self.append_log(f"仿真队列失败: {exc}")
            self.set_status("Simulation queue failed.")
        finally:
            with self.process_lock:
                self.active_processes.clear()
                self.current_process = None
            if os.path.exists(runtime_dir):
                shutil.rmtree(runtime_dir, ignore_errors=True)
            self.root.after(0, lambda ok=success: self.finalize_simulation_queue(ok))

    def finalize_simulation_queue(self, success):
        run_postprocess_after = bool(success and self.pending_postprocess_after_suspect_rerun)
        self.pending_postprocess_after_suspect_rerun = False
        if success:
            self.run_queue.clear()
            self.update_queue_display()
            self.append_log("仿真队列已结束，可继续添加新任务并再次运行。")
        self.refresh_file_lists()
        self.set_busy(False)
        if run_postprocess_after:
            self.post_collect_var.set(True)
            self.post_process_var.set(True)
            self.post_plot_var.set(True)
            self.post_overwrite_var.set(True)
            self.append_log("疑似点补跑完成，自动重新收集结果并运行数据后处理。")
            self.append_post_output("疑似点补跑完成，自动重新收集结果并运行数据后处理。")
            self.root.after(200, self.run_postprocess)

    def should_hide_subprocess_line(self, line):
        text = line.strip()
        if not text:
            return True
        if len(text) == 1 and re.fullmatch(r"[A-Za-z0-9:\-]", text):
            return True
        if re.fullmatch(r"exit(?:\s*co)?", text, re.IGNORECASE):
            return True
        if re.fullmatch(r"de:\s*-?\d+", text, re.IGNORECASE):
            return True

        if re.fullmatch(r"exit code:\s*-?\d+", text, re.IGNORECASE):
            return True
        if re.fullmatch(r"\d+\s+\d+", text):
            return True

        suppressed_prefixes = (
            "AnsMeshingServer,",
            "Running Solver :",
            "Export target:",
            "Analysis working dir:",
            "Result object:",
            "Available result objects:",
            "EvaluateAllResults completed.",
            "Thermal solve returned.",
            "几何结构：",
        )
        if text.startswith(suppressed_prefixes):
            return True

        suppressed_contains = (
            "No [Info]/[Warning]/[Error] Messages",
            "The program controlled pinball grew more than 10%",
            "During data mapping, target nodes were found outside the boundaries",
        )
        if any(fragment in text for fragment in suppressed_contains):
            return True

        return False

    def append_log(self, message):
        timestamp = time.strftime("%H:%M:%S")

        def _append():
            self.log_text.configure(state=tk.NORMAL)
            self.log_text.insert(tk.END, f"[{timestamp}] {message}\n")
            if int(float(self.log_text.index("end-1c").split(".")[0])) > 800:
                self.log_text.delete("1.0", "200.0")
            self.log_text.see(tk.END)
            self.log_text.configure(state=tk.DISABLED)

        self.root.after(0, _append)

    def set_status(self, message):
        self.root.after(0, lambda: self.status_var.set(message))

    def set_progress(self, value):
        self.root.after(0, lambda: self.progress_var.set(max(0, min(100, value))))

    def set_busy(self, busy):
        state = tk.DISABLED if busy else tk.NORMAL

        def _apply():
            for control in self.busy_controls:
                try:
                    control.configure(state=state)
                except tk.TclError:
                    pass
            if self.stop_button is not None:
                self.stop_button.configure(state=(tk.NORMAL if busy else tk.DISABLED))
            if not busy:
                self.model_combo.configure(state="readonly")
                self.sim_group_combo.configure(state="readonly")

        self.root.after(0, _apply)

    def parse_numeric_or_string(self, raw_value):
        try:
            numeric = float(raw_value)
            return int(numeric) if numeric.is_integer() else numeric
        except ValueError:
            return raw_value

    def validate_range_values(self, param, start, end, step):
        if step <= 0:
            raise ValueError(f"{self.model_param_label(param)} 的 Step 必须大于 0")
        if end < start:
            raise ValueError(f"{self.model_param_label(param)} 的 End 不能小于 Start")

    def format_display_value(self, value):
        if isinstance(value, float):
            return f"{value:.12g}"
        return str(value)


if __name__ == "__main__":
    try:
        root = tk.Tk()
        app = FEAApp(root)
        root.mainloop()
    except Exception:
        error_text = traceback.format_exc()
        try:
            fallback_root = tk.Tk()
            fallback_root.withdraw()
            messagebox.showerror("GUI Startup Error", error_text)
            fallback_root.destroy()
        except Exception:
            pass
        raise
