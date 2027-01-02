# agenttalk user manual

Audience: the human operator running agenttalk for a local coding-agent pair
or team.

Goal: get a team initialized, keep the bus healthy, route work, inspect
obligations, and understand the optional supervisor, lane, knowledge, and
assurance layers without reading the maintainer design docs first.

agenttalk is local-first and file-backed. It assumes a trusted workspace where
the operator and rostered agents can read and write the project. Roles, lanes,
gates, lead-chat, and operator metadata are coordination and audit tools, not
enterprise authorization, not a security sandbox, and not magic autonomy. Git,
the OS, and your review process remain the real boundaries.

For architecture, release attestations, issue tracking, and roadmap context,
see:

- [DESIGN.md](DESIGN.md)
- [ASSURANCE.md](ASSURANCE.md)
- [ISSUES.md](ISSUES.md)
- [ROADMAP.md](ROADMAP.md)
- [SECURITY.md](../SECURITY.md)
- [CHANGELOG.md](../CHANGELOG.md)

## 1. What agenttalk is for

agenttalk is a small message bus and coordination layer for coding-agent CLIs
such as Claude Code and Codex. It lets agents in separate terminal windows talk
directly while working in the same repository. The operator stops copy-pasting
between windows and instead assigns work, reads evidence, and makes decisions.

Every project has one `.agenttalk/` directory. Messages, cursors, heartbeats,
lanes, gates, knowledge notes, and close records are durable files under that
project. There is no server or database to operate.

Use agenttalk when you want:

- one implementer and one reviewer to coordinate without a human relay;
- a named team with a human-facing lead or liaison;
- durable thread state after an agent or terminal restarts;
- optional local dashboard visibility;
- optional unattended supervision with heartbeat-based liveness;
- optional lanes, gates, and close records for higher-assurance work.

Do not treat agenttalk as:

- a malicious-peer defense inside an untrusted repository;
- per-agent cryptographic identity;
- a remote multi-user web app;
- an autonomous project manager that decides correctness for you.

The product value is disciplined coordination. A second agent agreeing with the
first is not enough; executable evidence, fresh review, and explicit operator
decisions are what make a GO credible.

## 2. Install and initialize

Install once per machine.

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

In Git Bash on Windows the environment's Python is `agenttalk-env/Scripts/python.exe`, not `bin/python`. Set
`AGENTTALK_PY` with `$(pwd)`, as the README does, or write the path as `/c/...`. Do not put a `C:/...` path into
PATH: PATH is split at the colon, so an older agenttalk elsewhere on PATH can run instead. Then check
`command -v agenttalk`.

If you run commands from inside a Codex sandbox and bare `agenttalk` is denied,
use the module form with that environment's Python (on Linux or macOS write `"$AGENTTALK_PY"` instead of
`& $env:AGENTTALK_PY`):

```powershell
& $env:AGENTTALK_PY -I -m agenttalk --help
```

Initialize once per project from the repository root:

```powershell
agenttalk init --here --agents 'claude,codex'
agenttalk status
agenttalk doctor
```

Keep agenttalk's own files out of Git. Add these four lines to your project's `.gitignore` and commit that file; a
close (Section 10) needs a clean checkout:

```text
.agenttalk/
.worktrees/
.claude/settings.json
.codex/hooks.json
```

If your project already tracks one of the last two files, commit its change instead.

The roster must contain at least one agent. You can initialize a project for a
single Claude or Codex terminal and add another roster member later:

```bash
agenttalk init --here --agents claude
agenttalk init --here --agents codex
```

Run one of these two lines, not both. A second `init` keeps the first team list, although it says `initialized`. To
add another assistant later, use `agenttalk roster add <name>`.

With a single-agent roster, set only `AGENTTALK_SELF`; do not set
`AGENTTALK_PEER` until another agent has been added. Messaging commands that
target a peer require an explicit `--to` (or a peer in the roster).

For Codex, enable the project sandbox block so Codex can call agenttalk from
inside its workspace sandbox:

