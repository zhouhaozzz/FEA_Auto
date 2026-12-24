"""Isolated Mechanical adapter, one model per run. Never imports Mechanical here."""

import json
import os
import re
import shutil
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

from .flux import read_grid
from .journal import atomic, fingerprint, sha
from .optics import analyze, table
from .worker import run

ROOT = Path(__file__).resolve().parents[1]
SOURCE = [
    "FEA_Thermal.py",
    "FEA_Stur.py",
    "geometry.py",
    "parameter_store.py",
    "read_write.py",
    "simple_framework/model_defs.py",
    "solve_checks.py",
    "parameters_modeling.txt",
    "parameters_simulation.txt",
]
STAGES = ("thermal", "structure", "optics")
DEFAULTS = dict(
    temperature=30.0,
    center=3000,
    side=0,
    face_mm=2.0,
    body_mm=4.0,
    cu_mm=4.0,
    inga_mm=1.0,
    group=False,
    single_mesh=False,
    skip_first=False,
)
LOAD = re.compile(r"^(\d+)_(\d+(?:\.\d+)?nm)_(M\d+)(?: |_)")


def kind(model):
    cols = Path(model).stem.split("_")[1:]
    switch = any(v in ("yes", "no") for v in cols)
    if len(cols) == 10 and switch:
        return "IN 1"
    if len(cols) == 18:
        return "INGA 1" if switch else "INGA 3"
    raise ValueError(f"未知几何文件名 {model}")


def plan(files, settings=None, mirror=None, heat_dir=None, models=None):
    cfg = {**DEFAULTS, **(settings or {})}
    if any(type(cfg[k]) is not bool for k in ("group", "single_mesh", "skip_first")):
        raise ValueError("开关应为布尔值")
    if cfg.keys() != DEFAULTS.keys():
        raise ValueError("未知配置字段")
    if not all(
        np.isfinite(cfg[k]) and cfg[k] > 0
        for k in ("face_mm", "body_mm", "cu_mm", "inga_mm", "center")
    ):
        raise ValueError("网格及对流系数必须为正值")
    if (
        not np.isfinite(cfg["temperature"])
        or round(cfg["temperature"], 1) != cfg["temperature"]
        or cfg["temperature"] <= -273.15
    ):
        raise ValueError("温度须有效且最多一位小数")
    if any(int(cfg[k]) != cfg[k] or cfg[k] < 0 for k in ("center", "side")):
        raise ValueError("对流系数应为非负整数")
    files = Path(files).resolve()
    material = files / "Material/SYS.engd"
    if not material.is_file() or not material.stat().st_size:
        raise ValueError(f"请在项目中提供材料库 {material}")
    heats = defaultdict(list)
    sources = {s: sha(ROOT / "src" / s) for s in SOURCE}
    revision = fingerprint(
        [sources, sha(Path(__file__)), sha(ROOT / "studio/optics.py"), "Mechanical 242"]
    )
    digest = {}

    def ref(p):
        if p not in digest:
            digest[p] = sha(p)
        return {"name": p.name, "hash": digest[p], "path": str(p)}

    for f in sorted(
        (Path(heat_dir).resolve() if heat_dir else files / "Heatload").glob("*.txt")
    ):
        match = LOAD.match(f.name)
        if not match:
            raise ValueError(f"无法识别载荷名 {f.name}")
        if mirror and mirror != match[3]:
            continue
        heats[match[3]].append({**ref(f), "wave": match[2]})
    cases = []
    requested = set(models) if models is not None else None
    for geo in sorted((files / "Model").glob("*.pmdb")):
        if requested is not None and geo.name not in requested:
            continue
        prefix = geo.name.split("_")[0]
        if mirror and mirror != prefix:
            continue
        if not heats[prefix]:
            raise ValueError(f"{prefix} 缺少热载荷")
        model = kind(geo)
        if model == "INGA 3" and cfg["side"] <= 0:
            raise ValueError("INGA 3 需要侧面对流系数")
        groups = defaultdict(list)
        for h in heats[prefix]:
            group = (
                re.split(r"nm_", h["name"], maxsplit=1)[-1]
                if cfg["group"]
                else h["name"]
            )
            groups[group].append(h)
        for batch in groups.values():
            if len({h["wave"] for h in batch}) != len(batch):
                raise ValueError("同一组含重复波长")
            case = dict(
                model=ref(geo),
                material=ref(material),
                cfg=cfg,
                kind=model,
                heats=batch,
                title=f"{prefix} · {geo.stem.split('_')[4]} m · "
                + " / ".join(h["wave"] for h in batch),
                revision=revision,
                sources=sources,
            )
            case["key"] = fingerprint(case)[:20]
            cases.append(case)
    if requested and {c["model"]["name"] for c in cases} != requested:
        raise ValueError("选择的模型已变更，请重新选择")
    if not cases:
        raise ValueError("找不到匹配的 PMDB / 热载荷")
    return cases


