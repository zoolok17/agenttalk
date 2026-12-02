---
name: agenttalk-send
description: Send a single message to a named agent, or broadcast a note/question to a group, over agenttalk. Use when the request does not require waiting for a reply. Requires `python -I -m agenttalk init` in the project root.
reviewed-against: "0.105"
---

# agenttalk-send - Send a message to a named agent or group (codex side)

You are running as a **Codex** agent. Other agents are in separate
terminals in the same project. Messages flow via `agenttalk`, backed
by `.agenttalk/` in the project root.

## Identity

Resolve your name and the default peer in your current shell:

```bash
SELF="${AGENTTALK_SELF:-codex}"
PEER="${AGENTTALK_PEER:-claude}"
```

`PEER` is only the compatibility default for the canonical two-agent
pair. In a roster with more than two agents, inspect `python -I -m agenttalk roster`
and use an explicit `--to <agent>`, `--to-group <group>`, or `--all`.
If the user is running two Codexes (or any same-kind team), they will
have set distinct `AGENTTALK_SELF` per terminal and may set
`AGENTTALK_PEER` only for the default point-to-point partner. Always
resolve inside your current shell - env from prior tool calls does
not persist.

If `.agenttalk/` is not under the current directory, pass `--root
<path>` before the subcommand on every invocation, for example
`python -I -m agenttalk --root <path> send --from "$SELF" --to "$PEER" ...`. Do
not write `python -I -m agenttalk send --root ...`; global options must precede the
subcommand.

## Invoking agenttalk under the Codex sandbox

Run bus commands from the current project WORKSPACE cwd, using AGENTTALK_ROOT for that workspace when it is set. If `AGENTTALK_PY` is set, invoke the bus with the pinned interpreter. In Bash:

```bash
"$AGENTTALK_PY" -I -m agenttalk <subcommand> ...
```

In PowerShell:

```powershell
& "$env:AGENTTALK_PY" -I -m agenttalk <subcommand> ...
```

If `AGENTTALK_PY` is not set, fall back to the runnable module form:

```bash
python -I -m agenttalk <subcommand> ...
```

Treat `agenttalk` as the installed/runtime package for this environment. Do NOT cd to, import from, or reference an agenttalk SOURCE checkout outside the workspace for bus I/O: no `..\agenttalk`, no sibling source paths, and no `D:\Projects\claude\agenttalk`. The only source-tree exception is when the current workspace itself is the agenttalk repo being worked on; then `<workspace>\src\agenttalk` is acceptable.

Do NOT run `pip install -e <agenttalk-source>` as an in-turn bus fix. If the runtime import resolves outside the workspace, ask the operator to install agenttalk non-editable into the runtime Python used by `AGENTTALK_PY`, or run the agent from the agenttalk workspace when intentionally developing agenttalk. If `AGENTTALK_PY` exists but cannot execute inside Codex workspace-write, ask the operator to opt in to the Python install directory with Codex `--add-dir` or equivalent config.
## When to trigger

When the user asks Codex to send, ping, message, notify a named agent,
or broadcast to a group - and the request does not require waiting for
a reply before continuing.

For true fire-and-forget traffic, use `kind=message` or `kind=note`.
`kind=question` opens a tracked `q-` request thread for point-to-point
sends. `python -I -m agenttalk broadcast --kind question` opens a tracked
broadcast thread with one obligation per recipient. Use either only
when the recipient(s) really owe an answer, and tell the user the
question is now pending. If the answer is needed before you continue,
use `agenttalk-handoff` instead.

**If you asked a question whose answer you need**, do not continue the work
that depends on it, and do not send your task-response, until you have read
the answer:

- Not wrapped: read the answer with `python -I -m agenttalk wait --for "$SELF" --to-request <q-id>`
  before you act on it. The scoped wait waits for the answer if it has not come
  yet, prints it, and leaves it marked unread: `status` and `threads` keep
  reporting it. `python -I -m agenttalk threads --for "$SELF"` only shows which of your
  questions have an answer waiting (a `REPLY-WAITING` row), not the answer
  itself. Do not drain just to clear that mark: `drain` consumes every unread
  message, not only this answer.
- Inside a managed wrapper turn (`AGENTTALK_WRAPPER_GENERATION` is set): send
  the question with `--await-reply` and end your turn. The wrapper brings the
  answer in a later turn, and other messages can come first: match the answer's
  request id to your question before you resume the dependent work. Never run
  `threads`, `wait` or `drain` inside a wrapped turn.

For request/response (e.g. "ask claude-rev to review X then wait"),
use `agenttalk-handoff`. To act as a passive listener, use
`agenttalk-listen`.

**Do NOT use this skill to coordinate splitting implementation work**
(e.g., "I'll do the frontend, you do the backend") without first
asking the user. See `$agenttalk-handoff` and `$agenttalk-listen` for
the full split-work rules; the short version is: don't split work not
already owned by the project's chosen planning authority without user
approval, and when a split is approved, every piece MUST be
cross-reviewed via `$agenttalk-handoff`.

