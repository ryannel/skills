"""The prompts the script sends, and filling them in for a builder, reviewer or planner."""
from __future__ import annotations

import argparse
import os
import re
from pathlib import Path

from orchestrate import config
from orchestrate import terms
from orchestrate import helpers
from orchestrate import processes
from orchestrate.plans import layout
from orchestrate import evidence
from orchestrate import settings
from orchestrate.plans import record_file
from orchestrate import registry
from orchestrate.hosts import launching
from orchestrate.hosts import visible


def prompt_text(name: str) -> str:
    """A prompt the script sends, kept with the skill of the role it is sent to: "builder/build" is
    builder/prompts/build.md. The file's last newline isn't part of the prompt. Its {fields} are filled in with
    str.format, so a literal brace in the file is written {{ or }}."""
    role, file = name.split("/")
    return (config.SKILLS / role / "prompts" / f"{file}.md").read_text().removesuffix("\n")


GOAL_LINE = ("Call your create_goal tool with the paragraph that starts \"Finish the work package\" as the objective, word for word. "
             "The rest of this message is for this turn only.\n\n")

# The builder's first prompt, in builder/prompts/build.md. It carries only what the builder skill can't: the
# work package and its files, this install's paths, this session's facts and the lead's note. A Codex builder makes the paragraph that starts
# "Finish the work package" its Codex goal, which Codex re-sends every turn, so nothing that is only for this turn sits in it. {lead} is the lead's --message under
# "From the lead", after the rules, {feedback} the User Feedback note, {earlier} names the handoff an earlier
# session left, {needs} one rule per kind of item that needs someone, and {rules} the user's rules; each is empty
# when there is none. {handoff} is where this session writes its own handoff if it stops short.
BUILD_TEMPLATE = prompt_text("builder/build")

REVIEW_TEMPLATE = prompt_text("reviewer/review")

DESIGN_REVIEW_TEMPLATE = prompt_text("reviewer/design-review")

PLAN_TEMPLATE = prompt_text("planner/plan")

# The kinds of task a planner is given, each with its file in the planner skill's tasks/ folder. Whoever builds the
# task knows its kind, so the prompt carries that file's instructions, and the skill holds what every kind shares.
PLAN_KINDS = {"project": "planning a new project", "module": "planning a module", "change": "changing the plan",
             "unblock": "unblocking a builder", "diagnose": "diagnosing a work package",
             "revise": "revising a design after its review", "fix": "fixing a module's plan files"}
RELATIVE_LINK = re.compile(r"\]\((?!https?:|#|/)([^)#]+)(#[^)]*)?\)")


def scope_text(scope: str | None) -> str:
    """The prompt's line for a planner limited to one module, which runs beside planners of other modules."""
    if not scope:
        return ""
    return (f"\n- This task is limited to {scope}, because planners of other modules may be working at the same "
            f"time. Change {scope}'s folder in the plans folder, the files outside it that {scope} owns, and "
            "additions to the shared project files, such as a glossary entry. If the task needs another module's "
            "files, or an interface in the module list that another module provides or uses, end with "
            "`BLOCKED: needs <MODULE>'s files`, saying which change and what it must deliver; the lead then gives "
            "the task to a planner for the whole project.")


def default_kind(tree: Path, prof: dict) -> str:
    """The kind of task of a `plan` with no `--kind`: a new project when there is no module list yet, otherwise a module."""
    path = tree / layout.project_file(prof, "architecture")
    return "module" if path.exists() and layout.module_table(path.read_text(encoding="utf-8",
                                                                            errors="replace")) else "project"


def kind_text(kind: str, skill: str = "planner") -> str:
    """The instructions for a kind of task, from its file in the skill's tasks/ folder, with links made absolute so
    they work in a prompt. Planning a new project includes planning its first modules, so it carries the module file
    too. The reviewer's kinds are `work-package` and `design`."""
    parts = []
    for name in ("project", "module") if (skill, kind) == ("planner", "project") else (kind,):
        path = config.SKILLS / skill / "tasks" / f"{name}.md"
        text = path.read_text(encoding="utf-8").strip()
        parts.append(RELATIVE_LINK.sub(lambda m: f"]({os.path.normpath(path.parent / m.group(1))}{m.group(2) or ''})", text))
    return "\n\n".join(parts)


# What a builder is sent after a failed review. It says what a review is, and leaves the review itself to be read
# from its file, because a list of findings to clear gets cleared and nothing more: the next reviewer starts again
# from the items. How to merge and finish is in the goal, which every turn restates.
FINDINGS_TEMPLATE = prompt_text("builder/findings")


