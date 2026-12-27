"""A local work queue for follow-up. Review evidence and resolution decisions have separate lifetimes."""

import hashlib
import json
import secrets
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from .repo import Fail


SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS issues(
    id TEXT PRIMARY KEY, revision TEXT NOT NULL, present INTEGER NOT NULL DEFAULT 1,
    title TEXT, file TEXT, line INTEGER, section TEXT, focus TEXT,
    verdict TEXT NOT NULL, severity TEXT, method TEXT, evidence TEXT NOT NULL,
    owner TEXT, token TEXT, expires INTEGER, decision TEXT, note TEXT,
    primary_id TEXT, primary_revision TEXT
);
CREATE INDEX IF NOT EXISTS pending ON issues(present, verdict, severity, id);
CREATE TABLE IF NOT EXISTS history(
    seq INTEGER PRIMARY KEY, id TEXT NOT NULL, revision TEXT NOT NULL,
    at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, actor TEXT NOT NULL, event TEXT NOT NULL, note TEXT
);
CREATE INDEX IF NOT EXISTS by_issue ON history(id, seq);
CREATE VIEW IF NOT EXISTS queue AS
SELECT i.*, CASE
    WHEN verdict IN ('duplicate','refuted') THEN verdict
    WHEN verdict NOT IN ('confirmed','plausible') THEN 'pending'
    WHEN EXISTS (SELECT 1 FROM issues p WHERE p.id=i.primary_id AND p.present=1
                 AND p.revision=i.primary_revision AND p.verdict=i.verdict) THEN 'merged'
    WHEN decision IS NOT NULL THEN decision
    WHEN expires > unixepoch() THEN 'claimed'
    ELSE 'open' END AS state
