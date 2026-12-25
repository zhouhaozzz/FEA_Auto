"""Read-only result discovery, profile comparisons and independent exports."""

import hashlib
import json
import os
import re
import shutil
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import numpy as np
from openpyxl import Workbook
from openpyxl.cell import Cell
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from src.path_window import path_bounds, validate_header

from .journal import fingerprint, sha
from .optics import profile

NAME = re.compile(
    r"^\d+_(M\d+)_(\d+(?:\.\d+)?)nm_(-?\d+(?:\.\d+)?)_(\d+(?:\.\d+)?)_path\.txt$",
    re.IGNORECASE,
)
METRICS = {
    "height_nm": "高度 σ / nm",
    "slope_nrad": "斜率 RMS / nrad",
    "PV_nm": "峰谷差 / nm",
    "detrended_nm": "去二次高度 / nm",
    "detrended_nrad": "去二次斜率 / nrad",
    "radius_km": "曲率半径 / km",
    "footprint_mm": "实际范围 / mm",
    "full_height_nm": "全长高度 / nm",
    "full_slope_nrad": "全长斜率 / nrad",
    "rotation_urad": "转角 / µrad",
    "legacy_PV_nm": "原版最大值 / nm",
}


@dataclass
class Record:
    file: Path
    mirror: str = ""
    wave: float | None = None
    temp: float | None = None
    length: float | None = None
    group: str = ""
    metrics: dict = field(default_factory=dict)
    issue: str = ""
    foot: float | None = None
    digest: str = ""
    family: str = ""
    configuration: str = ""
    checked: bool = False
    clipped: bool = False
    mirror_mm: float | None = None

    model_mm: float | None = None
    index_file: str = ""
    index_digest: str = ""
    copper_unit: str = ""
    model_name: str = ""
    model_digest: str = ""
    beam_source: str = ""
    beam_group: str = ""
    span: int = 0
    sigma_mm: float | None = None
    beam_file: str = ""
    beam_digest: str = ""
    heat_digest: str = ""
    skip_first: bool | None = None
    bounds: dict = field(default_factory=dict)

    @property
    def title(self):
        if not self.mirror:
            return self.file.stem
        return f"{self.mirror} · {self.wave:g} nm · {self.length:g} mm"

    @property
    def series(self):
        return (
            self.mirror,
            self.wave,
            self.temp,
            self.group,
            self.family,
            self.mirror_mm,
        )

    @property
    def summary(self):
        m = self.bounds
        if not m or self.mirror_mm is None:
            return self.issue
        x = m["center_x_mm"]
        ref = f"中心 X {x:g} mm" if x is not None else "仅 S，缺少 X"
        width = f"{self.span}σ（σ = {self.sigma_mm:g} mm）" if self.span else "全长"
        return (
            f"镜长 {self.mirror_mm:g} mm   {ref}   中心 S {m['center_s_mm']:g} mm\n"
            f"{width}   实取 S {m['start_s_mm']:g}–{m['end_s_mm']:g} mm   "
            f"{m['points']}/{m['samples']} 点"
            + ("（截至全长）" if self.clipped else "")
            + (f"\n{self.beam_group}   {self.beam_file}" if self.span else "")
        )

    def curve(self):
        check_sources([self])
        _, x, y, residual = profile(self.file, self.foot)
        return x, y, residual


def checkpoint(root, row, parent, *, with_digests=False):
    manifest = (root / row["manifest"]).resolve()
    if not manifest.is_relative_to(root) or sha(manifest) != row["digest"]:
        raise ValueError("清单校验失败")
    data = json.loads(manifest.read_text(encoding="utf8"))
    if data["id"] != row["id"] or data["parent"] != parent or not data["files"]:
        raise ValueError("上游断点已变化")
    files = []
    for name, digest in data["files"].items():
        file = (manifest.parent / name).resolve()
        if not file.is_relative_to(manifest.parent) or sha(file) != digest:
            raise ValueError(f"{file.name} 校验失败")
        files.append((file, digest) if with_digests else file)
    return files


