# agenttalk project profile (version 1, proposed)

Status: **proposed**. Every row below is `inferred`. Nothing binds until the maintainer (the operator) confirms rows.
Measured on master `00a083a9`, 2026-12-01.

In plain words: this page says how the agenttalk code is organised. It names the areas of the code (the bus, the
supervisor, the console and so on), says where a new piece of code should go, and says which area may use which.
It also lists today's known breaches of those rules and says for whom the code is written. It is for people who add or
review code in agenttalk, and for the agents that do the same. A builder reads it before adding a new function, class or
module; a reviewer cites it. The maintainer, the operator, confirms each row; until then a row is a hint, not a rule. It
does not change what the code does and does not decide whether today's breaches get repaired.

The format and the rules for using this page are in `src/agenttalk/skills/devkit/_shared/references/project-profile.md`.
Readership here covers code only, not documentation and not messages. Python only; Java is deferred.

## How to read the status and source columns
- Status `inferred`: written by an agent, not yet checked by the maintainer. `confirmed` is set only by the maintainer.
- Source: `document` (a project document says it; the file and part are named), `docstring` (the module's own first line),
  `observed` (seen in the code or in recent pull requests), `none` (a guess of the intent; the most likely to be wrong).
- Patterns are dotted module names, `agenttalk.` left off. `x.*` is `x` and everything below it. The most specific pattern wins.

## Areas
| Id | Area | Owns | Modules | Status | Source |
|---|---|---|---|---|---|
| A1 | Primitives and shared helpers | atomic writes, JSON-lines, signing, lock order and lifecycle lock, redaction, printed-command rule, interpreter path, Git index safety (used by several areas) | `_atomic` `_jsonl` `signing` `lock_order` `lifecycle_lock` `redaction` `printed_commands` `interpreter_path` `git_index_safety` | inferred | document (DESIGN 4.7, 7; OVERVIEW appendix F), docstring |
| A2 | The bus | mailbox, cursors, config, locking, validation, authority; views derived from messages | `store` `threads` `correlation` `display` `transcript` `reply_transport` `reply_refusals` `tagged_reask` `avatars` | inferred | document (DESIGN 7), docstring |
| A3 | Assurance | typed evidence, gates, milestone closes, ephemeral reviewers, scan producer, acceptance records | `gates` `close` `ephemeral` `assurance` `coverage_contract` `coverage_parse` `acceptance` `acceptance_audit` `acceptance_cold` `acceptance_coverage` `acceptance_git` `acceptance_history` `acceptance_hygiene` `acceptance_live` `acceptance_obligations` `acceptance_preflight` `acceptance_registry` `acceptance_schema` `acceptance_staging` | inferred | document (DESIGN 4.4, 7), docstring |
| A4 | Middle tier | ownership registry, lanes, knowledge, operator attention, onboarding ledger | `domains` `lanes` `knowledge` `knowledge_pack` `lesson_context` `attention` `onboarding` `lane_occupancy` | inferred | document (DESIGN 4.5, 7), docstring |
| A5 | Operations | supervisor and its lifecycle, PowerShell host, launch admission, wrapper, lead loop, health and mail-age alarms, stall detection | `supervisor` `supervisor_lifecycle` `powershell_host` `launch_admission` `wrapper.*` `wrapper_runtime` `wrapper_logs` `lead_loop_runtime` `lead_loop_cadence` `lead_routine` `lead_relay` `health` `deadman` `turn_events` `capacity` `checkpoint` `conversation_size` `git_job` `coordination_stall` | inferred | document (DESIGN 4.6, 7; OVERVIEW 5), docstring; `coordination_stall` none |
| A6 | Surfaces | command-line verbs, console server, dashboard intents, overview screen, read-only reports, diagnostics, skill install | `__init__` `__main__` `cli` `web` `intents` `overview` `drift` `doctor` `install_skills` `skill_currency` `codex_config` | inferred | document (DESIGN 7); `drift` none |
| A7 | Work board | reducer, facts, feed, publication tags | `work_board` `work_board_facts` `work_board_feed` `work_tags` `envelope_snapshot` | inferred | document (OVERVIEW appendix F), docstring |
| A8 | Gateway | paid gateway, its front and service, reasoning handling, spend ledger, budget feed | `ovh_gateway` `ovh_gateway_front` `ovh_gateway_reasoning` `ovh_gateway_service` `budget` `gateway_run_log` | inferred | document (OVERVIEW 8, appendix F) |
| A9 | Comprehension | code-map scan of a repository, local, own locks | `comprehension.*` | inferred | document (DESIGN-55, README) |
| A10 | Clean-up and hygiene | scratch roots, janitor, checkout release, backups | `scratch` `janitor` `worktree_release` `recovery` | inferred | docstring; document (OVERVIEW appendix F) |
| A11 | Repository tooling | the agenttalk repository's own developer gate | `dev_gate` `dev_gate_experiment` `dev_gate_trial` | inferred | docstring |
| A12 | Shared pure rules | rules that two or more areas use and that must not live in one of them | `wrapper.usage_park` `barrier_advice` | inferred | docstring, observed (bus, supervisor and attention use `wrapper.usage_park`; cli, doctor and lanes use `barrier_advice`) |

Files that are not Python modules and belong to no area pattern: `skills/` (bundled skill text), `web_static/` (console
pages), `knowledge_packs/` (lesson packs). `__init__` in the A6 row is the root package `agenttalk` itself (it holds only `__version__`); it sits with the entry point
`__main__`, and has its own exact pattern, not a catch-all.

## Where a new thing goes (placement rows)
| Id | A new... | goes in | Status | Source |
|---|---|---|---|---|
| P1 | command-line verb | its argument parser and a thin handler in `cli`; the logic in the module of the area that owns the concern, never in `cli` | inferred | document (DESIGN 7) for the verbs; none for "logic stays out" |
| P2 | field in a stored record | the module that owns the record: message and config fields in `store`, a close record field in `close`, a lane field in `lanes`, a note field in `knowledge`; written by the owner's existing serialized, durable writer, in one of two supported forms: whole-file replace through `_atomic`, or an append-only log through `_jsonl` (knowledge notes and other event lists are appended, never replaced) | inferred | document (DESIGN 7, principle 3) |
| P3 | supervisor behaviour | `supervisor` (policy), `supervisor_lifecycle` (orchestration) or `powershell_host` (host rules); what the wrapper must report goes through the health record `wrapper_runtime`, never by importing the wrapper | inferred | document (DESIGN 4.6, OVERVIEW 5); the last clause none |
| P4 | wrapper behaviour | `wrapper/`: loop in `loop`, per-CLI behaviour in that CLI's adapter, prompt text in `prompt`, a watchdog or heartbeat in its own module there | inferred | document (DESIGN 7) |
| P5 | check or gate | an evidence rule in `gates`; a verdict rule in `close` as a pure function; a delivery rule in `lanes`; nothing that decides GO or HOLD in `assurance` (it only produces evidence) | inferred | document (DESIGN 4.4, 7) |
| P6 | read-only report or screen | a pure builder in its own module (as `overview`, `drift`), called by a thin verb; the console reads the same builder | inferred | none |
| P7 | console route or panel | `web` (route), `intents` (a typed action), `web_static/` (page); the data comes from the store or a builder, not from the supervisor or wrapper | inferred | document (DESIGN 4.8) |
| P8 | pure rule (parsing, detection, a reducer) | its own small module with the docstring "Pure ...", importing no store and no writer | inferred | docstring convention |
| P9 | clean-up routine | `janitor` for the sweep; `worktree_release` for releasing one checkout | inferred | docstring |
| P10 | developer-gate or CI rule | `dev_gate*` and `.github/`; nothing the product imports | inferred | docstring |
| P11 | project policy (domains, gates, roster entries) | the project's own files, never agenttalk's code | inferred | document (DESIGN principle 5) |
| P12 | helper that two or more areas need | not inside one of them: in A1 when it only uses primitives, in A12 when it is a pure rule. (The decided silent case: a Git-safety helper used by several areas, pull request 963.) | inferred | observed |
| P13 | reader of a capacity or rate-limit file | `capacity`, not `store`; `store` keeps mailbox, cursor and config files. (The decided silent case: capacity-file readers were added to `store`, pull request 967.) | inferred | observed, docstring of `capacity` |

What the rows cannot judge: the order of the `acceptance_*` modules among themselves (no document says); whether a surface
may call operations code directly (written as allowed, being the same or a higher layer); module size (no rule).

## What may use what (dependency rows)
A layer may use the layers below it, never the ones above. Modules on one line are siblings and may use each other.

| Id | Rule | Status | Source |
|---|---|---|---|
| D1 | Layers, top to bottom: `cli`; then `web` `doctor` `overview` `janitor` `install_skills` `intents` `skill_currency`; then `supervisor` `supervisor_lifecycle` `powershell_host` `launch_admission` `wrapper` `lead_loop_runtime` `lead_loop_cadence` `coordination_stall` `deadman` `wrapper_runtime`; then `close` `lanes` `knowledge` `attention` `ephemeral`; then `domains`; then `store` `threads` `display` `transcript` `gates` `health`; then `_atomic` `_jsonl` `signing` `lock_order`. `store` and `attention` may use `wrapper.usage_park` (it is A12). | inferred | document (OVERVIEW 1, 5, 6; DESIGN 4.4 to 4.8, 7) |
| D2 | Only the program entry point imports `cli`. | inferred | none |
| D3 | `supervisor` and `wrapper` do not import each other; they meet in the health record `wrapper_runtime`, and both may use `wrapper.usage_park`. | inferred | document (DESIGN 4.6) |
| D4 | `web` and `intents` do not import `supervisor`, `supervisor_lifecycle`, `wrapper` or `powershell_host`. | inferred | document (OVERVIEW 1, 7; DESIGN 4.8) |
| D5 | The gateway (`ovh_gateway`, `ovh_gateway_front`, `ovh_gateway_reasoning`) imports none of the bus, assurance, middle tier, supervisor, wrapper, console or `cli`. | inferred | document (OVERVIEW 8, appendix E) |
| D6 | `comprehension.*` imports none of `supervisor`, `wrapper`, `web`, `cli`, `ovh_gateway`. | inferred | document (DESIGN-55, README) |
| D7 | Modules whose first line says "pure" (`work_board`, `coordination_stall`, `coverage_parse`, `wrapper.usage_park`) import no `store`, `_atomic`, `cli`, `web`, `doctor` or `supervisor`. `domains` is not on this list (see corrections). | inferred | docstring |
| D8 | The product (`store`, `gates`, `close`, `lanes`, `knowledge`, `supervisor`, `wrapper`, `web`, `threads`) does not import `dev_gate*`. | inferred | docstring |
| D9 | `wrapper.claude_adapter` and `wrapper.codex_adapter` do not import each other; they meet in `wrapper.events`. | inferred | document (DESIGN 7), docstring |
| D10 | `lanes` and `knowledge` do not import each other; both may use `domains`. | inferred | document (DESIGN 4.5) for the shared registry; the no-import part none |
| D11 | `git_index_safety` imports primitives only. | inferred | observed |

## Corrections from the structure trial
The trial's first rules had four mistakes, found by measuring them (the trial saw 21 breaches; with these corrections
the same measure gives 17 rows). Corrected here, the code unchanged:
1. **The bus uses the vocabulary of `gates` and `health`.** The first rules put `gates` above the bus. The bus and `threads`
   import constants from `gates` and a record shape from `health`, which is intended. Both now sit at the bus level (D1).
