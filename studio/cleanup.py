"""Retire only owned scratch data. Keep verified results, logs and failed attempts."""

import json
import logging
import re
import shutil
import stat
from pathlib import Path

from .journal import exclusive, fingerprint, sha

logger = logging.getLogger(__name__)
_GEOMETRY = Path(__file__).resolve().parents[1] / "Geometry"
_UUID = r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}"
_CAD_TEMP = re.compile(
    rf"(?:{_UUID}(?:\.scdocx)?|ElectronicsDatabaseAddIn\.log|"
    r"\.ansys/(?:\.ansys\.rnd|ansyscl\.[^/]+\.log|licdebug\.[^/]+\.out)|"
    rf"ActivePIMgrClient/MutexLocks/{_UUID} (?:Plugin|WaitList|WaitListData) *\d+|"
    r"Ansys/RunningCADs/[^/]+/v\d+/\d+\.(?:direct|plugin))",
    re.IGNORECASE,
)


def _plain(path):
    info = path.lstat()
    return not (
        stat.S_ISLNK(info.st_mode)
        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _tree_size(folder):
    """Refuse to traverse symlinks, junctions or inaccessible directories."""
    if not _plain(folder):
        raise ValueError("目录含有链接")
    size = 0
    for item in folder.iterdir():
        if not _plain(item):
            raise ValueError("目录含有链接")
        size += _tree_size(item) if item.is_dir() else item.stat().st_size
    return size


def retire_stage(root, attempt, stage, artifacts):
    """Only called after the built-in solver has committed a verified checkpoint."""
    if stage not in ("thermal", "structure"):
        return
    folders = ["tmp", "src", "Geometry", "Files"]
    if stage == "structure":
        folders.append("out/Thermal")  # The verified upstream field stays in tN.
    for name in folders:
        path = attempt / name
        try:
            if not path.is_dir():
                continue
            if (
                attempt.parent.parent != root
                or path.resolve(strict=True) != path
                or any(f.resolve().is_relative_to(path) for f in artifacts)
            ):
                continue
            _tree_size(path)
            shutil.rmtree(path)
        except (OSError, ValueError, RuntimeError) as exc:
            logger.warning("保留阶段临时文件 %s  %s", path, exc)


def _check_task(batch, task):
    if not (
        task.parent in (batch, batch / "work")
        and re.fullmatch(r"cad_[a-z0-9_]{8}", task.name)
        and task.resolve(strict=True) == task
    ):
        raise ValueError("非本批工作目录")
    if {p.name for p in task.iterdir()} - {"Files", "Geometry", "tmp", "stage.log"}:
        raise ValueError("包含额外文件")
    size = _tree_size(task)
    if {p.name for p in (task / "Files").iterdir()} != {"Model"} or any(
        (task / "Files/Model").iterdir()
    ):
        raise ValueError("还有未归档模型")
    scripts = list((task / "Geometry").iterdir())
    if {p.name for p in scripts} - {
        "read_write.py",
        "cad_session.py",
        "FEA_auto_geom_IN 1.py",
        "FEA_auto_geom_INGA 1.py",
        "FEA_auto_geom_INGA 3.py",
    }:
        raise ValueError("存在其他脚本")
    if any(not p.is_file() or sha(p) != sha(_GEOMETRY / p.name) for p in scripts):
        raise ValueError("建模脚本有变化")
    if (task / "stage.log").exists() and not (task / "stage.log").is_file():
        raise ValueError("建模日志异常")
    if (task / "tmp").exists() and not (task / "tmp").is_dir():
        raise ValueError("临时目录异常")
    return size


def retire_cad(batch, task):
    """A cleanup failure must never turn a completed model into a failed one."""
    try:
        _check_task(batch, task)
        log = task / "stage.log"
        if log.is_file():
            logs = batch / "logs"
            logs.mkdir(exist_ok=True)
            if logs.resolve(strict=True) != logs:
                return False
            saved = logs / (task.name + ".log")
            if not saved.exists():
                with log.open("rb") as src, saved.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
            if not _plain(saved) or sha(saved) != sha(log):
                return False
        # Keep the log and receipt matchable if SpaceClaim still holds a temp file.
        for name in ("tmp", "Geometry", "Files"):
            if (task / name).is_dir():
                shutil.rmtree(task / name)
        log.unlink(missing_ok=True)
        task.rmdir()
        return True
    except (OSError, ValueError, RuntimeError) as exc:
        logger.warning("保留建模临时文件 %s  %s", task, exc)
        return False


def _verified_old_attempt(batch, task):
    """Legacy runs have no attempt ID in the receipt. Require an exact log match."""
    size = _check_task(batch, task)
    temp = task / "tmp"
    seen = []
    for entry in temp.rglob("*"):
        if entry.is_file():
            relative = entry.relative_to(temp).as_posix()
            if not _CAD_TEMP.fullmatch(relative):
                return None
            info = entry.stat()
            seen.append((relative, info.st_size, info.st_mtime_ns))
    log = task / "stage.log"
    if not log.is_file() or log.stat().st_size > 1024 * 1024:
        return None
    text = log.read_text(encoding="utf8")
    match = re.search(
        r"^模型已导出到: (.+\.pmdb)\n建模完成，总用时: [\d.]+ 秒\s*\Z",
        text,
        re.MULTILINE,
    )
    if not match:
        return None
    source = Path(match[1])
    if source.parent != task / "Files/Model":
        return None
    model = batch / "Files/Model" / source.name
    receipt = fingerprint(source.name)[:16] + ".json"
    record = batch / "receipts" / receipt
    if not record.exists():
        record = batch / receipt
    if model.resolve(strict=True) != model or record.resolve(strict=True) != record:
        return None
    meta = json.loads(record.read_text(encoding="utf8"))
    if (
        isinstance(meta, dict)
        and meta["status"] == "新建"
        and meta["file"] == source.name
        and (
            meta.get("attempt") == task.name
            if record.parent != batch
            else task.parent == batch
        )
        and meta["hash"] == sha(model)
        and model.stat().st_size
    ):
        return (
            fingerprint(sorted(seen)),
            sha(log),
            meta["hash"],
            size - log.stat().st_size,
        )
    return None


def review_cad(runtime, batch, approved=None):
    """Preview without deletion. A confirmed run takes the lock and rechecks every item."""
    root = Path(runtime).resolve() / "geometry"
    if (
        batch.parent != root
        or not re.fullmatch("[0-9a-f]{16}", batch.name)
        or batch.resolve(strict=True) != batch
    ):
        raise ValueError("仅支持本工作台的建模批次")
    selected = {}
    with exclusive(root, "另一个窗口正在建模或整理，请结束后再检查临时文件。"):
        for folder in (batch, batch / "work"):
            if not folder.is_dir() or folder.resolve(strict=True) != folder:
                continue
            for task in folder.glob("cad_*"):
                if approved is not None and task not in approved:
                    continue
                try:
                    signature = _verified_old_attempt(batch, task)
                except (OSError, ValueError, TypeError, RuntimeError, KeyError):
                    continue
                if not signature:
                    continue
                if approved is None or (
                    signature == approved[task] and retire_cad(batch, task)
                ):
                    selected[task] = signature
    return selected
