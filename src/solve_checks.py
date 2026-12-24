import os
from pathlib import Path


def studio_app(factory):
    # PyMechanical copies only the staged factory settings, never the user's profile.
    profile = os.getenv("STUDIO_EXPORT_PROFILE")
    expected = (Path.cwd() / "tmp/user").resolve()
    if (
        not profile
        or Path.home().resolve() != expected
        or Path(profile).resolve() != expected
        or Path(os.getenv("APPDATA", "")).resolve() != expected / "AppData/Roaming"
    ):
        raise RuntimeError("Mechanical 临时配置目录不匹配")
    return factory(version=242, private_appdata=True, copy_profile=True)


def check_solution(solution):
    if not os.getenv("STUDIO_GROUP"):
        return
    status = str(solution.Status).split(".")[-1].lower()
    if status not in ("done", "solved", "uptodate"):
        raise RuntimeError(f"Mechanical solution not complete: {solution.Status}")