def counted_reviews(e: dict, after: int | None = None) -> list[dict]:
    """The reviews a work package's counts cover, oldest first: those after the last diagnosis or `human reopen`
    (by position, since both can be recorded in the same second as a review) and not older than its definitions. `after`
    takes the reviews from that position instead."""
    auth = (e.get("authorised") or {}).get("at") or ""
    start = e.get("counted_after", 0) if after is None else after
    return [r for r in (e.get("reviews") or [])[start:] if (r.get("at") or "") >= auth]


def review_notes(mid: str, prof: dict, stem: str, feedback: list | None, earlier: list[dict], judged: list) -> str:
    """What a work package reviewer is told beyond the template, as paragraphs: the User Feedback, where the earlier
    failed reviews that still count are kept, and a planner's judgement that earlier findings overreached. The
    earlier findings aren't printed, because a reviewer who starts from them checks the places they name; the
    record holds their names, for a finding that is still there. Empty when there is none of these."""
    parts = []
    if feedback:
        parts.append(feedback_note(feedback, mid, layout.record_rel(prof, stem), "review"))
    if earlier:
        files = [r["review"] for r in earlier if r.get("review")]
        kept = (f"Those reviews are {', '.join(files)}. Your review replaces the latest one, and the script keeps a "
                "copy of it" if files else "Those reviews are no longer in the working folder")
        parts.append(f"{mid} has failed review {helpers.plural(len(earlier), 'time')} since the script last started "
                     f"counting. {kept}. "
                     f"The name of each finding is in {layout.record_rel(prof, stem)} under "
                     f"work_packages.{mid}.reviews.")
    if judged:
        j = judged[-1]
        on = f" on {j['at'][:10]}" if j.get("at") else ""
        parts.append(f"A planner's diagnosis{on} kept {mid}'s items as written, for this reason: {j.get('why', '')}. "
                     "Judge the items as they are written.")
    return "".join(f"\n{p}\n" for p in parts)


def main_check_note(mid: str, failure: dict, command: str, contained: bool) -> str:
    """What a reviewer is told when a main-branch check fails since a commit the work package landed. `contained` is
    whether the failing run was on a commit that holds the work under review."""
    name = failure["check"]
    return (f"\n{mid} landed {failure['culprit'][:12]}, and the main branch fails a slow check since that commit. "
            f"The script reports: {failure['text']}. `python3 {config.LOOP} main-check {name}` lists each attempt's "
            f"failing tests, time and load, and the check runs `{command}`. Judge whether {mid}'s work broke it. If it "
            "did, that is a Must Fix outside the items, because the check passed before, and the builder can fix it "
            "with the items as they are. If it didn't, say in the review what did, since the lead takes it up next. "
            + ("" if contained else "The failing run was on an earlier commit than yours, so the builder may have "
               "fixed it since: look at your own commit before you decide. ")
            + "There is no need to wait for the check's next run.\n")


def plan_prompt(worktree: Path, tree: Path, prof: dict, scope: str | None, host: str, task: str, kind: str) -> str:
    active = sorted({f"{r['module']} {r['work_package']}" for r in registry.active_builds(worktree)
                     if r.get("module") and r.get("work_package") and not r.get("checks_only")
                     and (not scope or r["module"].upper() == scope)})
    note = ("\n\nBuilders are working on " + ", ".join(active) +
            ". Keep their work packages and items as they are unless the task calls for changing them. "
            "Changing a running work package's items makes its builder yield. "
            "If new work needs to land first, place it before the running work package in DONE.json, "
            "or add a dependency when the fix belongs to another module.") if active else ""
    return PLAN_TEMPLATE.format(task=task, active=note, skill=launching.skill_note("planner", host),
                                kind=kind_text(kind),
                                kind_name=PLAN_KINDS[kind], loop=config.LOOP, **settings.paths_for_prompt(tree, prof),
                                glossary=layout.project_file(prof, "glossary"), scope=scope_text(scope))


CHECK_TAIL_LINES = 30


def stream_end(text: str, lines: int = CHECK_TAIL_LINES) -> str:
    return "\n".join(text.rstrip().splitlines()[-lines:]) or "(nothing)"


def feedback_note(feedback: list[dict], mid: str, record: str, role: str = "build") -> str:
    """The User Feedback for a work package, oldest first: each question the lead asked, and the user's words as the
    script recorded them. For the builder, and for the reviewer, who counts it as the user's own words."""
    lines = []
    for f in feedback:
        items = ", ".join(f.get("items") or []) or mid
        asked = f"asked \"{f['asked']}\"; " if f.get("asked") else ""
        lines.append(f"- {f.get('at')}, on {items}: {asked}the user said \"{f.get('said')}\"")
    use = ("Check any claim about what the user chose against it." if role == "review" else
           "Use their words as given, and cite that record rather than restating them as your own, because the "
           "reviewer checks your work against it.")
    return (f"User Feedback on {mid}, recorded by the script in {record} under work_packages.{mid}.human_feedback, "
            f"oldest first. These are the user's own words. {use}\n" + "\n".join(lines))


