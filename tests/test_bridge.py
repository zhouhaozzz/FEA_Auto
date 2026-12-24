import shutil
from pathlib import Path

from studio import solver
from studio.batch import run_cases
from studio.journal import Journal


def test_mechanical_handoff(tmp_path, monkeypatch, factory_profile):
    files = tmp_path / "Files"
    for name in ["Model", "Heatload", "Material"]:
        (files / name).mkdir(parents=True)
    for prefix, tail in [
        ("M1", ["no", 1, 1, 1]),
        ("M2", [1] * 11 + ["yes"]),
        ("M3", [1] * 12),
    ]:
        filename = (
            "_".join(map(str, [prefix, 0.65, 0.06, 0.05, 0.2, 0.64, 0.05, *tail]))
            + ".pmdb"
        )
        (files / "Model" / filename).write_text("mock")
        for i in range(1, 4):
            f = files / f"Heatload/00{i}_{i * 50}nm_{prefix} SASE_100k.txt"
            f.write_text(f"0,0,{i}\n0,1,0\n1,0,0\n1,1,0\n")
    (files / "Material/SYS.engd").write_text("mock")
    cases = solver.plan(files, dict(group=True, side=2000))
    assert [c["kind"] for c in cases] == ["IN 1", "INGA 1", "INGA 3"]
    original = solver.run

    def isolated(args, cwd, env, timeout):
        # Replace the import in a disposable script before launch. Never load real Ansys.
        f = Path(args[3])
        code = f.read_text(encoding="utf8").replace(
            "from ansys.mechanical.core import App", "from mock_mechanical import App"
        )
        assert "ansys.mechanical" not in code
        f.write_text(code, encoding="utf8")
        shutil.copyfile(
            Path(__file__).with_name("mock_mechanical.py"),
            f.parent / "mock_mechanical.py",
        )
        original(args, cwd, env, timeout)

    monkeypatch.setattr(solver, "run", isolated)
    root = tmp_path / "queue"
    status = run_cases(cases, root, retries=0, min_free_gb=0, limit=101, timeout=30)
    if status != ["done"] * 3:
        errors = [r["detail"] for r in Journal(root).rows() if r["state"] == "failed"]
        logs = [p.read_text(encoding="utf8")[-700:] for p in root.rglob("stage.log")]
        raise AssertionError((errors, logs))
    assert len(list(root.rglob("optics.json"))) == 3
    assert len(list(root.rglob("*_face.txt"))) == 9
    assert len(list(root.rglob("Temperature_*.txt"))) == 9
    assert len(list(root.rglob("stage.log"))) == 6
    for name in ("tmp", "src", "Geometry", "Files"):
        assert not list(root.rglob(name))
    assert len(list((files / "Model").glob("*.pmdb"))) == 3

    def unexpected_run(*_):
        raise AssertionError("already completed")

    monkeypatch.setattr(solver, "run", unexpected_run)
    assert run_cases(cases, root, retries=0, min_free_gb=0, limit=101) == status
    assert all(r["tries"] == 1 for r in Journal(root).rows())

    from studio.outputs import catalog

    items, warning = catalog(tmp_path)
    assert not warning and len(items) == 9
    assert {item.path.name for item in items} == {
        "optics.json",
        "Thermal",
        "Deformation_all",
    }
    assert all(item.category == "求解" and "50nm" in item.title for item in items)

    from benchmarks.compare import compare

    assert len(list(compare(root, root))) == 9

    from studio.results import scan

    assert len(scan(root)) == 9
    from studio.archive import publish

    project = tmp_path / "project"
    assert publish(root, project) == (9, [])
    assert len(scan(project)) == 9
    assert {p.name for p in project.iterdir()} == {"M1", "M2", "M3"}
    orphan = root / "old/s2/out/Deformation_all"
    orphan.mkdir(parents=True)
    (orphan / "001_M4_50nm_30.0_0.22_path.txt").write_text("bad")
    rows = scan(root)
    assert len(rows) == 9 and all(r.metrics for r in rows)
    rows[0].file.write_text("corrupt")
    current = scan(root)
    assert sum(bool(r.metrics) for r in current) == 6
    assert sum(bool(r.issue) for r in current) == 1
