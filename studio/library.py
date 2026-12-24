"""Shared project inputs, preferences and path-independent lookup of prior plans."""

import json
import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

from .journal import fingerprint, sha
from .solver import LOAD, inputs, plan


class Preferences:
    """Each window updates only the fields it owns."""

    def __init__(self, runtime):
        self.file = runtime / "preferences.sqlite3"
        with closing(sqlite3.connect(self.file)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS settings(name TEXT PRIMARY KEY, value TEXT)"
            )

    def get(self, name, default=None):
        with closing(sqlite3.connect(self.file)) as db:
            row = db.execute(
                "SELECT value FROM settings WHERE name=?", (name,)
            ).fetchone()
        return json.loads(row[0]) if row else default

    def save(self, **values):
        with closing(sqlite3.connect(self.file)) as db, db:
            db.executemany(
                "INSERT OR REPLACE INTO settings VALUES (?,?)",
                [
                    (k, json.dumps(v, default=str, ensure_ascii=False))
                    for k, v in values.items()
                ],
            )

    def path(self, name, default):
        return Path(self.get(name) or default)


def put(source, target, expected=None):
    """Publish a verified independent copy. Never replace an existing file."""
    expected = expected or sha(source)
    if target.exists():
        if sha(target) == expected:
            return False
        raise FileExistsError(f"已保留同名不同内容的文件，请检查 {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with NamedTemporaryFile(dir=target.parent, suffix=".part", delete=False) as out:
            tmp = Path(out.name)
            with source.open("rb") as src:
                shutil.copyfileobj(src, out, 1024 * 1024)
        if sha(tmp) != expected:
            raise ValueError(f"复制校验失败 {source.name}")
        if os.name == "nt":
            tmp.rename(target)
        else:
            os.link(tmp, target)
        return True
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)


def convert_into(destination, writer, layout):
    """Validate a whole conversion before touching the library."""
    with TemporaryDirectory() as tmp:
        stage = Path(tmp) / "data"
        rows = writer(stage)
        ready = layout == 0 and all(LOAD.match(r[0]) for r in rows)
        out = (
            destination
            if ready
            else destination
            / ("原版分组" if layout == 1 else "CSV" if layout == 2 else "其他分布")
        )
        pending = []
        for src in stage.rglob("*"):
            if not src.is_file():
                continue
            rel = src.relative_to(stage)
            target = out / ("预览图" if ready and src.suffix == ".png" else "") / rel
            if target.exists():
                if sha(src) == sha(target):
                    continue
                if src.suffix == ".txt" and same_grid(src, target):
                    continue
                raise FileExistsError(
                    f"同名文件内容不同，已保留原文件。请改分组、输出名或保存目录后重试。{target}"
                )
            pending.append((src, target))
        for src, target in pending:
            put(src, target)
        return rows, out, ready


def same_grid(new, existing):
    """Tolerate numeric serialization round-off in legacy MATLAB exports."""
    import numpy as np

    from .flux import read_grid

    try:
        return all(
            x.shape == y.shape and np.allclose(x, y, rtol=1e-12, atol=0)
            for x, y in zip(read_grid(new), read_grid(existing))
        )
    except ValueError:
        return False


def import_inputs(source, project):
    """Import an existing Files directory or a single flat input folder."""
    from .solver import kind

    models = source / "Model" if (source / "Model").is_dir() else source
    heats = source / "Heatload" if (source / "Heatload").is_dir() else source
    pending = []
    for p in models.glob("*.pmdb"):
        kind(p)
        pending.append((p, project / "Model" / p.name))
    for p in heats.glob("*.txt"):
        if LOAD.match(p.name):
            pending.append((p, project / "Heatload" / p.name))
    material = source / "Material/SYS.engd"
    if material.is_file():
        pending.append((material, project / "Material/SYS.engd"))
    if not pending:
        raise ValueError("未找到 PMDB、可识别的热载荷或材料库")
    for p, target in pending:
        if not p.stat().st_size:
            raise ValueError(f"空文件 {p}")
        if target.exists() and sha(p) != sha(target):
            raise ValueError(f"未导入，库内已有同名不同内容的文件 {target}")
    return sum(put(p, target) for p, target in pending)


def _identity(case):
    """Only source paths may change. Keep the ordered loads and solver revision."""

    def without_path(ref):
        return {k: v for k, v in ref.items() if k != "path"}

    data = dict(case)
    del data["key"]
    for field in ("model", "material"):
        data[field] = without_path(case[field])
    data["heats"] = [without_path(h) for h in case["heats"]]
    return fingerprint(data)


def prior_cases(root, cases):
    db_path = root / "studio.sqlite3"
    if not db_path.exists():
        return cases
    with closing(
        sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        rows = list(
            db.execute(
                "SELECT id,manifest FROM tasks WHERE stage='thermal' AND state='done' ORDER BY updated DESC"
            )
        )
    needed = {_identity(c) for c in cases}
    existing = {key.removesuffix("-thermal") for key, _ in rows}
    prior = {}
    hashes = {}
    for task, manifest in rows:
        try:
            folder = (root / manifest).resolve().parent
            if not folder.is_relative_to(root.resolve()):
                continue
            spec = json.loads((folder / "case.json").read_text(encoding="utf8"))
            key = spec.pop("key")
            if key + "-thermal" != task or fingerprint(spec)[:20] != key:
                continue
            spec["key"] = key
            identity = _identity(spec)
            if identity not in needed or identity in prior:
                continue
            for _, ref in inputs(spec):
                path = Path(ref["path"])
                if path not in hashes:
                    hashes[path] = sha(path)
                if hashes[path] != ref["hash"]:
                    break
            else:
                prior[identity] = spec
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return [c if c["key"] in existing else prior.get(_identity(c), c) for c in cases]


def project_plan(root, *, heat_names=None, **cfg):
    """Limit solver discovery to the selected files, preserving original input identities."""
    if heat_names is None:
        cases = plan(**cfg)
    else:
        folder = Path(cfg.get("heat_dir") or Path(cfg["files"]) / "Heatload").resolve()
        with TemporaryDirectory() as tmp:
            for name in heat_names:
                if (
                    Path(name).name != name
                    or not LOAD.match(name)
                    or not name.lower().endswith(".txt")
                ):
                    raise ValueError("热载荷选择无效，请重新选择")
                source = folder / name
                if not source.is_file():
                    raise ValueError(f"选中的热载荷已移走，请重新选择 {name}")
                shutil.copyfile(source, Path(tmp) / name)
            cases = plan(**{**cfg, "heat_dir": tmp})
            for case in cases:
                for heat in case["heats"]:
                    heat["path"] = str(folder / heat["name"])
                del case["key"]
                case["key"] = fingerprint(case)[:20]
    return prior_cases(root, cases)