def inputs(case):
    return [("Model", case["model"]), ("Material", case["material"])] + [
        ("Heatload", h) for h in case["heats"]
    ]


def stage_files(case, attempt):
    for source in SOURCE:
        dest = attempt / "src" / source
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / "src" / source, dest)
        if sha(dest) != case["sources"][source]:
            raise ValueError(f"求解脚本已改变 {source}")
    for folder, item in inputs(case):
        dest = attempt / "Files" / folder / item["name"]
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(item["path"], dest)
        if sha(dest) != item["hash"]:
            raise ValueError(f"输入已变更 {dest.name}")
    (attempt / "Geometry").mkdir()
    (attempt / "out/Thermal").mkdir(parents=True)
    (attempt / "tmp").mkdir()
    cfg = case["cfg"]
    sim = {
        "temperature": cfg["temperature"],
        "conv_center": cfg["center"],
        "conv_side": cfg["side"],
        "ns_mirror(mm)": cfg["body_mm"],
        "ns_cu(mm)": cfg["cu_mm"],
        "ns_inga(mm)": cfg["inga_mm"],
        "optics_face(mm)": cfg["face_mm"],
    }
    atomic(
        attempt / "run_config.json",
        dict(
            prefix=case["model"]["name"].split("_")[0],
            colling_type=case["kind"],
            geometries=[case["model"]["name"]],
            heat_loads=[h["name"] for h in case["heats"]],
            simulation_parameters=sim,
        ),
    )
    paths = [str(attempt / "Files/Heatload" / h["name"]) for h in case["heats"]]
    (attempt / "out/Init HeatFlux List.txt").write_text(
        "".join(p + "\n" for p in paths), encoding="utf8"
    )
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(
            ("FEA_", "STUDIO_", "PMI_", "MPI_", "PYTHONPATH", "PYTHONHOME")
        )
    }
    env.update(
        TMP=str(attempt / "tmp"),
        TEMP=str(attempt / "tmp"),
        PYTHONUTF8="1",
        PYTHONNOUSERSITE="1",
        OPENBLAS_NUM_THREADS="1",
        OMP_NUM_THREADS="1",
        MKL_NUM_THREADS="1",
        STUDIO_GROUP="1",
        STUDIO_HEADLESS="1",
        STUDIO_WAVES=json.dumps([h["wave"] for h in case["heats"]]),
    )
    if cfg["single_mesh"]:
        env["STUDIO_SINGLE_MESH"] = "1"
    if not cfg["skip_first"]:
        env["STUDIO_NUMERIC_FLUX"] = "1"
    return env


