"""The scan's findings on a page or two, for the person and for the agents who read next."""

from __future__ import annotations

import collections

from .repo import HISTORY_DAYS, Repo

SHOWN = 10


def _n(value) -> str:
    return f"{value:,}" if isinstance(value, int) else str(value)


def _size(count: float) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if count < 1000 or unit == "GB":
            return f"{count:.0f} {unit}"
        count /= 1000
    return ""


def _table(head: list[str], rows: list[list]) -> list[str]:
    cells = [[str(c).replace("|", "\\|") for c in map(_n, row)] for row in rows]
    return ["| " + " | ".join(head) + " |", "|" + "---|" * len(head), *("| " + " | ".join(r) + " |" for r in cells), ""]


def write(repo: Repo, m: dict, leads: list[dict], broken: list[dict]) -> str:
    text = [f"# Scan of {repo.root.name}", "",
            f"Commit `{repo.commit[:12]}`, {m['scanned'][:10]}. History covers the last {HISTORY_DAYS} days. "
            "`measurements.json` holds every number, `leads.json` what tools suspect, and `broken-rules.json` what the "
            "project's own checks report.", ""]
    selection = m["selection"]
    text += [(f"Review inventory · {selection['eligible_files']:,} eligible files across the commit. "
             f"Skipped {selection['data_files']:,} data files. Lockfiles inform dependency checks only."),
             "Excluded · " + ", ".join(f"{n:,} {k}" for k, n in selection["left_out"].items())]
    for key, label in [("exclude", "Run exclusions"), ("include_patch", "Selected patches")]:
        if selection[key]:
            text.append(label + " · " + ", ".join(f"`{p}`" for p in selection[key]))
    text.append("")
    for section, name in ((_health, "health"), (_code, "code"), (_structure, "structure"), (_shape, "shape"),
                          (_names, "names"), (_tests, "tests"), (_checks, "checks"), (_check_runs, "check_runs"), (_docs, "docs"),
                          (_agents, "agent_setup"), (_sessions, "sessions"), (_files, "working_files"),
                          (_libraries, "libraries"), (_navigation, "navigation")):
        if m.get(name):
            text += section(m[name], m)
    text += _leads(leads, broken)
    if m["not_measured"]:
        text += ["## What wasn't measured", ""]
        text += [f"- **{step.replace('_', ' ')}**: {reason}" for step, reasons in m["not_measured"].items()
                 for reason in reasons]
        text.append("")
    return "\n".join(text)


def _health(h: dict, m: dict) -> list[str]:
    whole, *parts = h["parts"]
    text = ["## Health", "", "`picture.html` draws this. Ranks use the limits of the SIG maintainability "
            "model (Heitlager, Kuipers and Visser, 2007): ++ very good, + good, o fair, - poor, -- very poor.", ""]
    if "complexity_rank" in whole:
        text.append(f"- **Complexity: {whole['complexity_rank']}**. {whole['moderate_percent']}% of the lines are in functions "
                    f"of moderate risk (cyclomatic complexity over 10), {whole['high_percent']}% of high risk (over 20) and "
                    f"{whole['very_high_percent']}% of very high risk (over 50).")
    if "copy_rank" in whole:
        text.append(f"- **Copies: {whole['copy_rank']}**. {whole['copied_percent']}% of the lines are copied.")
    if structure := m.get("structure"):
        text.append(f"- **Spread of a change**: a part depends on {structure['propagation_cost_percent']}% of the parts on "
                    f"average, directly or not (propagation cost). {_n(structure['files_in_cycles'])} files are in import "
                    "circles.")
    half = h["half_the_heat_is_in"]
    if half["files"]:
        text.append(f"- **Hotspots**: half of the heat, which is recent change times complexity, is in {_n(half['files'])} of {_n(half['of'])} "
                    f"files, which hold {half['lines_percent']}% of the lines.")
    if grown := [p for p in h["trend"] if p["lines"] >= h["trend"][-1]["lines"] / 20]:      # not the first few files
        first, last = grown[0], grown[-1]
        days = round((last["time"] - first["time"]) / 86400)
        text.append(f"- **Trend over {days} days**: from {_n(first['lines'])} to {_n(last['lines'])} lines. Lines nested five "
                    f"levels or more went from {first['deep_percent']}% to {last['deep_percent']}%, and lines in files over "
                    f"1,000 lines from {first['in_long_files_percent']}% to {last['in_long_files_percent']}%.")
    rows = [[p["part"], p["lines"], _growth(p), p["heat_percent"], p.get("complexity_rank", ""), p.get("copy_rank", ""),
             _or_blank(p["depended_on_by_percent"]), ", ".join(p["stands_out"])] for p in parts[:SHOWN]]
    text += ["", "The parts where the hotspots are:", "",
             *_table(["Part", "Lines", "In a month", "% of heat", "Complexity", "Copies", "% of code that depends on it",
                      "Stands out for"], rows)]
    if odd := [p for p in parts[SHOWN:] if p["stands_out"]]:
        reasons = "; ".join(f"`{p['part']}` for {', '.join(p['stands_out'])}" for p in odd[:SHOWN])
        text += [f"Also standing out: {reasons}.", ""]
    rows = [[f["file"], f["lines"], f["complexity"], f["commits"], f["fixes"],
             ", ".join(f"`{x['name']}` ({x['commits']})" for x in f["functions"])] for f in h["hotspots"]]
    return [*text, "The hottest files, where complex code changed most and most recently:", "",
            *_table(["File", "Lines", "Complexity", "Commits in 90 days", "Of them fixes", "Functions changed most"], rows)]