FROM issues i WHERE present=1;
"""


@contextmanager
def database(work, *, initialize=False, write=False):
    path = Path(work) / "issues.sqlite"
    if not initialize and not path.exists():
        raise Fail("run progress for this ID to index responses first")
    try:
        with closing(sqlite3.connect(path, timeout=30)) as db, db:
            db.row_factory = sqlite3.Row
            if initialize:
                db.executescript(SCHEMA)
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
    except sqlite3.Error as exc:
        raise Fail(f"issue queue at {path}: {exc}") from exc


def counts(db):
    return {r[0]: r[1] for r in db.execute("SELECT state, count(*) FROM queue GROUP BY state")}


def sync(work, findings, stamp, state_of, plan):
    """Update changed evidence only. A changed claim cannot inherit a prior agent's decision."""
    with database(work, initialize=True, write=True) as db:
        last = db.execute("SELECT value FROM meta WHERE key='snapshot'").fetchone()
        if last and int(last[0]) >= stamp:
            return counts(db)
        for key in ("id", "commit"):
            current = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            if current and current[0] != plan[key]:
                raise Fail(f"issue queue has a different {key}")
            db.execute("INSERT OR IGNORE INTO meta VALUES (?,?)", (key, plan[key]))
        previous = {r[0]: (r[1], r[2]) for r in db.execute("SELECT id, revision, present FROM issues")}
        for f in findings:
            key = f["id"]
            # Proximity group numbers shift as unrelated responses arrive.
            raw = json.dumps({k: v for k, v in f.items() if k != "group"}, sort_keys=True, ensure_ascii=False)
            revision = hashlib.sha256(raw.encode()).hexdigest()
            old = previous.pop(key, None)
            if old and old[0] == revision:
                if not old[1]:
                    db.execute("UPDATE issues SET present=1 WHERE id=?", (key,))
                continue
            if old:
                event(db, key, old[0], "watcher", "superseded", "Evidence changed. Check the new version.")
            verdict = f.get("verdict") or {}
            db.execute("""INSERT OR REPLACE INTO issues
                       (id, revision, title, file, line, section, focus, verdict, severity, method, evidence)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                       (key, revision, str(f.get("title") or "Untitled"), str(f.get("file") or ""),
                        f.get("line") if isinstance(f.get("line"), int) else None, f["section"], f["focus_area"],
                        state_of(f), str(verdict.get("severity") or ""), verdict.get("method"), raw))
        db.executemany("UPDATE issues SET present=0, owner=NULL, token=NULL, expires=NULL WHERE id=?",
                       ((key,) for key, (_, present) in previous.items() if present))
        db.execute("INSERT OR REPLACE INTO meta VALUES('snapshot',?)", (str(stamp),))
        return counts(db)


def event(db, key, revision, actor, action, note=None):
    db.execute("INSERT INTO history(id, revision, actor, event, note) VALUES (?,?,?,?,?)",
               (key, revision, actor, action, note))


def arguments(parser):
    parser.add_argument("--id", required=True, help="run ID")
    parser.add_argument("action", choices=("stats", "list", "show", "claim", "renew", "release",
                                           "resolve", "reopen", "check", "merge", "export", "import"))
    parser.add_argument("--catalog", type=Path, help="directory of portable findings for export or import")
    parser.add_argument("--local", type=Path, help="directory holding a separate imported issue queue")
    parser.add_argument("--issue", help="candidate ID inside this run")
    parser.add_argument("--owner", help="unique agent or operator name")
    parser.add_argument("--token", help="token returned by claim")
    parser.add_argument("--minutes", type=int, default=30, help="lease duration")
    parser.add_argument("--limit", type=int, help="list size (default 10) or claim batch size (default 1)")
    parser.add_argument("--state", default="open", help="follow-up state or all")
    parser.add_argument("--severity", choices=("high", "medium", "low"))
    parser.add_argument("--verdict", choices=("confirmed", "plausible", "duplicate", "refuted"))
    parser.add_argument("--path", help="repository-relative path prefix")
    parser.add_argument("--search", help="literal text in the title or file")
    parser.add_argument("--decision", choices=("fixed", "dismissed", "deferred"))
    parser.add_argument("--note", help="evidence for the decision, or reason for reopening")
    parser.add_argument("--merges", type=Path, help="validated summary merge map from this run")


def select(db, a):
    where, params = [], []
    if a.action == "claim" and a.state != "open":
        raise Fail("only open issues can be claimed")
    if a.state not in ("open", "claimed", "fixed", "dismissed", "deferred", "merged", "duplicate",
                       "refuted", "pending", "all"):
        raise Fail("unknown queue state")
    for field, value in (("id", a.issue), ("severity", a.severity), ("verdict", a.verdict),
                         ("state", None if a.state == "all" else a.state)):
        if value:
            where.append(field + "=?")
            params.append(value)
    if a.path:
        where.append("instr(file,?)=1")
        params.append(a.path)
    if a.search:
        where.append("instr(lower(title || ' ' || file), lower(?))>0")
        params.append(a.search)
    if a.owner and a.action == "list":
        where.append("owner=? AND state='claimed'")
        params.append(a.owner)
    limit = a.limit if a.limit is not None else (1 if a.action == "claim" else 10)
    if not 1 <= limit <= 50:
        raise Fail("choose a limit from 1 to 50")
    query = """SELECT id, title, file, line, verdict, severity, method, state, revision,
                      CASE WHEN state='claimed' THEN owner END AS claimed_by
               FROM queue WHERE """ + (" AND ".join(where) or "1") + """
               ORDER BY CASE severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END,
                        verdict, id LIMIT ?"""
    return [dict(row) for row in db.execute(query, (*params, limit))]


def merge(db, run, pairs, actor):
    """Use the same run-qualified map as summary. Refuse ambiguous or already claimed rows."""
    if not isinstance(pairs, dict):
        raise Fail("expected a merge map")
    for source, target in pairs.items():
        seen = {source}
        while isinstance(target, str) and target in pairs:
            if target in seen:
                raise Fail("cyclic merge")
            seen.add(target)
            target = pairs[target]
        if not all(isinstance(k, str) and k.startswith(run + "/") for k in (source, target)):
            raise Fail("only same-run merges are supported by this queue")
        sid, tid = (k.split("/", 1)[1] for k in (source, target))
        s, t = (db.execute("SELECT * FROM queue WHERE id=?", (k,)).fetchone() for k in (sid, tid))
        if not s or not t or s["verdict"] != t["verdict"] or t["verdict"] not in ("confirmed", "plausible"):
            raise Fail(f"check the verdicts for {sid} and {tid}")
        if s["state"] == "merged" and s["primary_id"] == tid:
            continue
        if s["state"] != "open" or t["state"] == "merged":
            raise Fail(f"check existing follow-up for {sid} and {tid}")
        db.execute("UPDATE issues SET primary_id=?, primary_revision=? WHERE id=?", (tid, t["revision"], sid))
        event(db, sid, s["revision"], actor, "merged", tid)
    return counts(db)


def run(work, a):
    action = a.action
    owner = (a.owner or "").strip()
    writing = action not in ("stats", "check", "list", "show")
    if writing and not owner:
        raise Fail("identify the agent with --owner")
    if not 1 <= a.minutes <= 1440:
        raise Fail("choose a lease from 1 to 1440 minutes")
    with database(work, write=writing) as db:
        if action in ("stats", "check"):
            states = counts(db)
            remaining = sum(states.get(k, 0) for k in ("open", "claimed", "pending", "deferred"))
            return {"states": states, "total": sum(states.values()), "remaining": remaining}
        if action == "merge":
            if not a.merges:
                raise Fail("provide --merges from summary")
            try:
                pairs = json.loads(a.merges.read_text())
            except (OSError, ValueError) as exc:
                raise Fail(str(exc)) from exc
            return merge(db, a.id, pairs, owner)
        if action in ("claim", "list"):
            rows = select(db, a)
            if action == "claim":
                for row in rows:
                    token = secrets.token_hex(16)
                    row["expires"] = db.execute("""UPDATE issues SET owner=?, token=?, expires=unixepoch()+?
                                                WHERE id=? RETURNING expires""",
                                                (owner, token, a.minutes * 60, row["id"])).fetchone()[0]
                    row.update(state="claimed", claimed_by=owner, token=token)
                    event(db, row["id"], row["revision"], owner, "claim")
            return {"items": rows, "states": counts(db)}
        row = db.execute("SELECT * FROM queue WHERE id=?", (a.issue,)).fetchone()
        if not row:
            raise Fail("specify an existing --issue")
        if action == "show":
            history = db.execute("SELECT at, actor, event, note FROM history WHERE id=? ORDER BY seq DESC LIMIT 10",
                                 (a.issue,))
            return {"state": row["state"], "evidence": json.loads(row["evidence"]), "note": row["note"],
                    "primary": row["primary_id"] if row["state"] == "merged" else None,
                    "owner": row["owner"] if row["state"] == "claimed" else None,
                    "history": [dict(item) for item in history]}
        note = (a.note or "").strip()
        decision = None
        if action == "reopen":
            if row["state"] not in ("fixed", "deferred", "dismissed", "merged") or not note:
                raise Fail("reopening a decision requires --note")
        else:
            if row["state"] != "claimed" or row["owner"] != owner or row["token"] != a.token:
                raise Fail("a current claim with matching --owner and --token is required")
            if action == "resolve":
                if not a.decision or not note:
                    raise Fail("provide --decision and --note with evidence")
                decision = a.decision
        if action == "renew":
            db.execute("UPDATE issues SET expires=unixepoch()+? WHERE id=?", (a.minutes * 60, a.issue))
        else:
            db.execute("""UPDATE issues SET decision=?, note=?, token=NULL, owner=NULL, expires=NULL,
                          primary_id=NULL, primary_revision=NULL WHERE id=?""", (decision, note, a.issue))
        event(db, a.issue, row["revision"], owner, decision or action, note)
        return dict(db.execute("SELECT id, state, expires FROM queue WHERE id=?", (a.issue,)).fetchone())


def export_catalog(work, target, plan):
    """Ship findings as stable text, excluding session logs, worker identities, decisions and leases."""
    if target.exists() and any(target.iterdir()):
        raise Fail("export to an empty directory")
    groups = {}
    with database(work) as db:
        for row in db.execute("""SELECT evidence FROM queue
                               WHERE verdict='confirmed' AND state='open' ORDER BY id"""):
            source = json.loads(row[0])
            item = {k: source.get(k) for k in ("id", "section", "review", "title", "file", "line",
                                              "focus_area", "scenario", "fix")}
            item["verdict"] = {k: source["verdict"].get(k) for k in ("verdict", "severity", "method", "reason")}
            section = item["section"]
            group = "across"
            if section.startswith("s") and section[1:].isdigit():
                start = (int(section[1:]) - 1) // 10 * 10 + 1
                group = f"s{start:04d}-{start+9:04d}"
            groups.setdefault(group, []).append(json.dumps(item, ensure_ascii=False))
    target.mkdir(parents=True, exist_ok=True)
    manifest = {"id": plan["id"], "commit": plan["commit"], "files": {}}
    for group, rows in sorted(groups.items()):
        name = group + ".jsonl"
        data = ("\n".join(rows) + "\n").encode()
        (target / name).write_bytes(data)
        manifest["files"][name] = hashlib.sha256(data).hexdigest()
    manifest["count"] = sum(len(rows) for rows in groups.values())
    (target / "catalog.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return {"directory": str(target), "findings": manifest["count"], "files": len(groups)}


def import_catalog(work, source, run_id):
    """Verify all partitions before touching a local follow-up queue."""
    import time
    stamp = time.time_ns()
    rows = {}
    try:
        manifest = json.loads((source / "catalog.json").read_text())
        if manifest["id"] != run_id or not isinstance(manifest["commit"], str):
            raise Fail("catalog ID or commit does not match")
        for name, digest in manifest["files"].items():
            if Path(name).name != name or not name.endswith(".jsonl"):
                raise Fail("invalid catalog filename")
            data = (source / name).read_bytes()
            if hashlib.sha256(data).hexdigest() != digest:
                raise Fail(f"changed catalog partition {name}")
            for line in data.splitlines():
                f = json.loads(line)
                if (f["id"] in rows or f["verdict"]["verdict"] != "confirmed"
                        or not all(isinstance(f[k], str) for k in ("id", "section", "focus_area"))
                        or f["verdict"]["method"] not in ("trace", "probe", "end-to-end")):
                    raise Fail(f"duplicate or invalid catalog issue in {name}")
                rows[f["id"]] = f
        if len(rows) != manifest["count"]:
            raise Fail("incomplete catalog")
    except (OSError, KeyError, ValueError, TypeError, AttributeError) as exc:
        raise Fail(f"cannot import catalog: {exc}") from exc
    if (work / "plan.json").exists():
        raise Fail("keep the imported catalog separate from the live review")
    work.mkdir(parents=True, exist_ok=True)
    return sync(work, list(rows.values()), stamp, lambda f: "confirmed", manifest)
