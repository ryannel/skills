"""One pool of active assignments per run. The host starts agents after reserving slots."""

from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3

from .repo import Fail


def slots(work, *, limit=None, start=None, finish=None):
    """Serialize claims, even when two launchers try for the last slot at the same time."""
    db = Path(work) / "workers.sqlite"
    if not db.exists() and limit is None and not start and not finish:
        return {"limit": None, "active": {}, "available": None}
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("CREATE TABLE IF NOT EXISTS capacity (id INTEGER PRIMARY KEY, n INTEGER NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS active (job TEXT PRIMARY KEY, started TEXT NOT NULL)")
        if limit is not None:
            if limit < 0:
                raise Fail("a parallel limit cannot be negative")
            conn.execute("INSERT OR REPLACE INTO capacity VALUES (1, ?)", (limit,))
        row = conn.execute("SELECT n FROM capacity WHERE id=1").fetchone()
        if not row:
            raise Fail("set --limit before reserving slots")
        cap = row[0]
        if finish:
            conn.execute("DELETE FROM active WHERE job=?", (finish,))
        active = dict(conn.execute("SELECT job, started FROM active ORDER BY started, job"))
        if start:
            if start in active:
                raise Fail(f"{start} already has a slot")
            if len(active) >= cap:
                raise Fail("no free slots in this run")
            active[start] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            conn.execute("INSERT INTO active VALUES (?, ?)", (start, active[start]))
        return {"limit": cap, "active": active, "available": max(0, cap - len(active))}
