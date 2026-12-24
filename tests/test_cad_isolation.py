"""Exercise the CAD isolation boundary without starting any ANSYS product."""

import os
import socket
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest

from Geometry import cad_session
from studio import modeling
from studio.worker import run


def test_isolated_batch_and_resume(tmp_path, monkeypatch):
    designs = [
        modeling.expand(model, "M2", modeling.defaults(model))[0]
        for model in modeling.MODEL_DEFINITIONS
    ]
    monkeypatch.setenv("ANSRV_GEO_HOST", "unrelated")
    monkeypatch.setenv("API_PORT", "50051")
    monkeypatch.setenv("FEA_OUTPUT_ROOT", "unrelated")
    monkeypatch.setenv("STUDIO_ISOLATED_CAD", "untrusted")
    monkeypatch.setattr(modeling, "isolation_issue", lambda _: "")
    workdirs, threads = [], set()

    def mock(cmd, cwd, env, timeout):
        assert env["STUDIO_ISOLATED_CAD"] == "1"
        assert env["TEMP"] == env["TMPDIR"] == str(cwd / "tmp")
        assert not {"ANSRV_GEO_HOST", "API_PORT", "FEA_OUTPUT_ROOT"} & env.keys()
        assert (cwd / "Geometry/cad_session.py").is_file()
        assert "from cad_session import launch_modeler" in Path(cmd[3]).read_text(
            encoding="utf8"
        )
        threads.add(threading.get_ident())
        workdirs.append(cwd)
        if len(workdirs) == 2:
            (cwd / "cad_error.txt").write_text("无法启动独立实例", encoding="utf8")
            raise RuntimeError("launch failed")
        folder = cwd / "Files/Model"
        folder.mkdir(parents=True)
        name = "_".join([env["FEA_GEOMETRY_PREFIX"], *cmd[4:]]) + ".pmdb"
        (folder / name).write_bytes(b"mock")

    def build():
        return modeling.build(
            designs,
            tmp_path / "run",
            tmp_path / "input",
            workers=8,
            runner=mock,
            guard=lambda: True,
            isolated=True,
        )

    files, statuses = build()
    assert len(workdirs) == 2 and len(threads) == 1
    assert statuses[0] == "新建" and "无法启动独立实例" in statuses[1]
    assert statuses[2] == "暂停"
    assert build() == (files, ["复用", "新建", "新建"])
    assert len(set(workdirs)) == 4 and not (tmp_path / "input").exists()
    assert os.environ["ANSRV_GEO_HOST"] == "unrelated"


def test_pause_before_new_cad_but_copy_existing(tmp_path, monkeypatch):
    values = modeling.defaults("IN 1")
    values["l"] = ["650", "652", "1"]
    designs = modeling.expand("IN 1", "M1", values)
    existing = tmp_path / "input/Model"
    existing.mkdir(parents=True)
    (existing / designs[1].name).write_bytes(b"existing")
    monkeypatch.setattr(modeling, "isolation_issue", lambda _: "内存不足")
    files, statuses = modeling.build(
        designs,
        tmp_path / "run",
        existing.parent,
        runner=lambda *_: pytest.fail("must not start CAD"),
        isolated=True,
    )
    assert statuses == ["暂停 内存不足", "已有", "暂停"]
    assert (files / "Model" / designs[1].name).read_bytes() == b"existing"
    # A source file can disappear after the UI has offered a copy-only run.
    with pytest.raises(RuntimeError, match="仅允许复制"):
        modeling.build(
            designs,
            tmp_path / "run",
            existing.parent,
            isolated=True,
            allow_launch=False,
            runner=lambda *_: pytest.fail("unconfirmed launch"),
        )


def test_cad_refuses_unowned_port(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("STUDIO_ISOLATED_CAD", "1")
    monkeypatch.setenv("AWP_ROOT242", str(tmp_path))
    launched = {}

    def launch(**kwargs):
        launched.update(kwargs)
        return object()

    monkeypatch.setitem(
        sys.modules,
        "ansys.geometry.core",
        SimpleNamespace(launch_modeler_with_spaceclaim=launch),
    )
    with pytest.raises(RuntimeError, match="端口"):
        cad_session.launch_modeler()
    assert launched["host"] == "127.0.0.1" and launched["port"] > 0
    assert launched["version"] == 242 and launched["hidden"]
    assert "端口" in (tmp_path / "cad_error.txt").read_text(encoding="utf8")


def test_listener_must_belong_to_child(tmp_path):
    code = (
        "import os,socket,sys; s=socket.socket(); s.bind(('127.0.0.1',0)); "
        "s.listen(); print(os.getpid(),s.getsockname()[1],flush=True); sys.stdin.read()"
    )
    with subprocess.Popen(
        [sys.executable, "-c", code],
        stdout=subprocess.PIPE,
        stdin=subprocess.PIPE,
        text=True,
    ) as child:
        try:
            # A Windows virtual environment may have a separate launcher PID.
            pid, port = map(int, child.stdout.readline().split())
            exe = Path(psutil.Process(pid).exe()).resolve()
            assert cad_session._owns_listener(exe, port)
            assert not cad_session._owns_listener(tmp_path / "other.exe", port)
            with socket.socket() as own:
                own.bind(("127.0.0.1", 0))
                own.listen()
                assert not cad_session._owns_listener(exe, own.getsockname()[1])
        finally:
            child.stdin.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows Job priority")
def test_job_priority(tmp_path):
    before = psutil.Process().nice()
    run(
        [
            sys.executable,
            "-c",
            "import psutil; assert psutil.Process().nice() == psutil.BELOW_NORMAL_PRIORITY_CLASS",
        ],
        tmp_path,
        dict(os.environ, STUDIO_ISOLATED_CAD="1"),
        10,
    )
    assert psutil.Process().nice() == before
