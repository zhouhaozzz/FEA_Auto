import subprocess
import sys

from studio.journal import Journal
from studio.solver import ROOT

DRIVER = """
from pathlib import Path
import os,sys
from studio.batch import run_cases
root=Path(sys.argv[1])
def mock(case,stage,attempt,previous,timeout):
    with (root/'counts').open('a') as f:f.write(stage+'\\n')
    if stage=='structure' and not (root/'interrupted').exists():
        (root/'interrupted').touch()
        (attempt/'unfinished').write_text('truncated')
        os._exit(70)
    f=attempt/'result'
    f.write_text('restored')
    return [f]
assert run_cases([dict(key='Z',title='restart')],root,compute=mock,limit=101,min_free_gb=0)==['done']
"""


def test_abrupt_dispatcher_death(tmp_path):
    cmd = [sys.executable, "-c", DRIVER, str(tmp_path)]
    assert subprocess.run(cmd, cwd=ROOT, timeout=30).returncode == 70
    journal = Journal(tmp_path)
    assert journal.get("Z-structure")["state"] == "running"
    assert journal.get("Z-thermal")["state"] == "done"
    subprocess.run(cmd, cwd=ROOT, check=True, timeout=30)
    assert (tmp_path / "counts").read_text().splitlines() == [
        "thermal",
        "structure",
        "structure",
        "optics",
    ]
    assert journal.get("Z-structure")["tries"] == 2
    assert all(r["state"] == "done" for r in journal.rows())
