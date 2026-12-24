"""Run each solver inside its own kill-on-close Windows Job, including descendants."""

import os
import subprocess
import sys
import time
from pathlib import Path


def run(command, cwd, env, timeout):
    if timeout <= 0:
        raise ValueError("timeout must be positive")
    log = Path(cwd) / "stage.log"
    if os.name != "nt":
        import signal

        with log.open("wb") as stream:
            p = subprocess.Popen(
                command,
                cwd=cwd,
                env=env,
                stdout=stream,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            try:
                code = p.wait(timeout=timeout)
            finally:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                p.wait()
    else:
        code = windows_run(command, cwd, env, timeout)
    if code:
        raise RuntimeError(f"Solver exit {code} (0x{code & 0xFFFFFFFF:08X}), see {log}")


def windows_run(command, cwd, env, timeout):
    # Suspend before launch so even a venv redirector cannot escape the job.
    import uuid

    import win32api
    import win32con
    import win32event
    import win32job
    import win32process

    job = win32job.CreateJobObject(None, "Local\\FEAStudio-" + uuid.uuid4().hex)
    info = win32job.QueryInformationJobObject(
        job, win32job.JobObjectExtendedLimitInformation
    )
    info["BasicLimitInformation"]["LimitFlags"] |= (
        win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    )
    if env.get("STUDIO_ISOLATED_CAD") == "1":
        limits = info["BasicLimitInformation"]
        limits["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_PRIORITY_CLASS
        limits["PriorityClass"] = win32process.BELOW_NORMAL_PRIORITY_CLASS
    win32job.SetInformationJobObject(
        job, win32job.JobObjectExtendedLimitInformation, info
    )
    flags = (
        win32con.CREATE_SUSPENDED
        | win32process.CREATE_NO_WINDOW
        | win32con.CREATE_UNICODE_ENVIRONMENT
    )
    # Only the bootstrap process writes the log. No globally inheritable file handles.
    child = [
        sys.executable,
        "-I",
        "-c",
        "import sys, subprocess; f=open('stage.log','wb'); "
        "p=subprocess.run(sys.argv[1:], stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL); "
        "sys.exit(p.returncode if p.returncode < 2147483648 else p.returncode-4294967296)",
        *command,
    ]
    ph = th = None
    try:
        ph, th, pid, _ = win32process.CreateProcess(
            None,
            subprocess.list2cmdline(child),
            None,
            None,
            False,
            flags,
            env,
            str(cwd),
            win32process.STARTUPINFO(),
        )
        try:
            win32job.AssignProcessToJobObject(job, ph)
        except Exception:
            win32api.TerminateProcess(ph, 1)
            raise
        win32process.ResumeThread(th)
        start = time.monotonic()
        while win32event.WaitForSingleObject(ph, 200) == win32event.WAIT_TIMEOUT:
            if time.monotonic() - start >= timeout:
                raise TimeoutError(f"Solver {pid} exceeded {timeout}s")
        return win32process.GetExitCodeProcess(ph)
    finally:
        job.Close()
        if th:
            th.Close()
        if ph:
            ph.Close()
