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
        if not np.isfinite(val).all() or val.max() <= 0:
            raise ValueError("数值超出范围，请检查功率与光斑尺寸")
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


def pixels(z, peak=None):
    from matplotlib import colormaps

    return colormaps["inferno"](
        np.clip(z / (z.max() if peak is None else peak), 0, 1), bytes=True
    )[..., :3]


def write_grid(file, g, caption, csv_output=False):
    """Serialise in MATLAB column order. Input units are mm and W/mm²."""
    from PIL import Image, ImageDraw, ImageFont

    x, y, z = g
    xs = [f"{v:.15g}," for v in x]
    ys = [f"{v:.15g}," for v in y]
    with file.open("x", encoding="ascii", newline="\n") as fp:
        if csv_output:
            fp.write("X_mm,Y_mm,PowerDensity_Wpermm2\n")
        for prefix, values in zip(xs, z.T):
            fp.writelines(f"{prefix}{yy}{v:.15g}\n" for yy, v in zip(ys, values))
    chart_height = 300
    top = 80
    image_height = top + chart_height + 68
    img = Image.new("RGB", (1200, image_height), "#101e2c")
    draw = ImageDraw.Draw(img)
    import os

    font_path = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts/msyh.ttc"
    font = (
        ImageFont.truetype(str(font_path), 17)
        if font_path.is_file()
        else ImageFont.load_default(size=16)
    )

    def put(pos, text, anchor="la"):
        draw.text(
            pos,
            text if font_path.is_file() else text.replace("²", "^2"),
            fill="#e8f3ff",
            font=font,
            anchor=anchor,
        )

    put((24, 9), caption)
    put(
        (1170, 9),
        f"Peak  {z.max():.6g} W/mm²     Integral  {integrate(g):.7g} W",
        "ra",
    )
    # Resample for display only, including non-uniform grids. Positive Y is up.
    col = np.linspace(x[0], x[-1], 960)
    row = np.linspace(y[0], y[-1], chart_height)
    sample = np.array([np.interp(col, x, r) for r in z])
    sample = np.array([np.interp(row, y, r) for r in sample.T]).T
    img.paste(Image.fromarray(pixels(sample[::-1], z.max())), (92, top))
    img.paste(
        Image.fromarray(pixels(np.linspace(1, 0, chart_height)[:, None])).resize(
            (20, chart_height)
        ),
        (1074, top),
    )
    for t in np.linspace(0, 1, 5):
        put(
            (92 + t * 960, top + chart_height + 16),
            f"{x[0] + t * (x[-1] - x[0]):.5g}",
            "ma",
        )
        put((78, top + chart_height * t), f"{y[-1] - t * (y[-1] - y[0]):.4g}", "rm")
        put((1102, top + chart_height * t), f"{z.max() * (1 - t):.4g}", "lm")
    put((572, top + chart_height + 42), "X / mm", "ma")
    put((16, top - 40), "Y / mm")
    put((530, top - 40), "Axes scaled independently", "ma")
    put((1074, top - 40), "W/mm²")
    img.save(file.with_suffix(".png"))


def export(beams, dest, span=6, grouped=False, csv_output=False):
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=False)
    summary = []
    for b in beams:
        grid = b.grid(span)
        folder = dest.joinpath(*b.label.rsplit("_", 1)) if grouped else dest
        folder.mkdir(exist_ok=True, parents=True)
        file = folder / b.filename
        if csv_output:
            file = file.with_suffix(".csv")
        write_grid(
            file,
            grid,
            f"{b.label[:25]}    {b.nm:g} nm    {b.watts:g} W    {span} sigma    {len(grid[0])} x {len(grid[1])}",
            csv_output,
        )
        summary.append(
            [
                str(file.relative_to(dest)),
                b.watts,
                integrate(grid),
                float(grid[2].max()),
            ]
        )
    return summary


def header_units(path):
    """Recognise common X,Y,q unit headers. No unit inference from magnitudes."""
    with Path(path).open("r", encoding="utf-8-sig") as stream:
        line = next(
            (s for s in stream if s.strip() and not s.lstrip().startswith("#")), ""
        )
    parts = (
        re.split("[,;]", line.strip()) if "," in line or ";" in line else line.split()
    )
    if len(parts) != 3:
        return None, None

    def normal(text):
        return re.sub(
            r"[\[\]()_ ^]", "", text.lower().replace("²", "2").replace("μ", "µ")
        )

    a, b, c = map(normal, parts)
    if not a.startswith("x") or not b.startswith("y"):
        return None, None
    units = {"mm": "mm", "m": "m", "cm": "cm", "um": "µm", "µm": "µm"}
    x, y = units.get(a[1:]), units.get(b[1:])
    if x != y:
        raise ValueError("X 与 Y 坐标单位不一致，请先统一坐标单位")
    for u in ["mW/mm²", "W/mm²", "W/m²", "W/cm²"]:
        if c.replace("per", "/").endswith(normal(u)):
            return x, u
    return x, None


def import_grid(path, length="mm", density="W/mm²", transpose=False):
    """Read a full rectangular X,Y,q map. No implicit fit or power scaling."""
    with Path(path).open("r", encoding="utf-8-sig") as fp:
        first = next(
            (s for s in fp if s.strip() and not s.lstrip().startswith("#")), ""
        )
        sep = "," if "," in first else ";" if ";" in first else None
        parts = first.strip().split(sep)
        if len(parts) != 3:
            raise ValueError("需要三列 X、Y、功率密度，可用逗号、分号或空格分隔")
        try:
            [float(v) for v in parts]
        except ValueError:
            if not (
                parts[0].strip().lower().startswith("x")
                and parts[1].strip().lower().startswith("y")
            ):
                raise ValueError("首行应为数值，或以 X、Y 开头的列名") from None
        else:
            fp.seek(0)
        raw = np.loadtxt(fp, delimiter=sep, ndmin=2)
    if (
        raw.shape[1] != 3
        or not np.isfinite(raw).all()
        or raw[:, 2].min() < 0
        or raw[:, 2].max() <= 0
    ):
        raise ValueError("功率密度必须非负且至少有一个正值，坐标须为有效数字")
    raw[:, :2] *= {"mm": 1, "m": 1000, "µm": 0.001, "cm": 10}[length]
    raw[:, 2] *= {"W/mm²": 1, "W/m²": 1e-6, "W/cm²": 0.01, "mW/mm²": 0.001}[density]
    if not np.isfinite(raw).all() or raw[:, 2].max() <= 0:
        raise ValueError("换算后数值超出范围，请检查输入数据")
    x, i = np.unique(raw[:, int(transpose)], return_inverse=True)
    y, j = np.unique(raw[:, int(not transpose)], return_inverse=True)
    if (
        len(x) < 2
        or len(y) < 2
        or len(x) * len(y) != len(raw)
        or len(np.unique(j * len(x) + i)) != len(raw)
    ):
        raise ValueError("网格缺点或坐标重复，请提供完整的矩形网格")
    z = np.empty((len(y), len(x)))
    z[j, i] = raw[:, 2]
    return x, y, z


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