def _growth(part: dict) -> str:
    before = part["lines_a_month_ago"]
    if before is None:
        return ""
    return f"{100 * (part['lines'] - before) / before:+.0f}%" if before else "new"


def _or_blank(value) -> str:
    return "" if value is None else str(value)


def _shape(s: dict, m: dict) -> list[str]:
    text = ["## Simplification", "", f"- {_n(s['types_nearly_the_same'])} pairs of types have nearly the same fields, of "
            f"{_n(s['types_with_fields'])} types with five fields or more."]
    if s.get("traits"):
        text.append(f"- {_n(s['traits_with_one_implementation'])} of {_n(s['traits'])} traits have one implementation.")
    if s.get("public_items"):
        most = ", ".join(f"`{p['part']}` {_n(p['named_only_inside'])} of {_n(p['public'])}" for p in s["public_by_part"][:5])
        text.append(f"- {_n(s['public_but_named_only_inside'])} of {_n(s['public_items'])} public items are named in no other "
                    f"part{': ' + most if most else ''}.")
    return [*text, ""]


def _code(c: dict, m: dict) -> list[str]:
    sizes = ", ".join(f"{_n(v['lines'])} lines of {kind} in {_n(v['files'])} files" for kind, v in c["files"].items())
    text = ["## Code", "", f"- {sizes}.",
            f"- {_n(c['source_files_over_1000_lines'])} source files are over 1,000 lines."]
    if c["functions"]:
        text.append(f"- {_n(c['functions'])} functions, {_n(c['functions_over_100_lines'])} of them over 100 lines.")
    if copied := m.get("copies"):
        text.append(f"- {_n(copied['pairs'])} pairs of copied blocks.")
    return [*text, ""]


def _cuts(circle: dict) -> str:
    (a, b), *more = circle["cut"]
    return f"`{a}` to `{b}`" + (f" and {len(more)} other link{'s' if len(more) > 1 else ''}" if more else "")


def _structure(s: dict, m: dict) -> list[str]:
    share = round(100 * s["commits_touching_several_parts"] / s["code_commits"]) if s["code_commits"] else 0
    text = ["## Structure", "", f"- {_n(len(s['parts']))} parts, going by {s['divided_by']}.",
            f"- {_n(s['commits_touching_several_parts'])} of {_n(s['code_commits'])} code commits ({share}%) touched more "
            "than one part."]
    for circle in s["part_cycles"][:5]:
        members = circle["members"]
        text.append(f"- These parts use each other in a circle: {', '.join(f'`{p}`' for p in members[:8])}"
                    f"{f' and {len(members) - 8} more' if len(members) > 8 else ''}. Cutting {_cuts(circle)} would break it.")
    if circles := s["file_cycles"]:
        text += ["", "Files that use each other in a circle, and a small set of imports whose removal would break each one:", "",
                 *_table(["Files", "Imports among them", "To cut", "For example"],
                         [[len(c["members"]), c["links"], len(c["cut"]), " to ".join(f"`{p}`" for p in c["cut"][0])]
                          for c in circles[:5]])]
    rows = [[p["part"], p["lines"], len(p["uses"]), len(p["used_by"]), p["instability"]] for p in s["parts"][:SHOWN]]
    text += [*([] if text[-1] == "" else [""]), *_table(["Largest parts", "Lines", "Uses", "Used by", "Instability"], rows)]
    if tied := s["files_in_different_parts_that_change_together"][:SHOWN]:
        text += ["Files in different parts that keep changing together:", "",
                 *_table(["Files", "Commits", "Share"],
                         [[" and ".join(t["files"]), t["commits"], f"{t['share']:.0%}"] for t in tied])]
    if choices := s["same_choice_in_many_files"][:SHOWN]:
        text += ["The same choice made in many files, which is where special cases gather:", "",
                 *_table(["Choice on", "Files"], [[c["on"], len(c["files"])] for c in choices])]
    return text


