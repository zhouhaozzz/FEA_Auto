"""Generate small synthetic files with the layout of ANSYS path exports."""

from pathlib import Path
import numpy as np


def generate(folder):
    folder.mkdir(parents=True, exist_ok=False)
    x = np.linspace(0, 0.65, 202)
    s = (x - 0.325) / 0.325
    for i, mm in enumerate(range(200, 331, 10), 1):
        for wave in (10, 20, 30):
            depth = 2 + (mm - 200 - wave * 3) ** 2 / 3000
            y = (depth * (1 - s**2) + wave / 8 * np.cos(s * np.pi * 2)) * 1e-9
            path = folder / f"{i:03d}_M1_{wave}nm_30.0_{mm / 1000:g}_path.txt"
            np.savetxt(
                path,
                np.column_stack((x, x - 0.325, 0 * x, 0 * x, y)),
                header="S (m)\tX (m)\tY (m)\tZ (m)\tU (m)",
                comments="",
            )


if __name__ == "__main__":
    generate(Path("runtime/demo_results"))
