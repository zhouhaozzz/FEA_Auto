"""Use disposable runs only, including for cleanup previews."""

import json
import shutil
import time
from types import SimpleNamespace

import pytest

from studio import cleanup, modeling
from studio.cleanup import review_cad
from studio.journal import atomic, exclusive, fingerprint, sha
from studio.outputs import catalog, remember

TEMP_NAME = "11112222-1111-2222-3333-aabbccddeeff.scdocx"


def exported(task, name):
    dest = task / "Files/Model" / name
    dest.parent.mkdir(parents=True)
    dest.write_bytes(b"model")
    (task / "tmp" / TEMP_NAME).write_bytes(b"transient")
    (task / "stage.log").write_text(
        f"模型已导出到: {dest}\n建模完成，总用时: 38.152 秒\n", encoding="utf8"
    )
    return dest


def legacy(runtime, suffix="a1234567", prefix="M7"):
    batch = runtime.resolve() / "geometry" / ("1" * 16)
    task = batch / f"cad_{suffix}"
    (task / "tmp").mkdir(parents=True)
    (task / "Geometry").mkdir()
    for name in ("read_write.py", "cad_session.py", "FEA_auto_geom_IN 1.py"):
        shutil.copyfile(modeling.ROOT / "Geometry" / name, task / "Geometry" / name)
    name = modeling.expand("IN 1", prefix, modeling.defaults("IN 1"))[0].name
    model = batch / "Files/Model" / name
    model.parent.mkdir(parents=True, exist_ok=True)
    exported(task, name).replace(model)
    receipt = batch / (fingerprint(name)[:16] + ".json")
    atomic(receipt, {"file": name, "status": "新建", "hash": sha(model)})
    return task, model, receipt


def test_success_only_and_resume(tmp_path):
    design = modeling.expand("IN 1", "M7", modeling.defaults("IN 1"))[0]
    calls = []

    def run(cmd, task, env, timeout):
        calls.append(task)
        if len(calls) == 1:
            (task / "stage.log").write_text("crash")
            raise RuntimeError("crash")
        exported(task, design.name)

    def build():
        return modeling.build(
            [design],
            tmp_path / "geometry",
            tmp_path / "input",
            runner=run,
            guard=lambda: False,
        )

    files, result = build()
    assert result == ["新建"]
    assert (calls[0] / "stage.log").read_text() == "crash"
    assert calls[1].parent == files.parent / "work" and not calls[1].exists()
    assert design.name in (files.parent / "logs" / (calls[1].name + ".log")).read_text(
        encoding="utf8"
    )
    assert (files / "Model" / design.name).read_bytes() == b"model"
    assert build() == (files, ["复用"])
    # A pre-upgrade receipt uses the same identity in the batch root.
    receipt = next((files.parent / "receipts").glob("*.json"))
    receipt.replace(files.parent / receipt.name)
    assert build() == (files, ["复用"]) and len(calls) == 2
    assert review_cad(tmp_path, files.parent) == {}


def test_busy_temp_file_preserves_model(tmp_path, monkeypatch):
    design = modeling.expand("IN 1", "M1", modeling.defaults("IN 1"))[0]
    calls = []

    def run(cmd, task, env, timeout):
        calls.append(task)
        exported(task, design.name)

    def locked(path):
        raise PermissionError(str(path))

    with monkeypatch.context() as mp:
        mp.setattr(cleanup.shutil, "rmtree", locked)
        files, status = modeling.build(
            [design],
            tmp_path / "geometry",
            tmp_path / "input",
            runner=run,
            guard=lambda: False,
        )
    assert status[0].startswith("新建 临时目录已保留")
    assert (files / "Model" / design.name).is_file() and len(calls) == 1
    preview = review_cad(tmp_path, files.parent)
    assert list(preview) == calls
    assert review_cad(tmp_path, files.parent, preview) == preview
    assert not calls[0].exists()


def test_old_preview_lock_and_recheck(tmp_path):
    task, model, receipt = legacy(tmp_path)
    batch = task.parent
    preview = review_cad(tmp_path, batch)
    assert list(preview) == [task] and task.exists()
    with exclusive(batch.parent), pytest.raises(RuntimeError, match="建模"):
        review_cad(tmp_path, batch, preview)
    with pytest.raises(ValueError):
        review_cad(tmp_path.parent, batch, preview)
    other, _, _ = legacy(tmp_path, "b1234567", "M8")
    model.write_bytes(b"changed")
    assert not review_cad(tmp_path, batch, preview)
    assert task.exists() and other.exists()
    model.write_bytes(b"model")
    assert review_cad(tmp_path, batch, preview) == preview
    assert (batch / "logs" / (task.name + ".log")).is_file()
    assert (
        not task.exists() and other.exists() and receipt.is_file() and model.is_file()
    )
    assert review_cad(tmp_path, batch, preview) == {}


@pytest.mark.parametrize(
    "change",
    [
        "failed",
        "unknown",
        "extra",
        "log",
        "script",
        "unmoved",
        "receipt",
        "changed_temp",
    ],
)
def test_skip_uncertain_attempt(tmp_path, change):
    task, model, receipt = legacy(tmp_path)
    preview = review_cad(tmp_path, task.parent)
    if change == "failed":
        (task / "cad_error.txt").touch()
    elif change == "unknown":
        (task / "tmp/用户文件.xlsx").touch()
    elif change == "extra":
        (task / "说明.txt").touch()
    elif change == "log":
        (task / "stage.log").write_text("failed")
    elif change == "script":
        (task / "Geometry/read_write.py").write_text("modified")
    elif change == "unmoved":
        (task / "Files/Model" / model.name).touch()
    elif change == "receipt":
        meta = json.loads(receipt.read_text(encoding="utf8"))
        meta["status"] = "已有"
        atomic(receipt, meta)
    else:
        (task / "tmp" / TEMP_NAME).write_bytes(b"changed and larger")
    assert not review_cad(tmp_path, task.parent, preview)
    assert task.is_dir() and model.exists()


