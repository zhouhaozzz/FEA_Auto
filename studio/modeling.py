"""Geometry plans in millimetres, isolated CAD jobs with verified reuse."""

import itertools
import json
import math
import os
import re
import shutil
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

import psutil

from src.geometry import GeometryParameters
from src.simple_framework.model_defs import MODEL_DEFINITIONS

from .cleanup import retire_cad
from .journal import atomic, exclusive, fingerprint, sha
from .solver import ROOT, kind
from .worker import run

TITLES = dict(
    l="镜长",
    b="镜宽",
    t="镜厚",
    OFHC_L_mid="中部铜管长度",
    OFHC_L_side="侧铜管长度",
    GAP_CU="铜管间隔",
    dw_length="定位长度",
    kong_height="孔高",
    kong_length="孔长",
    l_optics="光学面长度",
    b_optics="光学面宽度",
    inga_opt="槽距光学面",
    l_ingac="铟镓槽长",
    kuan_ingac="铟镓槽宽",
    shen_ingac="铟镓槽深",
    xiakuan_ingac="铟镓槽底宽",
    r="圆角半径",
    height_inga="铟镓高度",
    notch_enabled="启用环槽",
    notch_optics="环槽距光学面",
    notch_top_shen="环槽上边深度",
    notch_side_shen="环槽侧边深度",
    notch_t="环槽厚度",
    kaicao="启用侧槽",
    cao_optics="侧槽距光学面",
    cao_kuan="侧槽宽度",
    cao_height="侧槽高度",
)
SWITCHES = ("kaicao", "notch_enabled")
LINKS = {"l_optics": ("l", 20), "b_optics": ("b", 2)}
BASE = {
    **GeometryParameters().as_dict(),
    "l": 0.65,
    "b": 0.06,
    "t": 0.05,
    "OFHC_L_mid": 0.221,
    "inga_opt": 0.008,
    "OFHC_L_side": 0.12,
    "kaicao": "no",
    "notch_enabled": "no",
    "cao_optics": 0.031,
    "cao_kuan": 0.007,
    "cao_height": 0.007,
}
LIMIT = 10000


def keys(model):
    return MODEL_DEFINITIONS[model]["args"]


def defaults(model):
    return {
        k: [
            BASE[k]
            if k in SWITCHES
            else ""
            if k in LINKS
            else f"{BASE[k] * 1000:.12g}",
            "",
            "",
        ]
        for k in keys(model)
    }


def load_design(path):
    path = Path(path)
    if path.suffix.lower() == ".pmdb":
        model = kind(path)
        prefix, *args = path.stem.split("_")
        raw = dict(zip(keys(model), args))
    else:
        raw = {}
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            k, sep, v = line.partition(":")
            if sep:
                raw[k.strip().split("→")[-1]] = v.strip()
        model = raw.get("colling_type", "")
        prefix = raw.get("geometry", "")
    if model not in MODEL_DEFINITIONS:
        raise ValueError("文件缺少有效的 colling_type")
    values = defaults(model)
    for k in values:
        if k not in raw:
            continue
        if k in SWITCHES:
            values[k] = [raw[k].lower(), "", ""]
        else:
            nums = [f"{float(x) * 1000:.12g}" for x in raw[k].split()]
            if len(nums) == 3 and float(nums[2]) == 0 and nums[0] == nums[1]:
                nums = nums[:1]
            if len(nums) not in (1, 3):
                raise ValueError(f"{k} 应为一个数或起止步长三项")
            values[k] = nums + [""] * (3 - len(nums))
    expand(model, prefix, values)
    return model, prefix, values


def save_design(path, model, prefix, values):
    expand(model, prefix, values)
    lines = [f"geometry: {prefix}", f"colling_type: {model}", "material: SYS"]
    for k in keys(model):
        fields = [x for x in values[k] if x]
        if fields:
            args = (
                fields if k in SWITCHES else [f"{float(x) / 1000:.12g}" for x in fields]
            )
            if len(args) == 1 and k not in SWITCHES:
                args.extend([args[0], "0"])
            lines.append(f"{k}: {' '.join(args)}")
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf8")


