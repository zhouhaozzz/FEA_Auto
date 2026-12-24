from __future__ import annotations

import os

for name in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
    os.environ[name] = "1"
import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

from .journal import Journal, atomic, exclusive
from .library import project_plan
from .solver import ROOT

LOCAL = ROOT.parent if (ROOT.parent / "validation_data/Files").is_dir() else ROOT
DATA = LOCAL / "反射镜项目" if LOCAL != ROOT else ROOT / "Files"
RUNTIME = LOCAL / "runtime"


def busy():
    """Read only the solver process names and paths of legacy Python drivers."""
    import psutil

    for p in psutil.process_iter(["name"]):
        name = (p.info["name"] or "").lower()
        if name in (
            "ansys.exe",
            "ansys242.exe",
            "ansyswbu.exe",
            "ansyscl.exe",
            "spaceclaim.exe",
            "discovery.exe",
            "ansys.geometryservice.exe",
        ):
            return True
        if name in ("python.exe", "pythonw.exe"):
            try:
                if any(
                    Path(a).name.lower() in ("fea_thermal.py", "fea_stur.py")
                    for a in p.cmdline()[1:3]
                ):
                    return True
            except (psutil.Error, OSError):
                pass
    return False


def dispatch(settings, root, solve, internal=False):
    cfg = settings.copy()
    workers = cfg.pop("workers", 1)
    timeout = cfg.pop("timeout", 3600)
    retries = cfg.pop("retries", 2)
    if solve and not internal and busy():
        raise RuntimeError("检测到已有求解器。请在原计算结束后再启动新版。")
    for k in ["files", "heat_dir"]:
        if cfg.get(k):
            settings[k] = cfg[k] = str(Path(cfg[k]).resolve())
    destination = cfg.pop("result_dir", None)
    cases = project_plan(root, **cfg)
    if not solve:
        return dict(
            groups=len(cases),
            loads=sum(len(c["heats"]) for c in cases),
            tasks=[c["title"] for c in cases],
        )
    if os.name != "nt":
        raise RuntimeError("Mechanical 2024 R2 需要 Windows")
    if not internal:
        if busy():
            raise RuntimeError("检测到已有求解器。请在原计算结束后再启动新版。")
        from importlib.util import find_spec

        if not find_spec("ansys.mechanical.core"):
            raise RuntimeError("请安装 requirements-ansys.txt")
        with exclusive(root / "watch"):
            (root / "pause").unlink(missing_ok=True)
            atomic(root / "request.json", settings)
            # Restart a crashed dispatcher only. A normal quarantine or pause exits gracefully.
            for attempt in range(3):
                p = subprocess.run(
                    [sys.executable, "-m", "studio", "_dispatch", "--root", str(root)],
                    cwd=ROOT,
                )
                if p.returncode in (0, 2, 3):
                    return p.returncode
                if (root / "pause").exists():
                    return 3
                time.sleep(1 + attempt)
            raise RuntimeError("调度器多次异常退出，请查看日志")
    from .batch import run_cases

    states = run_cases(cases, root, workers=workers, retries=retries, timeout=timeout)
    if destination:
        try:
            from .archive import publish

            count, errors = publish(root, destination, {c["key"] for c in cases})
        except Exception as exc:
            count, errors = 0, [str(exc)]
        try:
            atomic(root / "publication.json", dict(count=count, errors=errors))
        except OSError as exc:
            print(f"Cannot save archive status: {exc}", flush=True)
        print(f"Published {count}, errors {len(errors)}", flush=True)
    print({s: states.count(s) for s in set(states)}, flush=True)
    return 2 if "failed" in states else 3 if "paused" in states else 0


def main():
    parser = argparse.ArgumentParser(prog="python -m studio")
    sub = parser.add_subparsers(dest="mode")
    sub.add_parser("gui")
    sub.add_parser("convert")
    for name in ("plan", "solve", "_dispatch", "status", "pause"):
        p = sub.add_parser(name)
        p.add_argument("--root", type=Path, default=RUNTIME / "queue")
        if name in ("plan", "solve"):
            p.add_argument("--files", default=str(DATA))
            p.add_argument("--heat-dir")
            p.add_argument("--mirror")
            p.add_argument("--config", type=Path)
            p.add_argument("--workers", type=int, default=1)
            p.add_argument("--timeout", type=int, default=3600)
            p.add_argument("--group", action="store_true")
            if name == "solve":
                p.add_argument("--mechanical", required=True, action="store_true")
    for name in ("flux", "optics", "audit"):
        p = sub.add_parser(name)
        p.add_argument("output", type=Path)
        p.add_argument("--excel", type=Path, required=name != "optics")
        p.add_argument("--span", type=int, choices=(2, 4, 6), default=6)
        if name != "flux":
            p.add_argument("--folder", type=Path, required=True)
        if name == "optics":
            p.add_argument("--label")
    p = sub.add_parser("screen")
    p.add_argument("heat", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--section", type=Path)
    args = parser.parse_args()
    if args.mode in (None, "gui", "convert"):
        from .ui import main as gui

        return gui(args.mode == "convert")
    if args.mode in ("flux", "optics", "audit"):
        from .flux import audit, export, workbook
        from .optics import report

        beams = workbook(args.excel) if args.excel else None
        if args.mode == "flux":
            result = export(beams, args.output, args.span)
        elif args.mode == "audit":
            result = audit(beams, args.folder, args.output, args.span)
        else:
            result = report(
                args.folder.rglob("*_path.txt"),
                args.output,
                beams,
                args.span,
                args.label,
            )
        print(len(result), args.output)
        return 0
    if args.mode == "screen":
        import numpy as np

        from .screen import Screen, Section

        s = Screen(
            Section(**(json.loads(args.section.read_text()) if args.section else {}))
        )
        q, total = s.load(args.heat)
        dt, u = s.solve(q)
        with args.output.open("xb") as f:
            np.savez_compressed(
                f,
                coordinates_m=s.xyz,
                delta_T_K=dt,
                uz_m=u,
                input_W=total,
                applied_W=q.sum(),
                top=s.top,
            )
        print(
            f"2D section only | {q.sum():.5f} W / {total:.5f} W | peak rise {dt.max():.5f} K"
        )
        return 0
    root = args.root.resolve()
    if args.mode == "pause":
        (root / "pause").touch()
        return 0
    if args.mode == "status":
        print(
            json.dumps(
                [dict(r) for r in Journal(root).rows()], ensure_ascii=False, indent=2
            )
        )
        return 0
    if args.mode == "_dispatch":
        return dispatch(
            json.loads((root / "request.json").read_text(encoding="utf8")),
            root,
            True,
            True,
        )
    settings = (
        json.loads(args.config.read_text(encoding="utf8"))
        if args.config
        else dict(
            files=str(Path(args.files).resolve()),
            heat_dir=str(Path(args.heat_dir).resolve()) if args.heat_dir else None,
            mirror=args.mirror,
            settings=dict(group=args.group),
            workers=args.workers,
            timeout=args.timeout,
        )
    )
    result = dispatch(settings, root, args.mode == "solve")
    if args.mode == "solve":
        return result
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
