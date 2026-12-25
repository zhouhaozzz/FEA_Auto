import json
import os
from pathlib import Path

import pytest

from studio import modeling, solver
from studio.archive import publish
from studio.batch import run_cases
from studio.journal import sha
from studio.library import Preferences, convert_into, import_inputs, project_plan
from studio.results import scan


def inputs(tmp_path):
    files = tmp_path / "files"
    for name in ("Model", "Material", "Heatload"):
        (files / name).mkdir(parents=True)
    (files / "Material/SYS.engd").write_bytes(b"material")
    for n in (1, 2):
        (files / f"Heatload/00{n}_{n * 10}nm_M1 SASE_10k.txt").write_text(str(n))
    for length in ("0.22", "0.23"):
        (
            files
            / f"Model/M1_0.65_0.06_0.05_{length}_0.63_0.058_yes_0.03_0.008_0.008.pmdb"
        ).write_text(length)
    return files


def simulated(case, stage, attempt, previous, timeout):
    paths = []
    geo = case["model"]["name"].split("_")
    if stage == "optics":
        path = attempt / "optics.json"
        path.write_text(
            json.dumps([dict(file=p.stem) for p in previous.glob("*_path.txt")])
        )
        return [path]
    for i, h in enumerate(case["heats"], 1):
        if stage == "thermal":
            p = attempt / f"Temperature_Geom1_Heat{i}_ConvCenter3000.txt"
            p.write_text(geo[4] + h["wave"])
            paths.append(p)
        else:
            for kind in ("path", "face"):
                p = attempt / f"{i}_M1_{h['wave']}_30.0_{geo[4]}_{kind}.txt"
                p.write_text(
                    "s\tx\ty\tz\tu\n0 0 0 0 0\n0.1 0.1 0 0 0.00001\n0.65 0.65 0 0 0\n"
                )
                paths.append(p)
    return paths


def complete(files, queue, **options):
    cases = solver.plan(files, dict(group=True, **options))
    assert run_cases(
        cases, queue, compute=simulated, min_free_gb=0, limit=101, retries=0
    ) == ["done"] * len(cases)
    return cases


def test_migrate_plan_and_select_subset(tmp_path):
    files = inputs(tmp_path)
    queue = tmp_path / "queue"
    cases = complete(files, queue)
    new = tmp_path / "new"
    assert import_inputs(files, new) == 5
    assert import_inputs(files, new) == 0
    cfg = dict(files=new, settings=dict(group=True))
    assert project_plan(queue, **cfg) == cases
    one = cases[0]["heats"][1]["name"]
    subset = project_plan(queue, heat_names=[one], **cfg)
    assert [len(c["heats"]) for c in subset] == [1, 1]
    assert Path(subset[0]["heats"][0]["path"]) == new / "Heatload" / one
    assert all(a["key"] != b["key"] for a, b in zip(cases, subset))
    with pytest.raises(ValueError):
        project_plan(queue, heat_names=["../" + one], **cfg)
    assert (
        project_plan(queue, files=new, settings=dict(group=True, center=2000)) != cases
    )
    (new / "Heatload" / one).write_text("revised")
    assert project_plan(queue, **cfg) != cases
    with pytest.raises(ValueError, match="同名"):
        import_inputs(files, new)
    assert (new / "Heatload" / one).read_text() == "revised"
    (new / "Heatload" / one).unlink()
    with pytest.raises(ValueError, match="移走"):
        project_plan(queue, heat_names=[one], **cfg)


def test_flat_models_without_new_batch(tmp_path):
    design = modeling.expand("IN 1", "M7", modeling.defaults("IN 1"))[0]
    files = tmp_path / "project"
    root = tmp_path / "geometry"

    def runner(cmd, cwd, env, timeout):
        out = cwd / "Files/Model" / design.name
        out.parent.mkdir(parents=True)
        out.write_bytes(b"cad")

    assert modeling.build(
        [design], root, files, runner=runner, guard=lambda: False, publish=True
    ) == (files, ["新建"])
    folders = list(root.iterdir())
    assert modeling.build([design], root, files, allow_launch=False, publish=True) == (
        files,
        ["已有"],
    )
    assert folders == list(root.iterdir())
    assert (files / "Model" / design.name).read_bytes() == b"cad"