2. **`domains` is not pure.** Its first line says "pure", yet it imports two name validators from `store`, below it in D1.
   It is dropped from D7. If the maintainer wants it pure, the validators would move down.
3. **`skill_currency` is a surface and may not import `cli`.** It was missing from D2 by oversight; it is added.
4. **`wrapper.usage_park` is not a wrapper rule.** The bus, the supervisor and attention use it. It is area A12 (more
   specific than `wrapper.*`), and the layer rule allows `store`, `attention` and the supervisor to use it.

Two silent cases decided (the first trial found the map silent): P12 (a shared Git-safety helper belongs in A1) and P13
(capacity-file readers belong in `capacity`). Also decided: `lifecycle_lock` and `git_index_safety` in A1; `avatars` in A2
(DESIGN 7 lists it under display); `drift` in A6; `coordination_stall` in A5 (it reads supervisor and thread state).

## Today's known violations (measured on master `00a083a9`)
These break a row above today. They are a list of known problems, never a permission. Only the maintainer adds an entry,
with a written reason. Each is (rule, importing module, imported module). The tool cannot tell an import inside a function
from one at the top of the file; this version does not record that. "Lines" are the line numbers in the importing module.

| # | Rule | Importing module | Imported module | Lines | Source |
|---|---|---|---|---|---|
| 1 | D1 | `attention` | `supervisor` | 980 | observed |
| 2 | D1 | `ephemeral` | `supervisor` | 530, 601 | observed |
| 3 | D1 | `gates` | `close` | 83 | observed |
| 4 | D1 | `skill_currency` | `cli` | 175 | observed |
| 5 | D1 | `store` | `close` | 323, 2264, 2867 | observed |
| 6 | D1 | `store` | `coordination_stall` | 4147 | observed |
| 7 | D1 | `store` | `ephemeral` | 7490, 7504, 7550, 7740, 7747, 7805, 7820, 7982 | observed |
| 8 | D1 | `store` | `intents` | 8019 | observed |
| 9 | D1 | `store` | `wrapper.obligations` | 4129, 8793 | observed |
| 10 | D2 | `skill_currency` | `cli` | 175 | observed |
| 11 | D3 | `supervisor` | `wrapper.recv_api` | 6051 | observed |
| 12 | D3 | `supervisor` | `wrapper.run` | 5510, 5576 | observed |
| 13 | D3 | `supervisor` | `wrapper.turn_watchdog` | 9196 | observed |
| 14 | D3 | `supervisor` | `wrapper.work_heartbeat` | 9211 | observed |
| 15 | D4 | `web` | `supervisor` | 1631, 2863 | observed |
| 16 | D7 | `coordination_stall` | `store` | 20 | observed |
| 17 | D7 | `coordination_stall` | `supervisor` | 18 | observed |

