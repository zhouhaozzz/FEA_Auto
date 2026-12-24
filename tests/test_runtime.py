import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from studio.batch import run_cases
from studio.journal import Journal, exclusive
from studio.solver import plan, stage_files, validate_thermal
from studio.worker import run


def child(path, code, timeout=8):
    run([sys.executable, "-c", code], path, dict(os.environ), timeout)


def test_process_crash(tmp_path):
    with pytest.raises(RuntimeError, match="86"):
        child(tmp_path, "import os;os._exit(86)")
    child(tmp_path, "print('after crash')")
    assert "after crash" in (tmp_path / "stage.log").read_text()


def test_timeout_tree(tmp_path):
    import psutil

    neighbor = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(12)"])
    try:
        with pytest.raises(TimeoutError):
            child(
                tmp_path,
                "import subprocess,time,sys; p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(12)']);open('pid','w').write(str(p.pid));time.sleep(12)",
                2.0,
            )
        pid = int((tmp_path / "pid").read_text())
        for _ in range(20):
            try:
                if psutil.Process(pid).status() == psutil.STATUS_ZOMBIE:
                    break
            except psutil.NoSuchProcess:
                # It may exit between opening the PID and querying its status.
                break
            time.sleep(0.15)
        else:
            pytest.fail("orphan process")
        assert neighbor.poll() is None
    finally:
        neighbor.terminate()
        neighbor.wait()


def test_lock(tmp_path):
    with exclusive(tmp_path):
        with pytest.raises(RuntimeError):
            with exclusive(tmp_path):
                pass


def test_resume(tmp_path):
    calls = []

    def mock(c, s, d, previous, timeout):
        calls.append(s)
        if s == "structure" and calls.count(s) == 1:
            child(d, "import os;os._exit(42)")
        f = d / "result"
        f.write_text(f"ok{len(calls)}")
        return [f]

    def go():
        return run_cases(
            [dict(key="A", title="test")],
            tmp_path,
            compute=mock,
            min_free_gb=0,
            limit=101,
        )

    assert go() == ["done"]
    assert calls == ["thermal", "structure", "structure", "optics"]
    assert go() == ["done"] and len(calls) == 4
    (tmp_path / "A/s2/result").write_text("corrupt")
    assert go() == ["done"]
    assert calls[4:] == ["structure", "optics"]
    db = Journal(tmp_path)
    db.update("A-optics", "running", "simulate unexpected exit")
    assert go() == ["done"] and len(calls) == 7
    assert db.get("A-structure")["tries"] == 3
    with db.db() as d:
        assert (
            d.execute(
                "SELECT count(*) FROM events WHERE state='interrupted'"
            ).fetchone()[0]
            == 1
        )


def test_pause_and_quarantine(tmp_path):
    def compute(c, s, d, prev, timeout):
        if c["key"] == "bad":
            raise ValueError("diverged")
        f = d / "ok"
        f.write_text("1")
        return [f]

    cases = [dict(key=n, title=n) for n in ("bad", "good")]
    stop = tmp_path / "pause"
    stop.touch()

    def go():
        return run_cases(
            cases, tmp_path, retries=1, compute=compute, limit=101, min_free_gb=0
        )

    assert go() == ["paused", "paused"]
    stop.unlink()
    assert go() == ["failed", "done"]
    assert Journal(tmp_path).get("bad-thermal")["tries"] == 2


def test_stage_isolation(tmp_path, monkeypatch, factory_profile):
    files = tmp_path / "Files"
    for d in ("Model", "Heatload", "Material"):
        (files / d).mkdir(parents=True)
    model = files / "Model/M1_0.65_0.06_0.05_0.221_0.63_0.058_no_0.031_0.007_0.007.pmdb"
    model.write_bytes(b"mock")
    for idx in [1, 2]:
        (files / f"Heatload/00{idx}_{idx}nm_M1 SASE_100k.txt").write_text(
            "0,0,1\n0,1,1\n1,0,1\n1,1,1"
        )
    (files / "Material/SYS.engd").write_bytes(b"mock")
    assert len(plan(files)) == 2
    batch = plan(files, dict(group=True))
    assert len(batch) == 1
    case = batch[0]
    monkeypatch.setenv("FEA_OUTPUT_ROOT", "forbidden")
    attempt = tmp_path / "scratch"
    env = stage_files(case, attempt)
    assert "FEA_OUTPUT_ROOT" not in env and env["TEMP"] == str(attempt / "tmp")
    assert all(
        Path(f).is_relative_to(attempt)
        for f in (attempt / "out/Init HeatFlux List.txt").read_text().splitlines()
    )
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import read_write as rw;assert rw.read_temp_conv()[0][0]==30;assert len(rw.read_ini_heat_flux_path())==2;assert len(rw.get_all_path(rw.cwd)[0])==1",
        ],
        cwd=attempt / "src",
        env=env,
        check=True,
    )
    model.write_bytes(b"changed")
    with pytest.raises(ValueError):
        stage_files(case, tmp_path / "second")
    assert plan(files, dict(group=True))[0]["key"] != case["key"]


