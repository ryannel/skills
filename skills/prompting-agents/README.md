# prompting-agents

More and more of an agent's work is writing for other agents: a brief for a subagent, a goal for a run that
lasts all night, a request for a review, an instruction file the next session will read. The agent on the other
end is usually as capable as the one writing, but it starts with nothing except the text it is given. Most bad
prompts fail in one of two ways. They tell that agent how to do work it already knows how to do, or they leave
out something it needed and had no way to find.

This skill teaches the writing agent to avoid both. Its one file, `SKILL.md`, says to guide the reader with the
intent and the outcome and leave the method to it, then covers what context a prompt has to carry, what to leave
out, where an instruction belongs, and how to write it plainly.

It doesn't cover writing or testing skills, which is the job of [skill-creator](../skill-creator/).

## Why it is one short file

Until December 2026 the skill also had a reference file for each model family, a file for each kind of prompt,
and longer notes on instruction files and writing style. The model files went out of date with every release, and
the rest mostly applied the same few ideas to different cases. The current version keeps those ideas and names no
model, so it doesn't need checking each time a model ships. When a model has a habit worth writing against, its
vendor's prompting guide is the place to read about it.

## Where the guidance comes from

The ideas come from what Anthropic, OpenAI and Google published about prompting their models in November 2026,
summarised in [workbench/prompting-agents](../../workbench/prompting-agents/README.md), and from corrections by
the owner of this repository. The shortened version hasn't been tested against the longer one yet.
