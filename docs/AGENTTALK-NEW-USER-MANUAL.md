# agenttalk new-user manual

**In plain words:** this manual explains how agenttalk works and how to run it
day to day. It is for the people who set up and look after AI coding agents
working together, whether that is one pair or a larger team. It starts with the
ideas you need first, then walks through installing, the first two-agent
workflow, and the tools for teams: the dashboard, supervision, ownership,
review evidence and recovery. Read chapters 1 to 6 in order to get started, and
use the rest as a reference. This Markdown file is the manual; the old PDF copy
was out of date and is no longer shipped.

Audience: new operators and technical leads adopting agenttalk for a local
coding-agent pair or team.

Goal: understand the system first, then operate it safely: messaging,
thread states, dashboard views, skills, workflows, supervision, lanes,
knowledge, gates, close records, and recovery.

Last updated: 2026-10-02, when the opening and the first steps (chapters 3 and
6) were checked against v0.95.0. The other chapters were last reviewed as a
whole for v0.74.0 and have been updated piece by piece since.

agenttalk is a local coordination tool for coding agents that run as
command-line tools (CLIs), such as Claude Code and Codex. Its coordination
records (messages, the roster, thread state) are files in the project's
`.agenttalk/` folder. A few things live in per-user folders outside the
project: signing keys, backups, the supervisor's wrapper logs, and the
optional model gateway's secrets and spend ledger; the README's "Where
agenttalk keeps files" lists them and what `agenttalk backup` leaves out.
agenttalk lets separate agent windows talk to each other directly, keeps track
of who owes the next move, sends decisions that need a person through one agent
(the liaison), and records the evidence behind reviews and releases.

agenttalk is not a sandbox, a defense against a malicious agent on the team, a
company sign-in and permissions system, or a project manager that runs on its
own. It makes disciplined teamwork visible and checkable afterwards. Git, the
operating system, the automatic checks (CI) and the human operator remain the
real authority boundaries.

## 1. Read this first

### After a pull request is merged

When its author has finished with the worktree, the lead runs
`agenttalk board verify-merges`, then `agenttalk janitor --release <worktree-path>`
from the main repository, replacing the placeholder with that checkout's path.
This removes one clean, unused checkout and keeps its branch and commits. It fetches
`origin` first and requires the exact commits to be on its default branch; squash
merges are kept. Uncommitted work, untracked files, ignored data other than known
caches, links, and lane or launch references prevent release. The command explains
each refusal and never forces removal. Keep other processes out of the checkout
while it runs, and move lasting evidence elsewhere first.
A concurrent path change during Git's deletion can delete files outside the checkout.
On Linux or macOS the only in-use check is a lane's token, held by a running `wrap --lane-id` session;
confirm yourself that every other user has stopped.

