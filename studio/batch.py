import logging
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psutil

from .cleanup import retire_stage
from .journal import Journal, atomic, exclusive, sha
from .solver import STAGES, ExportFormatError, calculate


def run_cases(
    cases,
    root,
    workers=1,
    retries=2,
    timeout=3600,
    compute=calculate,
    min_free_gb=2,
    limit=85,
):
    root = Path(root).resolve()
    if not (1 <= workers <= 32 and 0 <= retries <= 5 and timeout > 0):
        raise ValueError("非法进程、重试或超时参数")
    with exclusive(root):
        db = Journal(root)
        db.seed([(c["key"] + "-" + s, c["title"], s) for c in cases for s in STAGES])
        stop = root / "pause"

        def work(case):
            if stop.exists():
                return "paused"
            parent = case["key"]
            previous = None
            for stage in STAGES:
                key = case["key"] + "-" + stage
                saved = db.resume(key, parent)
                if not saved:
                    if stop.exists():
                        return "paused"
                    if (
                        psutil.virtual_memory().percent >= limit
                        or psutil.disk_usage(str(root)).free < min_free_gb * 2**30
                    ):
                        db.update(key, "paused", "内存或磁盘余量不足，请释放资源后继续")
                        return "paused"
                    row = db.get(key)
                    # A missing prerequisite also invalidates any visible downstream completion.
                    for later in STAGES[STAGES.index(stage) + 1 :]:
                        k = case["key"] + "-" + later
                        if db.get(k)["state"] == "done":
                            db.update(k, "pending", "上游校验失效")
                    if row["state"] == "running":
                        db.update(key, "interrupted", "上次运行中断")
                    if row["state"] == "done":
                        db.update(key, "invalid", "校验失败或上游数据改变")
                    for retry in range(retries + 1):
                        if stop.exists():
                            return "paused"
                        db.update(key, "running", f"第 {retry + 1} 次尝试")
                        attempt = (
                            root / case["key"] / (stage[0] + str(db.get(key)["tries"]))
                        )
                        try:
                            attempt.mkdir(parents=True, exist_ok=False)
                            atomic(attempt / "case.json", case)
                            files = compute(case, stage, attempt, previous, timeout)
                            saved = db.checkpoint(key, parent, files, attempt)
                        except ExportFormatError as exc:
                            stop.touch(exist_ok=True)
                            db.update(
                                key, "failed", f"导出配置错误，已暂停新任务。{exc}"
                            )
                            return "failed"
                        except Exception as exc:
                            db.update(key, "failed", f"{type(exc).__name__}: {exc}")
                            if retry == retries:
                                return "failed"
                            time.sleep(min(8, 0.25 * 2**retry))
                            continue
                        # Cleanup errors must not invalidate a committed stage or retry a solve.
                        if compute is calculate:
                            try:
                                retire_stage(root, attempt, stage, files)
                            except Exception:
                                logging.getLogger(__name__).exception(
                                    "阶段已完成，清理时出错 %s", attempt
                                )
                        break
                parent = sha(saved / "verified.json")
                previous = saved
            return "done"

        with ThreadPoolExecutor(max_workers=workers) as pool:
            return list(pool.map(work, cases))