def human_rules_line(rules: list[str]) -> str:
    return " ".join(f"The user's rule: {r.strip().rstrip('.')}." for r in rules)


def resources_rule(prof: dict) -> str:
    """The project's exclusive resources, and that `lock` queues for them: in Thrum a builder that met a held lock
    reported it as a fault and asked for another builder's work to be restarted."""
    names = (prof.get("exclusive resources") or "").strip()
    shared = prof.get("shared_resources") or {}
    out = ""
    if names and names.lower() not in ("none", "none."):
        out += (f"- This project's exclusive resources are: {names.rstrip('.')}. Wrap a command that uses one in "
                "`lock <name> -- <command>`, which waits its turn while another run holds it.\n")
    if shared:
        listed = ", ".join(f"{n} (up to {c} runs at once)" for n, c in shared.items())
        out += (f"- This project's shared resources are: {listed}. `lock <name> -- <command>` shares one up to that "
                "number, and `lock <name>.alone -- <command>` has it alone, for a run that needs the whole device; "
                "`lock --help` says how each waits.\n")
    if out and prof.get("lock_hold_limit_s"):
        out += (f"- The script stops a command that holds a lock for longer than "
                f"{helpers.limit_text(prof['lock_hold_limit_s'])}, so hold one only for the part of the work that "
                f"needs the "
                "resource.\n")
    return out


def session_rule(headless: bool, host: str, prof: dict | None = None) -> str:
    """Whether an approval prompt can appear in this session, which the script knows and the lead often doesn't:
    in Thrum a headless session spent three turns trying to use Computer Use, whose prompts it could never show.
    Questions asked through a tool reach nobody either: a builder and a reviewer in Thrum each asked one and
    waited. On Codex under `workspace-write`, a program with a window needs a request to run outside the sandbox;
    under `danger-full-access` there is no sandbox, so nothing is said about one."""
    sandbox = (prof or {}).get("sandbox", "workspace-write")
    codex = (" A browser, or another program with a window, starts only outside Codex's sandbox, so ask to run it "
             "there from the start and say what it is for. Each such request is decided on its own, so an item is "
             "blocked only once its own request has been refused.") if host == "codex" and sandbox == "workspace-write" else ""
    if headless:
        return ("This session runs in the background, so no approval prompt, such as a Computer Use or a permission "
                "dialog, can appear in it, and a question you ask through a tool reaches nobody." + codex)
    app = "the Codex app" if host == "codex" else "the Claude app"
    return (f"This session is visible in {app}, so an approval prompt can appear in it if someone is there to "
            "answer it." + codex)


def earlier_handoff(worktree: Path, prof: dict, stem: str, mid: str) -> str:
    """A note naming the handoff an earlier session on this work package left in the working folder, for a session that
    starts without it."""
    rel = layout.handoff_rel(prof, stem, mid)
    try:
        here = evidence.evidence_file(worktree, prof, rel).read_text(errors="replace")
    except OSError:
        here = None
    if not (here or "").strip():
        return ""
    return handoff_note(rel, mid)


def handoff_note(rel: str, mid: str) -> str:
    """What a new session is told about the handoff at `rel` that an earlier session on `mid` left."""
    return (f"\nAn earlier session on {mid} stopped short and left a handoff at {rel}. Read it before you start. "
            "Where it disagrees with the done-when file or the plan, those win, because a planner may have changed "
            "them since. Rewrite the handoff if you stop short too.\n")


