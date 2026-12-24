"""Discover existing results in place. Never move project or checkpoint files."""

import csv
import json
import logging
import re
import sqlite3
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from .solver import LOAD

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Output:
    category: str
    title: str
    detail: str
    path: Path
    modified: float
    batch: Path | None = None


def destination(runtime, category):
    return runtime / "成果" / category


def remember(runtime, path):
    """Index only custom locations. Default exports are discoverable without an index."""
    if path.parent in (
        destination(runtime, "功率密度"),
        destination(runtime, "后处理"),
    ):
        return True
    return remember_paths(runtime, [path])


def remember_paths(runtime, paths):
    """Index explicit exports together, without a sidecar in the user's folder."""
    try:
        with closing(sqlite3.connect(runtime / "exports.sqlite3", timeout=1)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS exports(path TEXT PRIMARY KEY)")
            db.executemany(
                "INSERT OR IGNORE INTO exports VALUES (?)",
                [(str(path.resolve()),) for path in paths],
            )
        return True
    except (OSError, RuntimeError, sqlite3.Error) as exc:
        logger.warning("导出已完成，无法记录自选路径 %s", exc)
        return False


def _rows(file, query, warnings):
    if file.is_file():
        try:
            with closing(
                sqlite3.connect(file.as_uri() + "?mode=ro", uri=True, timeout=1)
            ) as db:
                yield from db.execute(query)
        except sqlite3.Error:
            warnings.append(f"{file.name} 暂不可读，请稍后刷新。")


def _summary(values):
    values = sorted(set(values))
    return "、".join(values[:4]) + (f" 等 {len(values)} 种" if len(values) > 4 else "")


def _model_title(models):
    parts = [model.stem.split("_") for model in models]
    title = _summary(cols[0] for cols in parts)
    try:
        lengths = {float(cols[4]) * 1000 for cols in parts}
    except (IndexError, ValueError):
        return title
    span = f"{min(lengths):g}"
    if len(lengths) > 1:
        span += f"–{max(lengths):g}"
    return f"{title}  ·  中部铜管 {span} mm"


def _export(path):
    if (
        path.suffix.lower() in (".png", ".tif", ".tiff", ".svg", ".pdf")
        and path.is_file()
    ):
        return Output(
            "后处理",
            path.name,
            "图片  ·  " + path.suffix[1:].upper(),
            path,
            path.stat().st_mtime,
        )
    if re.fullmatch(r"audit_\d{8}_\d{6}_\d{6}\.csv", path.name) and path.is_file():
        with path.open(encoding="utf-8-sig", newline="") as source:
            counts = Counter(r.get("status") for r in csv.DictReader(source))
        title = (
            f"一致 {counts['match']}  ·  不一致 {counts['mismatch']}  ·  无模板 {counts['no reference']}"
            if counts
            else path.name
        )
        return Output("载荷核对", title, "CSV", path, path.stat().st_mtime)
    if path.is_file() and path.suffix.lower() in (".txt", ".csv", ".xlsx"):
        kind = "后处理" if path.suffix.lower() == ".xlsx" else "功率密度"
        return Output(
            kind, path.name, path.suffix[1:].upper(), path, path.stat().st_mtime
        )
    if not path.is_dir():
        return
    if re.fullmatch(r"Report_\d{8}_\d{6}_\d{6}", path.name):
        book = path / "面形统计.xlsx"
        if book.is_file() and (path / "report_index.json").is_file():
            data = json.loads((path / "report_index.json").read_text(encoding="utf8"))
            title = f"面形统计  ·  {data['scope']}"
            detail = f"{int(data['count'])} 条  ·  Excel"
            if path.with_suffix(".zip").is_file():
                detail += " + ZIP"
            return Output("后处理", title, detail, path, book.stat().st_mtime)
    if re.fullmatch(r"Heatload_\d{8}_\d{6}_\d{6}", path.name):
        files = [
            p
            for pattern in ("*", "*/*/*")
            for p in path.glob(pattern)
            if p.suffix.lower() in (".txt", ".csv") and p.is_file()
        ]
        if files:
            labels = [m for f in files if (m := LOAD.match(f.name))]
            title = files[0].stem
            if labels:
                title = (
                    _summary(m[3] for m in labels)
                    + "  ·  "
                    + _summary(m[2] for m in labels)
                )
            formats = _summary(f.suffix[1:].upper() for f in files)
            return Output(
                "功率密度",
                title,
                f"{len(files)} 份  ·  {formats}",
                path,
                path.stat().st_mtime,
            )


def catalog(runtime, include_stages=True):
    runtime = Path(runtime).resolve()
    warnings = []
    items = []
    for batch in (runtime / "geometry").glob("*"):
        if not re.fullmatch("[0-9a-f]{16}", batch.name):
            continue
        try:
            folder = batch / "Files/Model"
            models = [
                p for p in folder.glob("*.pmdb") if p.is_file() and p.stat().st_size
            ]
            if models:
                items.append(
                    Output(
                        "建模",
                        _model_title(models),
                        f"{len(models)} 件  ·  PMDB",
                        folder,
                        folder.stat().st_mtime,
                        batch,
                    )
                )
        except OSError:
            warnings.append("部分模型目录暂不可读。")

    exports = set()
    for category, pattern in (
        ("功率密度", "Heatload_*"),
        ("后处理", "Report_*"),
        ("载荷核对", "audit_*.csv"),
    ):
        for folder in (runtime, destination(runtime, category)):
            exports.update(folder.glob(pattern))
    for (saved,) in _rows(
        runtime / "exports.sqlite3", "SELECT path FROM exports", warnings
    ):
        if isinstance(saved, str) and Path(saved).is_absolute():
            exports.add(Path(saved))
    for path in exports:
        try:
            if output := _export(path):
                items.append(output)
        except (OSError, ValueError, TypeError, KeyError, csv.Error):
            warnings.append("部分导出记录暂不可读。")

    if not include_stages:
        items.sort(key=lambda item: (item.modified, str(item.path)), reverse=True)
        return items, " ".join(dict.fromkeys(warnings))
    queue = runtime / "queue"
    stages = {
        "thermal": ("温度场", "out/Thermal"),
        "structure": ("结构变形", "out/Deformation_all"),
        "optics": ("面形指标", "optics.json"),
    }
    query = "SELECT title, stage, manifest, updated FROM tasks WHERE state='done'"
    for title, stage, manifest, updated in _rows(
        queue / "studio.sqlite3", query, warnings
    ):
        if stage not in stages or not manifest:
            continue
        try:
            record = (queue / manifest).resolve()
            if (
                record.name != "verified.json"
                or not record.is_relative_to(queue)
                or not record.is_file()
            ):
                continue
            label, relative = stages[stage]
            path = (record.parent / relative).resolve()
            if path.is_relative_to(record.parent) and path.exists():
                items.append(Output("求解", title, label, path, float(updated)))
        except (OSError, ValueError, TypeError, RuntimeError):
            warnings.append("部分求解记录暂不可读。")
    items.sort(key=lambda item: (item.modified, str(item.path)), reverse=True)
    return items, " ".join(dict.fromkeys(warnings))
