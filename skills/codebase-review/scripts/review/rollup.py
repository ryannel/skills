"""Combine review evidence across batches and runs without overwriting raw verdicts."""

import re
from collections import Counter, defaultdict

from .repo import Fail

IMPACT = ("high", "medium", "low")
METHODS = {"trace": "Source trace", "probe": "Isolated probe", "end-to-end": "End-to-end reproduction"}
STANDING = {"confirmed", "plausible"}


def method_label(finding):
    return METHODS.get((finding.get("verdict") or {}).get("method"), "Method unreported")


def normalize(text):
    return " ".join(re.findall(r"\w+", str(text or "").casefold()))


def suggestions(items):
    """Match primary and supporting locations as well as wording. A match always needs judgment."""
    by_key = defaultdict(set)
    locations = defaultdict(list)
    for identity, f in items.items():
        for field in ("cause", "title"):
            value = normalize(f["verdict"].get(field) or f.get(field))
            if value:
                by_key[field, value].add(identity)
        # Different callers often cite the same implementation in their trace.
        text = " ".join(str(part or "") for part in
                        (f.get("evidence"), f["verdict"].get("reason"), f.get("scenario"), f.get("fix")))
        for symbol in re.findall(r"\b[A-Z]\w*(?:::|\.)[a-z_]\w*\b", text):
            by_key["symbol", symbol].add(identity)
        for loc in [f, *(f.get("related") or [])]:
            if isinstance(loc, dict) and loc.get("file") and isinstance(loc.get("line"), int):
                locations[loc["file"]].append((loc["line"], identity))
    for path, hits in locations.items():
        start = previous = None
        for line, identity in sorted(hits):
            if start is None or line - previous > 3:
                start = line
            by_key["location", f"{path}:{start}"].add(identity)
            previous = line
    result = []
    shown = set()
    for (kind, key), ids in sorted(by_key.items()):
        if len(ids) < 2 or (kind == "symbol" and len(ids) > 10):
            continue
        members = tuple(sorted(ids))
        if members not in shown:
            result.append({"match": kind, "value": key, "ids": list(members)})
            shown.add(members)
    return result


def reconcile(rows, merges):
    """Use run-qualified ids. Keep every supporting verdict and expose conflicting severity judgments."""
    if not isinstance(merges, dict):
        raise Fail("expected an object mapping duplicate ids to primary ids")
    aliases = {}
    standing = {}
    raw = Counter()
    for identity, f in rows.items():
        verdict = f.get("verdict") or {}
        outcome = verdict.get("verdict", "unverified")
        if f.get("quote_check") != "ok":
            outcome = "quote not found"
        raw[outcome] += 1
        if outcome == "duplicate":
            aliases[identity] = identity.split("/", 1)[0] + "/" + str(verdict.get("duplicate_of"))
        elif outcome in STANDING:
            standing[identity] = f

    for source, target in merges.items():
        if source not in standing or not isinstance(target, str) or target not in standing:
            raise Fail(f"merge needs two standing run/finding ids, got {source!r} and {target!r}")
        aliases[source] = target

    groups = {key: [key] for key in standing if key not in aliases}
    for source in aliases:
        key, seen = source, set()
        while key in aliases:
            if key in seen:
                raise Fail(f"cyclic duplicate link at {key}")
            seen.add(key)
            key = aliases[key]
        if key not in groups:
            raise Fail(f"{source} has no standing primary finding at {key}")
        if source in standing and standing[source]["verdict"]["verdict"] != standing[key]["verdict"]["verdict"]:
            raise Fail(f"resolve conflicting verdicts before combining {source} and {key}")
        groups[key].append(source)

    issues = []
    for key, sources in groups.items():
        main = standing[key]
        evidence = [{"id": name, "file": rows[name].get("file"), "line": rows[name].get("line"),
                     "title": rows[name].get("title"), **rows[name]["verdict"]} for name in sources]
        levels = {v["severity"] for v in evidence if v.get("severity") in IMPACT}
        issues.append({"id": key, "title": main.get("title"), "fix": main.get("fix"), "scenario": main.get("scenario"),
                       "severity": main["verdict"]["severity"], "verdict": main["verdict"]["verdict"],
                       "method": method_label(main), "sources": evidence, "severity_conflict": len(levels) > 1})
    issues.sort(key=lambda i: (i["verdict"] != "confirmed", IMPACT.index(i["severity"]), i["id"]))
    confirmed = [i for i in issues if i["verdict"] == "confirmed"]
    return {"candidates": len(rows), "raw": dict(raw), "confirmed": len(confirmed),
            "plausible": len(issues) - len(confirmed), "merged": len(aliases),
            "severity": dict(Counter(i["severity"] for i in confirmed)),
            "evidence": dict(Counter(i["method"] for i in confirmed)),
            "possible_duplicates": suggestions({k: standing[k] for k in groups}),
            "merges": merges, "verifier_duplicates": {k: v for k, v in aliases.items() if k not in merges},
            "issues": issues}


def markdown(data):
    """A short draft. The lead supplies judgment about priority and runtime limits."""
    levels = ", ".join(f"{data['severity'].get(k, 0)} {k}" for k in IMPACT)
    raw = data["raw"]
    lines = [f"## Review · `{data['commit'][:12]}`", "",
             (f"**{data['confirmed']} confirmed** ({levels}) · {data['plausible']} plausible · "
             f"{raw.get('refuted', 0)} refuted · {data['merged']} merged"), ""]
    if data["issues"]:
        lines += ["### What to address first" if data["confirmed"] else "### What to verify next", ""]
        for issue in data["issues"][:3]:
            title = issue["title"] or issue["id"]
            lines += [f"- **{title}** · {issue['severity']} · {issue['verdict']} · {issue['method']}",
                      f"  {issue['fix'] or 'No fix recorded.'}"]
        lines.append("")
    lines += ["### What ran", "", "| Scope | Depth | Reviews done | Verification batches | Candidates |",
              "|---|---|---:|---:|---:|"]
    for row in data["runs"]:
        lines.append(f"| {row['target']} | {row['depth']} | {row['done']}/{row['planned']} | "
                     f"{row['batches']} | {row['candidates']} |")
    done = sum(row["done"] for row in data["runs"])
    batches = sum(row["batches"] for row in data["runs"])
    lines += ["", f"{done} completed reviews · {batches} verification batches · {data['candidates']} candidates",
              "", (f"{data['recorded_files']} distinct files with recorded section coverage. "
              "Overview assignments sample their areas."), ""]
    if data["evidence"]:
        lines += [" · ".join(f"{k} {v}" for k, v in data["evidence"].items()), ""]
    if data["possible_duplicates"]:
        lines.append("**Provisional totals.** Check the suggested overlaps before publishing.")
    lines.extend(f"- {warning}" for warning in data["warnings"])
    lines += ["", " · ".join(f"[{r['id']}]({r['report']})" for r in data["runs"])]
    return "\n".join(lines)
