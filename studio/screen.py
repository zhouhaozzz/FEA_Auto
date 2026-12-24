"""Linear 2-D thermal / plane stress screening model, independent of Mechanical."""

from dataclasses import dataclass

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.linalg import splu

from .flux import integrate, read_grid


@dataclass(frozen=True)
class Section:
    length: float = 0.65
    thickness: float = 0.05
    width: float = 0.06
    cooling_length: float = 0.30
    h: float = 3000.0
    k: float = 148.0
    E: float = 130e9
    nu: float = 0.28
    alpha: float = 2.6e-6
    nx: int = 80
    nz: int = 8

    def __post_init__(self):
        if (
            not all(np.isfinite(v) for v in vars(self).values())
            or min(
                self.length,
                self.thickness,
                self.width,
                self.k,
                self.h,
                self.cooling_length,
                self.E,
            )
            <= 0
            or not -1 < self.nu < 0.5
            or self.cooling_length > self.length
            or self.nx < 2
            or self.nz < 1
        ):
            raise ValueError("无效截面或材料参数")


def assemble(rows, cols, values, m, n):
    a, b = np.broadcast_arrays(rows[:, :, None], cols[:, None, :])
    return coo_matrix((values.ravel(), (a.ravel(), b.ravel())), shape=(m, n)).tocsc()


class Screen:
    """Bottom-centred Robin segment. Two translation pins and one rotation constraint."""

    def __init__(self, section):
        p = self.section = section
        x = self.x = np.linspace(-p.length / 2, p.length / 2, p.nx + 1)
        z = np.linspace(-p.thickness, 0, p.nz + 1)
        self.xyz = np.stack(np.meshgrid(x, z), axis=-1).reshape(-1, 2)
        n = len(self.xyz)
        grid = np.arange(n).reshape(p.nz + 1, p.nx + 1)
        self.top = grid[-1]
        lower = grid[:-1, :-1].ravel()
        cell = lower[:, None] + [0, 1, p.nx + 1, p.nx + 2]
        tri = np.vstack([cell[:, [0, 1, 3]], cell[:, [0, 3, 2]]])
        coords = self.xyz[tri]
        area = p.thickness * p.length / (p.nx * p.nz * 2)
        edge = np.roll(coords, -1, axis=1) - np.roll(coords, -2, axis=1)
        dx = edge[:, :, 1] / (2 * area)
        dz = -edge[:, :, 0] / (2 * area)
        vol = area * p.width
        kt = (
            p.k
            * vol
            * (dx[:, :, None] * dx[:, None, :] + dz[:, :, None] * dz[:, None, :])
        )
        kt = assemble(tri, tri, kt, n, n)
        # Integrate h N_i N_j exactly over clipped portions of bottom edges.
        ds = p.length / p.nx
        a = np.clip((-p.cooling_length / 2 - x[:-1]) / ds, 0, 1)
        b = np.clip((p.cooling_length / 2 - x[:-1]) / ds, 0, 1)
        c0 = b - a
        c1 = (b**2 - a**2) / 2
        c2 = (b**3 - a**3) / 3
        robin = (
            p.h
            * p.width
            * ds
            * np.stack([c0 - 2 * c1 + c2, c1 - c2, c1 - c2, c2], axis=1).reshape(
                -1, 2, 2
            )
        )
        edges = np.stack([grid[0, :-1], grid[0, 1:]], axis=1)
        self.H = assemble(edges, edges, robin, n, n)
        self.thermal = splu(kt + self.H)
        B = np.zeros((len(tri), 3, 6))
        B[:, 0, ::2] = B[:, 2, 1::2] = dx
        B[:, 1, 1::2] = B[:, 2, ::2] = dz
        D = (
            p.E
            / (1 - p.nu**2)
            * np.array([[1, p.nu, 0], [p.nu, 1, 0], [0, 0, (1 - p.nu) / 2]])
        )
        dofs = (2 * tri[:, :, None] + [0, 1]).reshape(-1, 6)
        BtD = B.transpose(0, 2, 1) @ D
        ku = assemble(dofs, dofs, vol * (BtD @ B), 2 * n, 2 * n)
        influence = vol * (BtD @ np.array([p.alpha, p.alpha, 0]))[:, :, None] / 3
        self.coupling = assemble(dofs, tri, np.repeat(influence, 3, axis=2), 2 * n, n)
        self.free = np.delete(np.arange(2 * n), [0, 1, 2 * p.nx + 1])
        self.elastic = splu(ku[self.free, :][:, self.free].tocsc())

    def gaussian(self, sigma_mm):
        if not np.isfinite(sigma_mm) or sigma_mm <= 0:
            raise ValueError("σ 应大于零")
        r = np.exp(-0.5 * (self.x * 1000 / sigma_mm) ** 2)
        r[[0, -1]] *= 0.5
        if r.sum() == 0:
            raise ValueError("光斑小于网格分辨率")
        return r / r.sum()

    def load(self, path):
        # Distribute sampled heat to neighbouring longitudinal nodes.
        x, y, z = read_grid(path)
        w = self.section.width * 500
        mask = np.abs(y) <= w
        line = np.trapezoid(z[mask], y[mask], axis=0)
        wx = np.gradient(x)
        wx[[0, -1]] *= 0.5
        f = np.interp(
            x / 1e3, self.x, np.arange(len(self.x)), left=np.nan, right=np.nan
        )
        ok = np.isfinite(f)
        a = f[ok]
        power = (line * wx)[ok]
        q = np.zeros_like(self.x)
        i = np.minimum(a.astype(int), len(q) - 2)
        np.add.at(q, i, power * (1 - (a - i)))
        np.add.at(q, i + 1, power * (a - i))
        if q.sum() <= 0:
            raise ValueError("网格与光斑无交集")
        return q, integrate((x, y, z))

    def solve(self, q):
        q = np.asarray(q, dtype=float)
        if q.shape != self.x.shape or not np.all(np.isfinite(q)) or q.min() < 0:
            raise ValueError("载荷无效")
        rhs = np.zeros(len(self.xyz))
        rhs[self.top] = q
        dt = self.thermal.solve(rhs)
        u = np.zeros(2 * len(dt))
        u[self.free] = self.elastic.solve((self.coupling @ dt)[self.free])
        if not np.isclose((self.H @ dt).sum(), q.sum(), rtol=1e-8, atol=1e-11):
            raise ArithmeticError("边界功率不平衡")
        return dt, u.reshape(-1, 2)[:, 1]

    def sweep(self, profiles, weights):
        """Compute independent basis fields once, then superpose for every power mix."""
        weights = np.asarray(weights, dtype=float)
        if (
            weights.ndim != 2
            or weights.shape[1] != len(profiles)
            or not np.isfinite(weights).all()
            or weights.min() < 0
        ):
            raise ValueError("功率组合无效")
        basis = np.asarray([self.solve(p) for p in profiles])
        return (weights @ basis.reshape(len(profiles), -1)).reshape(len(weights), 2, -1)