def verified(root):
    uri = (root / "studio.sqlite3").as_uri() + "?mode=ro"
    db = sqlite3.connect(uri, uri=True, timeout=3)
    db.row_factory = sqlite3.Row
    try:
        rows = {
            r["id"]: r for r in db.execute("SELECT * FROM tasks WHERE state='done'")
        }
    finally:
        db.close()
    for key, r in rows.items():
        if r["stage"] != "structure":
            continue
        try:
            ident = key.removesuffix("-structure")
            hot = rows[ident + "-thermal"]
            checkpoint(root, hot, ident)
            paths = checkpoint(root, r, hot["digest"])
            case_path = (root / r["manifest"]).with_name("case.json")
            raw = case_path.read_bytes()
            spec = json.loads(raw)
            if spec.pop("key") != ident or fingerprint(spec)[:20] != ident:
                raise ValueError("任务参数不符")
            geometry = spec["model"]["name"].split("_")
            family = fingerprint(
                [
                    geometry[:4] + geometry[5:],
                    spec["cfg"],
                    spec["material"]["hash"],
                    spec["revision"],
                ]
            )
            for file in paths:
                if file.name.endswith("_path.txt"):
                    heat = next(
                        h for h in spec["heats"] if "_" + h["wave"] + "_" in file.name
                    )
                    yield Record(
                        file,
                        group=Path(heat["name"]).stem.split("_", 2)[2],
                        family=family + heat["hash"],
                        model_mm=float(geometry[1]) * 1000,
                        index_file=str(case_path),
                        index_digest=hashlib.sha256(raw).hexdigest(),
                        model_name=spec["model"]["name"],
                        model_digest=spec["model"]["hash"],
                        skip_first=spec["cfg"].get("skip_first"),
                        heat_digest=heat["hash"],
                        configuration=family,
                    )
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            IndexError,
            StopIteration,
        ) as exc:
            yield Record(root / ident, issue=f"未通过断点校验 {exc}")


def sources(root):
    root = Path(root).resolve()
    if not root.is_dir():
        return
    for parent in root.parents:
        if (parent / "studio.sqlite3").is_file():
            for r in verified(parent):
                if r.file.is_relative_to(root):
                    yield r
            return
    for folder, dirs, files in os.walk(root):
        base = Path(folder)
        if "studio.sqlite3" in files:
            dirs.clear()
            yield from verified(base)
            continue
        if "report_index.json" in files:
            dirs.clear()
            continue
        index = base.parent / "工况.json"
        archive = None
        if base.name == "path" and index.is_file():
            try:
                raw = index.read_bytes()
                archive = json.loads(raw)
                index_digest = hashlib.sha256(raw).hexdigest()
                if archive["format"] != "studio-1":
                    raise ValueError("无法识别工况版本")
                series = archive["series"]
                family = fingerprint([series, base.parent.name])
                models = {}
                for model, digest in archive["models"].items():
                    parts = model.split("_")
                    if parts[:4] + parts[5:] != series["geometry"]:
                        raise ValueError("模型与工况几何不一致")
                    models[parts[4]] = model, digest
                for missing in sorted(set(archive["records"]) - set(files)):
                    yield Record(
                        base / missing, issue="路径文件缺失，请在项目文件中补齐结果"
                    )
            except (
                KeyError,
                ValueError,
                TypeError,
                OSError,
                IndexError,
                AttributeError,
            ) as exc:
                yield Record(base, issue=f"工况索引不可读 {exc}")
                continue
        for name in sorted(files):
            if name.lower().endswith("_path.txt"):
                # The legacy solver writes a reduced two-column copy alongside the full path.
                if (
                    base != root
                    and base.name.casefold() == "deformation"
                    and (base.parent / "Deformation_all" / name).is_file()
                ):
                    continue
                if archive is not None:
                    try:
                        entry = archive["records"][name]
                        parts = name.split("_")
                        wave = parts[2]
                        model, model_digest = models[parts[4]]
                        if parts[1] != series["geometry"][0]:
                            raise ValueError("镜号不符")
                        yield Record(
                            base / name,
                            group=archive["series"]["group"],
                            configuration=family,
                            family=family + archive["waves"][wave],
                            digest=entry["hash"],
                            model_mm=float(series["geometry"][1]) * 1000,
                            index_file=str(index),
                            index_digest=index_digest,
                            model_name=model,
                            model_digest=model_digest,
                            skip_first=archive["series"]["settings"].get("skip_first"),
                            heat_digest=archive["waves"][wave],
                        )
                    except (KeyError, IndexError, TypeError, ValueError):
                        yield Record(
                            base / name, issue="未登记的路径文件，请补齐结果或检查来源"
                        )
                    continue
                group = base.relative_to(root).as_posix()
                yield Record(base / name, group="" if group == "." else group)


AUTO_GROUP = "自动匹配"


