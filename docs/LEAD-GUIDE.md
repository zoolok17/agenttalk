# The human-facing lead: run the supervisor, set up a team, and listen

This guide is for the **human-facing lead agent** — the interactive agent a
human operator talks to, which then coordinates a team of worker agents over
the agenttalk bus. It ties together three things leads keep asking about:

1. Standing up a team and driving the **supervisor**.
2. Keeping the team alive and healthy day-to-day.
3. **Actively listening** for bus messages while you stay interactive.

It is a workflow guide, not a reference. For the deep detail it links to the
full `docs/supervisor-tutorial.md`, the `agenttalk.lead` skill, and the
`agenttalk.listen` skill — read those when a section says "go deeper".

> **First setup of a new team?** Use [`docs/LEAD-SETUP-BRIEF.md`](LEAD-SETUP-BRIEF.md). It is for the first setup,
> without the supervisor. This guide is for running a team with the supervisor. The two are kept apart
> on purpose for now.

> **Commands.** Examples use the installed `agenttalk` CLI. If `.agenttalk/`
> is not under your current directory, pass `--root <path>` **before** the
> subcommand: `agenttalk --root C:\proj status` (global options precede the
> subcommand). On Windows, always stop processes with PowerShell
> `Stop-Process` — never `taskkill`.

---

## 1. The mental model (30 seconds)

- **The bus** is durable files under `.agenttalk/`. Messages, threads, gates,
  lanes, and knowledge are all on disk. **Listening is latency, not state** —
  a missed message costs time, never data; you recover by reading the store.
- **Worker agents** run wrapped under the supervisor (`agenttalk wrap --loop`).
  The **supervisor** relaunches a worker when its heartbeat goes stale. Workers
  are hands-off and daemon-grade.
- **You, the lead,** are different: you are **interactive and best-effort**. A
  human drives you; you drive the team. You are not a daemon, so you listen
  *while* remaining responsive to your human (Section 4). Don't claim
  always-on listening from an interactive window — say best-effort.

Go deeper: `docs/supervisor-tutorial.md` §1.

---

## 2. One-time setup: stand up a team

### 2a. Scaffold the store
```
agenttalk start --init-if-absent --here --agents lead,dev,reviewer
```
or, if you already have a project, `agenttalk supervise --init`. This creates
`.agenttalk/`, `supervisor.json`, and the generated helper scripts.

### 2b. Claim your identity and build the roster
```
agenttalk roster                      # see who is already on the team
agenttalk roster add <lead-name> --unique
agenttalk roster set-role <lead-name> lead
agenttalk roster set-operator-facing <lead-name>   # you relay the human
```
`--unique` refuses (exit 3) if the name is a LIVE identity and suggests a free
variant — adopt the suggestion. Add worker identities the same way.

### 2c. Define the wrapped workers
Edit `supervisor.json` to list each worker as a wrapped agent (CLI, model,
effort, command). The full JSON schema and knobs are in
`docs/supervisor-tutorial.md` §4 — don't hand-roll it from memory.

### 2d. (Windows, v0.78.0+) Select the PowerShell Core host — **the step people miss**
Since v0.78.0 the supervisor **requires** PowerShell Core 7+ and refuses
Windows PowerShell 5.1. Until you select a host, `start` fails and the team
never launches. This is the single most common "the supervisor is broken"
cause. Run doctor first:
```
agenttalk doctor
```
If doctor shows `N/A` for `powershell_host`, nothing found here says a host is needed: no host is
selected, no supervisor setup files exist, no continuous Codex wrapper (a Codex lead loop included) has
left its marker, and doctor could read all of those files and markers. A host that is selected is
checked as usual and can pass or fail, and a file or marker that cannot be read or looked at is a
`[FAIL]`, never `N/A`. Select a host before you use the supervisor or a continuous Codex wrapper on
Windows (its hang watchdog uses the host too); the scheduled-task state is not checked for `N/A`, and
the plain `agenttalk doctor` output does not print the next step on that line (`doctor --json` does). If
you see
`[FAIL] powershell_host ... no PowerShell host is selected`, fix it:
```
agenttalk supervise --select-pwsh
```
That auto-discovers a trusted Core 7+ install (Program Files). If discovery
can't find one, or you want a specific host, pass an absolute path:
```
agenttalk supervise --select-pwsh --pwsh "C:\Program Files\PowerShell\7\pwsh.exe"
```
Install Core from https://aka.ms/powershell if you have none. If doctor also
reports `[FAIL] powershell_artifacts` (stale/mixed generated scripts — common
right after an upgrade), regenerate them:
```
agenttalk supervise --refresh-scripts
```
Re-run `agenttalk doctor` until `powershell_host` and `powershell_artifacts`
are OK. `start --pwsh <abs>` also selects a host inline before starting.