def validate_thermal(case, folder):
    temps = []
    for i, h in enumerate(case["heats"], 1):
        record = folder / f"temperature_exports_heat{i:02d}_rank0.jsonl"
        meta = json.loads(record.read_text(encoding="utf8"))
        cfg = case["cfg"]
        side = cfg["side"] if case["kind"] == "INGA 3" else 0
        want = dict(
            geometry_name=case["model"]["name"],
            heat_file=h["name"],
            heat_number=i,
            runtime_model_type=case["kind"],
            export_ok=True,
            conv_center=cfg["center"],
            conv_side=side,
            temp_center=cfg["temperature"],
            stable_geom_index=1,
            task_index=1,
        )
        if any(meta.get(k) != v for k, v in want.items()):
            raise ValueError("温度场身份或参数不一致")
        f = (
            folder
            / f"Temperature_Geom1_Heat{i}_ConvCenter{int(cfg['center'])}_ConvSide{int(side)}_temp{cfg['temperature']:.1f}_pipe0.0_1.txt"
        )
        if Path(meta["txt_path"]).name != f.name:
            raise ValueError("温度场文件名错误")
        a = table(f)
        if (
            a.shape[1] != 5
            or np.any(a[:, 0] != np.floor(a[:, 0]))
            or len(np.unique(a[:, 0])) != len(a)
            or a[:, 4].min() <= -273.15
            or np.ptp(a[:, 4]) == 0
        ):
            raise ValueError("温度场异常")
        temps.append(f)
    if len({sha(f) for f in temps}) != len(temps):
        raise ValueError("不同载荷产生相同温度文件，需复核")
    return temps


def validate_structure(case, out):
    files = []
    geo = case["model"]["name"].split("_")
    for h in case["heats"]:
        for kind_name in ("path", "face"):
            matches = list(
                out.glob(f"*_{geo[0]}_{h['wave']}_*_{geo[4]}_{kind_name}.txt")
            )
            if len(matches) != 1:
                raise ValueError(f"{h['wave']} {kind_name} 结果丢失或重复")
            f = matches[0]
            if float(f.stem.split("_")[3]) != case["cfg"]["temperature"]:
                raise ValueError("结构分析温度不符")
            a = table(f)
            if np.ptp(a[:, -1]) == 0:
                raise ValueError("变形值全部相同")
            if kind_name == "path":
                if len(a) < 200:
                    raise ValueError("路径结果不完整")
                analyze(f, length_mm=float(geo[1]) * 1000)
            files.append(f)
    if len({sha(f) for f in files}) != len(files):
        raise ValueError("多载荷变形场重复，需复核")
    return files


def calculate(case, stage, attempt, previous, timeout):
    if stage == "optics":
        rows = [
            analyze(p)
            for p in sorted((previous / "out/Deformation_all").glob("*_path.txt"))
        ]
        if len(rows) != len(case["heats"]):
            raise ValueError("路径数据缺失")
        f = attempt / "optics.json"
        atomic(f, rows)
        return [f]
    env = stage_files(case, attempt)
    out = attempt / "out"
    if stage == "thermal":
        for h in case["heats"]:
            read_grid(attempt / "Files/Heatload" / h["name"])
        args = ["FEA_Thermal.py", "0", "0", "1", case["kind"], "0"]
    elif stage == "structure":
        temps = validate_thermal(case, previous / "out/Thermal")
        for f in temps:
            shutil.copyfile(f, out / "Thermal" / f.name)
        atomic(
            out / "Thermal/temperature_manifest.json",
            {"groups": [[p.name for p in temps]]},
        )
        args = [
            "FEA_Stur.py",
            "0",
            "1",
            case["kind"],
            "1",
            case["heats"][0]["wave"],
            "1",
            str(out / "Thermal"),
            str(out),
        ]
    else:
        raise ValueError(stage)
    run(
        [sys.executable, "-B", "-u", str(attempt / "src" / args[0]), *args[1:]],
        attempt,
        env,
        timeout,
    )
    if stage == "thermal":
        return validate_thermal(case, out / "Thermal") + list(
            (out / "Thermal").glob("*.jsonl")
        )
    return validate_structure(case, out / "Deformation_all")