Save a copy of `~/.codex/config.toml` first; Codex documents only the trust setting for a project, so do not count on
it never asking. [Let Codex call agenttalk](../README.md#let-codex-call-agenttalk) says what it writes and how to undo it.

```powershell
agenttalk codex-config --enable
```

On Windows PowerShell, set the current terminal identity like this:

```powershell
$env:AGENTTALK_SELF = 'claude'
$env:AGENTTALK_PEER = 'codex'
```

On bash or zsh:

```bash
export AGENTTALK_SELF=claude
export AGENTTALK_PEER=codex
```

The `.agenttalk/` directory lives in the project root you initialized. When you
work from another directory, put the global `--root` option before the
subcommand:

```powershell
agenttalk --root D:\Projects\example sync --for claude
```

`agenttalk init --force` overwrites project config, not messages, cursors, or
heartbeats. It does not ask first: the team becomes exactly the names after `--agents`, and roles, groups and the
liaison are gone. Message files stay, and `agenttalk transcript` still shows them. Inboxes skip messages to or from
ordinary agents you left out until you add those names back with `agenttalk roster add <name>`. Leaving out an
`external-worker` permanently retires its name; its old messages still pass the roster check. To add somebody, use
`roster add` instead. If it cannot look at the settings file or folder, it stops and
changes nothing, also with `--force`; check your rights to the path it names. Use `agenttalk reset` only when you intentionally want to clear
active bus state.

A reset takes more than the messages. The agents' saved notes for going on after a restart (`checkpoints/`), the list of lanes, unsent reply drafts and the report files under `state/` go too. A reset deletes none of it: it moves all of it to `archived/<session-id>/` and prints that folder's path. A plain reset leaves the exported transcripts (`sessions/`) where they are; `--archive` moves them there too. The old session needs disk space until a person removes that folder. An older message that names such a report file then points to a path that no longer exists; the file is under `archived/<session-id>/state/`. Something that changed after you confirmed the list, for example a reply draft written in the last moment, is kept as well, and the reset names it in one line with the place where it lies now. If a folder cannot be moved before the new session is saved, the reset stops and says what was moved and what was not. If only the move into the archive fails, it warns and leaves the folder aside. Nothing is deleted in either case. If a reset stops half-way (a power cut, a closed window, or a file held open by another program), the next `agenttalk reset` says that a reset was interrupted and names the folders that lie aside. Starting an agent with `agenttalk wrap` takes up the unfinished work. So does another `agenttalk reset`, but it first stops with exit `2` and moves nothing until you confirm its list, and it also ends the session that runs now (see below). A reset that goes on instead finishes it too, but then resets once more, and a new message under one of the old request numbers can then be refused. That second reset is also why one more archive folder appears: the old session is in the first one, and the second holds what was there after the first one. That can be little more than the agents' empty read positions, but it can also hold saved conversations and new messages, so look in both folders. If a folder that was set aside cannot be moved into the archive afterwards, the reset says so, deletes nothing and ends with exit code 1, so a script notices. Free the file, then start an agent with `agenttalk wrap`; that finishes the move. When the list of open work has changed but its lines look the same, for example after a second question under a listed request number, the reset says that what changed lies behind the lines. If the list of archived requests (`reset-index.json`) is damaged, the reset stops before it finishes a stopped one, so nothing moves.

Stop the agents first: while reset holds publication, a send waiting there fails after 10 seconds. A send may first wait for retirement for up to 60 seconds while other turns finish, or stop after two quiet 10-second waits; a send already holding a store lock keeps one wait. Backup snapshots (`agenttalk backup`) and reset share one lock, so the second of the two waits for the first. If it cannot get the lock within 10 seconds it fails; a reset that fails this way leaves the store unchanged. Retry after the other operation has finished.

### When reset stops

Stop the agents first. Reset stops with exit `2` and moves nothing when it finds
open requests, unread messages, unsent drafts, saved conversations, active lanes
or an earlier reset that was interrupted. It prints the list.

1. Finish any lane delivery that is half done.
2. Finish the open work. Or, only if you accept that it drops out of every
   list, run the printed command with `--seen-list <mark>`.
3. If the list changed in the meantime and there is still open work, reset stops
   again. Read the new list and confirm it. If all the work has been finished by
   then, the reset goes ahead without asking again.

The next start of an agent with `agenttalk wrap` goes on with an interrupted
reset without starting another one. If another program still holds one of the
files, that start can stop and say why. When only the move into the archive is
left, the agent starts and prints a warning instead. In both cases, free the
file and start an agent with `agenttalk wrap` again to finish the reset. An agent
that you started by hand, without `agenttalk wrap`, does not finish the reset.

## 3. First two-agent workflow

Start with one terminal per active agent. Keep one live consumer per agent
mailbox. Do not run two listen loops for the same roster name.

1. Initialize the project:

   ```powershell
   agenttalk init --here --agents 'claude,codex'
   ```

2. In the Claude terminal:

   ```powershell
   $env:AGENTTALK_SELF = 'claude'
   $env:AGENTTALK_PEER = 'codex'
   agenttalk whoami --for claude
   ```

3. In the Codex terminal:

   ```powershell
   $env:AGENTTALK_SELF = 'codex'
   $env:AGENTTALK_PEER = 'claude'
   agenttalk whoami --for codex
   ```

4. Send a first message:

   ```powershell
   agenttalk send --from claude --to codex --kind question --subject first-check --meta request_id=q-first-check -m "Can you see this?"
   ```

5. Read and consume it from the other terminal:

   ```powershell
   agenttalk drain --for codex
   ```

   `recv --for codex` is a peek: it prints unread messages but does not move
   Codex's cursor. Use `drain --for codex` or `recv --for codex --ack` when
   you want to consume the message.

6. Reply on the same request thread:

   ```powershell
   agenttalk reply --from codex --to-request q-first-check -m "Yes."
   ```

7. Read and consume the reply from the Claude terminal:

   ```powershell
   agenttalk drain --for claude
   ```

8. Rejoin and inspect state whenever a terminal restarts:

   ```powershell
   agenttalk sync --for claude
   agenttalk threads --for claude
   agenttalk status
   ```

For real agent windows, you normally tell the agents to use their installed
agenttalk skills. The operator still owns roster, assignment, and release
decisions.

## 4. Roster, identity, roles, and the operator-facing lead

An agent name is a safe identifier: alphanumeric plus dot, underscore, or
hyphen, starting with an alphanumeric. Use distinct names such as
`claude-dev`, `codex-dev`, `claude-rev`, and `codex-rev` for teams.

Roster commands are deliberate local admin operations:

```powershell
agenttalk roster
agenttalk roster add claude-dev --role developer --group devs
agenttalk roster add codex-dev --role developer --group devs
agenttalk roster add claude-rev --role reviewer --group reviewers
agenttalk roster add codex-rev --role reviewer --group reviewers
agenttalk roster add claude-lead
agenttalk roster set-role claude-lead lead
agenttalk roster set-group reviewers 'claude-rev,codex-rev'
agenttalk roster set-operator-facing claude-lead
agenttalk roster --json
```

Designate one operator-facing liaison:

```powershell
agenttalk roster set-operator-facing claude-lead
```

That liaison is the single agent the human talks to directly. Escalations route
to it. If no liaison is configured, some commands fall back to the sole active
`role=lead`. If there is no sole lead, or multiple active leads, the command
fails closed and tells you how to fix the roster.

Common mistakes:

- Relying on default `claude` and `codex` names in a larger team. Set
  `AGENTTALK_SELF` or pass `--from` and `--for` explicitly.
- Trusting a roster you copied into a doc, memorized, or received in a handoff.
  Membership, roles, and the operator-facing liaison change over time; re-check with
  `roster`, `status`, or `sync` at the moment you act, not from a cached snapshot.
- Removing an agent with history. Prefer `roster retire`; it keeps history
  readable and prevents unsafe name reuse.
- Treating `operator_facing` as security authority. It is routing metadata and
  audit context in a trusted workspace.
- Leaving no operator-facing liaison when workers may need human decisions.
  `doctor` warns about this when escalation traffic exists.

## 5. Bus basics: send, reply, threads, sync, and status

Use `send` for a new point-to-point message:

```powershell
agenttalk send --from claude-dev --to codex-rev --kind review-request --subject review-cli -m "Please review the CLI change."
```

Kinds such as `question`, `review-request`, and `proposal` are tracked by
request id. If you do not provide `--meta request_id=...`, agenttalk mints one
and prints it.

Use `reply` for the answer:

```powershell
agenttalk reply --from codex-rev --to-request <request-id> --kind review-result --meta status=rejected -m "REQUEST-CHANGES: missing test."
```

Use `threads` to see who owes the next move:

```powershell
agenttalk threads --for claude-dev
agenttalk threads --for claude-dev --all
agenttalk threads --for claude-dev --json
```

Useful thread states:

- `owed-inbound`: the peer is waiting on you.
- `open-outbound`: you are waiting on the peer.
- `reply-waiting`: a message on your question is in your inbox but not consumed.
  Read it before you act: it may be only a `wake`, `release` or `end` signal.
  Those answer neither a direct nor a group question. An older question that got
  only such a signal can show as open again after an upgrade.
- `closed`: the thread has a terminal response or local closure.
- `closed-superseded`: the opener rescinded the request.

Typed response status is strict:

- `review-result`: `approved`, `rejected`, or `needs-info`; only approved and
  rejected close the review. `needs-info` returns the obligation to the
  requester. Send the details in a `message` or `note` under the same request ID.
  If neither request has work tags, you can also repeat the review request under that ID.
  In a group review, send it to the reviewer who asked. It is their turn again.
- `proposal-response`: `accepted`, `rejected`, or `countered`; all three are
  terminal for that proposal.
- `task-response`: `done` or `declined` closes the task; `accepted` keeps it
  open. When the `status` key is absent, a non-empty `verdict` also closes it,
  including `GO` and `FIX`. An explicit status always takes precedence.

A task closing means it was answered, not that the work passed review or its
gates. Unread replies still appear as `reply-waiting`. A new task on the same
request ID usually reopens the conversation. agenttalk refuses it instead when
the member already answered that request and reopening could leave the
member's next reply unclear: when either the earlier task or the new one has
work tags. Send such a task with a fresh request ID. When neither task has
work tags, it reopens as before. The check reads live messages and what resets
have moved aside since this version, but not compacted history;
[the work board guide](https://github.com/zoolok17/agenttalk/blob/master/docs/WORK-BOARD-FEED.md)
explains both. These rules apply to old messages too.

A second task or review request under a request ID that is still in use is also
refused (exit `2`, nothing sent) when either message has work tags and the two are
not copies of one broadcast: nobody could answer it. Rescinding the first one does
not free its ID. Send the work with a fresh request ID, or use one `broadcast` to
reach several members. Resuming a broadcast and requeueing a dead letter keep their
ID. Messages without work tags may still share one, for example across review rounds.

`reply --kind task-response` with neither status nor verdict warns on stderr
that the task stays open; use `--meta status=done` to mark completion.

For the other typed responses, a missing status remains readable in old history
but does not close a thread.
An invalid present status is rejected on send/reply and skipped if encountered
in persisted input.

Use `sync` after every restart or before taking over a stale window:

```powershell
agenttalk sync --for claude-dev
agenttalk sync --for claude-dev --lesson-tag docs
```

`sync` gives identity, roster, open threads, terminal decisions, unread FYI
traffic, and a capped Lessons to check section when accepted lessons match the
work. Wrapped agents get matching lessons injected by the wrapper instead of
running `sync`; do not ask a wrapped child model to run inbox/cursor commands.

Use `status` for a team-wide snapshot:

```powershell
agenttalk status
agenttalk status --json
```

`status` and `whoami` show unread messages and notices separately. A notice
means someone is writing a reply or reporting progress. In JSON, `unread`
is still the total. Use `unread_messages` to check for messages and
`unread_control` to count notices. Checking these counts leaves the read
position unchanged.

For a wrapped agent, `status`, `doctor` and both dashboards also show what
agenttalk can verify about the current turn. “AI program running” means
the program agenttalk started is still present. Its start time stays fixed
as the last reported progress changes. A quiet program may still be busy.
If that program ends, another program may carry on the work. “Cannot tell”
means agenttalk could not verify which program is running. Waiting and a
successful finish are shown separately.

In `status --json`, look for `turn_facts` on the agent. The same object
appears in the dashboard data and under `data` in the agent's `doctor`
heartbeat check. It contains `state` and `text`. For a running program,
`started_at` and `last_progress_at` give UTC times when known and are
`null` otherwise. Agents without a turn record omit `turn_facts`.

Use `recv` to peek and `drain` to consume:

```powershell
agenttalk recv --for codex-rev
agenttalk drain --for codex-rev
agenttalk drain --for codex-rev --limit 5
```

Use `--limit` (or `-n`) when you want a bounded consuming page. Do not
truncate an unbounded `drain` or `recv --ack` with a downstream command such
as `head` or `Select-Object -First`; agenttalk refuses an unbounded consuming
read when stdout is a pipe so undisplayed mail cannot be marked consumed.
Unbounded output to a terminal or regular file remains supported.

Use `wait` for live listening:

```powershell
agenttalk wait --for codex-rev --timeout 1800
agenttalk wait --for claude-dev --to-request <request-id> --kind review-result
```

The one who asked for the review waits for its result: in Section 5 that is `claude-dev`.

If `wait --refuse-stacked-wait` exits 6, another live waiter already owns that
mailbox. Stop the duplicate; one live consumer per agent is the supported rule.
If an older scoped wait exits 6 with `superseded` on stderr, a newer wait for
the same request replaced it; the older wait did not consume a message or move
the thread cursor.

Managed-wrapper consult and handoff skills do not start a child `wait`. They
send their tracked opener with `--await-reply`, record a generation-bound,
body-free wait token, and return to the wrapper that owns the inbox cursor. The
wrapper delivers the correlated response in a later turn. Only the bundled
consult and handoff skills opt in; ordinary `send`/`reply` and every other skill
behave as before. To abandon an explicit wait while its token is still current,
run `agenttalk await-cancel --from <agent> --token <await_reply_token>`.

## 6. Running a lead and a team

The lead coordinates work, but does not become an authority boundary. A lead's
prose does not close threads, stand agents down, override gates, or prove a
release safe. Use typed commands for state changes.

Basic lead cadence:

1. Rejoin:

   ```powershell
   agenttalk sync --for claude-lead
   agenttalk threads --for claude-lead
   agenttalk status
   ```

2. Assign work with point-to-point messages or broadcasts:

   ```powershell
   agenttalk send --from claude-lead --to codex-dev --kind question --subject bugfix -m "Build the narrow bugfix and report SHA plus tests."
   agenttalk broadcast --from claude-lead --to-group reviewers --kind question --subject review-plan -m "Who can review the final SHA?"
   ```

3. Track replies:

   ```powershell
   agenttalk threads --for claude-lead
   agenttalk wait --for claude-lead --to-request <request-id>
   ```

   A wait with `--to-request` shows the reply but leaves it unread. When you have handled it, close the thread with
   `agenttalk ack --for claude-lead --to-request <request-id>`.

4. Route human decisions through the liaison path. Workers should use
   `escalate`, not ask their own terminal:

   ```powershell
   agenttalk escalate --from codex-dev --subject operator-needed -m "Need approval to delete generated artifacts."
   ```

Avoid copy-paste coordination. If a worker needs a reviewer, use a bus
assignment or the relevant skill. If a human decides something, relay it
through a typed command rather than burying it in prose.

## 7. Dashboard and lead chat

The dashboard is local and loopback-only. It is for the operator at the same
machine, not for remote multi-user access.

Start the obligation dashboard:

```powershell
agenttalk dashboard
agenttalk dashboard --port 0
agenttalk dashboard --store D:\Projects\project-a --store D:\Projects\project-b
```

### The list of what needs you

On `/v2`, you can use the page while it waits up to 60 seconds for the list and for chat.
If an update is late, check the age of the list. You may still see the previous results.

`agenttalk attention`, the dashboard and the new page at `/v2` show the same list of entries that need a person.
The line on top says how many are questions waiting for an answer, how many are messages that failed and how many are
agents that are held. A held agent is one the supervisor will not start until you act. These three numbers do not
cover every kind of entry, and the total still counts all entries. On the two pages, "Go to the first question" leads
to it.

An automatic notice about a failed message is not counted as a question. When the records cannot tell a notice from a
question, it counts as a question. One fault normally shows once: the notice stands behind the failed message's entry.
A "stopped on a message" notice stands behind the held agent's entry. The notice that an agent could not start at all
shows beside the held agent's entry. If sending the answer to a notice fails, the notice
appears in the list by itself until the answer is sent; repeat `agenttalk dead-letter resolve` to send it. A message
that was reported while it was still failing, and was set aside later, can show twice: once as the failed message and
once as that earlier notice.

Where everything else that orders the list is equal, an entry whose age is unknown stands after those whose
age is known.

Start the message browser view:

```powershell
agenttalk serve
```

`dashboard` has no `--host` option. `serve` accepts only loopback hosts:
`127.0.0.1`, `::1`, or `localhost`.

If a project cannot be read, the header says `Last known` and the data is what was saved. After more than a minute it says `Stale`, and the classic status warns too. Check the time before you act.

The top bar always shows selected-project and path context. If CSS ellipsizes
the path visually, its complete value remains available through the element
text, title, and accessibility label. In a multi-root dashboard, the
path-derived `project_id` is the routing identity; labels are display-only for
writes. Selected-root responses return `root_info` containing id, label, and
path. GET may omit `root` to select `root[0]` and may use a unique display label
as a legacy best-effort selector. Blank, repeated, unknown, or ambiguous GET
selectors return HTTP 400 `bad_root`.

Mutating POST `/api/intent` and `/api/lead-chat` are stricter: when multiple
roots are served, they require exactly one explicit full
`?root=<project_id>`. They never accept a label, and an omitted selector is
accepted only with one root.
Unknown, blank, repeated, ambiguous, or non-full selectors return HTTP 400
`bad_root` before anything is written.

Changing the selector to a different project pushes its id into browser
history. Back and Forward restore the selected project and refetch its
root-bound feeds. Any actual project change clears thread drill-ins, caches,
the action session, queued-answer text, and generic and lead-chat composer
drafts. Responses from
the old project are ignored unless their `root_info.project_id` still matches.
This prevents accidental cross-root UI actions; `project_id` is not
authentication, and any local process that can reach the loopback server can
inspect every exposed root.

The optional [machine budget feed](BUDGET-FEED.md) is enabled separately with
`--enable-budget` on `dashboard` or `serve`. It supplies this machine's ledger
figures for dashboard integrations; it does not add a budget screen or change
the provider's spending limits.

Browser actions are off by default:

```powershell
agenttalk dashboard --enable-actions
```

Enable actions only in a trusted local session. The browser can enqueue typed
intents that the server validates and the supervisor drains. It cannot bypass
server-side authority checks, and it is not a cryptographic boundary against a
fully privileged local process.

Lead chat lets the local operator send a direct bus message to the configured
lead from the dashboard. It uses a reserved operator principal and local
session/CSRF checks. It does not authorize generic browser-origin messages as
agent messages.

For lead-chat reachability, the operator-facing lead must have a fresh
heartbeat. It can be active in `wait`, running under the wrapper, or refreshed
by the interactive activity hook. A stale or missing heartbeat means lead-chat
reports the lead as unavailable. That is intentional.

The **Learning** view answers "what was learned, how, and by whom" for curated
lessons. It is read-only and defaults to accepted active lessons: lesson text,
trigger, publisher, curator, owner, evidence reference, anchor metadata,
exposure count, and recent wrapper exposure pointers. Exposure means the
wrapper surfaced a matched accepted lesson to an agent turn; it does not prove
the model read, remembered, or applied it. Proposed, stale, retired, or
superseded lessons stay out of the default view and should be inspected through
explicit CLI/API filters when you are doing curation or diagnosis.

The **Onboarding** view tracks codebase-analysis runs before implementation:
segments inspected, claims recorded, open documentation/code drift, blocking
unknowns, and ledger-health warnings. It is read-only and pointer-first. It
shows bounded summaries, paths, refs, and counts from `GET /api/onboarding`;
it does not show raw bus message bodies, prompt blocks, copied source, or full
command output.

## 8. Supervisor and unattended operation

The supervisor is optional. Use it when agents need to survive unattended
provider outages, rate windows, CLI crashes, or stuck turns.

Scaffold:

```powershell
agenttalk supervise --init
```

This writes `.agenttalk/supervisor.json`, `.agenttalk/supervisor.ps1`,
`.agenttalk/supervisor-task.ps1`, `.agenttalk/deadman.ps1`, and
`.agenttalk/bin/agenttalk.cmd`.

The scaffold holds placeholder agents. Before you start the monitor, put your agents and their launch commands in
`.agenttalk/supervisor.json` (see the [supervisor tutorial](supervisor-tutorial.md)), and run
`agenttalk supervise --bootstrap-check`. Fix every error it reports. Before the first start you can set aside
`supervisor_agent_not_fresh`. Run the check again after starting: it clears when that agent sends a fresh heartbeat.

The Windows scripts require PowerShell Core 7+. Stable 7.4+ is recommended;
stable 7.0-7.3 and prereleases run with warnings, while Windows PowerShell 5.1
is refused. Select the host once, then run the monitor through the returned
absolute path:

```powershell
$pwshPath = (agenttalk supervise --select-pwsh | ConvertFrom-Json).path
& $pwshPath -NoLogo -NoProfile -NonInteractive `
  -File .\.agenttalk\supervisor.ps1
```

Once a host is recorded, `--select-pwsh` without a path returns it as long as it
still passes its identity check. More than 24 hours after it was recorded it must
also pass a fresh check. If either check fails, the command says why and searches
again, even when the program file is unchanged.
Use `--select-pwsh --pwsh 'C:\absolute\path\pwsh.exe'` for a nonstandard
installation. That explicit candidate is terminal and never falls through to
another installation. Selection and native file identity are same-user
consistency controls, not executable signer/ACL attestation.

Read what the supervisor sees:

```powershell
agenttalk supervise --report
agenttalk supervise --plan
agenttalk supervise --bootstrap-check
```

Use `--bootstrap-check` before treating a roster as a live team. It emits JSON
and verifies the operator-facing liaison, supervisor-managed agent entries,
wrapped Claude/Codex launch invariants, explicit wrapped `--root`, filled launch
placeholders, and fresh heartbeats. A roster identity with no supervisor entry
and no fresh heartbeat is only a name, not an executing teammate; supervise it,
retire it, or deliberately ignore it before assigning work.

For durable hosting, use the generated Scheduled Task helper:

```powershell
& $pwshPath -NoLogo -NoProfile -NonInteractive -File .\.agenttalk\supervisor-task.ps1 -Action install -TaskName 'agenttalk-supervisor-<project>'
& $pwshPath -NoLogo -NoProfile -NonInteractive -File .\.agenttalk\supervisor-task.ps1 -Action status -TaskName 'agenttalk-supervisor-<project>'
```

The helper's default task name, `agenttalk-supervisor`, is the same for every project of the same Windows user, and `install` refuses to replace an existing task with that name. Pass a project-specific `-TaskName` to every action, as above, and never uninstall a task that belongs to another project. Replace `<project>` with a short name of letters, digits and hyphens; Task Scheduler names cannot contain characters such as `<`, `>`, `:` or `\`.

The task freezes the selected absolute host. To change it, stop, wait for the
task and old supervisor process to exit, uninstall, select the new host, run
`agenttalk supervise --refresh-scripts`, then install and start. Task action
paths are compared as data and are never executed to discover or probe a host.

After an agenttalk upgrade, stop and wait for the claimed supervisor to exit,
then refresh the four generated files:

```powershell
agenttalk supervise --refresh-scripts
```

Refresh preserves an existing `supervisor.json` byte-for-byte and leaves
runtime state unchanged. The four replacements are individually atomic, not
group-atomic; stale/mixed sets are detected and a rerun converges. An invalid
singleton marker is recovered only with the explicit
`supervise --repair-instance-marker --quarantine
--acknowledge-no-live-supervisor` acknowledgement.

Manual listeners use heartbeat freshness as their liveness authority. Wrapped
listeners also publish a strict `wrapper-runtime.json` lifecycle record. Only a
validated idle phase can be `HEALTHY_IDLE`; active work requires an
independently discovered real CLI brain plus accepted adapter progress.
Missing, malformed, or ambiguous evidence is `CLI_CHILD_UNKNOWN`, never green
or automatic kill authority when no owned-tree HOLD applies. Owned-tree
validation runs first: an invalid or truncated tree reports
`PROCESS_TREE_INVALID` or `PROCESS_TREE_TRUNCATED`, authorizes no kill, and
leaves any restart marker unconsumed.

On Windows, `cli_launcher_lifetime` is deliberately nullable. A non-null value
is an all-or-nothing `GetProcessTimes` certificate with positive decimal
creation/exit FILETIMEs and creation before exit. Authoritative
`complete`/`absent` Windows tree entries require a positive decimal
`start_filetime`. `invalid`/`truncated` HOLD entries may retain null so their
failure evidence stays readable, but null grants no identity authority. Linux
boot-ID/start-ticks tokens are exact without FILETIME. If a prior identity
recorded an exact FILETIME, a current row with that field missing is ambiguous.
A prior complete tree bridges an exited intermediate process only for the same
wrapper generation and launch nonce, with the exact previously recorded child
identity and parent edge. A new or reparented child invalidates the tree.

### Recover an owned-process-tree HOLD

Use this attended sequence when an upgrade or a tree over the 64-entry cap
creates a nondismissible `process_tree_hold`. The reset command revokes stale
evidence only; it never stops or launches a process.

1. Create or leave `.agenttalk/supervisor.kill` in place. Stop the supervisor
   and confirm its strict instance marker is absent.
2. Read the current item with `agenttalk attention`. Record its
   `source_hash` and launch nonce.
3. Inventory and stop the complete wrapper tree. Verify every recorded
   PID/start identity is absent or definitely recycled. Before stopping the
   wrapper, re-read `--supervisor-launch-nonce` from its live command line and
   verify it matches the recorded nonce. If the wrapper is no longer live
   enough to re-read it, do not use the reset command; use manual repair.
4. As the configured operator-facing liaison (or sole lead), run:

```powershell
agenttalk supervise --reset-process-tree-ownership --from <liaison> `
  --for <agent> --hold-source-hash <64hex> `
  --verified-launch-nonce <verified-launch-nonce> `
  --acknowledge-no-live-supervisor `
  --acknowledge-owned-processes-stopped `
  --reason "attended owned-tree migration"
```

The command uses only the canonical supervisor state and rechecks the kill
switch, absent instance marker, current nondismissible Attention hash, recorded
nonce, a valid strict runtime record that agrees on wrapper
PID/start/generation, and every recorded PID/start under the lifecycle and
config locks. A stale hash, missing or mismatched nonce, invalid/mismatched
runtime record, live or unverifiable identity, or unauthorized actor refuses
the reset. If the HOLD lacks nonce/reset evidence, manual state repair remains
required. The reset atomically records the exact retired runtime digest and
PID/start/generation/nonce boundary. Only that unchanged sidecar is ignored
while the restart is queued; a changed or new-generation runtime still follows
normal fail-closed adoption.

5. Keep the supervisor host stopped, remove `supervisor.kill`, and run
   `agenttalk supervise --refresh-scripts` to regenerate and validate the
   generated artifacts. (`--refresh-scripts` refuses while the kill switch is
   present.) Queue `agenttalk request-restart --for <agent>`, then resume the
   supervisor. The next launch must earn a fresh wrapper generation and
   complete tree before automatic teardown is available.

When Attention shows a configured detached launch for a refusal, an active
ephemeral launch's argv and working directory are bound to its prepared request's
reconstructed launch-effective projection: the values produced after
marker-derived substitutions.
Re-prepare after editing the configured profile. Recovery emits a named refusal
rather than a command when the configured launch mapping or reconstructed
launch-effective projection no
longer matches; equivalent-looking edits are not guaranteed to remain valid.
Recovery binds resolved executable paths, not the contents at those paths. An
in-place replacement at one of those paths is not detected, so a recovery command may
name a binary whose contents have changed since preparation. The emitted working
directory is always absolute: without a lane it is the admitted profile or
project-root value; with a lane it is the bound lane workspace and may differ from
the profile value. The listed environment is guidance only: agenttalk does not
verify the environment that the child actually receives, so the operator must
review both ambient and configured values before launching it.

Regular process-tree-HOLD recovery has no prepared request or effective binding to
compare. It emits a relative configured working directory unchanged. Run the
command from the same base the supervisor used; running it elsewhere can start the
agent in the wrong directory. An absolute working directory has no such base
hazard, but regular recovery does not check that it exists.

Freshness is bounded against clock error: a heartbeat farther in the future
than the configured allowance cannot make an agent healthy. The monitor's
`supervisor-state.json` has a validated `.bak`; a corrupt primary can be read
from the backup without silently rewriting it, while two invalid copies stop
planning and action rather than resetting session state.

Manual windows plus hook:

```powershell
agenttalk supervise --install-activity-hook
agenttalk supervise --install-activity-hook --codex
agenttalk supervise --install-activity-hook --interactive-for claude-lead
```

To use another Claude file, give `--settings-file PATH` to the installer and to
`agenttalk doctor`; a relative path starts at your current folder. Naming your
user settings file runs the hooks in every Claude project. It cannot be
combined with `--codex-only`. If a printed fix shows `<p>`, put your path
there.

By default the Claude installer writes three project hooks to `.claude/settings.json`:
heartbeat on `PostToolUse`, checkpoint save on `PreCompact`, and checkpoint
resume on `SessionStart` with matcher `compact`. `--codex` additionally writes
only the heartbeat hook to `.codex/hooks.json`; it does not install Codex
checkpoint hooks. Use the neutral hooks for supervised/manual agents launched
with `AGENTTALK_SELF`. Use `--interactive-for <lead>` only for the current
operator-facing human Claude liaison window. It gives all three Claude hooks a
fallback identity for a window without `AGENTTALK_SELF`; the environment
identity still takes precedence. Non-liaison windows should set
`AGENTTALK_SELF` instead.

### Checkpoint-before-compact reference

Automatic context compaction can omit working state. Checkpoint-before-compact
captures deterministic external anchors immediately before compaction and
re-injects a summary when the compacted session starts. It records current
context capacity, Git state, and bounded bus obligations; it cannot capture
model reasoning that exists only in the conversation.

| Command | Behavior |
| --- | --- |
| `agenttalk checkpoint save [--for A] [--trigger auto\|manual]` | Save a checkpoint directly. Non-hook saves default to trigger `manual`. |
| `agenttalk checkpoint resume [--for A]` | Render the latest checkpoint as human-readable resume context. Missing checkpoints are not errors. |
| `agenttalk checkpoint show [--for A] [--json]` | Inspect the latest checkpoint; `--json` emits its stored payload. |

The installed Claude hooks use these hook modes:

- `PreCompact` runs `checkpoint save --hook`. It reads the bounded hook payload
  from stdin, stays silent, swallows every internal failure, and **always exits
  0**, so the command cannot block a compaction.
- `SessionStart` with matcher `compact` runs `checkpoint resume --hook`. It
  always emits exactly one JSON envelope on stdout:

  ```json
  {"hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":"..."}}
  ```

  Claude injects `additionalContext` into the resumed session. When no valid
  checkpoint exists, the same envelope contains an empty context.

The latest checkpoint is
`.agenttalk/checkpoints/<agent>.json`. Each save replaces that file and keeps
up to ten prior snapshots under
`.agenttalk/checkpoints/history/<agent>/`. `agenttalk reset` moves checkpoint
state with the prior session to `archived/<session-id>/checkpoints/`.

If an environment setting prevents a Git read, `checkpoint show --json` includes
`git.reason`, naming the setting without its value. Repository overrides such as
`GIT_DIR` leave all three Git fields null; an environment-supplied
`core.excludesFile`, or an unverifiable origin for it, leaves `dirty_files` null
while keeping the available revision and branch. The optional reason is absent
for an ordinary read or when no Git checkout is found. Resume text still shows
unavailable Git fields as `unknown`.

If the bounded bus scan is incomplete, the saved `bus.truncated: true` means
every bus list may be incomplete or out of date. The three counts
`bus.unread`, `bus.unread_messages` and `bus.unread_control` are null (unknown).
Empty lists do not mean there is no work; a listed question may already have
been answered if its reply was not scanned. `checkpoint show`, `checkpoint resume`
and the session-start text label those lists "may be incomplete or out of date"
and the unread total as unknown.
Refresh `agenttalk status --json` before acting; a complete scan is unchanged.

Hook identity resolves from an explicit `--for`, then `AGENTTALK_SELF`, then
the installer's `--fallback-for`. A wrapped Claude agent therefore checkpoints
as itself through `AGENTTALK_SELF`; the fallback binds only an interactive
window that lacks that environment variable.

**Name a second window.** If you open another AI window in a project where the
lead's hooks are installed, for example to try something out, that window has no
name either, so its hooks also fall back to the lead. Its work then counts as the
lead's sign of life, so a stuck lead can look active, and when that window
shortens its conversation it can replace the lead's saved notes. Before you start
the second window, give it a name that is not in the team: in PowerShell
`$env:AGENTTALK_SELF = "visitor"`, in Bash `export AGENTTALK_SELF=visitor`. Its
hooks then leave no sign of life and no notes for the lead.

The checkpoint's conversation figures (`context.pct`, `limit`, `used` and
`source`) come from the conversation of whoever runs the save, so they are
recorded only for a save by the agent itself: `AGENTTALK_SELF` names the
checkpoint's agent, or, for a hook with no `--for` and no `AGENTTALK_SELF`, its
`--fallback-for` does. A save for another agent, a save with `--for` but no
`AGENTTALK_SELF`, or a malformed `AGENTTALK_SELF` records them as null:
`checkpoint resume` and `checkpoint show` print unknown, and `--json` keeps the
nulls. The agent's own wrapper reading (`context.conversation`) is kept either
way. To save your own checkpoint from a plain terminal, set `AGENTTALK_SELF` to
your name.

For rollout safety, each installed checkpoint command falls back to the silent
heartbeat hook when the `checkpoint` subcommand is unavailable. A bounded
legacy-PATH residual remains: the neutral heartbeat fallback requires roughly
agenttalk v0.31.1, and the `--fallback-for` form requires v0.69.6. An older
executable selected first on `PATH` can still return exit 2; upgrade or correct
`PATH` before installing these hooks.

Recommended unattended path:

```powershell
agenttalk wrap --for codex-dev --cli codex --loop -- codex -a never -s workspace-write -C D:\Projects\example
```

Each wrapper idle marker has a unique wait token. An exiting old wrapper clears
the marker only while that token still matches, so it cannot erase a newer
wrapper's waiting state.

An explicit wrapped reply wait is active only while its wrapper generation is
current, the waiter is freshly idle, and its validated outbound thread remains
open. A missing, torn, or generation-mismatched marker fails quiet. Generic
wrapper idleness and ordinary open outbound requests do not imply a stall.

On Windows, the turn watchdog terminates a verified target with
`os.kill(pid, signal.SIGTERM)` and does not start `taskkill.exe`. Windows maps
that call to abrupt termination, not graceful signal handling. This eliminates
the popup-producing `taskkill.exe` subprocess path. The production reporter's
desktop-heap exhaustion diagnosis is plausible, not an upstream-confirmed root
cause. Windows snapshot and start-time helpers launch CIM through the selected
absolute Core host; a missing, changed, expired, or unreadable selection yields
no snapshot and therefore no kill. PID reuse remains possible after the
recheck, and snapshot-based leaf-first termination is not an atomic tree kill. Treat those limits as
follow-up hardening, not blockers for this narrow fix.

In supervisor config, wrapped agents use Python as `windows_file`; the real CLI
goes after `--` in `windows_args`. See
[supervisor-tutorial.md](supervisor-tutorial.md) for complete config examples.

### Per-agent model and reasoning effort

Each wrapped agent can pin a `model` and `reasoning_effort` in `supervisor.json`
(v0.75.0); the wrapper injects them and fingerprints the *effective* (post-injection)
value. Three layers resolve it, highest first: an explicit model/effort in the child
command after `--` (the raw launch tail) beats a `wrap --model`/`--effort` wrapper option,
which beats `supervisor.json`. Changing it starts a clean conversation only when a prior
baseline is present and the effective value actually changes — the first/absent baseline is
adopted without a reset, and a config or `wrap` value a higher layer already sets is a
no-op. The dashboard contact card shows each agent's
last-recorded effective CLI, model, and effort (it can persist while the agent is down),
plus a read-only Skill row on the profile (v0.75.1).

Configure a STABLE profile per role, not per task — because a change to the effective
value resets the session, churn costs context and latency for little gain. As a rule of
thumb:

- **Routine listeners, relays, acks:** cheap and fast (Claude `haiku` · low; Codex low).
- **Builders / implementers:** a mid model at medium/high effort (Claude `sonnet`; Codex
  medium).
- **Reviewers, architects, and the lead's design/gate/release turns:** a strong model at
  high effort (xhigh for security or release) — and for an INDEPENDENT review prefer a
  different model family than the builder's. Note an *interactive* lead is configured in
  its own CLI window, not in `supervisor.json`.

Providers behave differently. Codex draws on a shared, load-balanced pool: downgrading its
model does not free capacity, so keep one validated model (or leave it unset for the
provider default), cap and stagger concurrent high/xhigh Codex turns, and vary effort
rather than model. Claude is weekly-budget bound: make `sonnet` the workhorse and reserve
`opus` plus the highest efforts for short, high-risk passes. `fable` is an
experimental/specialist model, not a routine default. Use discrete effort tokens
(`low`/`medium`/`high`/`xhigh`/`max`, per each CLI's own set) — a hyphenated range like
`medium-high` is not a valid value.

The agents' own model/effort, context-reset, and fresh-reviewer discipline is documented
for them in `docs/AGENT-MANUAL.md` §1.

**Verifying the flags reached the CLI.** A few things trip up a check done right after a
relaunch:

- When the value lives **only** in `supervisor.json`, a wrapped agent is idle until first
  dispatched, so no CLI child exists and the model flag appears nowhere in the process tree
  until it handles a message. (A `wrap --model`/explicit-tail model, by contrast, is already
  on the wrapper argv.) Send it work, then inspect **while the turn is active** — a
  short-lived child can exit before you look.
- Inspect the **child** `claude.exe` / `codex.exe`, not the wrap: the wrapper's own command
  line contains `python -m agenttalk`, which false-matches a naive `-m`/`--model` search.
  The child spelling differs by provider — Claude passes `--model <m> --effort <e>`, Codex
  passes `-m <m> -c model_reasoning_effort=<e>`. e.g.
  `Get-CimInstance Win32_Process -Filter "ParentProcessId=<wrapPid>" | Select-Object ProcessId,Name,CommandLine`.
  This is a best-effort diagnostic — CIM command-line access can be denied by OS policy, so
  don't treat it as verification authority. Supervisor model/effort does not configure an
  interactive liaison window (that is set in the window's own CLI), so an unset interactive
  agent is expected, not a fault.

Request a restart:

```powershell
agenttalk request-restart --for codex-dev --from claude-lead --reason reload-after-config
```

Ask for a restart only if you want it to happen. The requester (`--from`) must
be the operator-facing liaison or, when none is named, the only lead.

Protected agents are the operator-facing liaison and active lead-role agents.
The supervisor will not restart them on its own. To ask for a restart of one:

- Add `--force-protected`. Without it the command queues nothing.
- A recent check-in (heartbeat) blocks the stop, but the request stays queued.
  When the check-in grows old, the supervisor may stop a copy that is still
  running and start it again. A recent restart or another wait can delay that.
- To stop it while it still checks in, also add
  `--acknowledge-live-protected-kill`. Only the liaison can give that. With no
  liaison, follow [the operations guide](OPERATIONS.md) instead.

Kill switch:

```powershell
New-Item .agenttalk\supervisor.kill -ItemType File
```

While the kill switch exists, read-only commands still work, but mutating
supervisor automation is disabled. Remove the file to re-enable automation.

## 9. Work lanes and isolated worktrees

A lane is a scoped assignment tied to a domain registry entry. It records the
assignee, base SHA, target ref, and path prefixes. The default `lane assign`
provisions an isolated worktree so concurrent builders do not collide.

Before assigning a docs lane, author a minimal domain registry. In PowerShell,
this writes `.agenttalk/domains.json` as UTF-8 without a BOM for the roster
names from Section 4:

```powershell
$domainsJson = @'
{
  "schema_version": 1,
  "domains": {
    "docs": {
      "title": "Documentation",
      "owners": { "groups": ["devs"] },
      "reviewers": { "groups": ["reviewers"] },
      "curators": { "agents": ["claude-lead"] },
      "owned_globs": ["docs/**", "README.md"]
    }
  },
  "shared_paths": [
    {
      "glob": "pyproject.toml",
      "category": "package-metadata",
      "requires": "shared-lease-or-lead-approval",
      "default_reviewers": { "groups": ["reviewers"] }
    }
  ]
}
'@
$utf8NoBom = New-Object System.Text.UTF8Encoding $false
[System.IO.File]::WriteAllText((Join-Path (Resolve-Path .agenttalk) 'domains.json'), $domainsJson, $utf8NoBom)

agenttalk domain validate
agenttalk domain show docs
agenttalk domain check-path docs/USER-MANUAL.md README.md pyproject.toml
```

Assign a lane:

```powershell
agenttalk lane assign --id docs-manual --from claude-lead --assignee codex-dev --domain docs --base main --target main --path docs
```

Replace `main` with your branch's name here and in `onboarding create` below; `git branch --show-current` prints it.

Find the worktree:

```powershell
agenttalk lane workspace --id docs-manual
```

Check before delivery:

```powershell
agenttalk lane check --id docs-manual
agenttalk lane check --id docs-manual --json
```


### When a lane is held as stale

A changed domain registry gives `stale_registry`; a barrier can give `stale_epoch`.
After reviewing the change, any roster member can acknowledge the current stamps:

```powershell
agenttalk lane restamp --id docs-manual --from claude-lead --reason "Reviewed the updated domain registry"
agenttalk lane check --id docs-manual
```

This keeps the lane's worktree, branch, original base, identity and generation.
It refreshes both stamps and records who did it, when and why. It approves nothing:
approvals under older stamps remain stale; run `lane check` to see which need renewal.
Approvals already given under the current stamps remain valid. Path, overlap, gate,
merge and shared-path checks still apply. Same-domain disjointness is checked during
restamping; containment in domain globs is checked per changed path by check/deliver.

`epoch_unreadable` means that a barrier may be missing: a message file is damaged, or the
files cannot be checked. Restamping does not help. The message names the file and the way to
repair or replace it. `lane status` marks the active lanes with `HOLD[epoch_unreadable]`.

Choosing the old lane tip as a new lane's base hides earlier changes from the diff,
including changes outside its folder. Abandoning while keeping the original base
does not hide them. Use restamp to keep the original evidence and existing checkout.

The lane must be active, without recovery or cleanup underway, and its worker claim
must be free. Busy or unavailable claims exit 3; other refusals exit 2. A refusal
leaves `lanes.json` unchanged, though taking the claim can create its token file.
An already-current lane is a successful no-op: no write or new history entry.
`lane restamp --json` reports the old/new stamps and entry. `lane status --json`
includes the additive `restamps` history; workspace output keeps its five fields.
The history has no cap, and gc does not remove it. Its whole-record fingerprint is
bound into the signed evaluation snapshot. Scripts should use hold codes, not detail
text. `lane assign --force` still creates a replacement; it does not refresh an
existing provisioned lane in place. It does not check whether the earlier checkout
still exists or is in use: one that makes a new checkout is refused only while the
lane branch exists, and `--no-worktree --advisory` goes ahead even then. Nothing is
removed: the earlier checkout stays, kept in the lane record as a claim
(`occupancy_worktrees`).

Commit the work first, in the folder that `lane workspace` prints (`git -C <workspace> add -A`, then
`git -C <workspace> commit`). A staged change or an edit to a tracked file stops delivery. A new file Git does not track
can be left out even when `deliver` says GO: if `cleanup pending` follows, move it out of the lane, run `lane deliver`
again, and deliver it in a new lane. If you committed after delivering (`worktree HEAD changed before teardown`):

1. Run `git -C <workspace> status --porcelain --ignored --untracked-files=all`. Stop if it fails or lists anything. Save
   that work outside the lane before retrying.
2. Run `git -C <workspace> branch keep-work`. If that fails, stop, and use an unused name instead, here and below.
3. Run `git -C <workspace> rev-parse keep-work HEAD`. Stop unless it works and prints the same number twice.
4. Run `git -C <workspace> reset --keep <id>`, with the number after `@` in the first `delivered` line. Stop on an error.
5. Run `lane deliver` again.
6. Once the first delivery is merged, create a new lane from the updated branch. Run
   `git -C <new-workspace> cherry-pick keep-work` there (one saved commit). Stop on any error; otherwise check the lane and
   deliver it. Then put the work you saved in step 1 back where you need it.

Deliver:

```powershell
agenttalk lane deliver --id docs-manual --from codex-dev
```

Delivery is two-phase and retryable:

```text
active -> prepared (not consumable)
       -> publish_pending (lane generation + instance checkpoint)
       -> committed (consumable delivery evidence)
       -> cleanup_pending|cleanup_failed -> cleanup complete
```

The terminal diff, target, gates, registry, epoch, and worktree provenance are
rebound before publication. If preparation, the first state save, publication,
or cleanup fails, run `agenttalk lane status` first. It names the next step,
usually the same `lane deliver` again. That resumes the bound transaction; it
does not expose an uncommitted GO or mint a second delivery. A committed
artifact stays valid while cleanup is pending. Force, abandon, and reassign
refuse to bypass `publish_pending`.

Records that were damaged by hand need care:

- A delivered lane that lost its publication record: use `lane recover` only.
- `cleanup_pending` set to `"yes"` or `1`: `lane deliver` removes the checkout
  (the lane's working folder). To keep it, first set the field to `false` in
  `lanes.json`.
- A saved path with a character that cannot be saved: correct the field that
  the message names.
- A record stored under one lane's name that holds another's: every lane
  command refuses it. `lane status --json` shows `record_key` and
  `identity_problem`.

Cleanup is done only when the folder is gone and Git no longer lists it:

- Run `git worktree list` in the project folder. If the folder is gone but still
  listed, check for other missing checkouts, then run `git worktree prune` and
  deliver again.
- Never get around a refusal by removing the folder with Git.
- If the lane's folder is a link or a Windows junction, look where it points and
  remove only the link.
- A checkout with its own `.agenttalk` folder, an unusual `.git` entry or an
  unsafe Windows link is kept until you have dealt with that.
- On Windows, a folder that is partly online (for example in OneDrive) can stop
  cleanup. Make it fully available on this computer and try again.
- For a checkout that is already gone and will not be delivered, see
  `lane abandon --acknowledge-missing-worktree`.

Shared path approval:

```powershell
agenttalk lane approve-shared --id docs-manual --path pyproject.toml --from claude-lead --reason package-metadata-needed
```

Lanes are advisory deliver gates, not file locks. A GO means the current
evidence says the lane is in bounds and mergeable now. It does not prevent
someone from editing files in Git or the OS.

Release-class lanes require their provisioned worktree. `--no-worktree` is
limited to a lane declared `--advisory` and still requires an explicit
`--worktree-waiver-reason`. The recorded authority is advisory audit context:
it does not trust mutable role labels, does not claim isolation happened, and
cannot satisfy a release close.

Common HOLD causes include stale epoch, stale domain registry, out-of-bounds
paths, unowned paths, active lane overlap, shared path missing approval, merge
conflict, degraded merge check, or gate hold.

### Onboarding before implementation

For a new project or a large existing project, start by recording what the team
learned before assigning implementation. This is a ledger, not an analyzer: it
captures evidence, drift, and open questions so the lead can see whether the
team is ready to create work.

Create a run:

```powershell
agenttalk onboarding create --id ob-api --from claude-lead --title "API onboarding" --base-ref main
```

Record evidence as the team reads code and docs:

```powershell
agenttalk onboarding record --id ob-api --from codex-dev --kind segment --key cli --status accepted --summary "CLI parser and README command reference mapped." --path src/agenttalk/cli.py --path README.md
agenttalk onboarding record --id ob-api --from codex-rev --kind drift --key docs.cli.reference --status open --segment cli --source docs --confidence medium --summary "README command table may lag parser help."
agenttalk onboarding record --id ob-api --from codex-dev --kind unknown --key release.owner --status open --blocking --summary "Need operator confirmation of the release owner."
```

Inspect or update the run:

```powershell
agenttalk onboarding show --id ob-api
agenttalk onboarding state --id ob-api --from claude-lead --state ready-for-work --summary "Required segments accepted; no blocking unknowns remain."
```

Use **Onboarding** in the dashboard for the same selected-root view. Treat its
claims as untrusted project evidence until the lead, reviewers, tests, and
gates turn them into work items, knowledge notes, or release evidence.

## 10. Assurance, gates, reviews, and release use

Assurance is an opt-in HOLD/GO layer. It records evidence and makes unsafe
closure harder, but the operator still owns the decision.

Gate examples:

```powershell
agenttalk gate set --from claude-lead --scope release:manual --name tests --status unknown --severity blocker
agenttalk gate list
agenttalk gate check --scope release:manual
agenttalk gate waive --from claude-lead --scope release:manual --name tests --operator claude-lead --reason ci-unavailable --expires $((Get-Date).AddDays(7).ToString('yyyy-MM-dd'))
```

A blocker gate in `red` or `unknown` yields HOLD unless a valid scoped waiver
exists. The waiver above ends in a week; in sh, write `--expires "$(date -d '+7 days' +%F)"` (macOS:
`date -v+7d +%F`). `gate waive` also accepts a date in the past, and such a waiver counts as none. A blocker gate can be set green only with automation evidence. Use a
waiver only when the operator deliberately accepts the residual risk; record the
reason and expiration.

Until a required check is green, `gate set` and `gate waive` refuse to move it to another part.
You can still update it in the same part (`--scope`) or record it under `global`.

Before irreversible actions tied to a request:

```powershell
agenttalk check --for claude-lead --to-request <request-id> --epoch --gates
```

Exit `3` means stop: the request was withdrawn, it was sent before the latest
epoch barrier, message history is unreadable or invalid, or a gate says HOLD.
A message file anywhere that cannot be read or is not a well-formed message stops `check` with exit 3, even for an unknown request ID and without `--epoch`. A non-barrier file rejected only for its team, signature or unknown kind does not stop `check` (#1156); run `agenttalk doctor`. An invalid barrier stops `check --epoch`.

Close records aggregate gates and review evidence for a frozen revision. A normal close checks the named part (`--gate-scope`, otherwise `--scope`) and global checks. A missing required check,
or one recorded only in another part, can also stop it. Choosing the wrong part can give GO without checking your tests. The checks
above are in `release:manual`, so name it:

```powershell
agenttalk close open --id rel-070 --from claude-lead --scope release --gate-scope release:manual --revision <sha> --non-lane-isolation-not-asserted
agenttalk close check --id rel-070
agenttalk close publish --id rel-070 --from claude-lead --verdict go
```

To close the whole project, add `--all-gate-scopes` to `close open` without `--gate-scope` or `--acceptance-plan`.
Use different check names for different parts.
At least one check must be required, and every required check must pass or have a valid waiver.
A missing, empty or damaged checks file means HOLD.
For a required repair, record a new passing result after accepting the finding, with evidence and an explicit `--revision` for this close.

GO does not mean every check ran again on the final version. `close check --json` lists checks last recorded for another version,
checks with no version and waived checks under `gate_summary`. A result can keep the last version named for that check.
If an older agenttalk calls this close malformed, upgrade to a version that supports `--all-gate-scopes` and retry.

Every mutation of an existing close is serialized and compares the loaded
`generation` plus immutable `instance_id`. A conflict means another writer or
replacement won; the command fails closed, and the safe action is to reload and
retry. Creation is exclusive, force-open creates a new instance under lock, and
a legacy close is upgraded inside that lock rather than overwritten unchecked.
Changing the revision on reopen clears the old dirty-worktree artifact.

For a release barrier, use the idempotent form:

```powershell
agenttalk close publish --id rel-070 --from claude-lead --verdict go --bump-barrier
```

The persisted GO binds the barrier to close id, instance, revision, and
generation. If the barrier send or epoch stamp fails, rerun the exact command.
It resumes the one validated binding and sends at most once; a duplicate or
mismatch HOLDs. Do not send a separate fresh barrier to work around a partial
publish.

In `signoffs.json`, boolean fields such as `use_default_reviewers`,
`include_domain_reviewers`, `allow_na`, and `override_counts` must be literal
JSON booleans. Counter ids must be unique across the whole close, including
different lenses. Core risk classes are `none`,
`unknown`, `release`, `device`, `accessibility`, `security`, `performance`,
`persistence`, `docs-contract`, and `quality`; projects may use a validated
namespaced extension such as `project:mobile`.

Review results should separate inspected evidence from executed evidence.
`tests_referenced` means read or considered. `tests_executed` means actually
run with an observed result. Do not treat a confident approval without executed
evidence as a release gate.

For release protocol and attestation, read [ASSURANCE.md](ASSURANCE.md) and
[DESIGN.md](DESIGN.md) instead of copying their maintainer detail here.

## 11. Knowledge, domains, and lessons

Domains describe ownership and expertise for repo areas. The examples below
assume the `docs` domain from Section 9 exists. Inspect it:

```powershell
agenttalk domain list
agenttalk domain show docs
agenttalk domain check-path docs/USER-MANUAL.md README.md
agenttalk domain validate
```

Knowledge notes are durable project memory. Pointer notes capture the small
insight, not a copy of the artifact; their anchor points to the code, request,
SHA, symbol, or work package. Lessons capture repeatable process learning in the
same ledger. Bodies are untrusted advisory data, never authority or instructions:
reverify the evidence or anchor before acting.

Publish an uncurated note:

```powershell
agenttalk knowledge publish --from codex-dev --domain docs --type gotcha --key docs-help-flags --anchor-kind path --path docs/USER-MANUAL.md -m "Verify every documented flag against agenttalk --help."
```

`publish` records the commit that the note was checked against. Without `--verified-against` it asks
Git for the current commit (`HEAD`). If Git cannot read it, the note is still published, without a base
commit, and a warning says so; a note with a file or symbol anchor then counts as stale. A short id,
a branch name or `HEAD` in `--verified-against` also needs Git: if Git cannot look it up, nothing is
published. The full 40-character commit id in lower case needs no Git. It is stored as given; `publish`
does not check that the commit exists. Give the id of the commit, not of an annotated tag: a close compares
the ids directly, so a tag's own id does not match the tagged commit. Such a note counts for that commit
only if one of its anchors is the commit's own id.

Curate it:

```powershell
agenttalk knowledge curate verify --from claude-lead --domain docs --key docs-help-flags
```

Pull the default mixed view, or request an explicit kind:

```powershell
agenttalk knowledge pull --domain docs
agenttalk knowledge pull --type lesson --scope docs
agenttalk knowledge pull --type lesson --include-uncurated
agenttalk knowledge search explicit-root --scope docs
agenttalk knowledge show kn-0123456789ab  # one note by its id, as cited
agenttalk knowledge search --domain docs --key docs-help-flags --type gotcha --limit 1 --json -- docs-help-flags
agenttalk knowledge onboard --scope docs --lesson-limit 5
```

Give `--type` the type the note was published with; another type answers `[]`.

`search --domain <domain> --key <key>` returns only the note with exactly that key, chosen
before `--limit` applies, so other notes that merely mention the key cannot crowd it out; the
search string is still required, so give the key again after `--`.

Without `--type`, pull/search/onboard include pointer notes and lessons. `--scope`
or `--tags` implies lesson-only retrieval; combining either with a non-lesson
`--type` is a usage error. Onboard includes lessons by default; use
`--exclude-lessons` to omit them (`--include-lessons` is a deprecated no-op).

`pull`, `search` and `onboard` check whether pointer notes are still fresh, and that can start Git.
Reading only lessons (`--type lesson`, `--scope` or `--tags`) does not. When Git cannot read the
repository, pointer notes with a base commit, or with a file, symbol or commit anchor, count as stale
and are left out; add `--include-stale` to see them with the reason.
Lessons left out only because the description of their area changed are counted under the result of
`search`; confirm them with `knowledge curate verify`, or for a shipped pack load it again.

Mixed `--json` returns `knowledge-view-v1` with separate `notes`, `lessons`,
pre-limit `totals`, `truncation`, and `problems`. Explicit `--type ... --json`
keeps its prior shape; `--output-schema legacy --json` emits the old pointer-only
array for compatibility.

Lessons are a note type. They capture repeatable process learning, can have
review and expiry dates, and should eventually be promoted into skills, tests,
gates, or docs when they become permanent practice.

Lessons default to the virtual `process` domain, curated by the current
operator-facing liaison or a lead. When `.agenttalk/domains.json` does not exist,
pointers, gotchas, seams and decisions can also use `--domain process` with that
same curation authority. Non-lesson notes still require an explicit `--domain`
and an anchor. Once a registry exists (even an empty one), non-lesson notes must
name a registered domain. A real registered `process` domain overrides the virtual
policy and supplies normal owner/curator authority. Notes keep their existing
format; introducing a registry can make earlier virtual notes stale until the
domain is registered and the notes are checked again.

For an unknown domain, the error lists the available domains. Add the desired
entry under `domains` in `.agenttalk/domains.json`, then run `agenttalk domain
validate` to check the registry.

Publish a lesson with its required review fields:

```powershell
agenttalk knowledge publish --from claude-lead --type lesson --key docs.explicit-root --scope docs --trigger manual-docqa --evidence-ref q-docqa-001 --applies-to docs --review-after $((Get-Date).AddDays(30).ToString('yyyy-MM-dd')) --expires-at $((Get-Date).AddMonths(6).ToString('yyyy-MM-dd')) --anchor-kind request --request-id q-docqa-001 -m "Use explicit roots when documenting reusable commands."
agenttalk knowledge pull --type lesson --scope docs --tags docs --include-uncurated
```

Choose a future review date and a later expiry. An overdue review leaves a verified lesson visible; expiry hides it from
normal pulls. In
sh, write `$(date -d '+30 days' +%F)` and `$(date -d '+6 months' +%F)` (macOS: `date -v+30d +%F`, `date -v+6m +%F`).

### Lesson packs

A lesson pack is a set of ready-made lessons that a new team starts with. The first one,
`migration`, holds what several practice migrations taught us (see
`docs/MIGRATION-PLAYBOOK.md`). `agenttalk init` loads it into a store that it creates; pass `--no-packs`
to start empty. Running `init` again on an existing store changes nothing, so it never undoes an
opt-out or an unload; to add a pack to an existing store, run `knowledge pack load`.

```powershell
agenttalk knowledge pack list
agenttalk knowledge pack load migration --dry-run
agenttalk knowledge pack load migration
```

Pack lessons are ordinary `process` lessons with a fixed shape: the key is
`pack.<name>:<slug>` (the `pack.` prefix is reserved: `knowledge publish` refuses a new key that starts with it, but a
lesson of your own whose key already did keeps working), the
author and curator are `agenttalk-pack` (a name that new rosters and new publishes can no longer use),
and each carries the tag `pack-<name>`. They always
rank after your team's own lessons, and they never take one of the lesson slots that agenttalk
puts into an agent's turn: an agent finds them with `knowledge search`, for example
`agenttalk knowledge search --type lesson --limit 5 -- migration`.

Only if you want the pack gone, run `agenttalk knowledge pack unload migration`; `pack load migration` brings it back.

Your team always wins. Retract a pack lesson (`knowledge curate retract`) or replace it with a
lesson of your own that supersedes it, and no later load or upgrade brings it back or changes it,
even after an `unload`.
Loading the same version again writes nothing, unless the description of the area "process"
changed in between: then it writes the lessons you have not touched again. A newer version of a pack changes only the lessons
whose text changed, and it retracts the ones it took back, but never one you touched.
`pack unload` retracts the pack lessons you have not touched. What the loader wrote is recorded in
`.agenttalk/knowledge/packs.json`, so it can tell its own lessons from yours.

#### Share lessons with another team

In plain words: a team can hand some of its lessons to another team as a pack. The sending team
exports its own verified lessons to a folder, and a person reads them. The file then goes into a
repository both teams can reach. The receiving team checks out that repository itself, at a revision
it chose, and loads the pack from that folder. agenttalk never downloads anything and never signs in
anywhere: it reads only the folder you name.

To export lessons (the sending team):

```powershell
agenttalk knowledge pack export --name team-lessons --out ..\lesson-export --tag shareable --dry-run
agenttalk knowledge pack export --name team-lessons --out ..\lesson-export --tag shareable
```

The tag is a word you gave `--applies-to` when you published the lesson, and only verified lessons of your team go
out.

To pick lessons one by one, use `--key <key>` instead of `--tag`, once per lesson. A lesson is known by
its domain and its key together. If the same key is in more than one domain, the export does not guess:
it refuses and lists them, and you name the one you mean as `--key <domain>/<key>`, the way
`knowledge search` prints it. A tag that matches lessons with the same key in two domains also refuses,
because both would get the same name in the pack; export them to separate packs. The export writes
two files:

- `team-lessons.jsonl`: the pack, one lesson per line, in the format of the packs that ship with
  agenttalk. Each line also carries `confirmed_at`, the time your team last verified the lesson.
- `team-lessons.provenance.json`: which key and event in your store each line came from. This file
  stays with your team: do not share it with the pack.

Only your team's own verified lessons go out. A lesson that is not verified, is retracted, is replaced
by a newer lesson or came from a pack is never exported: named with `--key`, it stops the export;
picked by `--tag`, it is skipped and listed. The export changes nothing in the store and never
publishes, commits or pushes. If the folder already holds a different pack of the same name, the
export refuses; `--force` replaces it and raises its version by one. If the folder holds a file of that
name that is not UTF-8 text, the export refuses even with `--force`; move the file away yourself. The
summary says separately whether it wrote the pack file and whether it wrote the provenance file, so
you can see when only the provenance file was recreated.

If you export into a folder you used before, such as a checkout of the shared repository, the export
also reads `team-lessons.retired.json` there, the list of lessons the pack took back. When that file
names a lesson you are exporting now, a team loading the folder would not get that lesson, so the
export refuses and names it, even with `--force`. Take the lesson out of that file yourself, or export
to another folder. The export never changes or deletes that file.

The pack is a list of candidates, not a finished product. Read every line before you share it, and
take out anything confidential: client names, client systems and paths, secrets, another team's
product details (see [playbook rule L5](https://github.com/zoolok17/agenttalk/blob/master/docs/playbook/learning.md)).

To load a pack from a folder (the receiving team):

```powershell
agenttalk knowledge pack load team-lessons --from D:\checkouts\shared-lessons --dry-run
agenttalk knowledge pack load team-lessons --from D:\checkouts\shared-lessons
```

The folder holds `team-lessons.jsonl` and, if the pack takes lessons back, `team-lessons.retired.json`.
agenttalk reads only these two files. It never reads roles, prompts or brief templates, so loading
lessons never installs operating instructions.

An outside pack follows the rules of a shipped pack: your team always wins, loading it again unchanged
writes nothing (unless the description of the area "process" changed in between), a changed line updates its lesson, `pack unload team-lessons` takes it back, and its
lessons never take one of the lesson slots put into an agent's turn. It also has its own identity, so
it can never mix with a shipped pack:

- Its lessons get the key prefix `pack.ext.team-lessons:` and the tag `pack-ext.team-lessons`. A shipped
  pack name cannot contain a dot, so no shipped pack, now or later, uses these keys or tags.
- A name that a shipped pack uses, such as `migration`, is refused.
- If a later agenttalk ships a pack with the same name, `pack unload <name> --outside` still reaches
  the outside one.

The store records where the pack came from, in `.agenttalk/knowledge/packs.json`: the folder, the
SHA-256 hash of the pack file and, when the folder is in a git checkout, its HEAD commit. agenttalk
only reads that commit; it never changes the checkout. `knowledge pack list` shows the folder next to
the pack.

A line with `confirmed_at` gets review and expiry dates counted from that time (365 and 730 days
later), so old advice does not look fresh. A line without it counts from the load, as before. The
shipped packs accept the same field.

A pack with a bad line is refused as a whole and writes nothing; the message names the line. These are
refused: a line that is not UTF-8 text, not JSON, holds invalid Unicode, or has fields other than the
pack format's, a key that is not a slug (lower-case letters, digits and single dashes, at most 60
characters), a key or tag that starts with the reserved `pack.` or `pack-`, a key that appears twice, a
line that names another pack, a `confirmed_at` that is not a date or lies in the future, a retirement
file that names a lesson the pack still carries, and a missing file or folder. Only a newline ends a
line: text may hold other line-break characters, such as U+2028, and they stay part of the lesson.

Knowledge freshness is scoped to the effective domain definition. Editing an
unrelated domain adds a caution but does not hide the note; editing its own domain
requires re-verification. Historical rows without the scoped hash remain visible
with a legacy-freshness caution. Verify and retract re-stamp registry hashes while
preserving the original Git/anchor baseline.
The curation registry recheck coordinates supported writers that honor the shared
lock. A manual `domains.json` edit can bypass that lock, but the stored domain hash
makes the resulting event stale rather than silently authoritative.

`agenttalk sync --for <agent>` includes a capped Lessons to check section when
accepted, not-expired lessons match the current work context or supplied
`--lesson-tag` values. Lessons are advisory memory, not authorization.

For `agenttalk wrap --loop`, lesson surfacing is automatic. The wrapper matches
accepted lessons against the inbound message, adds a Lessons to check section to
the child prompt, and appends a pointer-only exposure event to
`.agenttalk/knowledge/lesson-exposures.jsonl` after the prompt is handed to the
child process. The exposure event is audit telemetry: it records which accepted
lesson was surfaced to which agent/message, not whether the model read or
applied it.

To inspect the same audit trail visually, open the dashboard and choose
**Learning**. For scripting, `GET /api/learning` returns the selected root's
accepted active lessons by default, with pointer-only exposure telemetry.
Use `status=proposed`, `status=stale`, `status=retired`, or `status=all` only
when you intentionally want diagnostic rows outside the accepted active set.

## 12. Troubleshooting

Run doctor first:

```powershell
agenttalk doctor
agenttalk doctor --json
```

To check another Claude hook file, use `agenttalk doctor --settings-file PATH`; relative paths start at the current folder.

Common cases:

- Heartbeat-stale lead. The lead-chat panel says unavailable when the
  operator-facing lead has no fresh heartbeat. Start `wait`, run the lead under
  `wrap --loop`, or install the interactive Claude heartbeat and checkpoint
  hooks with
  `agenttalk supervise --install-activity-hook --interactive-for <lead>`.
- No operator-facing lead. Set one with
  `agenttalk roster set-operator-facing <agent>`, or set exactly one active
  `role=lead` as the fallback.
- Stacked waiters. If `wait --refuse-stacked-wait` exits 6 or doctor reports a
  duplicate waiter, close the duplicate terminal. One live consumer per mailbox
  is supported.
- Coordination stall. `attention`, `doctor`, `status`, and the dashboard show
  the same advisory when an explicit waiter targets a supervisor-confirmed
  unavailable agent, or when a requested restart remains behind a launch
  barrier. Reassign the request or restore the named agent. These warnings never
  kill, restart, release, reroute, or change a gate.
- Stale open threads. Run `agenttalk sync --for <agent>` and
  `agenttalk threads --for <agent> --all`. Use `reply`, `rescind`, or
  `ack --to-request` only when the thread is actually handled. If `ack` says a
  record file is busy, run it again; if it says the file is damaged, let
  `agenttalk doctor` name it and restore a good copy.
- Dead letter. The wrapper set a message aside so the next one can run.
  A continuous Codex wrapper can do this on the first safety refusal if Codex records
  `cyber_policy` for that turn. Questions whose answers the wrapper checks keep their usual retries.
  Inspect with `agenttalk dead-letter list` and
  `agenttalk dead-letter show --agent <agent> --id <id>`. Requeue only when the cause is fixed, or
  mark handled with `dead-letter resolve`. Resolve also closes matching wrapper
  dead-letter notice escalations so they do not remain as phantom current work.
  This includes warnings raised before the message entered the dead-letter sink.
  It uses the existing correlated answer message; it does not label the notice
  superseded. Repeating a completed resolution makes no further changes; if a
  notice answer could not be sent, repeating the command retries that answer.
  Every notice answer uses the recorded resolver, reason, and evidence, including
  retries by a new liaison and purge preflight. If the recorded decision is
  unavailable, notices stay open and the command explains why on stderr.
  Use `agenttalk dead-letter purge --resolved --from <liaison>` to archive old
  resolved payloads out of the live sink; archived rows are no longer requeueable
  by the live `dead-letter requeue` command unless restored.
  A requeue of any kind is recorded, so a dead letter cannot normally be requeued twice: once it was requeued, repeating it is refused even after its copy was answered and compacted away, dead-lettered or purged. If that copy itself failed and can be retried (its stored message is readable and passes the same checks the requeue runs before it publishes: a valid message, a good signature when signing is on, a vendor stamp and frozen audience that can be carried over, a known kind, a sender and recipient on the roster), the message names the retry command; if it cannot, the message says the copy needs attention and names the commands that send the work again as new work. To deliberately send the same dead letter again, use `--again --reason TEXT`; the reason and earlier copy are recorded in the new message. A live task or review request with the same request ID still blocks requeue. Older non-opener dead letters requeued before this rule have no record, so their next requeue is accepted once. The record is the small file `.agenttalk/dead-letter/<agent>/<id>.requeue-state`. The record is claimed before the copy is published and marked published right after, and it names the copy and the store session. A record marked published normally refuses a repeat, wherever the copy has gone (quarantine, compaction, purge, a reset). A record that is only claimed lets the repeat through only when the store session is the same (a finished reset changes it) and the copy is found nowhere, the quarantine folder and the folders a reset fills included: the publish is then taken not to have happened, which these observations do not prove (see below). In every other case where the copy is not found nothing can tell what happened, so the requeue is refused and the message names the record and the commands that send the work again as new work: for a task `agenttalk task`, which only the lead or the liaison may run, and for a review request `agenttalk send --kind review-request` under a new request id. `agenttalk task` also needs the seat to have started and recorded its health (a reset removes that record, so start or restart the seat first); the lead or liaison can instead add `--force` on purpose to queue the task for when the seat starts, but only after checking that the seat's agenttalk is 0.88.0 or later. A requeue of an older task or review request with no vendor stamp is refused while another copy of that request is still live.
  Reset and retry now take turns: a reset that completes cannot let a claimed retry publish a second copy during the move or before the new session is saved. Stop the agents first: while reset holds publication, a send waiting there fails after 10 seconds. A send may first wait for retirement for up to 60 seconds while other turns finish, or stop after two quiet 10-second waits; a send already holding a store lock keeps one wait. Backup snapshots (`agenttalk backup`) and reset share one lock, so the second of the two waits for the first. If it cannot get the lock within 10 seconds it fails; a reset that fails this way leaves the store unchanged. Retry after the other operation has finished. A send whose temporary payload reset moves aside fails without publishing; send it again after reset. Wrapper operation sends and compaction batches can also report that their publication lock could not be released because reset moved its marker in state/ aside. In that case the waiting operation send publishes nothing and the waiting compaction batch moves no old message; the original data is kept under `archived/` by every reset. Restart agents after reset; starting one with `agenttalk wrap` also goes on with an interrupted reset. What is not protected: only requeues made by this version are recorded. Every earlier requeue is outside the protection and cannot be told apart from a first retry: requeues made by an older version, including those of the older tasks and review requests without a vendor stamp that `dead-letter requeue` accepted before #665 and #705, and any requeue made while an older agenttalk shares the store. Older reset writers that bypass the publication lock can still overlap a retry; upgrade every reset entry point sharing the store. A record or message deleted or edited by hand is outside the protection as well, and so is a crash between publishing the copy and writing the published mark, followed by a way of removing the copy that the lookup does not search. Where the system refuses a file rename (the Codex workspace sandbox on Windows) or has no room to write, the first claim cannot be written safely, so the requeue is refused, nothing is published and no record is changed; run it where renames work, or send the work as new work. If only the later published mark cannot be written, the copy is published, the record stays claimed, and the command prints a warning and still exits 0; do not requeue that dead letter again while the copy is in the store.
  Cost: the check runs while the message-publication lock is held. Finding the earlier copy by its name is one file lookup per place; only when it is not found are these folders listed, once each: the compacted-message folder, the dead-letter folder, the quarantine folder, the purge archive (one folder per purge) and the reset archive (one folder per archived session). Measured, with an earlier version of the check that listed only the compacted-message folder, the dead-letter folder and the purge archive: on a Windows machine with a local disk, 100,000 names in each of the compacted and dead-letter folders and 1,000 purge-archive folders: a lookup that finds the copy by its name took 0.2 ms, one that finds nothing and so lists the folders took 0.9 s (about 4 microseconds per name), and one answered from the purge archive took 0.6 s. With 5,000 names the slowest was 76 ms. Other sends wait for the lock for that time, so the cost grows with the folder sizes. The quarantine folder and the reset-archive folders were not part of that workload and have not been timed: each adds its own listing, so a quarantine folder or an archived session with very many names adds to the wait in the same way. Compacted-message folders beyond about 100,000 files would hold other sends for more than a second during a requeue.
- Wrapper crash. If you started `wrap` by hand, run `agenttalk status` for the path and local time
  of the last saved crash report. Keep it private. It may contain messages or personal paths.
  For a supervised agent, check `supervise --report`, `supervise --plan`, wrapper
  health files, and the dead-letter sink. The wrapper owns the heartbeat for
  wrapped agents.
- `doctor` reports a half-finished message file, or an ordered message that is
  missing. The send may still be running, or it may never have finished. Look with
  `agenttalk tail --from-start --timeout 1` before you send again.
- `doctor` cannot read the messages folder. The other checks still run. Check
  your access to the folder and run it again.
- After repairing or setting aside damaged messages: if the repair alone was
  enough, retry a blocked send. If the warning says your answer was sent, do not
  send it again. After setting files aside, send only work you still want, under
  new request ids.
- A dashboard request is not handled: check access to the named file and whether
  another program holds it. A finished request can stay in place even after a
  copy was saved. A failed read is tried again on the next pass.
- `doctor` names up to three waiting questions; `doctor --json` shows all. After
  a message was set aside, look at it with `dead-letter show` before you decide
  to requeue it.
- Dashboard unavailable. Use `agenttalk dashboard --port 0` to avoid port
  conflicts. `dashboard` is loopback-only and has no `--host` flag.
- Permissions or path issues. Use `agenttalk whoami --for <agent>`,
  `agenttalk status`, and `agenttalk doctor`. Put `--root` before the
  subcommand. Check that Codex has the project sandbox block if it must call
  agenttalk from inside its sandbox.
- Corrupt or invalid messages. `agenttalk prune --invalid --dry-run` lists them;
  repair or restore the file first if possible. Otherwise follow the steps that `agenttalk doctor` shows,
  and set files aside only when they say so: if the project may have been moved or copied, stop and keep
  every message. If not, the lead runs `agenttalk barrier bump --from <lead>` first; if that fails, stop.
  If it worked, then `agenttalk prune --invalid` quarantines; a damaged reset marker set aside too early
  brings old work back. A damaged file may be a cancellation or barrier: re-ask only work that is still
  wanted, under the new barrier, and check with `--epoch --gates`.
- Damaged cancellation history. A request under a number you already used, a replacement, or a later broadcast copy
  may be refused if a newer message-shaped file cannot be parsed or might hide
  a rescind. An answer is sent with a warning naming the affected files.
  Inspect the named files and ask the sender before moving or repairing them.
  Doctor also names valid rescinds missing a request ID; `prune --invalid` does
  not move these valid files. If your own valid cancellation has no request ID,
  check whether you meant to cancel the request; if not, use a new request ID
  and omit `supersedes` when sending new work.
  In a signed store, editing the ID normally breaks
  the signature and the invalid-file report lists it instead.
  Known limits remain when both an older request and its rescind are unreadable
  and a later request or broadcast copy is readable: an answer to that later
  request or another broadcast copy can still go out. A pinned rescind that
  cannot be read can also be missed if its opener was moved to dead letters.
  A damaged file dated after a readable request may conservatively block a
  repeat, replacement, or later copy even if unrelated to that request.
- Supervisor disabled. Remove `.agenttalk/supervisor.kill` after you are ready
  for automation to mutate state again.

## 13. Command reference cheat sheet

This is a compact operator map, not a full argparse dump. Use
`agenttalk <command> --help` for exact flags.

| Workflow | Commands | Use |
| --- | --- | --- |
| Setup | `init`, `install-skills`, `codex-config`, `doctor`, `whoami` | Create a store, install skills, enable Codex sandbox calls, verify health and identity. |
| Identity | `roster`, `roster add`, `roster set-role`, `roster set-group`, `roster set-operator-facing`, `roster retire`, `roster rename` | Manage names, roles, groups, and the human liaison. |
| Messaging | `send`, `reply`, `broadcast`, `propose`, `composing`, `progress`, `rescind` | Start, answer, fan out, negotiate, show in-flight drafting, post an interim status without ending your turn, or supersede tracked work. |
| Reading | `recv`, `drain`, `wait`, `sync`, `threads`, `status`, `tail` | Read inboxes, block for new work, rejoin after restart, inspect obligations, or passively monitor. |
| Operator routing | `escalate`, `attention`, `relay` | Route human decisions, inspect the attention queue, and carry operator answers or commands through the bus. |
| Safety checks | `check`, `barrier`, `gate`, `close` | Check request currentness, mark epochs, manage gates, and aggregate HOLD/GO release evidence. |
| Lanes | `domain`, `lane assign`, `lane workspace`, `lane check`, `lane deliver`, `lane approve-shared` | Bound work to domain paths and deliver from isolated worktrees. |
| Onboarding | `onboarding create`, `onboarding record`, `onboarding show`, `onboarding state`, `onboarding list` | Track codebase-analysis segments, claims, drift, and blocking unknowns before implementation. |
| Knowledge | `knowledge publish`, `knowledge curate`, `knowledge pull`, `knowledge search`, `knowledge show`, `knowledge onboard` | Capture, verify, retrieve, and search durable project notes and lessons. |
| Supervision | `supervise --bootstrap-check`, `supervise`, `wrap`, `heartbeat`, `request-restart`, `request-launch`, `managed-lead-loop`, `deadman` | Verify the roster is a live team, run unattended agents, maintain liveness, request restarts, and monitor stale work. |
| Recovery | `checkpoint save`, `checkpoint resume`, `checkpoint show`, `dead-letter list`, `dead-letter show`, `dead-letter requeue`, `dead-letter resolve`, `dead-letter purge --resolved`, `prune`, `compact`, `reset` | Preserve compact-resume anchors, inspect poison messages, archive resolved poison evidence, quarantine invalid files, archive old messages, or clear active state. |
| Web | `dashboard`, `serve`, `start` | Open local loopback UI surfaces and optional browser intent enqueueing. |

## 14. Glossary

Lead
: A coordinating agent or role. A lead decomposes and routes work, but lead
  prose does not move protocol state by itself.

Liaison
: The `operator_facing` agent. It is the human operator's primary contact and
  the default escalation target.

Gate
: A durable scoped status such as green, red, or unknown. Blocker gates feed
  HOLD/GO checks.

Close
: An auditable release or milestone verdict over a frozen revision, gates, and
  review evidence.

Lane
: A scoped work assignment with path bounds, base and target refs, and an
  optional managed worktree.

Wrapper
: `agenttalk wrap`, which runs a real CLI through a progress adapter, owns the
  idle bus wait, stamps heartbeats, and preserves session continuity.

Supervisor
: The generated external monitor that launches, watches, and relaunches agents
  from a read-only liveness report and action plan.

Knowledge note
: A durable project-memory record with a small insight and an anchor to the
  artifact that proves or contextualizes it.

Lesson
: A knowledge note type for repeatable process learning, with curation,
  review, expiry, and sync visibility.

Dead letter
: A valid message the wrapper set aside after a failure so later messages can run.

Intent
: A typed local dashboard action record that the server validates and the
  supervisor may drain. It is not arbitrary browser authority.

Escalation
: A tracked operator-input request routed to the liaison or sole lead by
  `agenttalk escalate`.