def build_prompt(host: str, headless: bool, prof: dict, stem: str, mid: str, work_package: dict | None, lead: str = "",
                 feedback: list[dict] | None = None, earlier: str = "", rules: list[str] = ()) -> str:
    """A builder's first prompt in a session. `work_package` is the work package as the done-when file has it now.
    `feedback` is the User Feedback to show, or None when the session has seen all of it. `earlier` is the note on
    earlier sessions and the script's own note, if there are any."""
    return BUILD_TEMPLATE.format(
        goal=GOAL_LINE if host == "codex" else "", work_package=mid, module=stem, done=layout.done_rel(prof, stem),
        loop=config.LOOP, skill=launching.skill_note("builder", host), glossary=layout.project_file(prof, "glossary"),
        module_dir=str(Path(layout.done_rel(prof, stem)).parent),
        purpose=(work_package or {}).get("name") or mid, vision=layout.project_file(prof, "vision"),
        lead=f"\nFrom the lead:\n{lead}\n" if lead else "",
        feedback=("\n" + feedback_note(feedback, mid, layout.record_rel(prof, stem)) + "\n") if feedback else "",
        handoff=layout.handoff_rel(prof, stem, mid), earlier=earlier, captures=f"{prof['evidence']}/{stem}/{mid}",
        needs="".join(f"- {line}\n" for line in [*needs_rules(work_package, headless), access_rule(prof),
                                               quiet_rule(work_package)]
                      if line),
        resources=resources_rule(prof), session=session_rule(headless, host, prof),
        rules="".join(f"- {human_rules_line([x])}\n" for x in rules))


def quiet_rule(work_package: dict | None) -> str:
    needed = ("This work package's proof needs quiet measurements. For each timing pair or capture that needs "
              "the machine to itself, run"
              if (work_package or {}).get("alone") else
              "If a timing pair or capture needs the machine to itself, run")
    return (f"{needed} the script's `lock quiet -- COMMAND...` in the foreground. "
            "Wrap just the measurement commands so other work can continue while you build and fix.")


def access_probe(tree: Path, prof: dict) -> dict:
    """Try the project's display wake and access check in order, even if waking fails."""
    results = {}
    for key in ("display_wake", "access_check"):
        if command := prof.get(key):
            code, out, err = processes.run_proc(command, tree, 30, shell=True)
            results[key] = {"exit": code, "tail": stream_end(err or out, 8)}
    return results


def access_rule(prof: dict) -> str:
    steps = [f"wake the display with `{prof['display_wake']}`" if prof.get("display_wake") else "",
             f"check the required access with `{prof['access_check']}`" if prof.get("access_check") else ""]
    steps = [step for step in steps if step]
    return ("Before reporting `BLOCKED needs_access`, " + ", then ".join(steps) + ". If the result conflicts with "
            "what the user said about the machine, report both and describe which operation still fails.") if steps else ""


def needs_rules(work_package: dict | None, headless: bool) -> list[str]:
    """One rule for each kind of item in the work package that needs someone, naming the items. Items that need access
    or hardware can be done only in a visible session, with someone at the machine; a headless run does the rest."""
    by_type: dict = {}
    for i in (work_package or {}).get("items", []):
        n = i.get("needs")
        if isinstance(n, dict) and n.get("type") in terms.NEEDS_TYPES and i.get("builder_result") != "pass":
            by_type.setdefault(n["type"], []).append(f"{i['id']} ({n.get('what')})" if n.get("what") else i["id"])
    out = []

    def named(kind: str) -> str:
        items = by_type[kind]
        return ", ".join(items) + (" needs" if len(items) == 1 else " need")
    if "human_feedback" in by_type:
        out.append(f"{named('human_feedback')} user feedback: someone has to look at the result and judge it. Do "
                   "every other item first and save the evidence for the user to look at, then end with "
                   "`BLOCKED needs_human_feedback: <the question for the user>`.")
    for kind, word in (("access", "approve a permission or a prompt"), ("hardware", "connect a device")):
        if kind not in by_type:
            continue
        if headless:
            out.append(f"{named(kind)} {kind}: someone has to {word}, and nobody can in this session. Do every "
                       f"other item, then end with `BLOCKED needs_{kind}: <what is needed>`.")
        elif kind == "access":
            out.append(f"{named(kind)} access. Ask for it as soon as you start, before other work, while someone may "
                       "be there to approve it. If nobody approves it, do the rest and end with "
                       "`BLOCKED needs_access: <what is needed>`.")
        else:
            out.append(f"{named(kind)} hardware. Check the device is connected before other work. If it isn't, do "
                       "the rest and end with `BLOCKED needs_hardware: <the device>`.")
    return out


