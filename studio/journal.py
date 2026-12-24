"""Crash-safe journal and verified manifests. One dispatcher per project."""

import hashlib
import json
import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path


def sha(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as fp:
        for chunk in iter(lambda: fp.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def fingerprint(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, allow_nan=False).encode()
    ).hexdigest()


def atomic(path, data):
    tmp = path.with_suffix(".part")
    with tmp.open("w", encoding="utf8") as f:
        json.dump(data, f, ensure_ascii=False, allow_nan=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


@contextmanager
def exclusive(root, busy_message="已有调度器管理此项目"):
    root.mkdir(parents=True, exist_ok=True)
    with (root / "dispatcher.lock").open("a+b") as f:
        f.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            raise RuntimeError(busy_message) from e
        yield


class Journal:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(exist_ok=True, parents=True)
        self.path = self.root / "studio.sqlite3"
        with self.db() as db:
            db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS tasks(
              id TEXT PRIMARY KEY, title TEXT, stage TEXT, state TEXT, tries INTEGER DEFAULT 0,
              detail TEXT DEFAULT '', manifest TEXT, digest TEXT, updated REAL);
            CREATE TABLE IF NOT EXISTS events(id TEXT, state TEXT, detail TEXT, updated REAL);
            """)

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=20)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA synchronous=FULL")
        try:
            with db:
                yield db
        finally:
            db.close()

    def seed(self, items):
        items = list(items)
        with self.db() as d:
            d.execute("CREATE TABLE IF NOT EXISTS current_plan(id TEXT PRIMARY KEY)")
            d.execute("DELETE FROM current_plan")
            d.executemany(
                "INSERT OR IGNORE INTO current_plan VALUES (?)",
                [(k,) for k, _, _ in items],
            )
            d.executemany(
                "INSERT OR IGNORE INTO tasks(id,title,stage,state,updated) VALUES (?,?,?,'pending',?)",
                [(k, title, stage, time.time()) for k, title, stage in items],
            )

    def get(self, key):
        with self.db() as d:
            return d.execute("SELECT * FROM tasks WHERE id=?", (key,)).fetchone()

    def rows(self, current=False):
        with self.db() as d:
            if (
                current
                and d.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='current_plan'"
                ).fetchone()
            ):
                return d.execute(
                    "SELECT tasks.* FROM tasks JOIN current_plan USING(id) ORDER BY updated DESC"
                ).fetchall()
            return d.execute("SELECT * FROM tasks ORDER BY updated DESC").fetchall()

    def update(self, key, state, detail="", manifest=None):
        if state == "done" and not manifest:
            raise ValueError("missing manifest")
        digest = sha(manifest) if manifest else None
        path = str(manifest.relative_to(self.root)) if manifest else None
        now = time.time()
        with self.db() as d:
            n = d.execute(
                """UPDATE tasks SET state=?,detail=?,manifest=?,digest=?,updated=?,
            tries=tries+? WHERE id=?""",
                (state, detail, path, digest, now, int(state == "running"), key),
            )
            if not n.rowcount:
                raise KeyError(key)
            d.execute("INSERT INTO events VALUES(?,?,?,?)", (key, state, detail, now))

    def checkpoint(self, key, parent, artifacts, attempt):
        items = {}
        for file in artifacts:
            if not file.is_file() or file.stat().st_size <= 0:
                raise ValueError(f"empty: {file}")
            items[file.relative_to(attempt).as_posix()] = sha(file)
        if not items:
            raise ValueError("empty stage")
        m = attempt / "verified.json"
        atomic(m, dict(id=key, parent=parent, files=items))
        self.update(key, "done", str(attempt.relative_to(self.root)), m)
        return attempt

    def resume(self, key, parent):
        row = self.get(key)
        if not row or row["state"] != "done":
            return None
        try:
            m = self.root / row["manifest"]
            if sha(m) != row["digest"]:
                return None
            data = json.loads(m.read_text(encoding="utf8"))
            if data["id"] != key or data["parent"] != parent or not data["files"]:
                return None
            if all(sha(m.parent / f) == h for f, h in data["files"].items()):
                return m.parent
        except (OSError, KeyError, ValueError, TypeError):
            pass
        return None
