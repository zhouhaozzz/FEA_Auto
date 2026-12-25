"""Publish complete, verified groups without relocating or mutating the queue."""

import csv
import hashlib
import io
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from .figures import write_image
from .journal import exclusive, fingerprint, sha
from .library import put
from .results import METRICS, NAME, checkpoint
from .solver import STAGES


def _verified(queue, rows, key):
    parent = key
    stages = {}
    for stage in STAGES:
        row = rows[key + "-" + stage]
        files = checkpoint(queue, row, parent, with_digests=True)
        manifest = queue / row["manifest"]
        spec = json.loads(manifest.with_name("case.json").read_text(encoding="utf8"))
        if spec.pop("key") != key or fingerprint(spec)[:20] != key:
            raise ValueError("任务参数与断点不符")
        stages[stage] = {p.name: (p, digest) for p, digest in files}
        parent = row["digest"]
    return spec, stages


def _series(spec):
    geometry = spec["model"]["name"].split("_")
    if not re.fullmatch(r"M\d+", geometry[0]):
        raise ValueError("镜号不规范")
    return dict(
        geometry=geometry[:4] + geometry[5:],
        settings=spec["cfg"],
        material=spec["material"]["hash"],
        revision=spec["revision"],
        group=Path(spec["heats"][0]["name"]).stem.split("_", 2)[2],
    )


def _folder(base, spec, cache):
    """One flat mirror directory unless distinct configurations actually coexist."""
    series = _series(spec)
    mirror = base / series["geometry"][0]
    waves = {h["wave"]: h["hash"] for h in spec["heats"]}
    model = spec["model"]
    for index in range(1, 10000):
        folder = mirror if index == 1 else mirror / f"工况 {index:02}"
        if not folder.resolve().is_relative_to(base.resolve()):
            raise ValueError("结果目录超出项目")
        if folder not in cache:
            file = folder / "工况.json"
            if file.is_file():
                data = json.loads(file.read_text(encoding="utf8"))
                if not isinstance(data, dict) or data.get("format") != "studio-1":
                    continue
            elif any(
                (folder / name).exists()
                for name in ("path", "face", "Thermal", "面形汇总.csv")
            ):
                continue
            else:
                data = dict(
                    format="studio-1", series=series, waves={}, models={}, records={}
                )
                write_image(file, json.dumps(data, ensure_ascii=False).encode("utf8"))
            cache[folder] = data
        data = cache[folder]
        if data["series"] != series or any(
            data["waves"].get(k, v) != v for k, v in waves.items()
        ):
            continue
        if data["models"].get(model["name"], model["hash"]) != model["hash"]:
            continue
        data["waves"].update(waves)
        data["models"][model["name"]] = model["hash"]
        return folder, data
    raise ValueError("找不到可用的工况目录")


def _publish(folder, data, spec, stages):
    table = stages["optics"]["optics.json"][0]
    metrics = {
        entry["file"]: entry for entry in json.loads(table.read_text(encoding="utf8"))
    }
    geometry = spec["model"]["name"].split("_")
    jobs = []
    entries = {}
    for i, load in enumerate(spec["heats"], 1):
        names = [
            n
            for n in stages["structure"]
            if (m := NAME.fullmatch(n))
            and m[1] == geometry[0]
            and m[2] + "nm" == load["wave"]
            and m[4] == geometry[4]
            and float(m[3]) == spec["cfg"]["temperature"]
        ]
        if len(names) != 1:
            raise ValueError("路径文件与镜号、波长或长度不符")
        path = names[0]
        prefix = path.removesuffix("_path.txt")
        face = prefix + "_face.txt"
        (hot,) = [
            v
            for n, v in stages["thermal"].items()
            if f"_Heat{i}_" in n and n.endswith(".txt")
        ]
        for (source, digest), kind, name in [
            (hot, "Thermal", prefix + "_temperature.txt"),
            (stages["structure"][face], "face", face),
            (stages["structure"][path], "path", path),
        ]:
            target = folder / kind / name
            if not target.resolve().is_relative_to(folder.resolve()):
                raise ValueError("输出位置超出镜号目录")
            jobs.append((source, target, digest))
        entries[path] = dict(
            hash=stages["structure"][path][1], metrics=metrics[Path(path).stem]
        )
    for source, target, digest in jobs:
        put(source, target, digest)
    data["records"].update(entries)


def _summary(folder, data):
    text = io.StringIO(newline="")
    writer = csv.writer(text)
    writer.writerow(
        [
            "镜号",
            "波长 / nm",
            "水温 / °C",
            "铜管 / mm",
            *METRICS.values(),
            "路径文件",
            "分析范围",
            "实测镜长 / mm",
            "模型标称长度 / mm",
            "路径 SHA-256",
            "热载 SHA-256",
            "求解跳过首行",
        ]
    )
    for name, entry in sorted(data["records"].items()):
        m = NAME.fullmatch(name)
        if not m:
            raise ValueError(f"工况索引中有无效的路径文件名 {name}")
        writer.writerow(
            [
                m[1],
                float(m[2]),
                float(m[3]),
                round(1000 * float(m[4]), 9),
                *(entry["metrics"].get(k) for k in METRICS),
                name,
                "全长",
                entry["metrics"].get("mirror_mm"),
                float(data["series"]["geometry"][1]) * 1000,
                entry["hash"],
                data["waves"][m[2] + "nm"],
                data["series"]["settings"].get("skip_first"),
            ]
        )
    csv_path = folder / "面形汇总.csv"
    content = text.getvalue().encode("utf-8-sig")
    digest = hashlib.sha256(content).hexdigest()
    current = sha(csv_path) if csv_path.exists() else None
    if current not in (None, digest, data.get("summary")):
        raise ValueError(f"{csv_path} 已被编辑，保留原表。请移走后补齐。")
    if current != digest:
        write_image(csv_path, content, replace=current is not None)
    data["summary"] = digest
    write_image(
        folder / "工况.json",
        json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf8"),
        replace=True,
    )


def publish(queue, base, keys=None):
    """A failed copy can be retried independently of the Mechanical dispatcher."""
    queue, base = Path(queue).resolve(), Path(base).resolve()
    if not (queue / "studio.sqlite3").is_file():
        return 0, []
    cache = {}
    errors = []
    total = 0
    with exclusive(queue / "publication", "正在整理结果，请稍后刷新"):
        with closing(
            sqlite3.connect((queue / "studio.sqlite3").as_uri() + "?mode=ro", uri=True)
        ) as db:
            db.row_factory = sqlite3.Row
            rows = {
                r["id"]: r
                for r in db.execute(
                    "SELECT * FROM tasks WHERE state='done' ORDER BY updated"
                )
            }
        for task in rows:
            key, _, stage = task.rpartition("-")
            if stage != "optics" or (keys is not None and key not in keys):
                continue
            try:
                spec, stages = _verified(queue, rows, key)
                folder, data = _folder(base, spec, cache)
                _publish(folder, data, spec, stages)
                total += len(spec["heats"])
            except (ValueError, OSError, KeyError, TypeError, IndexError) as exc:
                errors.append(f"{rows[task]['title']}  {exc}")
        for folder, data in cache.items():
            if data["records"]:
                try:
                    _summary(folder, data)
                except (ValueError, OSError, KeyError, TypeError) as exc:
                    errors.append(str(exc))
    return total, errors
