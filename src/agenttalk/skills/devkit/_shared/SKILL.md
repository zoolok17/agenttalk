---
name: _shared
description: >-
  Shared reference material for the devkit skills (the canonical evidence profiles, the
  routing index and the plain-language voice). This is NOT an invocable capability
  skill - do not run it; the other devkit skills link to its references/ files.
category: reference
reviewed-against: "0.105"
---

# _shared (reference holder - do NOT invoke)

This directory is not a capability skill. It exists only to bundle shared reference material
that the other devkit skills link to, installed alongside them under the same Agent-Skills
directory (so a skill's `../_shared/references/...` link resolves at the install location):

- references/evidence.md - the canonical typed-evidence output profiles every skill emits.
- references/routing.md - the task-to-skill routing index, negative triggers, capacity
  guidance, the dual-review-mode rules, and the lead GO checklist.
- references/secure-coding.md - the general rules for writing code with security in mind
  (the note, the
  ten protections S1 to S10, the handoff lines); the skills that write code point to it in
their first step.
- references/plain-language.md - the plain-language voice for text a person reads
  (release notes and similar, documentation, code comments, interface text), with one
  length and structure rule per kind; agent-to-agent text is out of scope.
- references/project-profile.md - the format of a project profile (areas, where a new thing goes,
  what may use what, the reader note), its statuses and approval rule, and when the skills
  `craft-code`, `review-code`, `refactor-code` and `definition-of-done` apply it.

Do NOT invoke `_shared`. If you are choosing which capability to apply, read
references/routing.md. If you are about to emit evidence, read references/evidence.md (your
skill also carries a short in-skill stub of its profile so you have the field shape even
without opening this file).
