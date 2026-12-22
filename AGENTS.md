# Time Manager: notes for coding agents

What this repository is: a Qt desktop application for Windows (Arabic and
English), with a Python core, a SQLite database and a browser extension.

Where to look first:

- `DESIGN.md` — the direction the UI follows: identity, palette, type, mood.
  Read it before touching anything visual. It is direction, not rules.
- `antislop.md` — the anti-slop rulebook (core). A filter for UI, copy, people,
  mobile layout and code comments, not a source of direction.
- `skills/` — the antislop skills we installed, one folder each. The version we
  installed is in `skills/VERSION`; update it deliberately, not by tracking a
  branch.
- `docs/` — architecture, database, packaging and extension notes.
- `tests/` — the suite. `pytest -q`; the UI files are large and are usually run
  in halves.

This app is a desktop program, not a website. Where an antislop rule assumes a
browser (viewport units, Core Web Vitals, touch tap targets, page weight), apply
its intent to the desktop equivalent and say plainly when a rule does not apply
at all. Do not invent a web-shaped fix for a Qt widget.

<!-- antislop:start -->
## antislop

Installed: v4.1.4 (see `skills/VERSION`). For UI, copy, people, mobile layout, or code comments, read `antislop.md` (core) and then the skill for the task:
- Core rules as a skill: `skills/antislop/SKILL.md`
- UI / visual: `skills/antislop-ui/SKILL.md`
- Copy & text: `skills/antislop-copywriting/SKILL.md`
- People: `skills/antislop-human/SKILL.md`
- Mobile / responsive: `skills/antislop-layoutmobile/SKILL.md`
- Code comments: `skills/antislop-code/SKILL.md`

Before starting UI, copy, or code comment work, follow the core's "Two Usage Modes" section in strict order: explicit session instruction first, then global preference, then ask. A session instruction always wins. For a resolved mode, say `antislop active: <mode> (session override).` or `antislop active: <mode> (global preference).` once before presenting findings or making edits, using the actual mode and source. Acknowledging the request without naming the source does not replace this notice. For a task with no UI, copy, interface, or comment surface, do not load or apply antislop and do not ask the mode question.

Only an explicit choice of antislop during or after selects a session mode. A request to review, audit, or avoid file edits does not select a mode; read the global preference in that case. Another skill's mode does not select antislop's mode.

If the mode is unresolved, ask during/after and end the response; wait for the answer before any UI review, planning, or concept. For read-only tasks, put the active-mode notice only at the start of the final answer, never in progress messages. For editing tasks, announce before the first edit and omit it from the final answer.

A change that touches UI, Arabic or English copy, or code comments ends with the Delivery Gate report for the part it touched: the scoped report for a small edit, the full one only for a genuine redesign. Backend, database, tests and packaging work does not load antislop.

This project is a Qt desktop app, not a website: a rule that assumes a browser applies only where a desktop equivalent exists, and the report says so when it does not.

To update antislop later: replace `antislop.md`, the skill folders and `skills/VERSION` together from one tagged release, so a newer skill never mixes with an older core.
<!-- antislop:end -->
