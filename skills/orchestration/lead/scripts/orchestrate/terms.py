"""The stored vocabulary: statuses, verdicts, block reasons and the other words the files hold."""
from __future__ import annotations

import re


# The settings' word for each kind of agent -> the role a launch resolves. A settings line names a kind, with or
# without a host in front: "- **Claude planner:** claude-fable-5-2 high" or "- **Reviewer:** high".
ROLE_KINDS = {"planner": "plan", "builder": "build", "reviewer": "review", "design reviewer": "design"}
ROLE_FALLBACK = {"design": "review"}  # a design review with no line of its own uses the reviewer's


REPORT_WORDS = ("DONE", "BLOCKED", "NEEDS_CONTEXT")
STATUSES = {"not_started", "in_progress", "ready_for_review", "done", "blocked", "parked"}
BUILDER_RESULTS = {"open", "pass"}  # what a builder says about an item
VERDICTS = {"", "pass", "fail", "could_not_judge"}
# Why a work package is Blocked: the `reason` of its `blocked` object, {"reason", "items"?, "what"}.
BLOCK_REASONS = ("needs_human_feedback", "needs_access", "needs_hardware", "needs_quiet", "needs_context", "needs_dependency",
                 "too_many_failed_reviews")
# What an item needs that a builder can't do alone: its `needs` object, {"type", "what"}.
NEEDS_TYPES = ("human_feedback", "access", "hardware")
# Blocks a planner answers by changing the work package, so a change to its definitions lifts them (authorise_doc).
REPLAN_LIFTS = ("needs_dependency", "needs_context")
DEFINITION_KEYS = ("statement", "check", "inspect", "ask", "target", "lock", "needs")
# Fields that say how an item's check runs rather than what it proves. They are part of the definitions hash, so a
# builder can't change them, but a planner or the user changing only these keeps the work package's progress and owes no
# design review: in Thrum, moving about 77 timing items to a quiet lock would otherwise have reset them all and sent a
# dozen modules back for design review. `reads` is hashed only where an item has it, so older hashes still match.
RUN_KEYS = ("lock", "reads")
TEXT_KEYS = ("statement", "check", "inspect", "ask", "target", "lock", "evidence", "review")
NEED = re.compile(r"^(?:([A-Za-z0-9_.-]+):)?([A-Za-z0-9_.-]+)$")  # "WP2" in this module, or "CORE:WP3"
TRAILER = "Orchestrate-Script: yes"
TRAILERS = (TRAILER, "Orchestrate-Loop: yes")  # the second marks the script's commits from before 2.0
STATUS_COMMIT = "orchestrate: update STATUS.md"  # the subject of the script's commits that only bring STATUS.md up to date
# A lead's mark that a work package is In Progress. The ref path keeps its name from before 2.1.0, so leads on older
# versions in other clones still see each other's marks.
HOLDS = "refs/orchestrate/claims"


# A failed review counts twice over. `failed_reviews` counts every failed review, and `failed_reviews_with_repeat`
# those that failed an item an earlier review failed, or repeated an earlier finding by name. A builder that fixes
# each finding and is shown a new one on another item isn't stuck, so the first count alone waits for
# FAILED_REVIEWS_TO_DIAGNOSE. But an item that fails again is not making progress, even when each review names a new
# defect in it: in a dogfood run one open-ended item failed eight reviews in a row, each on a new defect, and a count
# of repeated findings alone stayed at 0. So the second count takes the item too, and at REPEATS_TO_DIAGNOSE of it a
# planner is asked once what keeps failing: an item that keeps failing on new defects usually asks for more than the
# vision and scope document does, or can't be proved as written. Both counts start again when a planner changes the work package's
# definitions, since the reviews they counted judged items that no longer exist.
NEW_SESSION_AFTER_FAILED_REVIEWS = 3
REPEATS_TO_DIAGNOSE = 3
FAILED_REVIEWS_TO_DIAGNOSE = 6
COUNTS = ("failed_reviews", "failed_reviews_with_repeat", "diagnoses")  # a work package's counts, kept by the script
