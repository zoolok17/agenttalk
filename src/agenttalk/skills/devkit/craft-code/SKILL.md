---
name: craft-code
description: >-
  Write the smallest, simplest, most readable correct change that matches the
  surrounding codebase. Use when implementing a feature, fixing a bug,
  refactoring production code, writing interface text (labels, buttons, empty
  states, error messages, tooltips), or adding, fixing or rewording only code
  comments. Do NOT use for writing tests (use test-coverage),
  reviewing an existing diff (use review-code), or documentation (use write-docs).
reviewed-against: "0.43"
category: production
evidence-profile:
  - production-handoff
---

# craft-code

Produce code that is **simple** (a maintainer grasps it fast — not merely short),
**efficient** (no avoidable algorithmic cost, no premature micro-optimization),
and **readable**, by making the smallest correct change that fits the codebase.
Work the checklist top to bottom; don't skip the AFTER gate.

## BEFORE — understand and scope
- [ ] **Write the security note before any code** ([secure coding
      rules](../_shared/references/secure-coding.md), step 1): where outside input reaches
      your change, how it could be misused, and what the code must do instead. A change
      that touches no trust boundary writes one line,
      `security-note: no trust boundary - <reason>`. A project's own boundaries and rules
      come from its brief or docs.
- [ ] If the assignment carries `lane_id`, run
      `agenttalk lane workspace --id <lane_id>` and work only in that
      path. When `AGENTTALK_PY` is set (the seat's pinned runtime), run agenttalk commands with `"$AGENTTALK_PY" -I -m agenttalk` in Bash or `& "$env:AGENTTALK_PY" -I -m agenttalk` in PowerShell; otherwise use the form your project's agent manual gives (`python -I -m agenttalk` under Codex, `agenttalk` elsewhere). If no workspace resolves, STOP and ask the lead; never create or
      reuse your own git worktree.
- [ ] Restate the task as the **smallest concrete outcome**. List what is explicitly
      OUT of scope: no speculative features, flags, config knobs, or abstractions
      (YAGNI — every guess has build/delay/carry/repair cost).
- [ ] Read the target file **plus 1–2 neighbors**. Note the naming style,
      error-handling pattern, formatter/linter config, and test layout. Match them —
      inconsistency is the top agent failure mode.
- [ ] **Design it twice**: for non-trivial work, compare a second, simpler way before any code.
      If it matters to whoever ordered the work, tell them what it saves and gives up. Your own
      choices need no answer. Silence never permits changing what was explicitly asked for.
- [ ] If the project has a profile ([profile reference](../_shared/references/project-profile.md)) and your change adds production behaviour (a new function, class, module or cross-area import), read its placement and dependency rows first and write one handoff line: `placement: <row id>` or `profile silent: <what is missing>`. Edits inside existing functions, documentation-only and test-only changes skip this. The code's existing conventions win over the profile's reader note.
- [ ] If your change adds or alters an entry point or a way to reach data (a route or command, a query or branch in a dispatcher, a changed lookup, a new returned field, a changed filter), with or without a profile, write one handoff line: `access: <allowed caller, resource, operation>; <where the check lives>; <allowed case tested>; <refused case tested>` or `access: not applicable: <true reason>`. With no answer you have an unknown policy: stop work on that exposure only and ask the lead or the person; never waive it. Existing access checks stay ([rules](../_shared/references/project-profile.md)).
- [ ] Search for code that already does part of the job and **reuse/extend it**
      rather than adding a parallel implementation.
- [ ] Find the project's build/test/lint commands in `AGENTS.md` / `CLAUDE.md`
      (or the README). Don't hardcode or guess them.

## WHILE — write it
- [ ] Choose protections from the ten principles S1 to S10 ([secure coding
      rules](../_shared/references/secure-coding.md), step 2) and build each with a test
      that fails without it.
- [ ] Make the **minimal correct change**; keep the diff small and reviewable.
      Don't fold unrelated refactors into a fix — land them separately.
- [ ] Prefer **deep modules**: a narrow interface hiding real complexity, over many
      shallow tiny functions. Complexity = dependencies + obscurity; resist
      fragmenting code into noise.
- [ ] **Rule of three**: don't introduce an abstraction until the third real
      duplication. Tolerate small duplication until the variation axes are known.
- [ ] **Don't optimize without measuring.** Write the clear version; if perf matters,
      profile, optimize only the proven hot path, and leave a comment citing the
      measurement.
- [ ] Name for **intent**; scale name length to scope (1-char names only for tiny
      loop indices). If a name needs a comment to explain it, rename it.
- [ ] Comment **WHY**, not what: rationale, trade-offs, gotchas, non-obvious
      constraints. Delete comments that restate the code. No unexplained magic numbers.
      Use plain words in one or two sentences, and spell out an abbreviation or a
      project-specific term the first time it appears in a file; the full story goes
      in the commit message or pull request (../_shared/references/plain-language.md,
      kind C).
- [ ] Interface text (labels, buttons, empty states, error messages, tooltips): as
      short as possible, say what the person can do next, never blame the reader, and
      never show a secret. Show private data only to a reader the product authorizes
      to see it (their own data, or what their role allows); the text never replaces
      the access checks. Hide internal paths only from public or unauthorized readers
      (a public page, a remote error response); a local diagnostic keeps the path when it
      helps the person fix the problem (../_shared/references/plain-language.md, kind D).
- [ ] Handle errors **by expectedness**: fail fast on programmer bugs; exceptions for
      truly exceptional cases; explicit return/Result for expected domain failures.
      Never silently swallow an error; attach context. Design errors out of existence
      where you can.
- [ ] Keep functions to one clear job; treat high cyclomatic complexity as a smell.
      If a function balloons, extract a **genuinely deeper** helper, not shallow shards.
- [ ] Build in small increments and sanity-check each.

- [ ] **Misleading success** (only for a check, gate, test, validation or workflow step
      that you add or change): look for one plausible way someone could follow the visible
      instructions, or get a passing result, while the intended outcome is still unmet (a
      mistake, a stale input or a shortcut all count; no guess about anyone's motive is
      needed). If your change already closes it, or you find none after a bounded look, say
      in the handoff what you inspected and why it covers the outcome. If a gap is left, make
      the correct path the simpler one or add one proportionate check on that outcome. If no
      tool can enforce it, say in the handoff what still needs a person's judgment; that is a
      valid result. A refusal your change adds must still let legitimate work through and say
      how to proceed.

## AFTER — verify (mandatory gate, not optional)
- [ ] Add the security lines to the handoff ([secure coding
      rules](../_shared/references/secure-coding.md), step 3): one form per line, and an
      `executed` line names only what its check covers. They go in `evidence`, the
      commands in `tests_executed`, the open lines in `residual_risk`.
- [ ] Re-read your own diff **as a reviewer**: is every line necessary? Delete dead
      code, unused params, leftover scaffolding, debug prints.
- [ ] Run the project **formatter, linter, type-checker, and the relevant tests/build**
      (commands from `AGENTS.md`/`CLAUDE.md`). Confirm it actually compiles and behaves.
- [ ] Do not declare done on unverified or "probably works" reasoning. If you changed
      behavior, hand off to **test-coverage** (tests) and **write-docs** (docs) — a
      behavior change is incomplete while its tests or docs still describe the old one.

## Evidence

Emit the `production-handoff` profile (full rules + bus-validated vs skill-policy: ../_shared/references/evidence.md).

Required fields:

- `changed_files`
- `base_ref`
- `head_ref`
- `summary`
- `tests_referenced`
- `tests_executed`
- `residual_risk`
- `required_review_lenses`
- `evidence`

For a deliberately selected source checkout, use -m agenttalk without -I and set PYTHONPATH to its src folder. This source mode can load local modules.