def historical_group(path):
    """Only use frequency directories next to a path or its wavelength."""
    parent = path.parent
    if re.fullmatch(r"[\d.]+nm|path|deformation_all", parent.name, re.IGNORECASE):
        parent = parent.parent
    if not re.fullmatch(r"\d+(?:\.\d+)?k(?:hz)?", parent.name, re.IGNORECASE):
        return "", ""
    name = parent.parent.name
    return (name if re.fullmatch(r"M\d+ .+", name, re.IGNORECASE) else "", parent.name)


def compatible(r, label):
    if re.split(r"[ _]", label)[0].upper() != r.mirror:
        return False
    if r.family:
        return label == r.group
    family, freq = historical_group(r.file)
    prefix, _, suffix = label.rpartition("_")
    return (not family or prefix.casefold() == family.casefold()) and (
        not freq or suffix.casefold() == freq.casefold()
    )


def match_beam(r, beams, group):
    """Only infer a group when mirror, frequency and wavelength resolve uniquely."""
    candidates = [
        b
        for b in beams
        if b.nm == r.wave
        and compatible(r, b.label)
        and (group == AUTO_GROUP or group == b.label)
    ]
    if len(candidates) != 1:
        raise ValueError(
            f"{r.mirror} {r.wave:g} nm 光斑匹配到 {len(candidates)} 组，请检查 Excel 或指定参数组"
        )
    return candidates[0]


def measure(r, length=None):
    raw = r.file.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if r.digest and digest != r.digest:
        raise ValueError("路径文件与归档不符，请检查文件或从断点补齐")
    r.digest = digest
    stream = BytesIO(raw)
    validate_header(stream.readline())
    a = np.loadtxt(stream, ndmin=2, comments=None)
    if a.shape[1] < 5 or not np.isfinite(a).all():
        raise ValueError("路径数据缺列或包含非有限数值")
    r.bounds = path_bounds(a[:, 0], a[:, 1], r.foot, r.model_mm)
    if length is not None and not np.isclose(length, r.bounds["mirror_mm"], rtol=1e-4):
        raise ValueError("指定镜长与路径长度不符")
    # Keep the solver's full-length kernel and checkpoint fingerprint unchanged.
    metrics, offsets, *_ = profile(r.file, r.foot)
    if len(offsets) != r.bounds["points"] or not np.allclose(
        offsets[[0, -1]] + r.bounds["center_s_mm"],
        [r.bounds["start_s_mm"], r.bounds["end_s_mm"]],
    ):
        raise ValueError("实际取样区间与路径不一致")
    if sha(r.file) != r.digest:
        raise ValueError("文件仍在写入")
    if any(
        v is not None and not np.isfinite(v) for k, v in metrics.items() if k != "file"
    ):
        raise ValueError("存在非有限指标")
    r.metrics = metrics
    r.mirror_mm = metrics["mirror_mm"]
    r.clipped = bool(r.foot and r.foot > r.mirror_mm + 1e-6)


def scan(root, span=0, beams=(), group=AUTO_GROUP, length=None, *, beam_file=None):
    if span not in (0, 2, 4, 6):
        raise ValueError("请选择全长或 2σ、4σ、6σ")
    beam_digest = ""
    if span and beam_file:
        from .flux import workbook

        beam_file = Path(beam_file).resolve()
        beam_digest = sha(beam_file)
        beams = workbook(beam_file)
        if sha(beam_file) != beam_digest:
            raise ValueError("光斑参数文件正在变化，请刷新")

    records = []
    for r in sources(root):
        records.append(r)
        if r.issue:
            continue
        match = NAME.match(r.file.name)
        if match:
            r.mirror = match[1].upper()
            r.wave, r.temp, r.length = map(float, match.groups()[1:])
            if r.model_name:
                # Mechanical writes the same metre-valued token used by the model.
                if (
                    match[4] != r.model_name.split("_")[4]
                    or r.mirror != r.model_name.split("_")[0]
                ):
                    r.issue = "镜号或铜管长度与模型文件名不符"
                    continue
                r.copper_unit = "模型文件名 (m)"
                r.length = round(r.length * 1000, 9)
            else:
                # Preserve the two naming conventions used in legacy exports.
                r.copper_unit = "旧文件名 (m)" if r.length <= 5 else "旧文件名 (mm)"
                if r.length <= 5:
                    r.length = round(r.length * 1000, 9)
        if span and not group:
            raise ValueError("截取光斑前请先指定 Excel 分组")
        if span and r.mirror and group != AUTO_GROUP and not compatible(r, group):
            records.pop()
            continue
        try:
            if span:
                if not r.mirror:
                    raise ValueError("无法从文件名识别镜号与波长")
                beam = match_beam(r, beams, group)
                r.beam_group, r.sigma_mm, r.span = beam.label, beam.sx, span
                r.beam_file, r.beam_digest = str(beam_file or ""), beam_digest
                r.beam_source = (
                    "手动指定"
                    if group != AUTO_GROUP
                    else "求解工况"
                    if r.family
                    else "历史目录与波长"
                    if historical_group(r.file)[1]
                    else "镜号与波长唯一匹配"
                )
                r.foot = span * beam.sx
            measure(r, length)
        except (ValueError, ArithmeticError, OSError, np.linalg.LinAlgError) as exc:
            r.metrics = {}
            r.issue = str(exc)
    anomalies(records)
    return sorted(
        records,
        key=lambda r: (r.mirror, r.temp or 0, r.length or 0, r.wave or 0, r.group),
    )