## Prerequisites

1. Verify `.agenttalk/` exists in the project root. Otherwise tell
   the user `python -I -m agenttalk init --here --agents <agent-list>` is needed.
2. Confirm `python -I -m agenttalk --help` runs. If missing, stop and ask the
   operator to install agenttalk non-editable into the runtime Python, or to run
   the agent from the agenttalk workspace if intentionally developing agenttalk.
3. For team sends, run `python -I -m agenttalk roster` if the target or group is
   not obvious.

## Procedure

Write the body to a UTF-8 text file first (your file-writing tool is the
simplest way; keep the file in your scratch folder, not in the project).
From a shell that has heredocs:

```bash
BODYFILE="<full path of the body file>"
cat > "$BODYFILE" <<'EOF'
<body>
EOF
```

From PowerShell, with a full path:

```powershell
$BODYFILE = "<full path of the body file>"
# $body holds the message text
[System.IO.File]::WriteAllText($BODYFILE, $body, [System.Text.UTF8Encoding]::new($false))
```

Do **not** pipe the body into `--file -`. When standard input uses the Windows code page
(such as cp1252, the usual case on Windows), piped text is read in that code page, not
UTF-8, so accented letters, an em dash or Japanese text come out garbled and nothing warns
you. A UTF-8 standard input is exact, but a file given by path is read as UTF-8 on every
setup.

Point-to-point:

```bash
SELF="${AGENTTALK_SELF:-codex}"
PEER="${AGENTTALK_PEER:-claude}"
TARGET="<agent-name-or-$PEER>"
python -I -m agenttalk send --from "$SELF" --to "$TARGET" --kind <kind> \
  --subject "<one line>" --file "$BODYFILE"
```

Broadcast:

```bash
SELF="${AGENTTALK_SELF:-codex}"
python -I -m agenttalk broadcast --from "$SELF" --to-group <group> --kind <message|note|question> \
  --subject "<one line>" --file "$BODYFILE"
# or:
python -I -m agenttalk broadcast --from "$SELF" --all --kind <message|note|question> \
  --subject "<one line>" --file "$BODYFILE"
```

- `--kind` defaults to `message`. Use `note` for informational
  fire-and-forget, `question` for a tracked question, `review-request`
  / `review-result` for review flows, and `proposal` /
  `proposal-response` only when you are deliberately using the
  proposal protocol. Prefer `$agenttalk-propose` over raw
  `send --kind proposal`.
- `--meta key=value` is repeatable for structured payload.
- Avoid inline `-m "<body>"` for multi-line text, apostrophes,
  backslashes, or Windows paths. Put the text in a UTF-8 file and pass
  `--file <path>` (see above); do not pipe it into `--file -`. Put
  machine-readable paths and roots in `--meta key=value`, not only in
  prose.
- Broadcast supports `message`, `note`, and `question`. It fans out
  one message per recipient, excluding the sender, and prints a shared
  `broadcast_id` / `request_id`.
- The CLI prints the rendered message - do not repeat it.

After sending, return control to the user with a one-line summary
including the message id or broadcast id. If you sent `kind=question`,
also mention that it is tracked by `python -I -m agenttalk threads` until answered.
Do **not** call `python -I -m agenttalk wait` from this skill - that is
`agenttalk-listen` or `agenttalk-handoff` - except to read the answer to a
question you need (see above).

## Do not

- Do not send `--kind end`. The user should explicitly ask to end the
  session, after which run `python -I -m agenttalk end --from "$SELF" --reason "..."`.
- Do not modify project files; this skill only sends a message.
- Do not guess a target in a multi-agent roster. Ask the user or use a
  named group they already requested.

- **Rescind, don't retract in prose (0.14.0).** To cancel a tracked
  request you opened (question / review-request / proposal), use
  `python -I -m agenttalk rescind --from $SELF --to-request <RID> -m "<why>"`. A prose
  "ignore my last message" moves no thread state — the peer's `wait`
  cannot see it and `check` still reports current. A rescind wakes a
  blocked scoped waiter with exit 3 and flips the thread to
  closed-superseded for every participant. A re-ask after a rescind needs
  a FRESH request_id.

- **Not-applicable beats placeholder acks (0.15.0).** A broadcast
  question that does not concern your role gets
  `python -I -m agenttalk reply --from "$SELF" --to-request <bid> --na` — it closes your obligation
  and shows the asker "(n/a)" instead of a fake answer. Never
  placeholder-ack, never go silent. (Refused on review-request/proposal
  threads — those need their typed responses.)

For a deliberately selected source checkout, use -m agenttalk without -I and set PYTHONPATH to its src folder. This source mode can load local modules.
