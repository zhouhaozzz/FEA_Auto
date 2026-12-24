"""Time equal full-field outputs, including assembly in both cold and basis paths."""

import os

for key in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ[key] = "1"
from time import perf_counter

import numpy as np

from studio.screen import Screen, Section


def measure(n=160):
    p = Section(nx=48, nz=6)
    weights = np.column_stack((np.linspace(0.2, 1.1, n), np.linspace(1, 0.2, n) ** 2))
    t0 = perf_counter()

    def cold(w):
        model = Screen(p)
        return model.solve(w[0] * model.gaussian(44) + w[1] * model.gaussian(78))

    ref = np.asarray([cold(w) for w in weights])
    t1 = perf_counter()
    model = Screen(p)
    profiles = [model.gaussian(44), model.gaussian(78)]
    reuse = np.asarray([model.solve(w @ profiles) for w in weights])
    t2 = perf_counter()
    model = Screen(p)
    fast = model.sweep([model.gaussian(44), model.gaussian(78)], weights)
    t3 = perf_counter()
    error = (
        np.max(np.abs(ref - fast), axis=(0, 2)) / np.max(abs(ref), axis=(0, 2))
    ).tolist()
    assert max(error) < 1e-8 and np.allclose(reuse, fast, rtol=1e-8, atol=1e-15)
    return dict(
        cases=n,
        nodes=len(model.xyz),
        cold_s=t1 - t0,
        reused_lu_s=t2 - t1,
        superposition_s=t3 - t2,
        cold_ratio=(t1 - t0) / (t3 - t2),
        reuse_ratio=(t2 - t1) / (t3 - t2),
        relative_max_errors=error,
    )


if __name__ == "__main__":
    import json

    print(json.dumps([measure() for _ in range(3)], indent=2))