def test_duplicate_temperature(tmp_path):
    case = dict(
        cfg=dict(temperature=30, center=3000),
        model=dict(name="a"),
        kind="IN 1",
        heats=[dict(name="a"), dict(name="b")],
    )
    for i in [1, 2]:
        p = (
            tmp_path
            / f"Temperature_Geom1_Heat{i}_ConvCenter3000_ConvSide0_temp30.0_pipe0.0_1.txt"
        )
        p.write_text("id\tx\ty\tz\tt\n1 0 0 0 30\n2 1 1 1 31\n3 2 2 2 32\n")
        record = dict(
            geometry_name="a",
            heat_file=case["heats"][i - 1]["name"],
            heat_number=i,
            runtime_model_type="IN 1",
            export_ok=True,
            conv_center=3000,
            conv_side=0,
            temp_center=30,
            stable_geom_index=1,
            task_index=1,
            txt_path=str(p),
        )
        (tmp_path / f"temperature_exports_heat{i:02d}_rank0.jsonl").write_text(
            json.dumps(record)
        )
    with pytest.raises(ValueError, match="相同"):
        validate_thermal(case, tmp_path)


def test_factory_export_settings(tmp_path, factory_profile, monkeypatch):
    import xml.etree.ElementTree as ET
    from studio.solver import ExportFormatError, prepare_export_profile
    from src.solve_checks import studio_app

    original = factory_profile.read_bytes()
    env = dict(os.environ)
    scratch = tmp_path / "tmp"
    prepare_export_profile(env, scratch)
    xml = Path(env["APPDATA"]) / "Ansys/v242/en-us/dsPreferences.xml"
    assert xml.is_relative_to(scratch)
    assert [item.get("value") for item in ET.parse(xml).getroot()] == [
        "1",
        "1",
        "0",
        "1",
    ]
    assert original == factory_profile.read_bytes()
    monkeypatch.chdir(tmp_path)
    for key in ("APPDATA", "USERPROFILE", "STUDIO_EXPORT_PROFILE", "HOME"):
        monkeypatch.setenv(key, env[key])
    assert studio_app(dict) == dict(
        version=242, private_appdata=True, copy_profile=True
    )
    monkeypatch.setenv("APPDATA", str(tmp_path / "real"))
    with pytest.raises(RuntimeError, match="临时配置"):
        studio_app(dict)
    with pytest.raises(ExportFormatError, match="AWP_ROOT242"):
        prepare_export_profile({}, scratch)
    factory_profile.write_text("<prefs/>")
    with pytest.raises(ExportFormatError, match="PID_Show_Node_Location"):
        prepare_export_profile(env, scratch)


def test_missing_coordinates_pause_before_retry(tmp_path):
    from studio.solver import check_columns
    from studio.optics import table

    good = tmp_path / "五列.txt"
    good.write_bytes(
        "节点数\tX位置 (m)\tY位置 (m)\tZ位置 (m)\t温度 (°C)\n1\t0\t0\t0\t30\n2\t1\t0\t0\t31\n3\t2\t0\t0\t32\n".encode(
            "gbk"
        )
    )
    check_columns(good, "温度场")
    assert table(good).shape == (3, 5)

    def bad_export(c, s, d, previous, timeout):
        f = d / "两列.txt"
        f.write_bytes("节点数\t温度 (°C)\n1\t30.02\n2\t30.03\n".encode("gbk"))
        check_columns(f, "温度场")

    cases = [dict(key=k, title=k) for k in ("one", "two")]
    assert run_cases(
        cases, tmp_path, compute=bad_export, retries=2, limit=101, min_free_gb=0
    ) == ["failed", "paused"]
    db = Journal(tmp_path)
    row = db.get("one-thermal")
    assert row["tries"] == 1 and "X、Y、Z" in row["detail"]
    assert (tmp_path / "pause").exists() and (tmp_path / "one/t1/两列.txt").exists()
    assert db.get("two-thermal")["tries"] == 0
    assert len(db.rows(current=True)) == 6
    db.seed(iter([("three-thermal", "three", "thermal")]))
    assert [r["id"] for r in db.rows(current=True)] == ["three-thermal"]
    assert len(db.rows()) == 7
