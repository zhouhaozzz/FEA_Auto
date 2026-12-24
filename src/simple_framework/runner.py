import os
import subprocess
import itertools
import numpy as np
import multiprocessing
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed

# Ensure src is in sys.path so we can import read_write
current_dir = os.path.dirname(os.path.abspath(__file__))
src_dir = os.path.dirname(current_dir)
if src_dir not in sys.path:
    sys.path.append(src_dir)

import read_write as rw
from geometry import GeometryParameters
from simple_framework.config import Config
from simple_framework.utils import ensure_dirs, get_files_by_ext
from simple_framework.model_defs import MODEL_DEFINITIONS

DEFAULT_MODEL_VALUES = {
    **GeometryParameters().as_dict(),
    "inga_opt": 0.008,
    "notch_enabled": "no",
    "kaicao": "no",
    "cao_optics": 0.031,
    "cao_kuan": 0.007,
    "cao_height": 0.007,
}

def run_subprocess_task(args):
    cmd, desc, cwd = args
    print(f"Starting: {desc}")
    try:
        subprocess.run(cmd, check=True, cwd=cwd)
        print(f"Completed: {desc}")
    except subprocess.CalledProcessError as e:
        print(f"Error in {desc}: {e}")

class FEARunner:
    def __init__(self):
        self.project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        self.config = Config(self.project_root)
        self.paths = self.config.paths

        # Ensure output directories exist
        ensure_dirs([
            self.paths["out_dir"],
            self.paths["ansys_out_dir"],
            os.path.join(self.paths["ansys_out_dir"], "Thermal"),
            os.path.join(self.paths["ansys_out_dir"], "Deformation"),
            os.path.join(self.paths["out_dir"], "Deformation_all"),
        ])

        # Initialize output files (HeatFlux List)
        try:
            rw.init_out_files()
            heat_flux_files = get_files_by_ext(self.paths["heatload_dir"], "txt")
            rw.save_heat_flux_path(heat_flux_files)
            print("Output files initialized and HeatFlux list saved.")
        except Exception as e:
            print(f"Error initializing output files: {e}")

        self.num_cores = self.config.num_cores
        raw_model_parallel_workers = self.config.get("model_parallel_workers", self.num_cores)
        try:
            self.model_parallel_workers = max(1, int(raw_model_parallel_workers))
        except (TypeError, ValueError):
            self.model_parallel_workers = max(1, self.num_cores)
        print(f"Parallel Execution Enabled. Cores: {self.num_cores}")

    def _frange(self, start, stop, step):
        """Floating point range."""
        if step == 0:
            return np.array([start])
        return np.arange(start, stop + step/1000.0, step)

    def _format_arg_value(self, value):
        if isinstance(value, (np.floating, float)):
            return f"{float(value):.12g}"
        if isinstance(value, (np.integer, int)):
            return str(int(value))
        return str(value)

    def _build_design_name(self, geometry_prefix, args):
        if not geometry_prefix:
            return None
        return f"{geometry_prefix}_{'_'.join(args)}"

    def _canonical_design_name(self, design_name):
        normalized_parts = []
        for part in str(design_name).split("_"):
            try:
                normalized_parts.append(self._format_arg_value(float(part)))
            except (TypeError, ValueError):
                normalized_parts.append(part)
        return "_".join(normalized_parts)

    def _load_existing_geometry_names(self):
        model_dir = self.paths["model_dir"]
        if not os.path.isdir(model_dir):
            return set()

        existing_names = set()
        for file_name in os.listdir(model_dir):
            if not file_name.lower().endswith(".pmdb"):
                continue
            file_path = os.path.join(model_dir, file_name)
            try:
                if os.path.getsize(file_path) <= 0:
                    continue
            except OSError:
                continue
            base_name = os.path.splitext(file_name)[0]
            existing_names.add(self._canonical_design_name(base_name))
        return existing_names

    def _expand_config_value(self, value):
        if value is None:
            return None
        if isinstance(value, list) and len(value) == 3:
            return self._frange(value[0], value[1], value[2])
        if isinstance(value, list) and len(value) == 1:
            return np.array([value[0]])
        return np.array([value])

    def _derive_model_default(self, key, combo):
        if key == "l_optics":
            mirror_length = float(combo.get("l", DEFAULT_MODEL_VALUES["l"]))
            return max(mirror_length - 0.02, 0.001)
        if key == "b_optics":
            mirror_width = float(combo.get("b", DEFAULT_MODEL_VALUES["b"]))
            return max(mirror_width - 0.002, 0.001)
        return DEFAULT_MODEL_VALUES.get(key, 0)

    def _run_logged_subprocess(self, cmd, desc, cwd, log_callback=None, env=None):
        self._log(log_callback, f"Starting: {desc}")
        process = subprocess.Popen(
            cmd,
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            env=env,
        )
        self._log(log_callback, f"Started PID {process.pid}: {desc}")

        if process.stdout:
            for line in process.stdout:
                message = line.rstrip()
                if message:
                    self._log(log_callback, message)

        return_code = process.wait()
        if return_code != 0:
            raise subprocess.CalledProcessError(return_code, cmd)

        self._log(log_callback, f"Completed: {desc}")

    def run_geometry_generation(
        self,
        log_callback=None,
        progress_callback=None,
        max_workers_override=None,
        model_name=None,
        config_values=None,
        geometry_prefix=None,
    ):
        """Generate geometry files based on parameters."""
        if config_values is None:
            self.config.reload()
            value_source = self.config
        else:
            value_source = dict(config_values)

        def get_config_value(key, default=None):
            if isinstance(value_source, dict):
                return value_source.get(key, default)
            return value_source.get(key, default)

        model_name = model_name or get_config_value('colling_type', 'INGA 1')
        geometry_prefix = geometry_prefix or get_config_value("geometry", None)
        self._log(log_callback, f"Generating geometry for model: {model_name}")

        if model_name not in MODEL_DEFINITIONS:
            self._log(log_callback, f"Error: Model '{model_name}' not found in definitions. Available: {list(MODEL_DEFINITIONS.keys())}")
            return

        model_def = MODEL_DEFINITIONS[model_name]
        script_path = os.path.join(self.project_root, "Geometry", model_def["script"])

        if not os.path.exists(script_path):
            self._log(log_callback, f"Error: Geometry script not found at {script_path}")
            return

        arg_keys = model_def["args"]
        independent_keys = []
        independent_ranges = []
        deferred_keys = []

        for key in arg_keys:
            val = get_config_value(key)
            if val is None and key in {"l_optics", "b_optics"}:
                deferred_keys.append(key)
                self._log(log_callback, f"Parameter '{key}' not customized. Using mirror-linked default.")
                continue

            expanded = self._expand_config_value(val)
            if expanded is None:
                default_value = DEFAULT_MODEL_VALUES.get(key, 0)
                self._log(log_callback, f"Parameter '{key}' not customized. Using default {default_value}.")
                expanded = np.array([default_value])

            independent_keys.append(key)
            independent_ranges.append(expanded)

        os.makedirs(self.paths["model_dir"], exist_ok=True)
        existing_geometry_names = self._load_existing_geometry_names()
        scheduled_geometry_names = set()
        skipped_existing = 0
        skipped_duplicate = 0
        skipped_samples = []
        candidate_count = 0

        # Prepare only the missing geometry tasks.
        tasks = []
        # itertools.product generates all combinations
        for values in itertools.product(*independent_ranges):
            candidate_count += 1
            combo = dict(zip(independent_keys, values))
            for key in deferred_keys:
                combo[key] = self._derive_model_default(key, combo)
            args = [self._format_arg_value(combo[key]) for key in arg_keys]
            design_name = self._build_design_name(geometry_prefix, args)
            canonical_design_name = self._canonical_design_name(design_name) if design_name else None
            if canonical_design_name and canonical_design_name in existing_geometry_names:
                skipped_existing += 1
                if len(skipped_samples) < 5:
                    skipped_samples.append(design_name)
                continue
            if canonical_design_name and canonical_design_name in scheduled_geometry_names:
                skipped_duplicate += 1
                continue
            if canonical_design_name:
                scheduled_geometry_names.add(canonical_design_name)

            cmd = [sys.executable, script_path] + args
            prefix_label = f"{geometry_prefix} " if geometry_prefix else ""
            desc = f"Geometry Gen [{prefix_label}{model_name}] Params: {args[:3]}..."
            env = os.environ.copy()
            if geometry_prefix:
                env["FEA_GEOMETRY_PREFIX"] = str(geometry_prefix)
            tasks.append((cmd, desc, self.project_root, env))

        if skipped_existing:
            self._log(
                log_callback,
                f"建模查漏补缺: 已跳过 {skipped_existing} 个已有模型，需要补算 {len(tasks)} 个模型。",
            )
            for sample in skipped_samples:
                self._log(log_callback, f"已存在，跳过: {sample}")
        if skipped_duplicate:
            self._log(log_callback, f"本次参数展开中跳过 {skipped_duplicate} 个重复建模组合。")
        if not tasks:
            self._log(log_callback, f"全部 {candidate_count} 个模型已存在，无需建模。")
            if progress_callback:
                progress_callback(1, 1, "全部模型已存在，无需建模。")
            return

        total = max(len(tasks), 1)
        requested_workers = max_workers_override
        if requested_workers is None:
            requested_workers = self.model_parallel_workers
        try:
            requested_workers = max(1, int(requested_workers))
        except (TypeError, ValueError):
            requested_workers = max(1, self.model_parallel_workers)

        max_workers = max(1, min(requested_workers, len(tasks)))
        self._log(
            log_callback,
            f"Launching {len(tasks)} geometry generation tasks with {max_workers} parallel worker(s)...",
        )

        if max_workers == 1:
            for index, task in enumerate(tasks, start=1):
                if progress_callback:
                    progress_callback(index - 1, total, task[1])
                self._log(log_callback, f"[{index}/{total}] {task[1]}")
                cmd, desc, cwd, env = task
                self._run_logged_subprocess(cmd, desc, cwd, log_callback, env=env)
                if progress_callback:
                    progress_callback(index, total, task[1])
        else:
            for index, task in enumerate(tasks, start=1):
                self._log(log_callback, f"[Queued {index}/{total}] {task[1]}")

            completed = 0
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                future_to_task = {
                    executor.submit(self._run_logged_subprocess, cmd, desc, cwd, log_callback, env): (cmd, desc, cwd, env)
                    for cmd, desc, cwd, env in tasks
                }
                for future in as_completed(future_to_task):
                    _cmd, desc, _cwd, _env = future_to_task[future]
                    future.result()
                    completed += 1
                    if progress_callback:
                        progress_callback(completed, total, desc)
        self._log(log_callback, "Geometry generation finished.")

    def run_thermal_analysis(self):
        """Run thermal analysis in parallel."""
        geometry_files = get_files_by_ext(self.paths["model_dir"], "pmdb")
        if not geometry_files:
            print("No geometry files found. Please run Geometry Generation first.")
            return

        heat_flux_files = get_files_by_ext(self.paths["heatload_dir"], "txt")
        if not heat_flux_files:
            print("No heat flux files found.")
            return

        colling_type = self.config.get("colling_type", "INGA 1")

        tasks = []
        for i, h_flux_path in enumerate(heat_flux_files):
            flux_name = os.path.basename(h_flux_path)
            for rank in range(self.num_cores):
                cmd = [
                    sys.executable,
                    self.paths["thermal_script"],
                    str(i),             # heat_flux_index
                    str(rank),          # rank
                    str(self.num_cores),# size
                    colling_type,
                    "0"                 # temp_check
                ]
                desc = f"Thermal Analysis [Flux: {flux_name}, Rank: {rank}/{self.num_cores}]"
                tasks.append((cmd, desc, self.project_root))

        print(f"Launching {len(tasks)} Thermal Analysis tasks with pool size {self.num_cores}...")
        with multiprocessing.Pool(processes=self.num_cores) as pool:
            pool.map(run_subprocess_task, tasks)

    def run_structural_analysis(self):
        """Run structural analysis in parallel."""
        colling_type = self.config.get("colling_type", "INGA 1")
        heat_flux_files = get_files_by_ext(self.paths["heatload_dir"], "txt")

        tasks = []
        for h_flux_path in heat_flux_files:
             basename = os.path.basename(h_flux_path)
             wavelength = basename.split('_')[1] if '_' in basename else "unknown"

             for rank in range(self.num_cores):
                 cmd = [
                    sys.executable,
                    self.paths["struct_script"],
                    str(rank),
                    str(self.num_cores),
                    colling_type,
                    "0",
                    wavelength
                 ]
                 desc = f"Structural Analysis [Wave: {wavelength}, Rank: {rank}/{self.num_cores}]"
                 tasks.append((cmd, desc, self.project_root))

        print(f"Launching {len(tasks)} Structural Analysis tasks with pool size {self.num_cores}...")
        with multiprocessing.Pool(processes=self.num_cores) as pool:
            pool.map(run_subprocess_task, tasks)

    def run(self):
        print("Starting Simplified FEA Workflow (Parallel Mode)...")
        self.run_geometry_generation()
        self.run_thermal_analysis()
        self.run_structural_analysis()
        print("Workflow Completed.")

    def _log(self, callback, message):
        if callback:
            callback(message)
        else:
            print(message)

if __name__ == "__main__":
    multiprocessing.freeze_support()
    runner = FEARunner()
    runner.run()