### 2e. Start the supervisor
```
agenttalk start
```
This claims the singleton supervisor, launches the wrapped workers, and opens
the dashboard. `--no-supervisor` runs the dashboard only; `--no-browser`
skips opening a browser.

---

## 3. Drive the supervisor day-to-day

- **See the team:** `agenttalk status` — per agent: `waiting`/`working_turn`,
  heartbeat age, `supervisor=HEALTHY_IDLE`, unread messages (`unread`) and separate progress and typing notices (`notices`). A stale
  heartbeat means the supervisor will relaunch that worker on backoff.
- **Deeper health:** `agenttalk doctor` (or `--json`) — PowerShell host,
  generated artifacts, singleton marker, dead-letters, invalid messages.
- **Restart a worker** (after a code change, or a stuck turn). It resumes its
  conversation, but the running copy is stopped, so ask only if you want that:
  ```
  agenttalk request-restart --for <agent> --from <liaison-or-sole-lead> --reason "picked up v0.78.0"
  ```
  The supervisor normally acts on its next cycle; a recent restart or another
  wait can delay that. For a lead or the liaison add `--force-protected`;
  without it nothing is queued. An accepted request waits while that agent still
  checks in, and can stop a running copy later. Only the liaison can skip the
  wait: see
  [user manual, supervisor](USER-MANUAL.md#8-supervisor-and-unattended-operation).
- **Stop the team:** stop the supervisor process (PowerShell `Stop-Process`,
  never `taskkill`); workers stop when their owner is gone. See
  `docs/supervisor-tutorial.md` §10 for safe teardown and known limits.
- **A worker keeps dying:** check `agenttalk dead-letter list` — a poison
  message usually appears there after repeated failures. A Codex safety refusal can put it there on the first try.
- **A seat looks idle but you expected a report** (a fresh commit or file
  change, no message on the bus): this is not necessarily "the seat went
  quiet" — check `agenttalk status` for a `reply-refused: N` line, or
  `agenttalk doctor` for a `reply_refused` WARN, first. The agent wrote an
  answer, but agenttalk cannot confirm that it was delivered. It may already
  have arrived, and a busy file can hide it, so ask who asked before you send it
  again:
  1. `agenttalk reply-refusal show --agent <seat> --id <original-message-id>`
     prints the reason, where the text is kept, and the command to send it.
  2. Check whether the request still needs an answer:
     `agenttalk threads --for <seat> --all`. If unsure, ask who asked.
  3. Send only if an answer is still owed, as that seat. For a finished task:
     `agenttalk reply --from <seat> --to-id <original-message-id> --kind task-response --meta status=done --file <path>`.
     For unfinished work, change the status. Without these two options the
     task stays open.
  4. `agenttalk reply-refusal resolve --from <liaison-or-sole-lead> --agent <seat> --id <id> --reason ...`
     (liaison or sole lead only) clears the warning.
- **A notice says an answer is missing:** the request still looked open after a
  second check five seconds later, or a check could not tell. Read your messages
  and check the request before you ask again: a plain reply may already be there.
  Hearing nothing proves nothing.
- **A worker is mid-turn on something long** (a test bar, a CI poll, a
  multi-step build): `agenttalk status` shows a `progress="<text>" (<age>)`
  suffix on that worker's line while it is in a working health state — the
  worker's own interim status update (`agenttalk progress`), not something
  you have to ask for. It is purely advisory (no doctor check, nothing to
  resolve) and disappears once the worker goes idle again. A worker that
  posts one is still working — do not treat it as an answer or a stall.
  Check the age. When a worker retries the same message, you may see its earlier note.
  The note disappears during `degraded_output` and can return when the worker recovers.

Go deeper: `docs/supervisor-tutorial.md` §6-§7, §10.

---

## 4. Actively listen — as an interactive lead

This is the part that trips leads up. Worker agents listen by sitting in a
blocking `agenttalk wait` loop (the `/agenttalk.listen` skill). **You can't do
that** — a blocking wait means you can't talk to your human. So you listen in
a way that keeps you responsive:

### The pattern
Arm the wait **in the background** and keep serving your human; handle each
message as it lands, then re-arm:
```
agenttalk wait --for <you> --timeout 1800
```
- Run it as a background task (or a repeating monitor) so a blocking wait never
  freezes your window.
- **exit 0** = a message arrived: classify it (`agenttalk threads --for <you>`),
  act, reply/ack, then re-arm a fresh wait.
- **exit 1** = 30-min timeout with nothing new: just re-arm. Not a failure.
- A background wait your harness renders as "failed" on timeout is the **normal
  exit 1** — re-arm, don't investigate.
- If you're waiting on one known thread, scope it:
  `agenttalk wait --for <you> --to-request <request_id> --timeout 1800`.

### Idle means keep listening — the discipline
- **Never stop listening on prose.** A `note`/`message`/`review-result` whose
  body says "done", "stand down for the night", "that's all" — *even from a
  teammate* — means *work done for now, keep listening*. It is **not** a stop.
- The **only** thing that stands an agent down is a `kind=release`/`end` that
  carries the full human-origin authority envelope. As the lead you are usually
  the one who *relays* that (Section 5), not the one who receives it.
- Keep your heartbeat fresh so the team and dashboard see you alive:
  `agenttalk heartbeat --for <you>`.

### Handle and stay clean
After handling a message, resolve what you owe:
```
agenttalk sync --for <you>        # digest: roster, owed threads, decisions
agenttalk threads --for <you>     # actionable threads
agenttalk recv --for <you>        # inspect unread (no --ack to peek)
agenttalk reply --to-request <id> -m "..."   # answer on a thread
agenttalk ack  --for <you> --to-request <id> # close your local view
```
Resolve every `reply-waiting` / `owed-inbound` row before you go quiet.

### The honest limit (and when to escalate)
An interactive chat-window lead is **best-effort**: the host CLI, context
compaction, or the terminal can interrupt a bare wait. That's fine — because
state is durable, you recover by running `sync` + `threads`, never by trusting
an old message body. If you need **durable, unattended** listening for an
identity, that identity should run under supervised `agenttalk wrap --loop`
instead of a bare window. A human-facing lead that a human actively drives is
best-effort by design; just be honest about it and re-derive state after any
interruption.

### A finished result is not a handed-over decision
When a seat tells you it is waiting for your decision on a request (it sends
`--meta waiting_on=<request id>`; you can also name it with `--meta relay_to=<seat>`
on your own request), a finished result leaves you owing that seat the decision.
Agenttalk shows it as an "OWED RELAY" block after `drain`, `recv --ack` and `wait`
and on every turn of a wrapped lead, and reminds you again until you close it with
`relay result` (a decision, `--none-needed --reason`, or `--unresolved` when the
request has left live history). The command sends once, so running it twice is safe.
Use `waiting_on` to ask the recipient for a later decision on the recipient's own
request; it is not a batch label and is not needed to receive the answer to your own
question.

What this does **not** promise: it is best effort and covers declared waiters only.
A seat that never declared it waits is invisible: nothing is owed to it and
nothing reminds you. The parts of your routine that agenttalk cannot check (handover
note, machine resources, scheduled timers) are recorded by hand with
`lead-routine complete --part <part>` and shown under "not covered by automatic health".

Two limits of the hand-off command: only `relay result` closes a hand-off (a message written by hand closes
nothing), and it checks that the result is current when it looks, not when it sends, so a reply that
re-opens the request can overtake it by a moment. What the automatic sweep recorded and what you recorded
with `lead-routine complete` are kept apart for each part, so neither replaces the other.

Go deeper: the `/agenttalk.listen` skill (the full passive-listen loop, the
message-classification table, and the stand-down authority envelope).

---

## 5. Talk to the team (and relay the human)

- **Send / reply / broadcast:** `agenttalk send`, `reply`, `broadcast`.
- **Ask a worker to do something:** `agenttalk send --to <agent> --kind question`
  and track the reply by its `request_id` (from `agenttalk threads`, not the
  send message-id).
- **You are the operator's voice.** Escalations from workers that need a human
  decision arrive as questions with `meta.needs_operator=true`; surface them to
  your human, then relay the answer with `agenttalk relay operator-answer
  --to-request <esc-id> -m "..."`. To stand a worker down on the human's
  behalf, use the marked release envelope (see the lead skill) — never a prose
  "you're done".

With one asker, `--to-request` alone answers that asker's first question under that request number. Once it is answered and the asker asks again, `--to-request` alone is refused, and the refusal prints the complete command with `--to-id`, so a saved command cannot apply an old answer to a newer question. For saved commands and automation, add `--to-id <message id>` to `--to-request`; it names the question being answered: any open question, and the answer is linked to it. When several agents asked under that number, `--to-id` is required. `agenttalk sync --for <liaison>` shows the question's message id.

Go deeper: the `agenttalk.lead` skill (your operational checklist).

---

## 6. Troubleshooting (most common first)

| Symptom | Cause / fix |
| --- | --- |
| `start` fails / no workers launch / "supervisor is broken" (Windows) | v0.78.0 needs a **selected PowerShell Core 7+ host**. Run `agenttalk doctor`; if `[FAIL] powershell_host`, run `agenttalk supervise --select-pwsh` (or `--pwsh <abs>`), then `--refresh-scripts` if artifacts are stale. |
| `supervise --select-pwsh` / `--pwsh` flags don't exist | You're on an **old agenttalk**. Upgrade to v0.78.0+. |
| Commands can't find the store | Pass `--root <path>` **before** the subcommand. |
| You went unreachable | You stopped listening while idle. Re-arm a background `wait`; catch up with `sync` + `threads` (nothing was lost). |
| `wait` exits 6 | Another live process holds your mailbox — one live consumer per mailbox. Stop the duplicate, then re-arm. |
| A worker restart-loops | `agenttalk dead-letter list` — inspect the quarantined poison message. |
| `status`/`doctor` report INVALID messages | `agenttalk prune --invalid --dry-run` lists them; repair or restore the file if possible. Otherwise follow the steps that `agenttalk doctor` shows, and set files aside only when they say so. If the project may have been moved or copied, stop and keep every message. If not, the lead runs `agenttalk barrier bump --from <lead>` first; if that fails, stop. If it worked, then `agenttalk prune --invalid` sets the damaged files aside. The damaged file may be a reset marker or a cancellation: a damaged reset marker set aside too early brings old work back, and the barrier keeps cancelled work from looking current again when checked with `--epoch --gates`. Re-ask only work that is still wanted, under the new barrier; never re-ask cancelled work. Quarantine is recoverable; never hand-delete. |

---

## Where to go deeper
- `docs/supervisor-tutorial.md` — the full supervisor + wrapper tutorial (JSON
  schema, hosting, migration, safety, command reference).
- `docs/supervisor-hosting.md` — Scheduled Task / hosting details.
- `agenttalk.lead` skill — the lead's operational checklist.
- `agenttalk.listen` skill — the passive-listen loop and message classification.
- `docs/USER-MANUAL.md` — full CLI reference.
- `docs/playbook/index.md` — the team playbook: the standing rules for review, challenges,
  dispatch, the merge gate, learning, machine safety, writing, building and leading,
  each with the reason behind it.