def groups(records):
    grouped = defaultdict(list)
    for r in records:
        if r.metrics and r.mirror:
            grouped[r.series].append(r)
    for items in grouped.values():
        yield sorted(items, key=lambda r: r.length)


def anomalies(records):
    # Keep the original local-neighbour thresholds. Never compare unrelated scans.
    for items in groups(records):
        xs = np.array([r.length for r in items])
        if len(set(xs)) != len(xs):
            for r in items:
                r.issue = "存在同条件同长度记录，需区分来源"
            continue
        if len(items) < 4:
            continue
        for r in items:
            r.checked = True
        for key, floor in {
            "height_nm": 0.35,
            "slope_nrad": 8,
            "detrended_nm": 0.08,
            "detrended_nrad": 2,
        }.items():
            ys = np.array([r.metrics[key] for r in items])
            threshold = max(floor, 8 * np.median(np.abs(np.diff(ys))))
            for i, r in enumerate(items):
                if i == 0 or i == len(items) - 1:
                    a, b = (1, 2) if i == 0 else (-3, -2)
                    expected = ys[a] + (ys[b] - ys[a]) * (xs[i] - xs[a]) / (
                        xs[b] - xs[a]
                    )
                else:
                    neighbors = [
                        ys[j]
                        for j in (i - 2, i - 1, i + 1, i + 2)
                        if 0 <= j < len(items)
                    ]
                    expected = np.median(neighbors)
                if abs(ys[i] - expected) > threshold:
                    r.issue = (
                        r.issue
                        + "  "
                        + f"{METRICS[key]} 偏差 {abs(ys[i] - expected):.4g} > {threshold:.4g}"
                    ).strip()


def check_sources(records):
    checked = set()
    for r in records:
        if r.digest and (not r.file.is_file() or sha(r.file) != r.digest):
            raise ValueError(f"{r.file.name} 已改变，请刷新数据")
        for source, expected, label in [
            (r.beam_file, r.beam_digest, "光斑参数"),
            (r.index_file, r.index_digest, "工况索引"),
        ]:
            if expected and (source, expected) not in checked:
                if not Path(source).is_file() or sha(source) != expected:
                    raise ValueError(f"{label}已改变，请刷新数据")
                checked.add((source, expected))


TRACE = {
    "center_s_mm": "中心 S / mm",
    "center_x_mm": "中心 X / mm",
    "start_s_mm": "起点 S / mm",
    "end_s_mm": "终点 S / mm",
    "start_x_mm": "起点 X / mm",
    "end_x_mm": "终点 X / mm",
    "points": "取样点数",
    "samples": "全长点数",
}
DETAILS = {
    "copper_unit": "铜管长度来源",
    "model_mm": "模型标称长度 / mm",
    "model_name": "模型名",
    "model_digest": "归档模型 SHA-256",
    "beam_group": "光斑组",
    "beam_source": "光斑匹配依据",
    "span": "倍率",
    "sigma_mm": "子午 σ / mm",
    "beam_file": "光斑参数文件",
    "beam_digest": "参数表 SHA-256",
    "digest": "路径 SHA-256",
    "heat_digest": "归档热载 SHA-256",
    "configuration": "工况标识",
    "index_file": "工况文件",
    "index_digest": "工况文件 SHA-256",
}


