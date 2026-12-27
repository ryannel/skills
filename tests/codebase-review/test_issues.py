"""Follow-up decisions must survive a restart and cannot hide unhandled work."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from test_review_state import Repo, lines


class Issues(Repo):
    def setUp(self):
        super().setUp()
        self.write("src/save.py", lines(10))
        self.commit()
        self.plan = self.load_plan(self.run_script("plan", "--scope", "all", "--depth", "quick", "--focus", "correctness"))
        self.work = Path(self.plan["work_dir"])
        self.args = ("issues", "--id", self.plan["id"])
        self.progress = ("progress", "--id", self.plan["id"])
        self.reader = next(r["id"] for r in self.plan["reviews"] if r["section"] != "across")
        self.ids = [f"{self.reader}#{i}" for i in range(1, 4)]
        self.items = [dict(file="src/save.py", line=1, quote="x = 0", title=f"Candidate {i}") for i in range(3)]
        self.findings(self.plan, self.reader, self.items, files={"src/save.py": "read"})
        for r in self.plan["reviews"]:
            if r["section"] == "across":
                self.findings(self.plan, r["id"], [], sampled=["src/save.py"], limits="No network")
        batch, = self.run_script("collect")["verify_batches"]
        self.assertEqual(self.issue("claim", "--owner", "first")["items"], [])
        verdicts = [dict(finding=key, verdict="confirmed", severity=severity, method="trace", reason="Traced")
                    for key, severity in zip(self.ids, ("low", "high", "medium"))]
        Path(batch["verdicts_file"]).write_text(json.dumps({"verdicts": verdicts}))
        self.run_script(*self.progress)

    def issue(self, *args, **kw):
        return self.run_script(*self.args, *args, **kw)

    def test_two_agents_can_drain_without_skips(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            batches = list(pool.map(lambda name: self.issue("claim", "--owner", name, "--limit", "2")["items"],
                                    ["alice", "bob"]))
        rows = batches[0] + batches[1]
        self.assertCountEqual([row["id"] for row in rows], self.ids)
        self.assertEqual(self.issue("stats")["states"], {"claimed": 3})
        self.assertNotEqual(self.issue("check", ok=False).returncode, 0)
        for row in rows:
            args = ("--owner", row["claimed_by"], "--token", row["token"], "--issue", row["id"])
            self.issue("renew", *args)
            self.assertNotEqual(self.issue("resolve", *args, "--decision", "fixed", ok=False).returncode, 0)
            self.issue("resolve", *args, "--decision", "fixed", "--note", "See regression test")
        self.run_script(*self.progress)
        self.assertTrue(self.issue("check")["complete"])
        self.issue("reopen", "--issue", self.ids[0], "--owner", "lead", "--note", "Regression")
        self.assertEqual(self.issue("stats")["remaining"], 1)

    def test_expired_claim_cannot_be_completed_by_previous_worker(self):
        first, = self.issue("claim", "--owner", "a")["items"]
        self.assertEqual(first["severity"], "high")
        with closing(sqlite3.connect(self.work / "issues.sqlite")) as db, db:
            db.execute("UPDATE issues SET expires=0")
        second, = self.issue("claim", "--owner", "a")["items"]
        self.assertEqual(first["id"], second["id"])
        args = ("--owner", "a", "--issue", first["id"], "--token")
        self.assertNotEqual(self.issue("release", *args, first["token"], ok=False).returncode, 0)
        self.issue("release", *args, second["token"])
        self.assertEqual(self.issue("stats")["states"], {"open": 3})

    def test_deferred_and_changed_evidence(self):
        row, = self.issue("claim", "--owner", "a", "--severity", "low", "--path", "src/")["items"]
        self.issue("resolve", "--owner", "a", "--token", row["token"], "--issue", row["id"],
                   "--decision", "deferred", "--note", "Missing device")
        self.assertEqual(self.issue("stats")["remaining"], 3)
        self.items[0]["title"] = "Different issue"
        self.findings(self.plan, self.reader, self.items, files={"src/save.py": "read"})
        self.run_script(*self.progress)
        item = self.issue("show", "--issue", row["id"])
        self.assertEqual(item["state"], "pending")
        self.assertIsNone(item["note"])
        self.assertEqual(item["history"][0]["event"], "superseded")

    def test_merge_and_query(self):
        path = self.work / "merges.json"
        keys = [self.plan["id"] + "/" + key for key in self.ids]
        path.write_text(json.dumps({keys[0]: keys[1]}))
        for _ in range(2):
            self.issue("merge", "--owner", "lead", "--merges", str(path))
        self.assertEqual(self.issue("stats")["states"], {"open": 2, "merged": 1})
        rows = self.issue("list", "--search", "Candidate", "--limit", "1")["items"]
        self.assertEqual(rows[0]["id"], self.ids[1])
        self.assertEqual(self.issue("show", "--issue", self.ids[0])["primary"], self.ids[1])
        path.write_text(json.dumps({keys[0]: keys[1], keys[1]: keys[0]}))
        self.assertNotEqual(self.issue("merge", "--owner", "lead", "--merges", str(path), ok=False).returncode, 0)

    def test_large_run_has_compact_report_and_queue_guide(self):
        items = [dict(self.items[0], title=f"Large example {i}", evidence="Z" * 1000) for i in range(120)]
        self.findings(self.plan, self.reader, items, files={"src/save.py": "read"})
        collected = self.run_script("collect")
        self.assertIsNone(collected["findings_file"])
        self.assertEqual(self.issue("stats")["total"], 120)
        self.assertEqual(len(self.issue("list", "--state", "all")["items"]), 10)
        self.run_script("report")
        for path in (self.work / "progress.md", self.work / "findings.md", self.root / self.plan["report"]):
            self.assertLess(path.stat().st_size, 5000)
            self.assertNotIn("Z" * 100, path.read_text())
        exported = self.run_script("collect", "--export-json")
        self.assertEqual(len(json.loads(Path(exported["findings_file"]).read_text())["findings"]), 120)

    def test_portable_catalog_round_trip(self):
        target, local = self.root / "catalog", self.root / "follow-up"
        exported = self.issue("export", "--catalog", str(target))
        self.assertEqual(exported["findings"], 3)
        args = ("import", "--catalog", str(target), "--local", str(local))
        self.assertEqual(self.issue(*args), {"open": 3})
        row, = self.issue("claim", "--owner", "worker", "--local", str(local))["items"]
        self.assertEqual(self.issue(*args), {"claimed": 1, "open": 2})
        self.assertEqual(self.issue("stats")["states"], {"open": 3})
        item = self.issue("show", "--issue", row["id"], "--local", str(local))
        self.assertEqual(item["evidence"]["verdict"]["reason"], "Traced")
        next(target.glob("*.jsonl")).write_text("")
        self.assertNotEqual(self.issue(*args, ok=False).returncode, 0)
        self.assertEqual(self.issue("stats", "--local", str(local))["total"], 3)
