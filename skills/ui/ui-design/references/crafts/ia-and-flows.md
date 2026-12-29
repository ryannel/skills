# Task modelling, workspace consolidation and navigation graphs

Align the structure of the interface with the user's real cognitive and perceptual work rather than the database schema. Blend Hierarchical Task Analysis (Annett & Duncan) with Jeff Patton's User Story Mapping, Kim Vicente's Cognitive Work Analysis, Sophia Prater's Object-Oriented UX (`ORCA`), Constantine & Lockwood's *Interaction Contexts* paired with Alan Cooper's *Excise* elimination, and Wharton et al.'s Cognitive Walkthrough (`CW1..CW4`).

## How to approach it

**Map real workflows, branches and human judgements before screens (`01-intent-and-tasks.md`).** Decompose the user's goal into its core task loops (`T1`, `T2`, …), distinguishing high-frequency inner loops from occasional setup or sign-off gates and tracing parallel exploration or retry branches. Inside each loop, name the exact perceptual or analytical judgement the person must make and the human bottleneck—change blindness across a scroll gap, working-memory loss across separate tabs, or several variables changing at once—that makes a passive list fail. Name domain objects and their states consistently across every surface (`GLOSSARY.md`).

**Consolidate each inner loop into one workspace (`S*`), and design a question-driven navigation graph (`02-architecture-and-system.md`).** Keep every tight perception-action loop inside one workspace rather than scattering its steps across pages or modals (Constantine & Lockwood). Connect workspaces by the questions a user naturally asks when looking at what is on screen:

- **Predictable orientation and context-preserving links:** clicking an entity in a collection lands on that entity's **Overview / Home**, never mid-pipeline. Sibling tools or inspectors integrate into the navigation or carry the active entity and version across the link—never drop the user onto a default demo fixture.
- **1-click drill-in, truth parity and zoom-out:** counts, badges and statuses must match across cards, drawers and full views. Every surprising aggregate number, `+N more…` truncation, error badge or diagram edge should explain or expand its underlying items in one click, and narrow detail views should offer a 1-click zoom-out to the parent entity or system view.
- **One signifier per destination per screen (Cooper & Raskin):** never layer linear wizard `"Next: Step 3 →"` buttons beneath a persistent global tab or stage bar that already lists those destinations, and never place two triggers in the same view that open the same drawer, modal or route. Two differently labelled controls for one destination make users hesitate over whether they do different things. Reserve in-body navigation links for summary cards on an Overview page, item-specific deep links that carry a parameter across, or empty-state actions.
- **Cold walkthrough (`CW1..CW4`) and non-jumping selection:** from the resting screen with zero code knowledge, check that *(CW1)* the user forms the right sub-goal, *(CW2)* the entry control is obvious, *(CW3)* activating it visibly shifts focus into the working loop, and *(CW4)* progress and Back/return paths are unmistakable. Opening an inspector or toggling a filter keeps the clicked item visibly highlighted in place without unexpected scroll or zoom jumps.

**Design all five states across real data distributions.** Specify `empty` (`N=0`), `loading`/streaming, `ideal` (including sparse `N=1..2`), `overflow` (`N=150+`, long names, narrow viewports), and recoverable `error` for every workspace `S*`.

## When these pull apart

Keeping a high-frequency judgement loop inside one coherent workspace beats mirroring backend CRUD tables as separate pages. Predictable orientation and one clear signifier per destination beat redundant "shortcut" buttons that clutter chrome.

## What you can settle, and what needs a person

You can run `ui sitemap` and `ui dossier check`, walk every `T*` forward and backward (`CW1..CW4`), verify cross-surface count parity and Back restoration, and test `N=0`, `N=2` and `N=150+` data shapes. Whether an unfamiliar domain workflow feels intuitive on first contact still benefits from watching a real user run one cold task.