def binding(prof: dict, role: str, mid: str = "", work_package: dict | None = None, done: str = "",
            review: str = "", rules: list[str] | None = None, headless: bool = True,
            lead_spoke: bool = False) -> tuple[str, list[str]]:
    """The short restatement for resumed turns, which may follow a compaction that dropped the first prompt, and the
    settings lines it found empty. It restates the goal and the role's own boundaries, and points to ORCHESTRATE.md
    for the project's rules rather than copying them: in Thrum the copy cut multi-line rules short. The user's rules
    stored with the run (`--human-rule`) go in whole. The line about items that need someone is left out when the
    lead has just written, because the lead's message is the newer fact. A reviewer is never told to merge."""
    missing = [label for label, value in prof.get("bounds", {}).items() if not value]
    if role == "review":
        fields = f", and the verdict fields and findings in {done}" if done else ""
        text = (f"What you write hasn't changed: the review at {review} and its folder of captures{fields}. Leave "
                "them uncommitted, because the script checks what you changed and merges it itself.")
    else:
        text = (f"Every item of {mid} has to pass with evidence, and the work has to be "
                f"merged with `python3 {config.LOOP} background -- python3 {config.LOOP} merge --worktree .`, which "
                f"keeps its place in the merge queue if your turn ends first. In {done}, change only {mid}'s items' "
                "`builder_result` and `evidence`; the script sets the status.")
        if not lead_spoke:
            for line in [*needs_rules(work_package, headless), access_rule(prof)]:
                if not line:
                    continue
                text += " " + line
        if (work_package or {}).get("alone"):
            text += " " + quiet_rule(work_package)
    if any(prof.get("bounds", {}).values()):
        text += f" The project's rules are in {config.PROFILE_FILE}; re-read them if this conversation no longer holds them."
    if rules:
        text += " " + human_rules_line(rules)
    return text, missing


def checks_note(prof: dict, work_package: dict | None, checked: str | None) -> str:
    """What the script already ran before it set Ready for Review, for the reviewer: in Thrum reviewers rebuilt and
    ran the test command twice and re-recorded captures the script's own clean-checkout run had covered."""
    if not work_package or not checked:
        return ""
    ids = [i["id"] for i in work_package.get("items", []) if i.get("check")]
    ran = ([f"the project's test command (`{prof['test_command']}`)"] if prof.get("test_command") else []) + \
        ([f"the `check` of {', '.join(ids)}"] if ids else [])
    if not ran:
        return ""
    return (f" Before it set Ready for Review, the script made sure that {' and '.join(ran)} passed on the files "
            f"at {checked[:12]}. Run one again only if you doubt that result.")


FINISH = "Finish the task and end with the last line it asks for."
# For a Claude reviewer or planner, where the script reads the end of a turn as the end of the work. In Thrum a
# reviewer ended its first turn with its test command still running in the background. Background tasks stay on,
# because without them a command is cut off at the Bash tool's ten-minute limit.
CLAUDE_TURN_NOTE = ("Your turn ending is read as your work ending, so wait for any command you run in the "
                    "background to finish before you reply.")


def review_prompt(host: str, prof: dict, stem: str, mid: str, commit: str, done: str, review: str,
                  work_package: dict | None, entry: dict, feedback: list[dict] | None, judged: list[dict], moved: str = "",
                  context: str = "", design: bool = False, tree: Path | None = None, brief: str | None = None) -> str:
    """A reviewer's prompt. `entry` is the work package's entry in the record file, `judged` the diagnoses that kept
    the plan and blamed the reviews, `moved` the note on a Ready for Review the script set after the builder's
    commit, `context` what changed since the last design review, and `tree` the reviewer's checkout, where a design
    reviewer finds the vision and scope document and the module list."""
    template = DESIGN_REVIEW_TEMPLATE if design else REVIEW_TEMPLATE
    headless = host not in config.APP_HOSTS or visible.visible_unavailable(host) is not None
    criteria = (f"\nJudge the design's fitness against these criteria from the lead as well. If a criterion changes "
                f"the agreed scope, explain the difference as a Suggestion.\n\n{brief}\n" if brief else "")
    return template.format(session=session_rule(headless, host, prof), criteria=criteria,
                           **settings.paths_for_prompt(tree or Path.cwd(), prof),work_package=mid, module=stem,
                           commit=commit, done=done, captures=review[:-len(".md")],
                           loop=config.LOOP, checks="" if design else checks_note(prof, work_package,
                                                                            record_file.ready_record(entry).get("checked")),
                           changed=f"\n{context}\n" if context else "", review=review,
                           module_dir=str(Path(done).parent), graded=prof["graded_examples"],
                           skill=launching.skill_note("reviewer", host), glossary=layout.project_file(prof, "glossary"),
                           kind=kind_text("design" if design else "work-package", "reviewer"),
                           answers=moved + review_notes(
                               mid, prof, stem, feedback,
                               [] if design else [r for r in counted_reviews(entry) if r.get("verdict") == "fail"],
                               judged))


def review_brief(a: argparse.Namespace) -> list[str]:
    return ["--brief", a.brief] if getattr(a, "brief", None) else []


CONTINUE_GOAL = "Continue the goal."  # what `thread resume` queues when the lead gives no --message
