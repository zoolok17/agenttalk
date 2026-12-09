---
reviewed-against: "0.106"
---

# Project profile: the format and the rules for using it

In plain words: a project profile is one short file that says where the code of a project
lives (its areas), where a new thing should go, which area may use which, and for whom the
code is written. Tools measure how complex code is and how much of it the tests cover; nothing
else checks that a new function sits in the right place. The profile belongs to the project
and is confirmed by a named person of the project. The skills stay general: they only say
"if the project has a profile, look at it before you add behaviour, and cite it when you
review". A project with no profile meets none of this.

What stays the same under every profile: correctness, security and tests. The code's own
conventions win over the profile, except that for new code a confirmed placement or dependency row wins.

## Where it lives
One folder in the project, `docs/profile/` by default. The brief (or the project overlay,
`definition-of-done/references/project-overlay.md`) may name another path. The file is
`PROJECT-PROFILE.md`. A checker's files (rules for a tool, a record of known violations)
are a separate, later addition and are not part of this format.

## What the file holds
| Part | Content |
|---|---|
| Areas `A1..` | the id, what the area owns, the module patterns that belong to it |
| Placement rows `P1..` | "a new <thing> goes in <place>" |
| Dependency rows `D1..` | which area or module may not import which, written as a direction |
| Today's known violations | each one with its rule id, the importing module and the imported module |
| Reader note | for whom the code is written, in a few lines (default: the least experienced person who could plausibly inherit it) |
| Exceptions | each one marked and explained |

Module patterns are dotted module names and are case-sensitive: `pkg.sub` matches that module
only; `pkg.sub.*` matches `pkg.sub` and every module below it. A module that matches several
patterns belongs to the most specific one (the longest); two equally specific matches are a
mistake in the profile; a module that matches none is "unplaced" and is listed as such.

## Status and source of every row
- **Status:** `confirmed` (the named maintainer has checked it), `inferred` (written by an
  agent from documents and code, not yet checked by the maintainer), `disputed` (someone has
  said it is wrong and the question is open).
- **Source:** `document` (a project document says it), `docstring` (the module's own first
  line says it), `observed` (seen in the code only), `none` (a guess of the intent that nothing backs; it stays `inferred`
  until the maintainer decides). A row whose source is `observed` cannot
  become `confirmed` without a written reason, so today's mistakes are not blessed by habit.
- **Only `confirmed` rows bind.** The skills ask a builder to follow them, a reviewer to cite
  them and a refactor to stay inside them. An `inferred` or `disputed` row is a hint: use it
  to look, never to block.

## Who approves, and what that is worth
The approval is the project's existing human review: the named maintainer's approval of the
pull request that changes the profile or its list of known violations. Only the maintainer
adds an entry to that list, with a written reason. Nothing here builds an identity system.
**Trust limit:** the approval is as strong as the project's review rules; anyone who can merge
without the maintainer's approval can change the profile. The list of known violations is a
list of known problems, never a permission.

## When the skills apply (the trigger)
The same trigger holds for the brief, the builder and the reviewer: **a profile exists and the
change adds production behaviour: a new function, class, module or cross-area import.** Edits
inside existing functions, documentation-only changes and test-only changes are outside.
- The brief names the profile (path and blob id) and the rows that apply.
- The builder writes one handoff line: `placement: <row id>` or `profile silent: <what is missing>`.
- The reviewer checks that line against the code and cites the confirmed row for any placement
  finding. "Profile silent" is a proposal for a new row, never a block, and never hides a
  correctness or security finding.
- **Not covered by the trigger:** a wrong-area edit made inside an existing function; moving
  code without adding any; a call into another module's private helper; module size.
  Reviewers catch these as they do today.
- A language with no configured checker is reported as "not checked", never as "compliant".

## Access, input and stored data (the X rows), and the access duty
Every map made by the project-setup wizard (`docs/PROJECT-SETUP-WIZARD.md`) also carries three rows in the same table
form: **X1** who may see or change what (allowed caller, resource and operation; where identity is established and where
each entry point checks; entry points where the check is unknown), **X2** where input is checked, **X3** where a change to
stored data begins and ends. A row may say `not applicable: <true reason>`, never "none, deliberately" for access; an
unknown access policy is an open question that blocks only the exposure it affects. Older confirmed maps without X rows
stay valid. A row for a rule about code that does not exist yet has the source `target: T<n> blob <id>`, which names an
entry of `docs/profile/CHOICES.md`; without that record it cannot be confirmed. **The access duty needs no profile:** a
change that adds or alters an entry point or a way to reach data carries `access: <allowed caller, resource, operation>;
<where the check lives>; <allowed test>; <refused test>` or `access: not applicable: <true reason>`; the reviewer lists the
exposures from the code. For new code a confirmed placement or dependency row wins over "match the surrounding code";
every other convention still wins; correctness and security win over both.

## A pinned profile and a newer one
The brief pins the profile by path and blob id when the task is assigned (the same way as an
overlay). If the profile on the target branch has changed since, the builder works to the
pinned one and writes `profile moved since pin: <ids>` in the handoff; the reviewer reads the
difference. A violation of the newer rule is fixed or reported, never waived by the older pin.

## The four results (when a checker is configured)
*Clean* (a successful, complete scan and nothing new), *new violation*, *error* (tool missing,
bad configuration, partial scan), *not assessed* (the checker did not run, the language is not
supported, approval is unresolved). Only the first proves "no new violation"; the others are
never shown as passing. This reference does not require a checker.

## Technical detail
- This file is pinned with the skill text: see PINNING in `../../definition-of-done/SKILL.md`
  (`profile-ref <blob>`). A running task does not silently receive changed profile rules.
- The profile file of a project is not pinned by this file; the task pins it, like an overlay.
- Readership (the reader note) covers code only, not documentation and not messages: those
  are governed by `plain-language.md`.