def _names(n: dict, m: dict) -> list[str]:
    text = ["## Names", "", f"- {_n(n['types'])} types. The commonest words in their names: "
            + ", ".join(list(n["words_in_type_names"])[:15]) + "."]
    if n["type_names_in_several_parts"]:
        names = list(n["type_names_in_several_parts"])
        text.append(f"- Names used for a type in more than one part: {', '.join(f'`{x}`' for x in names[:SHOWN])}.")
    if n["glossary"]:
        text.append(f"- The glossary has {_n(n['glossary_terms'])} terms. The code never uses "
                    f"{_n(len(n['terms_the_code_never_uses']))} of them.")
        if words := n["frequent_words_not_in_the_glossary"][:SHOWN]:
            text.append(f"- Common in type names and not in the glossary: {', '.join(words)}.")
    return [*text, ""]


def _tests(t: dict, m: dict) -> list[str]:
    text = ["## Tests", "", f"- {_n(t['tests'])} tests. Test files have {_n(t['lines_in_test_files'])} lines, beside "
            f"{_n(t['lines_of_source'])} of source.",
            f"- {_n(t['fixed_waits'])} fixed waits, {_n(t['skipped'])} skipped tests, and mocks in "
            f"{_n(len(t['files_with_mocks']))} files."]
    if slow := t.get("slowest"):
        text.append(f"- {_n(t['seconds_in_all'])} seconds of tests in `{t['timed_by']}`. The slowest: "
                    + ", ".join(f"`{s['test']}` ({s['seconds']:.0f} s)" for s in slow[:3]) + ".")
    return [*text, ""]


def _checks(c: dict, m: dict) -> list[str]:
    rules = ", ".join(f"`{rule}` {_n(count)}" for rule, count in list(c["exceptions_by_rule"].items())[:SHOWN])
    text = ["## Checks", "", f"- Configured in {', '.join(f'`{p}`' for p in c['configured'][:SHOWN]) or 'nothing found'}.",
            f"- {_n(c['exceptions'])} exceptions, {_n(c['exceptions_without_a_reason'])} without a reason."]
    if rules:
        text.append(f"- Most often excepted: {rules}.")
    text += [f"- `{r['command']}` ended with exit code {r['exit']} after {_n(r['seconds'])} seconds." for r in c.get("ran", [])]
    return [*text, ""]


def _check_runs(c: dict, m: dict) -> list[str]:
    text = [f"## How the checks have been going, over {c['days']} days", ""]
    for record in c["records"]:
        text += [f"From {record['source']}: {_n(record['runs'])} runs that took {_duration(record['hours'] * 3600)}, "
                 f"{_duration(record['hours_in_failed_runs'] * 3600)} of it in runs that failed or timed out"
                 + (f", and {_duration(record['hours_waiting'] * 3600)} more waiting for a turn" if record["hours_waiting"] else "")
                 + ". " + record["counted"], "",
                 *_table(["Check", "Runs", "In all", "Half take over", "One in ten over", "Failed", "In the last 7 days", "Latest"],
                         [[f"`{r['check']}`", r["runs"], _duration(r["hours"] * 3600), _duration(r["median_seconds"]),
                           _duration(r["one_in_ten_over_seconds"]), _percent(r["failed_percent"]),
                           _percent((r["last_7_days"] or {}).get("failed_percent")),
                           f"{r['latest']['ended']}, {_n(r['latest']['in_a_row'])} in a row" if r["latest"] else ""]
                          for r in record["checks"][:SHOWN]])]
        if again := record.get("passed_when_run_again_unchanged"):
            text += [f"{_n(again)} runs passed when they were started again on the same commit.", ""]
    return text


def _duration(seconds: float | None) -> str:
    if seconds is None:
        return ""
    return f"{seconds:.0f} s" if seconds < 120 else f"{seconds / 60:.0f} min" if seconds < 7200 else f"{_n(round(seconds / 3600))} h"


def _percent(value: int | None) -> str:
    return "" if value is None else f"{value}%"


def _docs(d: dict, m: dict) -> list[str]:
    readme = d["readme"]
    about = f"`{readme['file']}` has {_n(readme['lines'])} lines and {_n(len(readme['images']))} images" if readme \
        else "There is no README at the root"
    return ["## Documents", "", f"- {_n(d['documents'])} documents with {_n(d['lines'])} lines, most in "
            + ", ".join(f"`{folder}` ({_n(lines)})" for folder, lines in list(d["largest_folders"].items())[:4]) + ".",
            f"- {_n(d['dead_links'])} dead links, {_n(d['names_not_found'])} names of files that weren't found, and "
            f"{_n(d['nothing_points_to'])} documents nothing points to.", f"- {about}.", ""]


