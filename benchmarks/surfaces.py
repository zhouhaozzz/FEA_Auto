"""Compare both implementations with each path's actual length in millimetres."""

import argparse
from pathlib import Path
import numpy as np
from src import postprocess as legacy
from studio.optics import analyze
from studio.results import sources


def compare(folder):
    errors = []
    for record in sources(folder):
        if record.issue:
            raise ValueError(f"{record.file}: {record.issue}")
        f = record.file
        a = legacy.read_numeric_matrix(f)
        if a.ndim != 2 or a.shape[1] < 5:
            raise ValueError(
                f"{f} 缺少五列路径数据，请选择 Deformation_all 或队列根目录"
            )
        x = a[:, 0]
        length = float(np.ptp(x)) * 1000
        full = legacy.remove_linear_trend(x, a[:, 4])[0]
        for foot in [length, 240]:
            xx, y0 = legacy.cut_footprint(x, full, foot, length)
            y = legacy.remove_linear_trend(xx, y0)[0]
            residual, radius = legacy.remove_quadratic_trend(xx, y)
            baseline = np.array(
                [
                    legacy._std(y) * 1e9,
                    legacy._rms(np.diff(y) / np.diff(xx)) * 1e9,
                    np.ptp(y) * 1e9,
                    legacy._std(residual) * 1e9,
                    legacy._rms(np.diff(residual) / np.diff(xx)) * 1e9,
                    radius / 1000,
                ]
            )
            actual = analyze(f, foot_mm=None if foot == length else foot)
            out = np.array(
                [
                    actual[k]
                    for k in [
                        "height_nm",
                        "slope_nrad",
                        "PV_nm",
                        "detrended_nm",
                        "detrended_nrad",
                        "radius_km",
                    ]
                ]
            )
            np.testing.assert_allclose(
                out, baseline, rtol=1e-10, atol=1e-12, err_msg=f"{f.name} {foot} mm"
            )
            errors.append(np.abs(out - baseline) / np.maximum(np.abs(baseline), 1e-15))
    if not errors:
        raise ValueError("No *_path.txt files")
    print(
        len(errors), "cases | maximum relative error per metric", np.max(errors, axis=0)
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    compare(parser.parse_args().folder)