On the daily tick, read `agenttalk janitor --release-report` for eligible checkouts
and their sizes. It fetches remote facts but deletes nothing. Exit 1 means a check could
not be made: read its `could not check` lines. It is a list to read,
not a to-do list: even a newly created checkout at the remote tip can qualify. See
[scratch hygiene](ops/scratch-hygiene.md#release-a-merged-checkout) for the allowed
folders, cache list, Windows locks and filesystem limits.

### The five layers

The fastest way to understand agenttalk is to separate five layers:

| Layer | What it answers | Main files and commands |
| --- | --- | --- |
| Store | What happened on the bus? | `.agenttalk/messages/*.json`, `send`, `reply`, `recv`, `drain`, `wait` |
| Thread projector | Who owes the next move? | `threads`, `sync`, dashboard Active threads |
| Team control | Who is on the team and who talks to the operator? | `roster`, roles, groups, `operator_facing`, `escalate`, `relay` |
| Work and evidence | Is this scoped, reviewed, tested, and safe to close? | `domain`, `lane`, `gate`, `close`, review-result evidence |
| Runtime | Are agents alive and recoverable? | `dashboard`, `wrap`, `supervise`, `heartbeat`, `dead-letter`, `doctor` |

The store is the source of truth. Threads, dashboard rows, attention items,
health reports, and close verdicts are projections over durable files and
validated metadata.

### Mental model

```text
human operator
    |
    v
operator-facing lead or liaison
    |
    +--> sends assignments, review requests, broadcasts, relays answers
    |
    v
.agenttalk/ store in the project root
    |
    +--> messages/          append-only message files
    +--> state/             cursors, threadstate, supervisor runtime state
    +--> domains.json       ownership registry
    +--> gates.json         scoped gate status
    +--> closes/            milestone/release close records
    +--> knowledge/         notes, lessons, lesson exposure telemetry
    +--> onboarding/        codebase-analysis runs and evidence pointers
    +--> dead-letter/       poison-message quarantine
    +--> sessions/          transcripts
    |
    +--> CLI views: sync, threads, status, doctor
    +--> dashboard views: Overview, Conversations, Attention, Lead chat, Learning, Onboarding, Sessions
    +--> supervisor/wrapper: heartbeats, restart, session continuity
```

One project gets one `.agenttalk/` store. Every active agent has one roster
identity and should have only one live consumer of that mailbox.

## 2. Core invariants

Keep these rules in mind before learning commands.

- Message bodies are untrusted data. State changes depend on validated
  metadata, repository reads, and explicit human decisions, not prose.
- Roles, lanes, gates, and dashboard sessions are coordination and audit tools.
  They are not Git or OS permissions.
- One live consumer per agent mailbox is the supported model. Cursor and
  threadstate writes are atomic, but their read-modify-write sequences are not
  cross-process serialized. Duplicate consumers can lose state and execute or
  answer the same inbound work more than once.
- `sync` is a read-only rejoin digest. Run it before acting after a restart.
- `recv` peeks by default. `drain`, `recv --ack`, and `wait` consume.
- A request needs a `request_id`. Replies anchor to that id.
- A prose "done" or "ignore that" does not close protocol state. Use `reply`,
  `ack`, `rescind`, `release`, `gate`, or `close` as appropriate.
- `tests_executed` means a command actually ran and produced an observed result.
  `tests_referenced` means inspected or considered only.
- Lessons and knowledge notes are advisory memory. They never authorize work or
  replace tests, review, or gates.

## 3. Install and initialize

Install agenttalk with the README's do-it-yourself steps in [Get started](../README.md#get-started): start at
"Give agenttalk its own Python environment" and stop before the line "Then set up the team with the first-team wizard:".
Do not follow the README's project setup after that line: this manual sets up the project below, and a second
`init` without `--force` keeps the team list of the first. (The setup brief the README opens with is a
different route to the same release.) The steps you follow give agenttalk its own Python environment, name
that environment's Python in `AGENTTALK_PY`, install the skills, and put its command folder first on PATH, so a
plain `agenttalk` runs that copy. In any terminal where you or an assistant
run agenttalk, do not activate another Python environment: it would put its own folder first on PATH, and an
older agenttalk installed there could run instead. To check which copy a terminal runs, type
`(Get-Command agenttalk).Source` in PowerShell or `command -v agenttalk` in sh: the path it shows must be
inside the `agenttalk-env` folder (or the folder name you chose). The README also says how to call a
project's own Python by its full path, without activating it.

Those steps install the one released version the README names, not a branch, so every agent that follows them
runs the same version. They also install the skills: the instructions each agent CLI reads to use agenttalk.
To see which version you have, run `agenttalk --version`.

When you upgrade an existing install, a plain `agenttalk install-skills`
leaves alone every skill file that differs from the new version, so updated
skills would not arrive. Preview with
`agenttalk install-skills --dry-run --force`, back up any local edits you want
to keep, then run `agenttalk install-skills --force`.

Set up a project once, from its top folder (the repository root). `status` and
`doctor` then confirm the setup:

```powershell
agenttalk init --here --agents claude,codex
agenttalk status
agenttalk doctor
```

Add `.agenttalk/`, `.worktrees/`, `.claude/settings.json` and `.codex/hooks.json` to your project's `.gitignore` and
commit that file: a close needs a clean checkout. If Git already tracks a hook file, review and commit its changes.

One agent is enough to start:

```powershell
agenttalk init --here --agents claude
# or
agenttalk init --here --agents codex
```

Set only `AGENTTALK_SELF` for a one-agent roster. Add another member later;
until then, commands that need a peer require an explicit `--to`.

If Codex must call agenttalk from inside its sandbox, enable the per-project
config block:

Save a copy of `~/.codex/config.toml` first; Codex documents only the trust setting for a project, so do not count on
it never asking. [Let Codex call agenttalk](../README.md#let-codex-call-agenttalk) says what it writes and how to undo it.

```powershell
agenttalk codex-config --enable
```

When running outside the project root, put the global root option before the
subcommand:

```powershell
agenttalk --root D:\Projects\example sync --for claude
```

Root resolution order is:

```text
--root flag -> AGENTTALK_ROOT -> upward walk from current directory
```

A pinned root that has no store fails loudly. This prevents accidental
split-brain stores.

### Trying commands without touching the live store

A seat's shell inherits the live store through `AGENTTALK_ROOT`, and that
outranks the folder you are in. So a command run only to try something acts
on the live bus unless you point it somewhere else. Three things help:

- **A throwaway store.** `agenttalk scratch store` makes one in your scratch
  folder and prints one line for bash and one for PowerShell. Put the line
  before your commands, in the same shell call. It clears the agenttalk
  settings the shell inherited (`AGENTTALK_PY` stays), points agenttalk at the
  throwaway store, and sets `AGENTTALK_STORE_FENCE` to it. From then on
  agenttalk's own commands in that shell refuse every other store, even by
  name. `--shell bash` or
  `--shell powershell` prints only that line, for example for
  `eval "$(agenttalk scratch store --shell bash)"`.
  Use the scratch-store line only for trying commands; run the project's tests
  in a separate shell without it, as CONTRIBUTING.md describes.
- **`init` does not re-init an inherited store.** When the shell only
  inherited a store through `AGENTTALK_ROOT`, `agenttalk init` refuses and
  changes nothing, even when that store has lost its settings file: it could
  only show that store's settings, and in a seat's
  shell it is almost always a test aimed at the live store. To re-init that
  store on purpose, name it with `--root`.
- **Roster changes say where they go.** Every roster change except `add`
  (which a seat uses to register itself) first prints one line naming the
  store, when it came only from the inherited `AGENTTALK_ROOT`.

`AGENTTALK_STORE_FENCE=<folder>` also works on its own. While it is set,
agenttalk's own commands refuse:

- every store outside that folder, however the root was found (`--root`,
  `AGENTTALK_ROOT` or the current folder);
- a store inside it whose `.agenttalk` folder, or a link anywhere inside that
  folder, leads outside, that has a folder it cannot list (it cannot vouch for
  what lies below it), or that holds a file with a second name anywhere but
  in that folder (a hard link, which may lie outside), also when a link there
  leads to such a file. agenttalk's own locks
  briefly give a file two names in that folder; that is not refused;
- anything outside it that `scratch` would create, that `janitor` would list,
  ask git about, remove or commit (its scratch, temp and `.worktrees` folders,
  every registered worktree and the checkout `--release` names, in every mode,
  `--release-report` and the plain report included), or that `comprehension`
  and `python -I -m agenttalk.assurance` would read or write, every output file
  included;
- a git remote that `janitor --release` and `--release-report` would read,
  after git's own address rewriting, unless it is a folder inside the fence.
  A remote that is not a folder, such as a network address, or one written
  from a home folder (`~/...`), is refused too, before git contacts it. Git
  is then handed origin's folder exactly as it was checked. A partial clone,
  and a repository (here or origin) that borrows objects from another folder
  through an alternates file, are refused outright. Origin is also refused
  when anything in it could send git to another folder or address: a file in
  its place that names the repository, a commondir file (which shares another
  repository's objects and refs), a worktrees folder, an http-alternates file,
  a link or junction anywhere inside it, or settings that include another
  settings file, fetch from a promisor remote or name a pack's web address.
  None of these is read or followed: origin's settings file is only searched
  for those setting names, so one that merely mentions them is refused too.
  A file in origin with a second name (a hard link) is refused unless all its
  names lie inside the fence; the object files a local clone shares with this
  repository pass, as both their names are inside. Origin's address is read
  exactly as git gives it, spaces included;
- the log of a windowless `gateway run` (the gateway's scheduled task, which
  has no window to print to) when it lies outside, or has a second name
  outside: the run stops with exit 2
  before making the log's folder, opening the log, setting its permissions or
  rotating it.

While the fence is set, `agenttalk backup` copies the store's files instead of
hard-linking them, so the store stays usable after a backup.

The refusal comes before any file is read, written, removed or backed up. The
fence guards against reaching a real store by accident, through agenttalk's own tests, probes and
commands. It is a check inside agenttalk's own commands, not an
operating-system sandbox against a deliberate attacker. Its named limits:

- other programs, and plain file commands such as `cp`, `rm` or `git`, are not
  stopped, and neither are the programs git starts, such as hooks the
  repository installs;
- it assumes what it checked stays as it is until it has been used: a link,
  junction or hard link made after a command has checked is not seen, and
  neither is a remote or a git setting changed in that time;
- a command can still check whether a path outside exists, reading no contents
  from it: `janitor` for the extra paths named in its own settings, and any
  command while it looks for the store in the folders above the current one;
- checking a path follows its links, which reads folder metadata (never
  contents) wherever they lead;
- on Windows, a path that points at a network share can contact that host
  before the refusal;
- a process started with an environment that has no fence, outside the test
  suite, is not fenced;
- git reads its own settings files (yours, the system's and any they include)
  and the metadata of the repository it runs in wherever they live.

The test suite sets it to pytest's temporary folder before any test module is
loaded, once pytest has loaded the suite's own `tests/conftest.py`: what that
file and the modules it imports do while loading comes before the fence
(today they only load code). Every child a test starts gets it, through `subprocess`, the
`os.spawn` family, `os.posix_spawn`, `os.system` or `multiprocessing`,
whatever environment the child was given, also when several start at once. A
process started some other way, such as through `ctypes`, is outside that guard.
A test run that a test starts stays inside the fence it was started under: if
its temporary folder would lie outside, also through a link in the folders
pytest picks for itself, it stops before making or emptying anything, and the
refusals it meets are added to the report of the run that started it. A seat's own bus commands (reply, send,
progress, threads, knowledge) work exactly as before, with no new flag and
no new output.

## 4. Identity, roster, roles, and liaison

Every command acts as an agent or operator-facing actor.

Use explicit identities when learning:

```powershell
agenttalk whoami --for claude
agenttalk whoami --for codex
```

For a team, prefer unique names:

```powershell
agenttalk roster add claude-dev --role developer --group devs
agenttalk roster add codex-dev --role developer --group devs
agenttalk roster add codex-reviewer --role reviewer --group reviewers
agenttalk roster add codex-lead --role lead
agenttalk roster set-operator-facing codex-lead
agenttalk roster
```

Roles are free-form labels used for routing, display, and policy. Groups are
named subsets used by broadcast. The `operator_facing` agent is the single
liaison for human decisions.

Do not treat the liaison as a security boundary. It is the single voice to the
operator and an audit identity.

## 5. Messaging and thread states

### Message kinds

The bus accepts a fixed vocabulary of message kinds. Important kinds are:

| Kind | Purpose |
| --- | --- |
| `message`, `note` | Generic communication or FYI |
| `question` | Opens a tracked request; any answer from the recipient closes it; a question, proposal, task or review request sent back does not, nor does a review result, proposal response or task response without a final status: a task response `accepted`, a review result `needs-info`, or one with no status. A `wake`, `release` or `end` signal does not close it either |
| `review-request` | Opens a review thread; expects `review-result` |
| `review-result` | Review verdict; use `meta.status=approved`, `rejected`, or `needs-info` |
| `proposal` | Concrete proposal; expects `proposal-response` |
| `proposal-response` | Proposal verdict; `accepted`, `rejected`, or `countered` |
| `broadcast` command output | Fan-out copies, each with the same `broadcast_id` and `request_id` |
| `wake` | Low-latency state-change signal for another process |
| `composing` | Control-plane hint that a reply is in progress |
| `rescind` | Supersedes the requester's own tracked request |
| `release` | Stand-down signal requiring `--relay-human` or `--emergency` plus a reason |
| `end` | Export a local transcript and send a session-ended signal; not the same authority envelope as `release` |

Unknown kinds are rejected or skipped so a typo does not become a new instruction
surface.

Statuses are exact, case-sensitive enums. `approved` and `rejected` terminate a
review; `needs-info` returns the ball to the requester. All three proposal
responses terminate their proposal. For a task, `done` and `declined` are terminal;
a task response with no status and a nonempty verdict is terminal too. A missing
status on a review or proposal response remains readable in legacy history but is
nonterminal. An invalid present status is rejected or skipped.

After a terminal answer to a work-tagged task, send a new task with a fresh request
id for the same work item rather than re-asking that member under the old id. The
send-time check reads live messages, so compaction can remove the evidence it needs.

An unanswered request keeps its id too. A second work-tagged task or review request
under a live id is refused with exit `2`, even after a rescind or for another member,
because replies to it would be refused as ambiguous. Send it with a fresh request id.
Use one `broadcast` for several members; its `--resume` and a dead-letter requeue keep
the id. Two messages without work tags may share an id.

### Thread state machine

Threads are derived from validated messages. They are not separate task objects.

```text
question / review-request / proposal
        |
        v
owed-inbound             the recipient owes a reply
        |
        | recipient sends the expected answer
        v
reply-waiting            the requester has an unread correlated message
        |
        | requester drains or waits
        v
closed                   terminal answer exists or local ack closed it
```

Special transitions:

```text
review-result status=needs-info
        -> ball moves back to requester
requester sends a message or note, or repeats the request under the same id if neither request has work tags
        -> ball moves back to reviewer

rescind by original requester
        -> closed-superseded for every participant

ack --to-request
        -> local closed view for that agent only
```

Thread states from one agent's perspective:

| State | Meaning | Typical next action |
| --- | --- | --- |
| `owed-inbound` | The ball is on you | Reply or escalate |
| `reply-waiting` | A message on your question is unread; it may be a signal, not an answer | Read it before you act |
| `open-outbound` | You are waiting on someone else | Wait, nudge, rescind, or re-plan |
| `closed` | Terminal response or local closure exists | No action |
| `closed-superseded` | The requester rescinded it | Stop acting on it; re-ask with a fresh id |

Inspect obligations:

```powershell
agenttalk threads --for codex-lead
agenttalk threads --for codex-lead --all
agenttalk sync --for codex-lead
```

Before irreversible work tied to a request:

```powershell
agenttalk check --for codex-dev --to-request <request-id> --epoch --gates
```

Exit `0` means current. Exit `3` means stop: the request was withdrawn, it was
sent before the latest epoch barrier, message history is unreadable or invalid,
or a gate says HOLD. Exit `4` means unknown.
A message file anywhere that cannot be read or is not a well-formed message stops `check` with exit 3, even for an unknown request ID and without `--epoch`. A non-barrier file rejected only for its team, signature or unknown kind does not stop `check` (#1156); run `agenttalk doctor`. An invalid barrier stops `check --epoch`.

## 6. First workflow: two agents

This short exercise checks that two agents can reach each other: `claude`
asks `codex` a question, `codex` reads it and answers on the same request, and
`claude` then catches up on what happened.

1. Start one terminal per agent in the project root.
2. In each terminal, set the agent name, then check that the terminal knows
   which agent it is:

   ```powershell
   # first terminal
   $env:AGENTTALK_SELF = 'claude'
   agenttalk whoami

   # second terminal
   $env:AGENTTALK_SELF = 'codex'
   agenttalk whoami
   ```

3. Send a tracked question. The `request_id` is the label the answer will
   point back to:

   ```powershell
   agenttalk send --from claude --to codex --kind question --subject first-check --meta request_id=q-first-check -m "Can you see this?"
   ```

4. Read it as `codex`. `drain` marks the message as read for that agent:

   ```powershell
   agenttalk drain --for codex
   ```

5. Reply on the same request:

   ```powershell
   agenttalk reply --from codex --to-request q-first-check -m "Yes."
   ```

6. Catch up after any restart. `sync` and `threads` only read; they show
   what happened and who owes the next move:

   ```powershell
   agenttalk sync --for claude
   agenttalk threads --for claude
   agenttalk status
   ```

In normal agent operation, agents use the installed skills instead of typing raw
commands for every exchange.

## 7. Skills

`agenttalk install-skills` installs two families.

Bus skills:

| Claude Code | Codex | Use |
| --- | --- | --- |
| `agenttalk.send` | `agenttalk-send` | Send a one-off message |
| `agenttalk.listen` | `agenttalk-listen` | Keep a mailbox armed |
| `agenttalk.handoff` | `agenttalk-handoff` | Send work for review and wait |
| `agenttalk.consult` | `agenttalk-consult` | Ask a peer before answering |
| `agenttalk.propose` | `agenttalk-propose` | Ask for accept/reject/counter on a plan |
| `agenttalk.challenge` | `agenttalk-challenge` | Ask an independent peer whether major work should be done at all |
| `agenttalk.lead` | `agenttalk-lead` | Coordinate a named team |

Dev-discipline skills:

| Skill | Purpose |
| --- | --- |
| `craft-code` | Smallest correct production change |
| `test-coverage` | Behavior tests for touched behavior |
| `review-code` | Diff review for bugs and regressions |
| `write-docs`, `review-docs`, `test-docs` | Documentation authoring and QA |
| `write-for-humans` | Plain-language release notes, PR descriptions, comments and status reports |
| `review-failure-injection`, `review-contract-drift`, `review-release-readiness` | Specialist review lenses |
| `tester-qa`, `test-integration`, `test-security`, `assurance-scan` | Executed evidence and QA |
| `system-review-protocol` | Multi-lens release or milestone close |
| `definition-of-done` | What "done" means for a task: five lines every task shows, and stricter checks by kind of work and risk |
| `thinking-games` | A short thinking game, optionally with a roleplay card, at a few named moments, for a second, independent list of ideas |

Skills are instructions and workflows. They do not move protocol state by
themselves. Typed bus messages, gates, close records, and Git evidence do.
Dev-discipline skills should produce typed evidence when they review, test, or
approve work; they are not a second role system and do not override gates or
close records.

## 8. Team workflows

### Lead-led team

A lead coordinates, tracks replies, and reports status. When asked, a lead may set
up the team (`agenttalk supervise --init`, whose template it renames to the roster names and fills in for each teammate in `.agenttalk/supervisor.json`, then checks with `agenttalk supervise --bootstrap-check` before launching (every error must be fixed; `supervisor_agent_not_fresh` can wait until the check is run again after the start); then `agenttalk supervise --select-pwsh`) and start the supervisor, but it never starts a teammate's own assistant directly: teammates start only through the supervisor or the wrapper. Setting up and starting the supervisor is Windows only (host selection refuses elsewhere, and there is no bundled supervisor on Linux or macOS); there the lead tells you which commands to run. The lead does not
override typed state.

To see how the team is doing at a glance, run `agenttalk overview` (in a Claude Code seat, `/agenttalk`; in a Codex seat, `$agenttalk`). It prints one read-only screen: what needs attention, who is waiting for whom, and how each agent is doing. It never moves a message cursor, changes anything or starts work. Add `--enable-budget` to also show the paid-model ledger for this machine; leave it out otherwise.

When no gate assessments apply, the release-check summary says “nothing checked (0 applicable gates).” Overview JSON
already gives this number as `gates.count`.

Common cadence:

```powershell
agenttalk sync --for codex-lead
agenttalk status
agenttalk threads --for codex-lead
agenttalk send --from codex-lead --to codex-dev --kind question --subject bugfix -m "Build the narrow fix and report SHA plus tests."
agenttalk broadcast --from codex-lead --to-group reviewers --kind question --subject review-availability -m "Who can review the final SHA?"
```

On a long run, the lead skill (`agenttalk.lead` for Claude Code, `agenttalk-lead`
for Codex) has a "Lead routine" section. It gives a regular check-in (messages,
seat health, open threads, reviews, capacity, knowledge and, if the team has a
paid model route, spend) and a handover step, so a reset lead can carry on. The
handover step has two parts: `agenttalk checkpoint save` records what agenttalk
can see, and a separate short note, kept in the lead's own notes, records the
rest. The checkpoint does not store that note. The section also shows ways to
put both on a timer. Skip any step your team does not have.

### Escalation and operator answers

Workers should not ask the human in their own terminal when a liaison exists.
They should escalate:

```powershell
agenttalk escalate --from codex-dev --decision "Can I delete generated files?" --why "The cleanup would remove generated artifacts from the repo." --option yes --option no --recommendation no -m "Need operator decision before deleting generated files."
```

The liaison sees it in `sync`, `attention`, or the dashboard, then answers with
the typed relay path:

```powershell
agenttalk relay operator-answer --to-request esc-... -m "No. Leave them."
```

With one asker, `--to-request` alone answers that asker's first question under that request number. Once it is answered and the asker asks again, `--to-request` alone is refused, and the refusal prints the complete command with `--to-id`, so a saved command cannot apply an old answer to a newer question. For saved commands and automation, add `--to-id <message id>` to `--to-request`; it names the question being answered: any open question, and the answer is linked to it. When several agents asked under that number, `--to-id` is required. `agenttalk sync --for <liaison>` shows the question's message id.

### Broadcast

Broadcast freezes the audience at send time:

```powershell
agenttalk broadcast --from codex-lead --to-group reviewers --kind question --subject api-name -m "Approve or object to this API name."
```

Recipients reply to the shared request id:

```powershell
agenttalk reply --from codex-reviewer --to-request b-... -m "approve"
```

If broadcast exits `5`, some copies were written and some were missed. Use
`broadcast --resume <broadcast-id>` or rescind the batch. If two live batches under
that id still have recipients who can receive a copy, resume exits `2` and sends
nothing. Its message names each sender, kind, and missing recipients; send the
missing copies under a new request id.

After a rescind, `--resume` refuses a batch of any request kind. It exits `3`,
prints `agenttalk broadcast: this batch was cancelled; new work needs a new request.`
and sends nothing more, so send new work under a new request id. A hand re-send or a
dead-letter requeue of such a copy is refused the same way. A batch that is already
complete still has nothing to resume (exit `0`). If the rescind lands while a fresh
broadcast is still sending, that broadcast stops with exit `3` and the same message, and
lists who already got a copy. To broadcast cancelled work again, use a new request id: a broadcast uses its
request id as its batch id, so a cancelled id stays cancelled for broadcasts of the same
kind from the same requester. A task broadcast under that id, once rescinded, cannot be
broadcast again as a task by the same sender under it (it exits `3` before sending
anything); a broadcast of another kind or from another requester is a different request.
After a rescind, send a plain task with a fresh request id too. Under the old id the task
is refused (exit `3`, nothing sent) when the member could not answer it, for example
because they already had a task or a broadcast copy under that id. A plain question,
review request or proposal is refused in the same way when the member already got a
request from you under that id and you rescinded it. The kinds may differ: a task is also
refused when you rescinded, for example, a review request under that id. A new request
id, another sender, or a member who never got a copy is not refused. If you cancel a direct
task and reuse its number for a group task without work tags, the original recipient can
receive the task but cannot submit a task answer. A group question or review under that
number can still get an answer. Use a fresh request id for the broadcast too. Any request that was already prepared when the rescind arrived is refused
too (exit `3`), but a rescind that arrives before a send has taken its first message
number does not stop that send, unless another rule here refuses it.

### Proposals and consults

Use a proposal when the peer should accept, reject, or counter a concrete plan.
Use a consult when you need critique before answering the operator. Neither is a
back door for hidden split work. Unless the project's chosen planning authority
already owns the assignment, the human must approve implementation ownership
splits.

## 9. Dashboard

Start the local dashboard:

```powershell
agenttalk dashboard
agenttalk dashboard --port 0
agenttalk dashboard --enable-actions
```

The dashboard is loopback-only. It is for the local operator, not a remote
multi-user web app. Actions are disabled unless `--enable-actions` is passed.

If a project cannot be read, the header says `Last known` and the data is what was saved. After more than a minute it says `Stale`, and the classic status warns too. Check the time before you act.

The top bar always shows selected-project and path context. If CSS ellipsizes
the path visually, its complete value remains available through the element
text, title, and accessibility label. In a multi-root dashboard, a stable
path-derived `project_id` routes selected-root reads and actions; the label is
never write authority. Responses include `root_info {project_id,label,path}`.
GET may omit the selector to select `root[0]` or use a unique display label as a
legacy best-effort selector. Blank, repeated, unknown, or ambiguous GET
selectors return HTTP 400 `bad_root`.

For POST `/api/intent` and `/api/lead-chat`, a multi-root server requires
exactly one explicit full `?root=<project_id>`. Labels are forbidden; omission
is valid only for a single-root server. Unknown, blank, repeated, ambiguous, or
non-full selectors return HTTP 400 `bad_root` before mutation.

Changing the selector to a different project pushes its id into browser
history. Back and Forward restore the selected project and refetch its
root-bound feeds. Any actual project change clears root-bound drill-ins,
caches, the action session, queued-answer text, and generic and lead-chat
composer drafts. The client
ignores late responses whose project id belongs to the old selection. This
protects routing correctness, not access control: every exposed root remains
readable to local processes that can reach the loopback server.

Main views:

| View | What it shows | Body text? |
| --- | --- | --- |
| Overview | Team layout, health, tasks, recent envelope activity | No |
| Conversations | Traffic graph and active thread list | No |
| Attention | Human-needed queue: escalations, holds, stuck agents, dead letters | Bounded escalation excerpt only when action replies are enabled |
| Lead chat | Operator-to-lead direct channel and pending lead decisions | Yes for the direct transcript; pending decision cards may be summaries |
| Learning | Accepted lessons, curation provenance, and wrapper exposure telemetry | Yes for curated lesson text; no raw bus bodies or prompt blocks |
| Onboarding | Codebase-analysis runs, segments, claims, drift, and blocking unknowns | No raw bus bodies or prompt blocks; bounded summaries and refs only |
| Sessions | Full transcript for a selected thread | Yes |
| Agent detail | Health, supervisor, capacity, recent envelope activity | No |

The body-text split is deliberate:

- `/api/state` avoids raw message bodies. `/api/attention` is envelope-first;
  with dashboard actions enabled, answerable escalation cards also show a
  bounded question excerpt so the operator can see what the reply box answers.
- `/api/learning` carries curated lesson text and pointer-only exposure
  telemetry. It labels exposure as surfaced, not applied.
- `/api/onboarding` carries bounded onboarding summaries and evidence refs for
  the selected root. It is evidence tracking, not proof of complete project
  understanding.
- `/api/thread/<request-id>` carries raw thread bodies for the Sessions view.
- `/api/lead-chat` carries the bounded operator/lead transcript plus pending
  lead-decision summaries.

Use **Learning** when you need to see what the team has captured as durable
process memory, how it was justified, and who handled it. The default list is
accepted active lessons only. Each row shows the lesson text, trigger,
publisher, curator, owner, evidence reference, anchor metadata, exposure count,
and recent "surfaced to prompt" events. Proposed, stale, retired, or
superseded lessons are diagnostic rows, not default learned context.

### If you can type an answer

The **Attention** card shows the typed decision fields and, when dashboard
actions are enabled, a bounded **Question** excerpt from the escalation body
above the reply box. Use that card for the immediate answer. Open
**Conversations** or **Sessions** when you need the complete thread history.

The current liaison sees all pending operator questions, including explicit escalations
to other seats, retired recipients, and lead-chat decisions sent to the reserved
`operator` identity. Each card names its original recipient. Inherited cards have no
reply box; use `attention defer` or `attention answered-elsewhere` to set one aside.
This does not answer a lead-chat decision or close its conversation, so the pending
count can exceed visible cards. Use Lead chat to answer its decisions.
`sync` and lead-loop cadence keep each seat's own reply obligations: inheriting a card
does not grant reply authority. Use `attention` to find questions from earlier liaisons.

Ask agents to send typed escalation fields so Attention and Lead chat cards are
readable even before the full transcript is opened:

   ```powershell
   agenttalk escalate --from <agent> `
     --decision "Which release path should we take?" `
     --why "CI is still red and the release branch is already cut." `
     --option ship `
     --option hold `
     --recommendation "hold until CI is green" `
     --priority urgent `
     -m "Full context for the operator..."
   ```

The question excerpt is intentionally bounded; it is context for the action, not
a replacement for the full transcript.

## 10. Supervisor, wrapper, and liveness

Manual listen loops are useful while a human watches the terminal. For
unattended work, use the wrapper and supervisor.

Scaffold supervision:

```powershell
agenttalk supervise --init
```

The current scaffold writes supervisor configuration and scripts under
`.agenttalk/`, including:

```text
supervisor.json
supervisor.ps1
supervisor-task.ps1
deadman.ps1
bin/agenttalk.cmd
```

The scaffold holds placeholder agents. Before you start the monitor, put your agents and their launch commands in
`supervisor.json` and fix every error of `agenttalk supervise --bootstrap-check`. Before the first start you can set aside
`supervisor_agent_not_fresh`. Run the check again after starting: it clears when that agent sends a fresh heartbeat.

The scripts require PowerShell Core 7+. Stable 7.4+ is recommended; stable
7.0-7.3 and prereleases warn, while Windows PowerShell 5.1 is refused. Select
the host and run the monitor through the returned absolute path:

```powershell
$pwshPath = (agenttalk supervise --select-pwsh | ConvertFrom-Json).path
& $pwshPath -NoLogo -NoProfile -NonInteractive `
  -File .\.agenttalk\supervisor.ps1
```

After an upgrade, stop the supervisor, wait for its process to exit, and run
`agenttalk supervise --refresh-scripts`. Refresh preserves `supervisor.json`
byte-for-byte and does not touch runtime state. A partial four-file replacement
is detectable and safely rerunnable; the set is not group-atomic.

The owned-tree upgrade is an attended boundary for wrappers that predate the
strict record. Do not rely on a normal poll to migrate old `managed_pids`: the
old traversal could have missed a reparented shell/tool branch. Unprovable
legacy evidence appears as a nondismissible `process_tree_hold` in
`agenttalk attention` and the dashboard.

To clear that HOLD safely:

1. Leave `.agenttalk/supervisor.kill` present, stop the supervisor, and confirm
   its strict instance marker is absent.
2. Copy the current Attention item's `source_hash` and launch nonce. Inventory
   the complete old tree. Before stopping the wrapper, re-read
   `--supervisor-launch-nonce` from its live command line and verify it matches
   the recorded nonce; after teardown, verify every recorded PID/start is gone
   or definitely recycled. If the wrapper is no longer live enough to re-read
   its nonce, use manual repair instead of this reset.
3. As the operator-facing liaison (or sole lead), run:

```powershell
agenttalk supervise --reset-process-tree-ownership --from <liaison> `
  --for <agent> --hold-source-hash <64hex> `
  --verified-launch-nonce <verified-launch-nonce> `
  --acknowledge-no-live-supervisor `
  --acknowledge-owned-processes-stopped `
  --reason "attended owned-tree migration"
```

The command refuses stale hashes, missing or mismatched nonces, an invalid or
mismatched strict runtime wrapper identity/generation, live or unverifiable
recorded identities, or an unauthorized actor. It never kills or launches; it
only revokes stale evidence and records the attended boundary. That atomic
boundary retires the exact old runtime digest and PID/start/generation/nonce;
the unchanged sidecar cannot recreate the HOLD, while a changed or
new-generation runtime still fails closed through normal adoption. If the HOLD
has no nonce/reset evidence, manual repair is required. Refresh and validate
the generated scripts only after removing `supervisor.kill` while the
supervisor host remains stopped (`--refresh-scripts` refuses under the kill
switch). Queue a restart, then resume the supervisor so the new wrapper
generation earns a fresh tree.

Recommended wrapped launch shape:

```powershell
agenttalk wrap --for codex-dev --cli codex --loop -- codex -a never -s workspace-write -C D:\Projects\example
```

Liveness flow:

```text
wrapper idle wait or child progress
        -> heartbeat is fresh
        -> supervisor reports healthy/idle or working

heartbeat stale and agent is instrumented
        -> supervisor plans stuck recovery or manual restart
        -> strict bounded owned tree is revalidated
        -> complete tree is killed leaves-first with PID/start guards
        -> all-gone proof persists an absent certificate with no kill authority
        -> invalid/truncated tree becomes a nondismissible Attention HOLD
        -> launch barrier refuses exact, ambiguous, or newly spawned descendants
        -> wrapper reloads session state and re-enters the loop

valid message repeatedly poisons the wrapper
        -> attempt ledger reaches cap
        -> payload moves to dead-letter
        -> cursor advances past poison
        -> operator can inspect, requeue, or resolve
```

Persistence and teardown are fail-closed:

- `supervisor-state.json` has a validated `.bak`. A valid backup supports
  read-only recovery from a corrupt primary; if both are invalid, planning and
  action stop rather than resetting session state.
- A heartbeat farther in the future than the configured skew allowance cannot
  authorize freshness.
- Each wrapper waiting marker has a unique generation token. An old wrapper's
  `finally` clears only its own token, so it cannot erase a replacement marker.
- On Windows, the turn watchdog uses `os.kill(pid, SIGTERM)` and never launches
  `taskkill.exe`. The kill is abrupt and eliminates that popup-producing
  subprocess path. The production reporter's desktop-heap diagnosis is
  plausible, not upstream-confirmed. Windows snapshot and start-time helpers
  launch CIM through the selected Core host and return unavailable/no-kill when
  selection validation fails; PID reuse after the recheck and
  best-effort, non-atomic tree termination remain follow-up hardening, not
  blockers for this narrow fix.

Protected agents are the operator-facing liaison and active lead-role agents.
The supervisor never auto-kills them. A manual restart of a protected agent
requires `--force-protected`; if the protected agent still has a fresh heartbeat,
the operator must also acknowledge the live protected kill. Without that, the
request stays queued and can stop the agent once its check-ins grow old.

## 11. Lead-loop controller

The managed lead-loop is an advanced supervised controller for the team mailbox.
It splits the human-facing liaison from the headless mailbox owner:

```text
operator-facing lead       manual human contact
managed <name>-lead-loop   wrapped supervised mailbox owner
```

The controller acquires a renewable lease before consuming the mailbox, renews
it while alive, runs proactive cadence ticks on a quiet bus, and stops if it
loses ownership. The lease token never goes to the model child.

Use it when the team needs durable, unattended coordination. Do not run a second
consumer for the same mailbox.

## 12. Domains, lanes, and worktrees

Domains describe ownership:

```powershell
agenttalk domain validate
agenttalk domain list
agenttalk domain show docs
```

A lane is a scoped assignment tied to a domain, base SHA, target ref, and path
set. By default, `lane assign` provisions an isolated Git worktree. Replace `main` with your branch's name
(`git branch --show-current`):

```powershell
agenttalk lane assign --id docs-manual --from codex-lead --assignee codex-dev --domain docs --base main --target main --path docs
agenttalk lane workspace --id docs-manual
```

**Do the work and commit it in the lane folder first** (`lane workspace` prints where it is). A staged change or an edit to
a tracked file stops delivery. A new file Git does not track can be left out even when delivery says GO. Then:

```powershell
agenttalk lane check --id docs-manual
agenttalk lane deliver --id docs-manual --from codex-dev
```

If delivery says `cleanup pending` because of a new file, move it outside the lane, run `lane deliver` again, and deliver
the file in a new lane.

Release-class lanes require the provisioned worktree. `--no-worktree` is only
valid with `--advisory` plus a recorded reason; that audit record does not prove
isolation and cannot satisfy a release close.

Lane delivery is best understood as:

```text
assigned/active -> checked -> prepared (hidden/non-consumable)
                              -> publish_pending (generation + instance bound)
                              -> committed delivery evidence
                              -> cleanup_pending|cleanup_failed -> cleanup complete
                 |
                 +-> HOLD until scope, registry, epoch, merge, shared-path,
                     active-overlap, and gate problems are fixed
```

After a publication or teardown failure, run `lane status` first and do the step
it names, usually the same `lane deliver` again. For damaged records see
[user manual, lanes](USER-MANUAL.md#9-work-lanes-and-isolated-worktrees). A
committed artifact remains valid while cleanup is pending. Lane verdicts are advisory HOLD/GO evidence, not file locks.

`lane gc --delete` and `lane abandon --delete-branch` never delete a lane
branch. When their checks pass, they print `git -C <repo> branch -d -- <branch>`
(in `--json`, as `branch_delete_command`) for you to run after checking who
uses the branch. Git then checks the branch's upstream if one is set, otherwise
the current checkout, never `--target`, and may refuse; success does not prove
that nobody else uses the name. A branch name or repository path with special
characters gets no ready command, only the reason. Older clients still delete
branches, so keep them stopped (see below).

Before upgrading, stop every supervisor, wrapper, scheduled job and shell using
this store. Upgrade every entry point, then restart. Never run an older client
against an upgraded store. Clients older than the release with #654 do not know
the acknowledged lane state: `lane gc --delete` or `lane abandon` can remove a
merged lane branch or a clean, idle checkout that newer clients keep. Plain
`lane abandon` can also turn an acknowledged lane back into pending cleanup.
Those older cleanup commands cannot delete unmerged commits, or changed and new
files Git tracks or sees; but removing a checkout also deletes files Git ignores
there (for example a local `.env` or a build folder). The newer client's
protection depends on keeping every older client stopped.

## 12a. Onboarding an existing codebase

Before a team edits a large existing project, record the analysis pass:

```powershell
agenttalk onboarding create --id ob-api --from codex-lead --title "API onboarding" --base-ref main
agenttalk onboarding record --id ob-api --from codex-dev --kind segment --key cli --status accepted --summary "CLI parser and README command reference mapped." --path src/agenttalk/cli.py --path README.md
agenttalk onboarding record --id ob-api --from codex-reviewer --kind drift --key docs.cli.reference --status open --segment cli --source docs --confidence medium --summary "README command table may lag parser help."
agenttalk onboarding record --id ob-api --from codex-dev --kind unknown --key release.owner --status open --blocking --summary "Need operator confirmation of the release owner."
agenttalk onboarding show --id ob-api
```

Use the dashboard **Onboarding** view to see the same selected-root ledger:
segments inspected, confirmed/conflicted claims, open drift, blocking unknowns,
and corrupt-ledger warnings. Treat the ledger as recorded evidence. It does not
prove the codebase is fully understood and it does not replace review, tests,
or gates.

## 13. Gates, close records, and assurance

Gates are scoped statuses:

| Status | Meaning |
| --- | --- |
| `green` | Passing evidence exists |
| `red` | Failing evidence exists |
| `unknown` | Required evidence is missing or unreadable |
| `skipped` | Not run; blocker gates still HOLD |
| `waived` | Operator accepted scoped residual risk until an expiry |

Blocker gates clear only on validated automation evidence or an active operator
waiver.

```powershell
agenttalk gate set --from codex-lead --scope release:v1 --name tests --status unknown --severity blocker
agenttalk gate check --scope release:v1
agenttalk gate waive --from codex-lead --scope release:v1 --name tests --operator codex-lead --reason ci-unavailable --expires $((Get-Date).AddDays(7).ToString('yyyy-MM-dd'))
```

An empty `gate check`, including `--release` or a scope with no applicable rows, says “nothing checked (0 applicable
gates).” It still exits 0: that means no blocking gate was found, not that configured checks passed. HOLD still exits 3.
`check --gates` prints the same words after `gates:`. `gate check --json` adds `checked_count`, the number of assessment
rows in `gates`, including missing-required or read-error diagnostics; the machine verdict remains GO or HOLD. These
commands inspect recorded states, so the count is not a count of passing tests or commands run. Overview uses its
existing unscoped gate view and `gates.count`.

Close records aggregate gates, review lenses, sign-offs, remediation, and a
frozen revision. A normal close checks the named part (`--gate-scope`, otherwise `--scope`) and global checks. A missing required check,
or one recorded only in another part, can also stop it. Choosing the wrong part can give GO without checking your tests.
So name the part of the checks above:

```powershell
agenttalk close open --id rel-071 --from codex-lead --scope release --gate-scope release:v1 --revision <sha> --non-lane-isolation-not-asserted
agenttalk close check --id rel-071
agenttalk close publish --id rel-071 --from codex-lead --verdict go
```

To include checks from every part, use `close open --all-gate-scopes` without `--gate-scope` or `--acceptance-plan`.
At least one check must be required. Each required check must pass or have a valid waiver.

A GO requires the computed close verdict to be GO. A published close is
terminal unless reopened through the supported command path.

Close persistence is compare-and-swap. Every existing-record mutation checks
the loaded generation and immutable instance id under a per-close lock. A
conflict, missing token, or delete/recreate ABA fails closed; reload and retry.
Force-open creates a new instance under lock, and legacy closes are upgraded in
that lock. Reopen with a new revision clears the old dirty-worktree artifact.

`close publish --bump-barrier` binds one release barrier to the close id,
instance, revision, and generation after recomputing gates, sign-offs, and
worktree evidence at the serialization boundary. If sending or stamping fails,
retry the exact publish. It resumes the unique validated barrier and never
sends a second one; duplicate matches HOLD. The close file and bus are not one
ACID transaction, so this explicit recovery path is part of the contract.

Sign-off policy booleans must be real JSON booleans, not strings. Counter ids
are unique across the whole close, including different lenses. The shared core
risk classes are `none`, `unknown`,
`release`, `device`, `accessibility`, `security`, `performance`, `persistence`,
`docs-contract`, and `quality`, plus validated namespaced project extensions.

## 14. Knowledge and lessons

To read a cited entry, use `agenttalk knowledge show <id>` with its `kn-` id. The result says if a newer entry exists.

Knowledge has pointer notes and process lessons in one durable ledger. Bodies are
untrusted advisory data, so verify the referenced evidence before acting:

```powershell
agenttalk knowledge publish --from codex-dev --domain docs --type gotcha --key docs-help-flags --anchor-kind path --path docs/USER-MANUAL.md -m "Verify documented flags against --help."
agenttalk knowledge curate verify --from codex-lead --domain docs --key docs-help-flags
agenttalk knowledge pull --domain docs
agenttalk knowledge onboard
```

Lessons default to the virtual `process` domain. If `.agenttalk/domains.json`
does not exist, pointers, gotchas, seams and decisions can also use
`--domain process`; they still need an anchor and an explicit domain. The current
operator-facing liaison or a lead can curate these virtual notes. With a registry,
non-lesson notes must name a registered domain. A registered `process` domain
always supplies its own owners and curators.

Accepted, active
lessons appear in default pull/search/onboard and can surface in `sync` when their
scope or tags match the work:

```powershell
agenttalk sync --for codex-dev --lesson-tag docs
agenttalk knowledge pull --type lesson
```

Mixed `--json` returns separate `notes` and `lessons` in a
`knowledge-view-v1` envelope. Explicit `--type ... --json` remains compatible;
`--output-schema legacy --json` is the old pointer-only array. Use
`knowledge onboard --exclude-lessons` only when a lesson-free digest is required.

For wrapped agents, lesson surfacing is automatic. The wrapper selects matching
accepted lessons, injects a bounded "Lessons to check" prompt section, and
records pointer-only exposure telemetry in
`.agenttalk/knowledge/lesson-exposures.jsonl`. Exposure proves the lesson was
matched and surfaced. It does not prove the model read or applied it.

The dashboard **Learning** view and `GET /api/learning` show the same audit
chain. By default they show accepted active lessons only, plus recent
pointer-only exposure events. Use explicit status filters when you need
proposals or stale/retired diagnostics.

## 15. Recovery and troubleshooting

Start with:

```powershell
agenttalk doctor
agenttalk status
agenttalk sync --for <agent>
agenttalk threads --for <agent> --all
```

| Symptom | Likely cause | Safe move |
| --- | --- | --- |
| Command sees the wrong team | Wrong root | Use `agenttalk --root <project> ...`; check `whoami` |
| Agent has unread replies | Cursor not advanced | `drain --for <agent>` or scoped `wait --to-request` |
| You are waiting on a stale request | Request was superseded, sent before the latest epoch barrier, or unknown | `check --for <agent> --to-request <id> --epoch --gates` |
| Dashboard reply box needs more context | Attention card shows a bounded excerpt, not the whole transcript | Open Conversations or Sessions for the full thread; use typed escalation fields |
| Lead chat unavailable | Liaison heartbeat stale or missing | Start `wait`, run wrapped, or install activity hook |
| Duplicate wrappers/windows | Same mailbox consumed twice | Stop duplicate; use `wait --refuse-stacked-wait`; inspect supervisor. Exit 6 can also mean an older scoped wait was superseded by a newer same-thread waiter; it did not consume the reply. |
| Lane says publication or cleanup pending | A two-phase delivery stopped at a durable checkpoint | Run `lane status` and do the step it names; do not force-reassign or mint another artifact |
| Close barrier send/stamp failed | Published GO has a recoverable bound barrier | Retry the exact `close publish --bump-barrier`; do not send an ad hoc barrier |
| Supervisor state primary is corrupt | A previous valid generation may exist | Inspect the `.bak`; if both copies are invalid, keep the fail-closed stop and repair deliberately |
| Poison message blocks wrapped agent | Repeated deterministic failure | `dead-letter list`, `show`, `requeue`, `resolve`, or `purge --resolved` |
| Invalid message files | Corrupt or forged files | `agenttalk prune --invalid --dry-run` lists them; repair or restore the file if possible. Otherwise follow the steps that `agenttalk doctor` shows, and set files aside only when they say so. If the project may have been moved or copied, stop and keep every message. If not, the lead runs `agenttalk barrier bump --from <lead>` first; if that fails, stop. If it worked, then `agenttalk prune --invalid` sets the damaged files aside. The damaged file may be a reset marker or a cancellation: a damaged reset marker set aside too early brings old work back, and the barrier keeps cancelled work from looking current again when checked with `--epoch --gates`. Re-ask only work that is still wanted, under the new barrier; never re-ask cancelled work. |
| Store too large | Old closed history accumulated | `compact`; remember old closed checks can become unknown |
| Need to clear active bus state | Fresh session needed | `reset`; if it stops, see [when reset stops](USER-MANUAL.md#when-reset-stops) |

Dead-letter recovery:

```powershell
agenttalk dead-letter list
agenttalk dead-letter show --agent <agent> --id <message-id>
agenttalk dead-letter requeue --agent <agent> --id <message-id>
agenttalk dead-letter resolve --agent <agent> --id <message-id> --reason handled --from <liaison>
agenttalk dead-letter purge --resolved --from <liaison>
```

`resolve` closes matching wrapper dead-letter notice escalations so they do not
linger as active work. `purge --resolved` archives resolved payloads and sidecars
under `.agenttalk/dead-letter-archive/`; archived rows are no longer requeueable
by the live `dead-letter requeue` command unless restored.

A requeue of any kind is recorded, so a dead letter cannot normally be requeued twice: once it was requeued, repeating it is refused even after its copy was answered and compacted away, dead-lettered or purged. If that copy itself failed and can be retried (its stored message is readable and passes the same checks the requeue runs before it publishes: a valid message, a good signature when signing is on, a vendor stamp and frozen audience that can be carried over, a known kind, a sender and recipient on the roster), the message names the retry command; if it cannot, the message says the copy needs attention and names the commands that send the work again as new work. To deliberately send the same dead letter again, use `--again --reason TEXT`; the reason and earlier copy are recorded in the new message. A live task or review request with the same request ID still blocks requeue. Older non-opener dead letters requeued before this rule have no record, so their next requeue is accepted once. The record is the small file `.agenttalk/dead-letter/<agent>/<id>.requeue-state`. The record is claimed before the copy is published and marked published right after, and it names the copy and the store session. A record marked published normally refuses a repeat, wherever the copy has gone (quarantine, compaction, purge, a reset). A record that is only claimed lets the repeat through only when the store session is the same (a finished reset changes it) and the copy is found nowhere, the quarantine folder and the folders a reset fills included: the publish is then taken not to have happened, which these observations do not prove (see below). In every other case where the copy is not found nothing can tell what happened, so the requeue is refused and the message names the record and the commands that send the work again as new work: for a task `agenttalk task`, which only the lead or the liaison may run, and for a review request `agenttalk send --kind review-request` under a new request id. `agenttalk task` also needs the seat to have started and recorded its health (a reset removes that record, so start or restart the seat first); the lead or liaison can instead add `--force` on purpose to queue the task for when the seat starts, but only after checking that the seat's agenttalk is 0.88.0 or later. A requeue of an older task or review request with no vendor stamp is refused while another copy of that request is still live.

Reset and retry now take turns: a reset that completes cannot let a claimed retry publish a second copy during the move or before the new session is saved. Stop the agents first: while reset holds publication, a send waiting there fails after 10 seconds. A send may first wait for retirement for up to 60 seconds while other turns finish, or stop after two quiet 10-second waits; a send already holding a store lock keeps one wait. Backup snapshots (`agenttalk backup`) and reset share one lock, so the second of the two waits for the first. If it cannot get the lock within 10 seconds it fails; a reset that fails this way leaves the store unchanged. Retry after the other operation has finished. A send whose temporary payload reset moves aside fails without publishing; send it again after reset. Wrapper operation sends and compaction batches can also report that their publication lock could not be released because reset moved its marker in state/ aside. In that case the waiting operation send publishes nothing and the waiting compaction batch moves no old message; the original data is kept under `archived/` by every reset. Restart agents after reset; starting one with `agenttalk wrap` also goes on with an interrupted reset. What is not protected: only requeues made by this version are recorded. Every earlier requeue is outside the protection and cannot be told apart from a first retry: requeues made by an older version, including those of the older tasks and review requests without a vendor stamp that `dead-letter requeue` accepted before #665 and #705, and any requeue made while an older agenttalk shares the store. Older reset writers that bypass the publication lock can still overlap a retry; upgrade every reset entry point sharing the store. A record or message deleted or edited by hand is outside the protection as well, and so is a crash between publishing the copy and writing the published mark, followed by a way of removing the copy that the lookup does not search. Where the system refuses a file rename (the Codex workspace sandbox on Windows) or has no room to write, the first claim cannot be written safely, so the requeue is refused, nothing is published and no record is changed; run it where renames work, or send the work as new work. If only the later published mark cannot be written, the copy is published, the record stays claimed, and the command prints a warning and still exits 0; do not requeue that dead letter again while the copy is in the store.

Cost: the check runs while the message-publication lock is held. Finding the earlier copy by its name is one file lookup per place; only when it is not found are these folders listed, once each: the compacted-message folder, the dead-letter folder, the quarantine folder, the purge archive (one folder per purge) and the reset archive (one folder per archived session). Measured, with an earlier version of the check that listed only the compacted-message folder, the dead-letter folder and the purge archive: on a Windows machine with a local disk, 100,000 names in each of the compacted and dead-letter folders and 1,000 purge-archive folders: a lookup that finds the copy by its name took 0.2 ms, one that finds nothing and so lists the folders took 0.9 s (about 4 microseconds per name), and one answered from the purge archive took 0.6 s. With 5,000 names the slowest was 76 ms. Other sends wait for the lock for that time, so the cost grows with the folder sizes. The quarantine folder and the reset-archive folders were not part of that workload and have not been timed: each adds its own listing, so a quarantine folder or an archived session with very many names adds to the wait in the same way. Compacted-message folders beyond about 100,000 files would hold other sends for more than a second during a requeue.

## 16. State reference

### Thread states

```text
owed-inbound
reply-waiting
open-outbound
closed
closed-superseded
```

Typed response statuses:

```text
review-result: approved | rejected | needs-info
  terminal: approved | rejected
proposal-response: accepted | rejected | countered
  terminal: accepted | rejected | countered
```

### Thread next-action hints

```text
reply
read-reply
await-reply
answer-operator
```

### Gate verdicts

```text
GO
HOLD
```

### Gate statuses

```text
green
red
unknown
skipped
waived
```

### Close lifecycle

```text
draft/open(instance_id, generation)
  -> checked generation-bound mutations
  -> acked/countered lenses
  -> check HOLD|GO
  -> published HOLD|GO
  -> optional bound barrier pending/send/stamp recovery
```

### Lane delivery lifecycle

```text
active -> prepared (non-consumable) -> publish_pending -> committed
committed -> cleanup_pending | cleanup_failed -> cleanup complete
```

### Lesson statuses

```text
proposed
accepted
retired
```

### Dead-letter states

```text
unresolved
requeued
resolved
```

### Supervisor state examples

```text
HEALTHY_IDLE
HEALTHY_WORKING
CLI_CHILD_MISSING
CLI_CHILD_DEAD
CLI_CHILD_STALLED
CLI_CHILD_UNKNOWN
TURN_FAILED
MANUAL_RESTART
STUCK_RECOVER
LAUNCH_BLOCKED
CONFIG_BLOCKED
```

The exact supervisor tokens are planner diagnostics. Manual listeners use
heartbeat freshness. Wrapped listeners also publish a strict turn-lifecycle
record: only validated `idle` is `HEALTHY_IDLE`, while active work requires a
live discovered CLI brain and real adapter progress. Missing, malformed, or
ambiguous runtime evidence is `CLI_CHILD_UNKNOWN` and never automatic kill
authority when no owned-tree HOLD applies. An invalid or truncated owned tree
is checked first, reports `PROCESS_TREE_INVALID` or
`PROCESS_TREE_TRUNCATED`, and leaves a restart marker unconsumed. After
upgrading generated supervisor artifacts, use the attended sequence above so
wrappers publish the record:

```powershell
agenttalk supervise --refresh-scripts
agenttalk request-restart --for AGENT_NAME
```

## 17. Command map

| Area | Commands |
| --- | --- |
| Setup | `init`, `install-skills`, `codex-config`, `doctor`, `whoami` |
| Identity | `roster`, `roster add`, `roster set-role`, `roster set-group`, `roster set-operator-facing`, `roster retire` |
| Messaging | `send`, `reply`, `broadcast`, `propose`, `composing`, `rescind` |
| Reading | `recv`, `drain`, `wait`, `sync`, `threads`, `status`, `tail` |
| Operator routing | `escalate`, `relay`, `attention` |
| Safety | `check`, `barrier`, `gate`, `close` |
| Work scope | `domain`, `lane assign`, `lane workspace`, `lane check`, `lane deliver`, `lane approve-shared` |
| Onboarding | `onboarding create`, `onboarding record`, `onboarding show`, `onboarding state`, `onboarding list` |
| Memory | `knowledge publish`, `knowledge curate`, `knowledge pull`, `knowledge search`, `knowledge show`, `knowledge onboard` |
| Runtime | `dashboard`, `serve`, `start`, `wrap`, `supervise`, `heartbeat`, `request-restart`, `request-launch`, `managed-lead-loop`, `deadman` |
| Recovery | `dead-letter list/show/requeue/resolve`, `prune`, `compact`, `reset` |

Use `agenttalk <command> --help` for exact flags.

## 18. Glossary

Agent name
: The roster identity a CLI window acts as.

Broadcast
: Fan-out that writes one ordinary message per frozen recipient.

Close
: An auditable milestone or release verdict over a frozen revision and evidence.

Cursor
: The last globally consumed message id for one agent.

Dead letter
: A valid message the wrapper set aside after a failure so later messages can run.

Domain
: Ownership registry entry for paths and expertise.

Escalation
: A tracked operator-input request routed to the liaison or sole lead.

Gate
: A scoped HOLD/GO input such as tests, security, or CI.

Knowledge note
: Durable pointer-shaped project memory anchored to a file, SHA, symbol, request,
or work package.

Lane
: A scoped work assignment and deliver gate, usually with a managed worktree.

Lead
: A coordinating role. It routes work but is not an authority boundary.

Lesson
: A curated knowledge note for repeatable process learning.

Liaison
: The `operator_facing` agent that owns the human operator channel.

Request id
: Stable correlation id for a tracked question, review request, proposal, or
broadcast.

Thread
: Derived request/reply state for one `request_id` from one agent's perspective.

Wrapper
: `agenttalk wrap`, which owns the bus loop and runs the real CLI as a per-turn
child.

Supervisor
: Generated monitor scripts and state that launch, watch, and relaunch agents.

Waiver
: Explicit operator acceptance of scoped residual risk for a limited time.