def test_projection_repeat_repair_and_variants(tmp_path):
    files = inputs(tmp_path)
    queue = tmp_path / "queue"
    result = files / "结果"
    cases = complete(files, queue)
    assert publish(queue, result) == (4, [])
    mirror = result / "M1"
    for folder in ("path", "face", "Thermal"):
        assert len(list((mirror / folder).glob("*.txt"))) == 4
    assert len(set(p.read_text() for p in (mirror / "Thermal").glob("*"))) == 4
    assert len((mirror / "面形汇总.csv").read_text("utf-8-sig").splitlines()) == 5
    first = next((mirror / "path").glob("*"))
    digest = sha(first)
    first.unlink()
    assert any("缺失" in r.issue for r in scan(mirror))
    assert publish(queue, result) == (4, []) and sha(first) == digest
    first.write_text("user edit")
    assert any("归档" in r.issue for r in scan(mirror))
    assert publish(queue, result)[1] and first.read_text() == "user edit"
    assert all(r.metrics for r in scan(queue))
    first.unlink()
    assert publish(queue, result) == (4, [])
    different = complete(files, queue, center=2000)
    assert publish(queue, result, {c["key"] for c in different}) == (4, [])
    assert len(list((mirror / "工况 02/path").glob("*"))) == 4
    assert len({r.configuration for r in scan(result)}) == 2
    assert len(scan(result)) == 8
    assert publish(queue, result) == (8, [])
    bad = next((queue / cases[0]["key"] / "t1").glob("*.txt"))
    bad.write_text("corrupt checkpoint")
    assert publish(queue, result)[1]


def test_flat_exports_and_conflicts(tmp_path):
    out = tmp_path / "Heatload"
    name = "001_10nm_M2 DEMO_10k.txt"
    grid = b"0,0,1\n0,1,0\n1,0,0\n1,1,0\n"

    def writer(stage):
        stage.mkdir()
        (stage / name).write_bytes(grid)
        (stage / Path(name).with_suffix(".png")).write_bytes(b"png")
        return [[name]]

    assert convert_into(out, writer, 0) == ([[name]], out, True)
    original = out / name
    original.write_bytes(grid.replace(b"\n", b"\r\n"))
    assert convert_into(out, writer, 0)[2]
    original.write_bytes(grid.replace(b"0,0,1", b"0,0,5"))
    with pytest.raises(FileExistsError):
        convert_into(out, writer, 0)
    assert original.read_bytes().startswith(b"0,0,5")
    assert not list(out.glob("Heatload_*"))
    assert not list(out.glob("*.png"))


@pytest.mark.skipif(os.name != "nt", reason="Windows dispatcher")
def test_dispatch_separates_publishing_from_solving(tmp_path, monkeypatch):
    from studio import batch
    from studio.__main__ import dispatch
    from studio.journal import Journal

    queue = tmp_path / "queue"
    files = inputs(tmp_path)
    attempts = []

    def run(cases, root, **kwargs):
        attempts.append(len(cases))
        return run_cases(
            cases, root, compute=simulated, min_free_gb=0, limit=101, **kwargs
        )

    monkeypatch.setattr(batch, "run_cases", run)
    dest = files / "结果"
    cfg = dict(files=str(files), settings=dict(group=True), result_dir=str(dest))
    dest.write_bytes(b"occupied")
    assert dispatch(cfg, queue, True, internal=True) == 0
    assert json.loads((queue / "publication.json").read_text(encoding="utf8"))["errors"]
    assert all(r["state"] == "done" and r["tries"] == 1 for r in Journal(queue).rows())
    assert attempts == [2]
    dest.rename(files / "reserved")
    assert publish(queue, dest) == (4, [])
    assert attempts == [2]
    assert dispatch(cfg, queue, True, internal=True) == 0
    assert json.loads((queue / "publication.json").read_text(encoding="utf8")) == dict(
        count=4, errors=[]
    )
    assert all(r["tries"] == 1 for r in Journal(queue).rows())


def test_preferences_merge_across_windows(tmp_path):
    first = Preferences(tmp_path)
    second = Preferences(tmp_path)
    first.save(post=tmp_path / "自选")
    second.save(conversion=tmp_path / "转换")
    assert second.path("post", None) == tmp_path / "自选"
    assert first.path("conversion", None) == tmp_path / "转换"