def test_cleanup_error_cannot_retry_solver(tmp_path, monkeypatch):
    from studio import batch
    from studio.journal import Journal

    calls = []

    def compute(case, stage, attempt, previous, timeout):
        calls.append(stage)
        result = attempt / "result"
        result.write_bytes(b"ok")
        return [result]

    def unexpected(*_):
        raise RuntimeError("cleanup failed")

    monkeypatch.setattr(batch, "calculate", compute)
    monkeypatch.setattr(batch, "retire_stage", unexpected)
    result = batch.run_cases(
        [{"key": "A", "title": "demo"}],
        tmp_path,
        compute=compute,
        min_free_gb=0,
        limit=101,
    )
    assert result == ["done"] and calls == list(batch.STAGES)
    assert all(
        row["tries"] == 1 and row["state"] == "done" for row in Journal(tmp_path).rows()
    )


def test_preserve_artifact_and_reject_link(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    attempt = root / "group/t1"
    (attempt / "Files").mkdir(parents=True)
    (attempt / "tmp").mkdir()
    artifact = attempt / "Files/result.txt"
    artifact.write_bytes(b"keep")
    # Simulate a Windows reparse point even on CI accounts without symlink privileges.
    original = cleanup._plain
    monkeypatch.setattr(cleanup, "_plain", lambda p: p.name != "tmp" and original(p))
    cleanup.retire_stage(root, attempt, "thermal", [artifact])
    assert artifact.is_file() and (attempt / "tmp").is_dir()
    task, _, _ = legacy(tmp_path)
    assert not review_cad(tmp_path, task.parent) and task.exists()


def test_catalog_mixed_locations(tmp_path):
    root = tmp_path / "工作台"
    _, model, _ = legacy(root)
    tag = "20261224_123456_111111"
    old = root / ("Heatload_" + tag)
    old.mkdir()
    (old / "001_5nm_M2 DEMO_100k.txt").write_text("map")
    custom = tmp_path / "客户" / ("Report_" + tag)
    custom.mkdir(parents=True)
    (custom / "面形统计.xlsx").touch()
    atomic(custom / "report_index.json", {"scope": "全长", "count": 12})
    audit = root / ("audit_" + tag + ".csv")
    audit.touch()
    (root / ("tryout_" + tag)).mkdir()
    assert remember(root, custom) and remember(root, custom)
    items, warning = catalog(root)
    assert not warning and len(items) == 4
    assert {x.path for x in items} == {model.parent, old, custom, audit}
    assert [x.modified for x in items] == sorted(
        [x.modified for x in items], reverse=True
    )
    assert not (root / "queue").exists()
    custom.rename(custom.with_name("moved"))
    assert len(catalog(root)[0]) == 3


def test_output_page(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from studio import output_page, ui

    root = tmp_path / "临时工作台"
    task, model, _ = legacy(root)
    monkeypatch.setattr(ui, "LOCAL", tmp_path)
    monkeypatch.setattr(ui, "RUNTIME", root)
    monkeypatch.setattr(ui, "DATA", tmp_path / "files")
    app = ui.QApplication.instance() or ui.QApplication([])
    w = ui.Window()
    w.resize(1120, 690)
    w.show()
    page = w.outputs

    def wait():
        end = time.monotonic() + 10
        while (w.job or page.reader) and time.monotonic() < end:
            app.processEvents()
            time.sleep(0.01)
        app.processEvents()
        assert not w.job and not page.reader, w.msg.text()

    opened = []
    copied = []
    clipboard = SimpleNamespace(setText=copied.append)
    monkeypatch.setattr(output_page, "reveal", opened.append)
    monkeypatch.setattr(
        output_page, "QApplication", SimpleNamespace(clipboard=lambda: clipboard)
    )
    w.nav.setCurrentRow(5)
    w.project.tabs.button(1).click()
    wait()
    assert page.selected().title == "M7  ·  中部铜管 221 mm" and page.check.isVisible()
    page.category.setCurrentText("后处理")
    assert not page.selected() and not page.copy.isEnabled()
    page.category.setCurrentText("建模")
    page.search.setText("missing")
    assert not page.selected() and not page.check.isVisible()
    page.search.setText("m7")
    page.open.click()
    page.copy.click()
    page.batch.click()
    assert opened == [model.parent, task.parent]
    assert copied == [str(model.parent)] and page.path.text() == copied[0]
    w.models.running = True
    page.check.click()
    assert not w.job and "建模正在运行" in page.info.text()
    w.models.running = False
    answers = [ui.QMessageBox.No, ui.QMessageBox.Yes]
    prompts = []

    def answer(_, title, message, choices, default):
        prompts.append((message, default))
        return answers.pop(0)

    monkeypatch.setattr(ui.QMessageBox, "question", answer)
    page.check.click()
    wait()
    assert task.exists() and prompts[0][1] == ui.QMessageBox.No
    assert "已取消" in w.msg.text()
    assert "预计释放" in prompts[0][0]
    page.check.click()
    wait()
    assert not task.exists() and model.exists() and not answers
    assert "已清理 1 个" in w.msg.text()
    page.check.click()
    wait()
    assert "没有可安全清理" in w.msg.text()
    w.close()
