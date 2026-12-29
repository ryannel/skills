# Self-decoding signs, domain copy, latency and motion

Every icon, badge, number, status dot, abbreviation and transition on a screen is a message from the designer to the user. Combine Clarisse Sieckenius de Souza's *Semiotic Inspection Method* (*The Semiotic Engineering of HCI*), Alan Cooper's *Implementation Model vs. User Mental Model*, Green & Petre's *Role-Expressiveness*, Susan Wiedenbeck's *Icon Comprehensibility*, Torrey Podmajersky's *Strategic Writing for UX*, and Miller/Card/Nielsen's response-time budgets.

## How to approach it

**Audit every visible sign on screen (de Souza).** Walk each surface and list every static sign (icons, pills, numeric badges, unit codes, status dots), dynamic sign (warning glyphs `⚠`, `:disabled` controls, counters) and explanatory sign (labels, tooltips, legends, helper copy). Any sign that a domain user cannot decode cold—a naked decimal like `⚠ .62`, a cryptic shorthand code like `14q` or `S2`, or an unlabelled glyph button—is a communicability bug.

**Ban implementation-model leakage and satisfy the four-part sign contract (Cooper).** Never surface raw backend floats, internal enum names (`snake_case`, `SCREAMING_SNAKE`), compiler placeholders or internal acronyms on primary cards or tables:

- If a metric does not inform a user decision, cut it from the primary view (or tuck engineering telemetry behind an optional diagnostics disclosure).
- If it *does* inform a decision, communicate four things—on the label itself or via an instant, keyboard-accessible disclosure/tooltip (or tap disclosure on touch):
  1. **Name:** plain domain words matching `GLOSSARY.md` (`Alignment 62%` or `Error budget 62%`, never `.62`).
  2. **Scale and threshold:** units and healthy range (`62% · target ≥ 75%`).
  3. **Cause:** why this status or warning triggered.
  4. **Action:** whether the user needs to act and which control resolves it—and for any `:disabled` control, *why* it is locked and what unlocks it.

**Pair icons with words and write outcome-oriented copy.** Outside universal glyphs (`✕` close, `+` add in context, magnifying-glass search), icons alone fail cold recognition; show text labels wherever space allows, and back compact toolbar icons with instant accessible labels and shortcut hints. Label actions with concrete verb-object outcomes (`Export Invoice CSV`, `Freeze Baseline`) rather than vague `Submit` or `OK` buttons, and write blame-free errors (*what failed · why in domain terms · 1-click recovery*).

**Match latency feedback and motion to human perception.** Keep direct manipulation, hover and focus feedback under `100–150ms`; show honest phase progress (not a frozen spinner) past `1s`; keep spatial transitions brisk (`120–220ms` ease-out) so motion explains where an element came from or went; and honour `prefers-reduced-motion: reduce`.

## When these pull apart

Comprehension beats terse visual minimalism every time: a badge that names what it measures with an instant threshold-and-action explanation beats a mysterious four-character code that leaves the user guessing.

## What you can settle, and what needs a person

You can scan templates and live DOMs (`ui probe` and `ui anatomy-js`) for naked numeric badges, unlabelled icon buttons, leaked internal tokens, terse native-`title`-only warnings and unexplained disabled controls. Whether domain terms match how practitioners speak belongs in `GLOSSARY.md` (`domain-language`) and benefits from user sign-off.
