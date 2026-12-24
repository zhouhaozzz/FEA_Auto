"""FEA_Cal heat input. Lengths in millimetres, power in watts."""

import csv
import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from math import isfinite, pi
from pathlib import Path

import numpy as np
from openpyxl import load_workbook


@dataclass(frozen=True)
class Beam:
    label: str
    column: int
    nm: float
    sx: float
    sy: float
    watts: float

    def __post_init__(self):
        if not re.fullmatch(r"[\w -]+_[\w.-]+", self.label) or any(
            Path(p).is_reserved() or p.strip(". ") != p
            for p in self.label.rsplit("_", 1)
        ):
            raise ValueError(f"非法分组名 {self.label!r}，示例 M1 SASE_100k")
        if not all(
            isfinite(v) and v > 0 for v in (self.sx, self.sy, self.nm, self.watts)
        ):
            raise ValueError("波长、光斑标准差及吸收功率须为有限正数")

    @property
    def filename(self):
        return f"{self.column:03d}_{self.nm:.12g}nm_{self.label}.txt"

    def grid(self, span=6):
        if span not in (2, 4, 6):
            raise ValueError("范围应为 2σ、4σ 或 6σ")
        x = np.linspace(-span / 2, span / 2, 500)
        y = np.linspace(-span / 2, span / 2, 100)
        val = (
            self.watts
            / (2 * pi * self.sx * self.sy)
            * np.exp(-0.5 * y[:, None] ** 2)
            * np.exp(-0.5 * x**2)
        )
        return x * self.sx, y * self.sy, val


def workbook(path):
    book = load_workbook(path, read_only=True, data_only=True)
    try:
        rows = [
            r
            for r in book.worksheets[0].iter_rows(max_col=5, values_only=True)
            if any(v is not None for v in r)
        ]
    finally:
        book.close()
    if not rows or len(rows) % 5:
        raise ValueError("第一张表 A:E 必须按每组五行排列，请检查公式缓存")
    result = {}
    for k in range(0, len(rows), 5):
        block = rows[k : k + 5]
        label = next((str(r[0]).strip() for r in block if r[0]), "")
        for i in range(2, 5):
            col = [r[i] for r in block]
            if all(v is None for v in col):
                continue
            try:
                power = float(
                    Decimal(str(col[4])).quantize(
                        Decimal("0.001"), rounding=ROUND_HALF_UP
                    )
                )
                b = Beam(
                    label, i - 1, float(col[0]), float(col[1]), float(col[2]), power
                )
            except (TypeError, ValueError, ArithmeticError) as exc:
                raise ValueError(
                    f"{label} 第 {k // 5 + 1} 组 {chr(65 + i)} 列无效，公式需保存计算值：{exc}"
                ) from exc
            key = b.filename.casefold()
            if key in result:
                raise ValueError(f"热载荷重名 {key}")
            result[key] = b
    if not result:
        raise ValueError("没有可用热载荷")
    return list(result.values())


def integrate(grid):
    x, y, z = grid
    return float(np.trapezoid(np.trapezoid(z, y, axis=0), x))


def pixels(z):
    # Low-to-high palette shared by the export and desktop view.
    colors = np.array(
        [
            [13, 24, 52],
            [35, 73, 146],
            [12, 156, 178],
            [102, 215, 164],
            [252, 221, 99],
            [255, 124, 79],
        ]
    )
    level = np.clip(z / z.max(), 0, 1) * (len(colors) - 1)
    return np.stack(
        [np.interp(level, np.arange(len(colors)), c) for c in colors.T], axis=-1
    ).astype("uint8")


def export(beams, dest, span=6):
    from PIL import Image, ImageDraw

    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=False)
    summary = []
    for b in beams:
        x, y, z = g = b.grid(span)
        file = dest / b.filename
        # Matlab (:) traverses y first. Serialize once per distinct coordinate.
        xs = [f"{v:.15g}," for v in x]
        ys = [f"{v:.15g}," for v in y]
        with file.open("x", encoding="ascii", newline="\n") as fp:
            for prefix, row in zip(xs, z.T):
                fp.writelines(f"{prefix}{yy}{v:.15g}\n" for yy, v in zip(ys, row))
        img = Image.new("RGB", (1040, 265), "#0e1831")
        img.paste(Image.fromarray(pixels(z)).resize((1000, 200)), (20, 30))
        draw = ImageDraw.Draw(img)
        draw.text(
            (20, 8),
            f"{b.nm:g} nm    {b.watts:g} W    peak sample {z.max():.6g} W/mm^2",
            fill="white",
        )
        draw.text(
            (20, 238),
            f"X: {x[0]:g} ... {x[-1]:g} mm      Y: {y[0]:g} ... {y[-1]:g} mm      integrated {integrate(g):.7g} W",
            fill="white",
        )
        img.save(file.with_suffix(".png"))
        summary.append([b.filename, b.watts, integrate(g), float(z.max())])
    return summary


def read_grid(path):
    raw = np.loadtxt(path, delimiter=",", ndmin=2)
    if (
        raw.shape[1] != 3
        or not np.isfinite(raw).all()
        or raw[:, 2].min() < 0
        or raw[:, 2].max() == 0
    ):
        raise ValueError(f"无效功率密度 {path}")
    x, y = np.unique(raw[:, 0]), np.unique(raw[:, 1])
    if len(x) < 2 or len(y) < 2 or len(x) * len(y) != len(raw):
        raise ValueError("热载荷网格不完整")
    a = raw.reshape(len(x), len(y), 3)
    if not (np.all(a[:, :, 0] == x[:, None]) and np.all(a[:, :, 1] == y)):
        raise ValueError("期望按 X 分组、Y 递增的 FEA_Cal 数据")
    return x, y, a[:, :, 2].T


def audit(beams, folder, output, span=6):
    """Enumerate filename and numerical matches independently, never relabel inputs."""
    rows = []
    for path in sorted(Path(folder).glob("*.txt")):
        if not re.match(r"^\d+_", path.name):
            raise ValueError(f"无法识别热载荷 {path.name}")
        grid = read_grid(path)
        matches = []
        nominal = None
        for b in beams:
            if b.column != int(path.name.split("_", 1)[0]):
                continue
            if b.filename == path.name:
                nominal = b
            if all(
                t.shape == a.shape and np.allclose(t, a, rtol=1e-10, atol=1e-15)
                for t, a in zip(b.grid(span), grid)
            ):
                matches.append(b.label)
        status = (
            "match"
            if nominal and nominal.label in matches
            else ("mismatch" if nominal else "no reference")
        )
        rows.append(
            [
                path.name,
                integrate(grid),
                nominal.watts if nominal else None,
                " | ".join(matches),
                status,
            ]
        )
    if not rows:
        raise ValueError("未找到热载荷")
    with Path(output).open("x", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(
            ["file", "integral_W", "named_group_total_W", "numeric_group", "status"]
        )
        w.writerows(rows)
    return rows