Rows 4 and 10 are one import seen by two rules. In the first trial a reviewer would have acted on 7 of its 21 breaches,
not on 4, and was unsure on 10; those judgements are in the trial's files, not repeated here.

Modules that no area names: none (checked against the 133 modules in this tree). Rows `observed` cannot become `confirmed`
without a written reason.

## Reader note
Readership
- This code is maintained by: the agenttalk team, people and agents, some of whom read Python only occasionally.
- Default: write for the least experienced person who could plausibly inherit it.
- Prefer named functions and plain loops to chained one-liners; one step per line.
- Add a short why-comment where a choice is not obvious, in plain words.
- Examples. Prefer: three plain lines such as `for line in lines:` then `if not line.strip(): continue` then `records.append(parse(line))`. Avoid: the same work as one chained expression.

An exception is fine where it is marked and explained. The code's existing conventions win over this note.

## Exceptions
None yet. An exception names the row, the module, the reason and who accepted it.

## Technical detail
- Measured with Import Linter 2.17 (grimp 3.20) on master `00a083a9`, in a throwaway environment, with ten rules matching
  D1 to D10 (D11 checked by reading the module's imports). Direct imports are the one-step chains of the tool's report.
- D1 is not expressible as one layer list in that tool for `wrapper.usage_park` (a layer cannot contain a module of another
  layer); the A12 exception is therefore written as two ignored imports. No checker is part of this version.
- Placement cannot be measured by an import rule; P1 to P13 are read by people.