def _agents(a: dict, m: dict) -> list[str]:
    text = ["## Agent setup", ""]
    for agent, loaded in a["loaded_at_the_start"].items():
        text.append(f"- {agent.capitalize()} loads about {_n(loaded['instruction_tokens'])} tokens of instructions from "
                    + ", ".join(f"`{f}`" for f in loaded["files"]) + ".")
    skills = a["skills_agents_load_here"]
    text.append(f"- {_n(len(skills))} project skills add about {_n(sum(skills.values()))} tokens of descriptions.")
    if memory := a.get("memory"):
        text.append(f"- {_n(memory['files'])} memories, with an index of about {_n(memory['index_tokens'])} tokens.")
    return [*text, ""]


def _sessions(s: dict, m: dict) -> list[str]:
    docs, skills = s["documents"], s["skills"]
    text = ["## What recorded sessions show", "", f"{_n(s['sessions'])} sessions since {s['since']}. " + s["counted"], "",
            *_table(["Sessions", "How many", "Tokens in the first request", "One in ten over", "Mostly"],
                    [[f"{r['host']}, {r['started_from']}, {r['kind']}", r["sessions"], r["median_tokens"],
                      r["one_in_ten_over_tokens"], ", ".join(f"{part} {_n(size)}" for part, size in list(r["made_of"].items())[:3])]
                     for r in s["first_request"][:SHOWN]]),
            f"- Agents opened {_n(docs['opened'])} of {_n(docs['in_the_repository'])} documents. The others hold "
            f"{docs['share_of_the_text_never_opened']}% of the text. {docs['counted']}"]
    if most := docs["opened_most"][:5]:
        text.append("- Opened most: " + ", ".join(f"`{d['file']}` ({_n(d['sessions'])} sessions)" for d in most) + ".")
    if skills["never_used"]:
        text.append(f"- Never used in {_n(skills['claude_sessions'])} Claude sessions: {', '.join(skills['never_used'])}.")
    if gone := s["looked_for_and_not_there"][:SHOWN]:
        text += ["", "Files that agents looked for and that aren't there:", "",
                 *_table(["File", "Sessions", "A file with the same name", "Named in"],
                         [[f"`{g['path']}`", g["sessions"], ", ".join(f"`{p}`" for p in g["same_name_at"]),
                           ", ".join(f"`{p}`" for p in g["named_in"][:2])] for g in gone])]
    return [*text, *([] if text[-1] == "" else [""])]


def _files(w: dict, m: dict) -> list[str]:
    text = ["## Working files", "", f"- {_n(w['untracked_and_not_ignored'])} files or folders are neither tracked nor "
            f"ignored. {_n(w['tracked_files_over_5_mb'])} eligible tracked files are over 5 MB."]
    big = [f"`{folder}` {'at least ' if s.get('at_least') else ''}{_size(s['bytes'])}"
           for folder, s in list(w["ignored_folders_on_disk"].items())[:6] if s["bytes"] > 1e6]
    if big:
        text.append(f"- Ignored folders on disk: {', '.join(big)}.")
    return [*text, ""]


def _libraries(b: dict, m: dict) -> list[str]:
    text = ["## Libraries and tools", "", f"- {_n(b['direct'])} direct libraries and {_n(b['in_all'])} in all, "
            f"{_n(len(b['in_several_versions']))} of them in several versions."]
    if "behind_by_a_breaking_release" in b:
        behind = b["behind_by_a_breaking_release"]
        names = ", ".join(f"`{x['library']}` {x['have']} (newest {x['newest']})" for x in behind[:SHOWN])
        text.append(f"- {_n(len(behind))} direct libraries are behind by a breaking release{': ' + names if names else ''}.")
    if "advisories" in b:
        text.append(f"- {_n(b['advisories'])} known vulnerabilities and warnings.")
    if not b["kept_current_by"]:
        text.append("- Nothing keeps the versions current automatically.")
    return [*text, ""]


def _navigation(n: dict, m: dict) -> list[str]:
    return ["## Finding things", "", f"- From names alone, a newcomer's first three guesses held a right file for "
            f"{n['in_three_percent']}% of {n['changes']} past changes, and the right folder for {n['right_folder_percent']}%.",
            ""]


def _leads(leads: list[dict], broken: list[dict]) -> list[str]:
    text = ["## Leads", "", "Tools suspect these, and tools like these are often wrong. Someone has to look at each one.", ""]
    places: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for lead in leads:
        places[lead["kind"]]["/".join(lead["file"].split("/")[:-1][:2]) or lead["file"]] += 1
    rows = [[kind, where.total(), ", ".join(f"{place} ({_n(n)})" for place, n in where.most_common(2))]
            for kind, where in sorted(places.items(), key=lambda item: -item[1].total())]
    text += _table(["Lead", "How many", "Mostly in"], rows) if rows else ["None.", ""]
    if broken:
        by_check = collections.Counter(b["check"] for b in broken)
        text += ["## Broken rules", "", *_table(["Check", "Reports"], [[f"`{c}`", n] for c, n in by_check.most_common()])]
    return text
