"""Choose a local SpaceClaim instance only when Studio requests isolation."""

import os
import socket
from pathlib import Path


def _owns_listener(exe, port):
    import psutil

    # Check the process tree before create_design() can change any document.
    for child in psutil.Process().children(recursive=True):
        try:
            if Path(child.exe()).resolve() != exe:
                continue
            for conn in child.net_connections(kind="tcp"):
                if (
                    conn.status == psutil.CONN_LISTEN
                    and conn.laddr.port == port
                    and conn.laddr.ip in ("127.0.0.1", "::ffff:127.0.0.1")
                ):
                    return True
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return False


def launch_modeler():
    if os.environ.get("STUDIO_ISOLATED_CAD") != "1":
        from ansys.geometry.core import launch_modeler as automatic

        return automatic()

    from ansys.geometry.core import launch_modeler_with_spaceclaim

    # Never fall back to a shared, remote or automatically selected service.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    try:
        modeler = launch_modeler_with_spaceclaim(
            version=242, api_version=242, host="127.0.0.1", port=port, hidden=True
        )
    except Exception:
        Path("cad_error.txt").write_text(
            "独立 SpaceClaim 启动失败，请检查可用许可证和安装。", encoding="utf8"
        )
        raise
    exe = (Path(os.environ["AWP_ROOT242"]) / "scdm/SpaceClaim.exe").resolve()
    if not _owns_listener(exe, port):
        reason = "无法确认端口属于本次启动的 SpaceClaim，已取消建模。"
        Path("cad_error.txt").write_text(reason, encoding="utf8")
        raise RuntimeError(reason)
    print(f"独立 SpaceClaim 2024 R2 · 127.0.0.1:{port}", flush=True)
    return modeler
