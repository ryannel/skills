# Batch 4: quota and hosts

Read `briefs/common.md` beside this file first.

The outcome this batch is after: work keeps running when a host or a model runs out, and the lead and the user hear
that quota is running short before it does, in a form they can act on. In Thrum, Fable ran out with no warning and
the script kept sending its own planner launches there, where they failed three times and were restarted by hand.
The lead couldn't change the routing because its host's permission mode refused the settings change, so the wrong
host stood for eight hours. Codex at 100% had the same effect earlier in the week. The quota verdict the lead was
given ("0% to 335% needed") was too wide to steer by, and the one line it did use was "at this pace, out by
<time>".

Your items in `IMPROVEMENTS.md`:

- **6. Count quota per model, warn before it runs out, and route around a host that is out.** That includes the
  backup marker in the Agents table, checking each model ID against what its CLI accepts, and a reason recorded when
  the lead pins a host. Routing around a host that is out should need no settings change, which is also what
  removes the permission problem above.
- **The lead's suspicion about the quota verdict**, under "What the Thrum lead asked for": make the forecast the
  lead and the user see one they can steer by.

`agent-relay` (in `skills/agent-relay/`) already reads each host's quota and model catalogue, and orchestrate starts
every agent through it, so look there before you add a second way to read either.