def append_values(sheet, values):
    # Do not scan every existing row to format the last one. Never evaluate source strings.
    cells = []
    for value in values:
        cell = Cell(sheet, value=value)
        if isinstance(value, str):
            cell.data_type = "s"
        cells.append(cell)
    sheet.append(cells)


def optics_report(root, output, excel=None, span=6, label=None):
    """Retain the command-line Optics sheet's metric names, append provenance."""
    if label and not excel:
        raise ValueError("指定光斑组需要 --excel 参数")
    records = scan(
        root, span if excel else 0, group=label or AUTO_GROUP, beam_file=excel
    )
    if not records:
        raise ValueError("没有找到匹配的 *_path.txt")
    book = Workbook()
    sheet = book.active
    sheet.title = "Optics"
    for index, r in enumerate(records):
        if not r.metrics:
            raise ValueError(f"{r.file.name} {r.issue}")
        row = {
            **r.metrics,
            **r.bounds,
            **{k: getattr(r, k) for k in DETAILS},
            "skip_first": r.skip_first,
            "clipped": r.clipped,
            "issue": r.issue,
            "path": str(r.file),
        }
        if index == 0:
            sheet.append(list(row))
        append_values(sheet, row.values())
    sheet.freeze_panes = "B2"
    sheet.auto_filter.ref = sheet.dimensions
    for col in sheet.columns:
        sheet.column_dimensions[col[0].column_letter].width = (
            42 if col[0].column == 1 else 22
        )
    check_sources(records)
    with Path(output).open("xb") as stream:
        book.save(stream)
    return records


def export_report(records, dest, scope, png=None, collect=False, pack=False):
    check_sources([r for r in records if r.metrics])
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=False)
    (dest / "report_index.json").write_text(
        json.dumps(dict(scope=scope, count=len(records)), ensure_ascii=False),
        encoding="utf8",
    )
    book = Workbook()
    sheet = book.active
    sheet.title = "面形统计"
    suspect = book.create_sheet("待复核")
    headings = [
        "镜号",
        "波长 / nm",
        "温度 / °C",
        "铜管 / mm",
        "分析范围",
        "光斑设定 / mm",
        "镜长 / mm",
        *METRICS.values(),
        *TRACE.values(),
        *DETAILS.values(),
        "求解跳过首行",
        "来源分组",
        "复核说明",
        "原文件",
    ]
    for ws in (sheet, suspect):
        ws.append(headings)
        ws.freeze_panes = "E2"
        for i, c in enumerate(ws[1], 1):
            c.fill = PatternFill("solid", fgColor="1A4A52")
            c.font = Font(color="FFFFFF", bold=True)
            ws.column_dimensions[get_column_letter(i)].width = (
                22 if i <= len(headings) - 3 else 55
            )
    for n, r in enumerate(records, 1):
        values = [
            r.mirror,
            r.wave,
            r.temp,
            r.length,
            scope + ("（截至全长）" if r.clipped else ""),
            r.foot,
            r.mirror_mm,
            *[r.metrics.get(k) for k in METRICS],
            *(r.bounds.get(k) for k in TRACE),
            *(getattr(r, k) for k in DETAILS),
            "缺少记录" if r.skip_first is None else "是" if r.skip_first else "否",
            r.group,
            r.issue or ("已检查" if r.checked else "样本不足，未检查突变"),
            str(r.file),
        ]
        for ws in [sheet, suspect] if r.issue else [sheet]:
            append_values(ws, values)
        if collect and r.metrics:
            if sha(r.file) != r.digest:
                raise ValueError("原文件有变化，请刷新后再导出")
            d = dest / "raw" / (r.mirror or "other") / str(n)
            d.mkdir(parents=True)
            shutil.copyfile(r.file, d / r.file.name)
            face = r.file.with_name(r.file.name[:-9] + "_face.txt")
            if not face.exists() and face.parent.name.lower() == "path":
                face = face.parent.parent / "face" / face.name
            if face.exists():
                shutil.copyfile(face, d / face.name)
    for ws in (sheet, suspect):
        ws.auto_filter.ref = ws.dimensions
    check_sources([r for r in records if r.metrics])
    book.save(dest / "面形统计.xlsx")
    if png:
        (dest / "当前视图.png").write_bytes(png)
    if pack:
        with ZipFile(dest.with_suffix(".zip"), "x", compression=ZIP_DEFLATED) as bundle:
            for p in dest.rglob("*"):
                if p.is_file():
                    bundle.write(p, p.relative_to(dest))
    return dest
