"""Compare successful standard and grouped Mechanical jobs without launching ANSYS."""

import argparse
import csv
import json
from pathlib import Path

import numpy as np

from studio.journal import Journal, sha
from studio.optics import analyze, table


def completed(root):
    db = Journal(root)
    by_id = {r["id"]: r for r in db.rows() if r["state"] == "done"}
    result = {}
    for name in sorted(by_id):
        if not name.endswith("-structure"):
            continue
        case_id = name[:-10]
        temp = db.resume(case_id + "-thermal", case_id)
        if temp is None:
            raise ValueError(f"Invalid thermal checkpoint {case_id}")
        struct = db.resume(name, sha(temp / "verified.json"))
        if struct is None:
            raise ValueError(f"Invalid structure checkpoint {case_id}")
        spec = json.loads((struct / "case.json").read_text(encoding="utf8"))
        for i, heat in enumerate(spec["heats"], 1):
            key = (
                spec["model"]["name"],
                spec["model"]["hash"],
                heat["name"],
                heat["hash"],
                spec["material"]["hash"],
            )
            if key in result:
                raise ValueError(f"Duplicate case {key[0]} {key[2]}")
            (tf,) = list((temp / "out/Thermal").glob(f"*_Heat{i}_*.txt"))
            (pf,) = list(
                (struct / "out/Deformation_all").glob(f"*_{heat['wave']}_*_path.txt")
            )
            (ff,) = list(
                (struct / "out/Deformation_all").glob(f"*_{heat['wave']}_*_face.txt")
            )
            result[key] = (spec["cfg"], table(tf), table(pf), table(ff), analyze(pf))
    if not result:
        raise ValueError("No verified results")
    return result


def compare(ref, test):
    a, b = completed(ref), completed(test)
    if a.keys() != b.keys():
        raise ValueError("不同模型或热载荷，请检查数据清单")

    def error(x, y):
        return np.max(np.abs(x - y)) / max(1e-20, np.max(np.abs(x)))

    for key in a:
        ca, t, p, f, m = a[key]
        cb, t2, p2, f2, n = b[key]
        if any(ca[k] != cb[k] for k in ca if k not in {"group", "single_mesh"}):
            raise ValueError("物理参数或首行策略不一致")
        for u, v in ((t, t2), (p, p2), (f, f2)):
            if u.shape != v.shape or not np.allclose(
                u[:, :4], v[:, :4], rtol=1e-9, atol=1e-12
            ):
                raise ValueError("节点或采样点不一致，拒绝逐行比较")
        errors = [error(u[:, -1], v[:, -1]) for u, v in ((t, t2), (p, p2), (f, f2))]
        errors.extend(error(m[k], n[k]) for k in ("height_nm", "slope_nrad", "PV_nm"))
        yield [
            key[0],
            key[2],
            *errors,
            "review"
            if any(
                e > tol
                for e, tol in zip(errors, [0.001, 0.005, 0.005, 0.01, 0.01, 0.01])
            )
            else "pass",
        ]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for k in ("reference", "candidate", "output"):
        parser.add_argument(k, type=Path)
    args = parser.parse_args()
    rows = list(compare(args.reference, args.candidate))
    with args.output.open("x", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(
            [
                "model",
                "heat",
                "temperature",
                "path",
                "face",
                "height",
                "slope",
                "PV",
                "status",
            ]
        )
        w.writerows(rows)
    raise SystemExit(2 if any(r[-1] == "review" for r in rows) else 0)