def axis(k, fields):
    start, end, step = fields
    if k in SWITCHES:
        if start not in ("yes", "no"):
            raise ValueError("请选择是否开槽")
        return [start]
    if k in LINKS and not any(fields):
        return [None]
    try:
        start = Decimal(start)
        end = Decimal(end) if end else None
        step = Decimal(step) if step else None
        if any(
            v is not None and (not v.is_finite() or abs(v) > 1000000)
            for v in (start, end, step)
        ):
            raise ValueError("请输入有效毫米值")
        if start <= 0 and not (k == "GAP_CU" and start == 0):
            raise ValueError("尺寸应为正数")
        if end is None and step is None:
            return [float(start)]
        if (
            end is None
            or step is None
            or not step
            or end <= 0
            or (end - start) * step < 0
        ):
            raise ValueError("请同时填写终值和非零步长，检查方向")
        if (end - start) / step >= LIMIT:
            raise ValueError("扫描数量过大")
        n = int((end - start) // step) + 1
        return [float(start + i * step) for i in range(n)]
    except (InvalidOperation, OverflowError):
        raise ValueError("请输入数字") from None


def validate(v):
    if v["l_optics"] > v["l"] or v["b_optics"] > v["b"]:
        raise ValueError("光学面超出镜体")
    if (
        v["OFHC_L_mid"] + 2 * (v.get("OFHC_L_side", 0) + v.get("GAP_CU", 0))
        > v["l"] + 1e-9
    ):
        raise ValueError("铜管与间隙总长超过镜长")
    if v.get("kaicao") == "yes" and (
        v["cao_optics"] + v["cao_height"] > v["t"] or v["cao_kuan"] * 2 >= v["b"]
    ):
        raise ValueError("侧槽超出镜体")
    if v.get("notch_enabled") == "yes" and (
        v["notch_optics"] + v["notch_t"] > v["t"]
        or 2 * v["notch_side_shen"] >= v["l"]
        or 2 * v["notch_top_shen"] >= v["b"]
    ):
        raise ValueError("环槽超出镜体")
    if "l_ingac" in v:
        if (
            v["l_ingac"] > v["l"]
            or v["xiakuan_ingac"] > v["l_ingac"]
            or v["inga_opt"] + v["kuan_ingac"] > v["t"]
            or v["shen_ingac"] * 2 >= v["b"]
        ):
            raise ValueError("铟镓槽尺寸与镜体不符")
        if (
            math.hypot((v["l_ingac"] - v["xiakuan_ingac"]) / 2, v["shen_ingac"])
            > 2 * v["r"]
        ):
            raise ValueError("铟镓槽圆角半径过小")


@dataclass(frozen=True)
class Design:
    model: str
    prefix: str
    args: tuple

    @property
    def name(self):
        return "_".join([self.prefix, *self.args]) + ".pmdb"


def expand(model, prefix, values):
    if not re.fullmatch(r"M[0-9]+", prefix):
        raise ValueError("镜号须为 M 加数字，例如 M7")
    axes = []
    for k in keys(model):
        try:
            axes.append(axis(k, values[k]))
        except ValueError as exc:
            raise ValueError(f"{TITLES[k]} · {exc}") from exc
    if math.prod(map(len, axes)) > LIMIT:
        raise ValueError(f"组合超过 {LIMIT} 个，请分批加入")
    designs = []
    for item in itertools.product(*axes):
        v = dict(zip(keys(model), item))
        for k, (source, margin) in LINKS.items():
            if v[k] is None:
                v[k] = max(v[source] - margin, 1)
        validate(v)
        args = tuple(
            v[k] if k in SWITCHES else f"{v[k] / 1000:.12g}" for k in keys(model)
        )
        designs.append(Design(model, prefix, args))
    return list(dict.fromkeys(designs))


def restore_queue(path):
    entries = json.loads(path.read_text(encoding="utf8"))
    designs = []
    for name in entries:
        if Path(name).name != name or not name.endswith(".pmdb"):
            raise ValueError("队列模型名称有误")
        d = expand(*load_design(name))[0]
        if d.name != name:
            raise ValueError("队列模型参数不一致")
        designs.append(d)
    return designs


def isolation_issue(folder):
    if os.name != "nt":
        return "隔离建模需要 Windows 和 SpaceClaim 2024 R2"
    install = os.environ.get("AWP_ROOT242")
    if not install or not (Path(install) / "scdm/SpaceClaim.exe").is_file():
        return "未找到 SpaceClaim 2024 R2，请检查 AWP_ROOT242"
    manifest = (
        Path(install) / "Addins/ApiServer/Presentation.ApiServerAddIn.Manifest.xml"
    )
    if not manifest.is_file():
        return "未找到 SpaceClaim 的 ApiServer 插件"
    try:
        version("ansys-geometry-core")
    except PackageNotFoundError:
        return "缺少建模依赖，请安装 requirements-ansys.txt"
    if psutil.virtual_memory().percent >= 85:
        return "内存占用达到 85%，释放内存后可继续"
    if shutil.disk_usage(folder).free < 2 * 2**30:
        return "建模磁盘可用空间不足 2 GiB，释放空间后可继续"
    return ""


def build(
    designs,
    root,
    existing,
    workers=1,
    stop=None,
    tick=None,
    runner=run,
    guard=None,
    *,
    isolated=False,
    allow_launch=True,
    publish=False,
):
    from .__main__ import busy

    designs = list(dict.fromkeys(designs))
    root = Path(root).resolve()
    if not designs or not 1 <= workers <= 16:
        raise ValueError("请检查队列和并发数")
    old = Path(existing)
    copy_only = all(
        (old / "Model" / d.name).is_file()
        and (old / "Model" / d.name).stat().st_size > 0
        for d in designs
    )
    if not copy_only and not allow_launch:
        raise RuntimeError("已有模型已变化，本次仅允许复制，请重新检查队列")
    if publish and copy_only:
        for d in designs:
            if tick:
                tick(d.name, "已有")
        return old, ["已有"] * len(designs)
    if isolated:
        workers = 1
    elif not copy_only and (guard or busy)():
        raise RuntimeError("检测到已运行的 ANSYS，暂不启动建模")
    src = ROOT / "Geometry"
    source_hash = {
        f: sha(src / f)
        for f in {
            "read_write.py",
            "cad_session.py",
            *(MODEL_DEFINITIONS[d.model]["script"] for d in designs),
        }
    }
    inputs = {
        d.name: sha(old / "Model" / d.name)
        for d in designs
        if (old / "Model" / d.name).is_file()
    }
    material = old / "Material/SYS.engd"
    batch = (
        root
        / fingerprint(
            [
                "spaceclaim-242" if isolated else "auto",
                sorted(d.name for d in designs),
                source_hash,
                inputs,
                sha(material) if material.is_file() else None,
            ]
        )[:16]
    )
    files = batch / "Files"
    models = files / "Model"
    paused = False

    def process(d):
        nonlocal paused
        if stop and stop.is_set():
            return "暂停"
        script = MODEL_DEFINITIONS[d.model]["script"]
        dest = models / d.name
        receipt = batch / "receipts" / (fingerprint(d.name)[:16] + ".json")
        previous = receipt if receipt.exists() else batch / receipt.name
        prior = old / "Model" / d.name
        if dest.exists() and previous.exists():
            try:
                if sha(dest) == json.loads(previous.read_text(encoding="utf8"))[
                    "hash"
                ] and (not prior.is_file() or sha(prior) == sha(dest)):
                    return "复用"
            except (ValueError, KeyError, TypeError, OSError):
                pass
        if (
            prior.is_file()
            and prior.stat().st_size > 0
            and prior.resolve() != dest.resolve()
        ):
            tmp = dest.with_suffix(".part")
            shutil.copyfile(prior, tmp)
            expected = sha(tmp)
            if expected != inputs.get(d.name) or expected != sha(prior):
                raise ValueError(f"复制过程中文件发生变化 {prior.name}")
            os.replace(tmp, dest)
            status = "已有"
        else:
            if copy_only:
                raise RuntimeError("已有模型已变化，请重新选择")
            for retry in range(2):
                if paused or (stop and stop.is_set()):
                    return "暂停"
                if isolated and (reason := isolation_issue(batch)):
                    paused = True
                    return "暂停 " + reason
                task = Path(tempfile.mkdtemp(dir=batch / "work", prefix="cad_"))
                (task / "Geometry").mkdir()
                (task / "tmp").mkdir()
                for f in [script, "read_write.py", "cad_session.py"]:
                    target = task / "Geometry" / f
                    shutil.copyfile(src / f, target)
                    if sha(target) != source_hash[f]:
                        raise ValueError("建模脚本已改变，请重新启动")
                env = {
                    k: v
                    for k, v in os.environ.items()
                    if not k.startswith(
                        ("FEA_", "STUDIO_", "PMI_", "MPI_", "PYTHONPATH", "PYTHONHOME")
                    )
                }
                env.update(
                    FEA_GEOMETRY_PREFIX=d.prefix,
                    TMP=str(task / "tmp"),
                    TEMP=str(task / "tmp"),
                    PYTHONUTF8="1",
                    PYTHONNOUSERSITE="1",
                )
                if isolated:
                    for key in (
                        "ANSRV_GEO_HOST",
                        "ANSRV_GEO_PORT",
                        "ANSYS_GEOMETRY_SERVICE_ROOT",
                        "API_ADDRESS",
                        "API_PORT",
                        "API_VERSION",
                        "ANS_DSCO_REMOTE_LOGS_FOLDER",
                    ):
                        env.pop(key, None)
                    env.update(
                        STUDIO_ISOLATED_CAD="1",
                        SPACECLAIM_MODE="2",
                        TMPDIR=str(task / "tmp"),
                        OMP_NUM_THREADS="1",
                        OPENBLAS_NUM_THREADS="1",
                        MKL_NUM_THREADS="1",
                    )
                try:
                    runner(
                        [
                            sys.executable,
                            "-B",
                            "-u",
                            str(task / "Geometry" / script),
                            *d.args,
                        ],
                        task,
                        env,
                        1200,
                    )
                    output = task / "Files" / "Model" / d.name
                    if not output.is_file() or not output.stat().st_size:
                        raise ValueError("未生成预期的 PMDB")
                    expected = sha(output)
                    os.replace(output, dest)
                    if sha(dest) != expected:
                        raise ValueError("归档模型校验失败")
                    status = "新建"
                    break
                except (OSError, RuntimeError, ValueError) as exc:
                    error = task / "cad_error.txt"
                    if isolated and error.is_file():
                        raise RuntimeError(
                            f"{error.read_text(encoding='utf8')}   详见 {task}"
                        ) from exc
                    if retry or (stop and stop.is_set()):
                        raise RuntimeError(f"{exc}   详见 {task}") from exc
        meta = {"file": d.name, "hash": expected, "status": status}
        if status == "新建":
            meta["attempt"] = task.name
        atomic(receipt, meta)
        if status == "新建" and not retire_cad(batch, task):
            return "新建 临时目录已保留，稍后可在项目文件检查"
        return status

    with exclusive(root):
        models.mkdir(exist_ok=True, parents=True)
        (batch / "receipts").mkdir(exist_ok=True)
        (batch / "work").mkdir(exist_ok=True)
        material = old / "Material/SYS.engd"
        if (
            material.exists()
            and material.resolve() != (files / "Material/SYS.engd").resolve()
        ):
            (files / "Material").mkdir(exist_ok=True)
            shutil.copyfile(material, files / "Material/SYS.engd")

        def task(d):
            nonlocal paused
            try:
                if (
                    publish
                    and d.name in inputs
                    and (old / "Model" / d.name).stat().st_size
                ):
                    status = "已有"
                else:
                    status = process(d)
                    if publish and not status.startswith("暂停"):
                        from .library import put

                        put(models / d.name, old / "Model" / d.name)
            except (ValueError, RuntimeError, OSError) as e:
                status = "失败 " + str(e)
                if isolated:
                    paused = True
            if tick:
                tick(d.name, status)
            return status

        with ThreadPoolExecutor(max_workers=workers) as executor:
            results = list(executor.map(task, designs))
    return (old if publish else files), results
