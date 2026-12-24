"""Read-only result discovery, profile comparisons and independent exports."""

import json
import os
import re
import shutil
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import numpy as np
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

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

    def curve(self):
        if sha(self.file) != self.digest:
            raise ValueError(f"{self.file.name} 已更改，请刷新")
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
            spec = json.loads(
                (root / r["manifest"]).with_name("case.json").read_text(encoding="utf8")
            )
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
                archive = json.loads(index.read_text(encoding="utf8"))
                if archive["format"] != "studio-1":
                    raise ValueError("无法识别工况版本")
                family = fingerprint([archive["series"], base.parent.name])
                for missing in sorted(set(archive["records"]) - set(files)):
                    yield Record(
                        base / missing, issue="路径文件缺失，请在项目文件中补齐结果"
                    )
            except (KeyError, ValueError, TypeError, OSError) as exc:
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
                        wave = name.split("_")[2]
                        yield Record(
                            base / name,
                            group=archive["series"]["group"],
                            configuration=family,
                            family=family + archive["waves"][wave],
                            digest=entry["hash"],
                        )
                    except (KeyError, IndexError, TypeError):
                        yield Record(
                            base / name, issue="未登记的路径文件，请补齐结果或检查来源"
                        )
                    continue
                group = base.relative_to(root).as_posix()
                yield Record(base / name, group="" if group == "." else group)


def scan(root, span=0, beams=(), group="", length=None):
    records = []
    for r in sources(root):
        records.append(r)
        if r.issue:
            continue
        match = NAME.match(r.file.name)
        if match:
            r.mirror = match[1].upper()
            r.wave, r.temp, r.length = map(float, match.groups()[1:])
            if r.length <= 5:
                r.length = round(r.length * 1000, 9)
        if span:
            if not group:
                raise ValueError("截取光斑前请先指定 Excel 分组")
            if r.mirror and r.mirror != re.split(r"[ _]", group)[0]:
                records.pop()
                continue
            if not r.family and r.group:
                folders = r.group.split("/")
                if any(
                    re.fullmatch(r"\d+(?:\.\d+)?[kK](?:[hH][zZ])?", folder)
                    and folder.lower() != group.rsplit("_", 1)[-1].lower()
                    for folder in folders
                ):
                    records.pop()
                    continue
            if r.family and r.group != group:
                records.pop()
                continue
            matches = [b for b in beams if b.label == group and b.nm == r.wave]
            if len(matches) != 1:
                r.issue = "无法唯一匹配波长"
                continue
            r.foot = span * matches[0].sx
        try:
            if r.digest and sha(r.file) != r.digest:
                raise ValueError("路径文件与归档不符，请检查文件或从断点补齐")
            r.digest = sha(r.file)
            r.metrics = profile(r.file, r.foot, length)[0]
            r.mirror_mm = r.metrics["mirror_mm"]
            r.clipped = bool(r.foot and r.foot > r.metrics["footprint_mm"] + 1e-6)
            if sha(r.file) != r.digest:
                raise ValueError("文件仍在写入")
            if any(
                v is not None and not np.isfinite(v)
                for k, v in r.metrics.items()
                if k != "file"
            ):
                raise ValueError("存在非有限指标")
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


def export_report(records, dest, scope, png=None, collect=False, pack=False):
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
            r.group,
            r.issue or ("已检查" if r.checked else "样本不足，未检查突变"),
            str(r.file),
        ]
        for ws in [sheet, suspect] if r.issue else [sheet]:
            ws.append(values)
            for c in ws[ws.max_row]:
                if isinstance(c.value, str):
                    c.data_type = "s"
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
    book.save(dest / "面形统计.xlsx")
    if png:
        (dest / "当前视图.png").write_bytes(png)
    if pack:
        with ZipFile(dest.with_suffix(".zip"), "x", compression=ZIP_DEFLATED) as bundle:
            for p in dest.rglob("*"):
                if p.is_file():
                    bundle.write(p, p.relative_to(dest))
    return dest
