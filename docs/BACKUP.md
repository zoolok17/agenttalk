# `agenttalk backup`: what it guarantees, and what it does not

Audience: anyone relying on `agenttalk backup` to protect a project's bus
store, and anyone building increments 2-4 (restore, vanished-store
detection, archive-out-of-tree) on top of its manifest format. See issue
#156 for the incident and design history.

## The problem this solves

The bus store (`.agenttalk/`) lives entirely inside the project tree. A
routine `rm -rf .agenttalk`, `Remove-Item -Recurse .agenttalk`, or `git
clean -fdx` destroys every message, the roster, cursors,
and archived cold storage in one shot, with nothing in agenttalk noticing
or warning first. `agenttalk init` does not add `.agenttalk/` to `.gitignore`: add that line yourself.
Until you do, even `git clean -fd` deletes the store, and `git add -A` stages your messages.

`agenttalk backup` writes a verified snapshot of the store, by default to a per-user
location genuinely outside the project tree, so it survives all three of
those.

## Usage

**Before you run it:** do [the checks](OPERATIONS.md#make-and-keep-a-backup), above all that the backup folder is outside the project.
```text
agenttalk backup [--json]
```

Prints the destination directory, the manifest path, and the manifest
hash. `--json` emits a machine-readable equivalent (`project_id`,
`destination`, `manifest_path`, `manifest_hash`, `file_count`,
`total_bytes`, `hardlink_used`, `sequence_at_snapshot`, `fence_seconds`, `secret_files_left_out`).
`secret_files_left_out`, and the `left out:` line (shown only when that number is not 0), count the Codex sign-in and secret items that were not copied:
each file, each further name of such a file, and each linked `.sandbox-secrets` folder (one item, however many
files it holds).

The `mode:` line says how the files were made. Only the messages are linked; every other
file is always copied (see below), so a usual store shows something like
`hardlink (150 other files copied, not linked)`. `hardlink` alone would mean
every file was linked. `copy (no hardlink support)` is for a disk that cannot link files, and a file whose link
failed is counted as `copied because a link failed` (if every link failed, the
line says `copy (every link failed: ...)`, not "no hardlink support"). In `--json`, `hardlink_used` is true
only when every file in the snapshot was linked; copying the other files on purpose makes it
false, so in practice it is false. False therefore does not mean that the backup shares nothing with the store.

## Codex sign-ins and secrets are left out

An agent can have its own Codex settings folder, `.agenttalk/codex-home/<agent>/`. These are never put in a backup,
not copied, not linked and not in the manifest:

| Left out | What it holds |
|---|---|
| `auth.json` | the Codex sign-in |
| `.credentials.json` | sign-ins to connected tool servers (MCP servers) |
| `.sandbox-secrets/`, with everything in it | the secrets of the Windows sandbox |

This also holds when one of them is a link, even a broken one, and for a second name (a hard link or a link) of
the same file anywhere in the store. If agenttalk cannot check a possible second name, it stops the backup and names
the file; do not delete it. On a drive that gives no file numbers, closing programs does not help: there only a drive
that gives them does. A **copy** is a file of its own and is not recognised. An older second name of a sign-in that was
later replaced or removed (a hard link to the old file) is not recognised either and is copied. Every other file is
still copied.
A secret folder such as `.sandbox-secrets/` may itself be a link. Inside it, agenttalk follows no further link to a
folder: the backup stops when it finds one (a Windows junction too), and when it finds a folder it may not read. It
names the place (for a folder it may not read, sometimes only as the system's "Permission denied" line). Put the
folder itself where the link is, or allow reading it, and run the backup again; do not delete any secret.
**Other files can hold secrets too, so a backup stays private:** settings such as `config.toml`, the
full conversations of agents with their own Codex folder, and copies of the `skills`, `plugins` and `rules` folders
that are only linked there.

A backup made by an older agenttalk can contain all three. Protect it like a password, or delete it. If you restore
one, remove them before anything starts ([Restore manually](OPERATIONS.md#restore-manually), step 3).

After restoring a new backup:

- **Codex sign-in, with the supervisor:** you do nothing if you are signed in to Codex on this machine. At the
  agent's next start the supervisor makes `auth.json` again, as a link or a copy of the one in its own Codex folder
  (`CODEX_HOME`, or `%USERPROFILE%\.codex` when that is not set). If there is no file there, the supervisor does not
  start the agent and warns that the folder is missing auth: run `codex login`, and it tries again.
- **Codex sign-in, if the agent used another account than yours,** or you start it without the supervisor: before it
  starts, set `CODEX_HOME` to the agent's folder and run `codex login`.
- **Connected tool servers:** nothing makes `.credentials.json` again. Set `CODEX_HOME` to the agent's folder and run
  `codex mcp login <server name>` for each server that needs a sign-in.
- **Windows sandbox:** agenttalk never makes or copies `.sandbox-secrets`; that is left to Codex. With the usual
  setting (`windows_sandbox` is `unelevated`) there is nothing to do. With `elevated`, expect to do the sandbox's
  administrator setup again for that agent.

## Where backups live

**A backup made with 0.109.0 or older can contain an agent's Codex sign-in** (when the agent runs Codex with its own settings folder inside `.agenttalk`). Protect such a backup like a password, or delete it ([#1347](https://github.com/zoolok17/agenttalk/issues/1347)).

`%LOCALAPPDATA%\agenttalk\recovery\<project_id>\<timestamp>\` on Windows,
`$XDG_CONFIG_HOME/agenttalk/recovery/<project_id>/<timestamp>/` (default
`~/.config`) on POSIX - the same per-user base directory `hmac-init` uses
for signing keys, overridable via `AGENTTALK_RECOVERY_DIR` for tests or an
operator who wants recovery storage on a different volume.

Under the test-and-probe store fence (`AGENTTALK_STORE_FENCE`), the backup folder must lie
inside the fence, as the store must. Otherwise `agenttalk backup` refuses before it makes
any folder, prints why and exits 2; set `AGENTTALK_RECOVERY_DIR` to a folder inside the
fence instead.

`project_id` is `signing.project_id_for_root`: a SHA-256 of the resolved
project root path, not of anything inside `.agenttalk/`. Deleting and
recreating the store at the same path recomputes the identical id, so a
later backup lands beside earlier ones automatically. Moving the project
to a new path changes the id (documented limitation, same as
`hmac-init`'s key file: the old backups are still on disk, just no longer
found by an unqualified `agenttalk backup` run from the new location).

Each backup gets its own timestamped directory with a self-contained
`manifest.json` - nothing is ever overwritten. There is no `restore` command:
to restore one, follow [Restore manually](OPERATIONS.md#restore-manually).

## What it guarantees

- **The messages and their publication order are one point in time. Stop other writers for a
  consistent backup.** The
  backup takes the lock `send()` uses (the message publication lock) while it
  clones the store, so messages cannot be published while it runs, and it
  reads the publication order under the same lock. That lock is the only
  thing the backup shares with the writers: other files (cursors, config,
  health and other state, logs, launch requests, lane delivery records) are
  written under their own locks or none, so while the clone runs one of
  them can change, and the snapshot can hold files from slightly different
  moments within that short time.
  Backup copying and `agenttalk reset` take turns. The second one waits, and fails if it cannot start within 10
  seconds; a reset that fails this way changes nothing. Run it again when the other has finished.
  The backup also stops if the session number in the settings file (`config.json`) changes while it copies: it then
  publishes nothing and asks you to run it again. A reset changes that number, and a
  reset during the later checks can leave you with a complete copy from before it. Other changes to
  the settings do not stop it. A settings file that is damaged or has no session number is backed up if nobody changes
  it meanwhile; if it changes or cannot be opened, the backup stops. A reset by an older agenttalk that has deleted
  files but not yet written the new session number can go unnoticed.
- **After the backup, only a message changed in place, by a person or a tool,
  can change it.** The one place that decides is
  `store.is_copy_only_backup_path` (#1243). A message (a file directly in
  `messages/` named `<message id>.json`) is hard-linked when the folder check
  below passes and the disk supports hard links: the backup and the store share
  that one file. Otherwise it is copied too. That is safe because
  agenttalk writes a message once, under the lock the backup holds, by
  renaming a finished file into place, and never changes it afterwards.
  Every other file is copied, including one the backup does not know: some
  of them are changed in place (logs such as
  `knowledge/lesson-exposures.jsonl` are appended to, and a person or a tool
  can edit `config.json` or `supervisor.json`), and a linked one would change
  inside the backup too. If a person or a tool writes a linked message file in
  place after a backup, that backup changes with it and its hash no longer
  matches. If the store's own `messages` or `archived` folder is a symbolic
  link to a folder elsewhere, the backup copies its contents. A restored store
  has normal folders in place of those links.

  Any other symbolic link to a folder, anywhere inside the store (also inside
  `messages` or `archived`), and any broken or looping symbolic link, also one
  that pointed to a single file, make the backup refuse rather than leave a gap.
  A backup that previously reported success may therefore be refused after this
  update. For a link to a folder, replace the link with a normal folder before
  retrying, or save that folder separately. For a broken link (the message says
  it points nowhere) or a looping one (it loops back on itself), put back the
  file or folder it pointed to, replace the link with a normal copy of it, or
  remove the link if nothing is left to copy.
  A link that cannot be read, for example because you may not read what it
  points to, is refused and named too: check that you may read the link and
  what it points to, then run the backup again.
  Symbolic links named like excluded lock or guard files are ignored; a broken
  junction named like one, for example `x.lock`, is still refused.
  A Windows junction (the folder link Windows makes without administrator
  rights) is not refused: the backup follows it and copies what it holds, like
  a normal folder. A junction whose folder is gone, for example on a disk that
  is not plugged in, or one that loops, is refused like a broken link: the
  message names it, and you connect the disk, put back the folder it pointed
  to, replace the junction with a normal copy of it, or remove the junction if
  nothing is left to copy.
- **A file that is being written while the backup copies it can be caught
  half-written. Stopping all other writers prevents that; it does not repair a
  file that was already damaged.** Most files other than messages are written
  without the lock the backup holds. When agenttalk replaces a file in one
  step, the snapshot holds the old or the new version, never a mix; a file
  that is appended to or edited in place at that very moment can be copied
  with only part of the change. That includes `config.json` edited by a
  person or a tool, and any file agenttalk writes on Windows when a sandbox
  blocks the usual rename: then agenttalk writes the file directly
  (`_atomic.write_text`), not in one step. With all writers stopped, no file
  is torn while the copy runs, but every file is copied as it is. A file left
  half-written earlier (for example `supervisor.json` after a crash during
  such a direct write) or damaged before the backup started is copied in that
  state.
- **Every file's hash in the manifest matches its snapshot bytes when it is made.**
  Verified twice: once when the manifest is written, once more as a
  self-check before the backup is published. A hash mismatch raises and
  the backup is discarded (see "Failure behavior" below) rather than
  silently shipping a manifest that lies about its own contents. The hashes
  show that the backup holds exactly the bytes that were copied and that they
  have not changed since. They do not show that those files are complete or
  healthy: a half-written or damaged file gets a matching hash. [Make and keep a backup](OPERATIONS.md#make-and-keep-a-backup) says how to check the messages.
- **A killed or crashed backup never leaves something that looks
  complete.** The clone is staged under a temp name and only renamed into
  its final timestamped directory after the manifest is written and
  self-verified.
- **A `send()` during a backup waits for the lock and can give up.** The backup holds the lock while it clones the store
  (linking the messages, and copying every other file byte by byte, as well
  as any message whose link fails and every file on a disk without hard links,
  which takes longer the more data there is) and while it reads and checks the
  publication order. Only creating hard links that succeed takes time that
  depends on the number of files and not on their size. The lock is
  not held for the hashing or the manifest write. A send that has to wait gets
  the lock when the backup lets go. A send normally gives up after two quiet
  10-second waits, or may wait up to 60 seconds while other turns finish; a send
  already holding a store lock keeps one wait. Its separate publication-lock
  wait still has a 10-second limit.
  Keeping the hashing outside the lock is a
  deliberate design choice made
  in response to issue #154 (still open): a fence around the WHOLE
  operation, including a full validation/hash pass, would reproduce that
  issue's lock-timeout-under-contention at snapshot scale. A load test
  (`tests/test_recovery.py::test_backup_fence_does_not_cause_send_timeouts_under_concurrent_load`)
  pins this: six threads sending in a tight loop against a 300-message
  store while a backup runs, asserting zero `TimeoutError`s.

## What it does NOT guarantee

- **This is not a replacement for #154's actual fix.** #154 (a
  `TimeoutError` on ordinary `send()` under contention, unrelated to
  backup) is still open. Backup avoids making that specific problem
  *worse*; it does not make it go away.
- **Not exactly-once for in-flight side effects.** A message a child was
  mid-way through acting on when the snapshot was taken has no way to
  record "acted on but not yet marked consumed" more precisely than the
  snapshot's own recorded publication sequence.
- **Three sidecar files can be stale or missing in a backup** (all
  self-documented as best-effort/advisory in their own module comments,
  none of them core durable state): the dead-letter resolution sidecar,
  the reply-refusal reason sidecar, and the `tail` command's own
  follow-cursor. A backup taken mid-write to one of these three could
  contain a stale or missing copy of just that file. agenttalk does not tear
  a message or the publication order while the backup runs, because it writes
  them under the lock the backup holds. That lock does not repair a message
  file damaged earlier, and it does not stop a person or a tool outside
  agenttalk from writing one. Config, cursor, health and other state files are
  not protected by that lock: while other writers run, one of them can be
  copied half-written (see "What it guarantees" above). Stopping all other
  writers prevents such a new tear while the copy runs, if the files were
  whole before; a file that was already damaged is copied as it is.
- **Lock/guard marker files are never included in a backup at all** (not
  hardlinked, not copied) - hardlinking one would let a stale backup
  break every future acquisition of that same lock on the LIVE store
  (this codebase's own generation-guard locks refuse to run if their
  guard file's hardlink count isn't exactly 1). Recognized via
  `store.is_lock_or_guard_artifact` - the lock module's own exported
  naming-convention predicate (every current and future lock follows a
  `.lock`/`.generation`-suffixed name, plus two legacy bare exceptions),
  not a separately hand-maintained list in the backup code, so a new
  lock added to `store.py` is covered automatically rather than needing
  a matching edit here. The same rule leaves out the short-lived private
  names the lock code gives a file while it publishes or removes it (a dot,
  an optional name, 32 hexadecimal characters, then `.prepare` or `.unlink`;
  `store._LOCK_HELPER_NAME`). Such a name can be there when the backup lists
  the folder and gone a moment later; copying it would fail the backup or put
  a stray file in the snapshot. A private `.unlink` leftover that a crash
  kept is left out of the snapshot too and is not deleted. A restored store
  creates fresh lock files on first use; it never needs the old ones.
- **Launch requests and lane delivery records must be copied, never linked.**
  The copy-by-default rule above already covers them; this is why they could
  never be linked, even before it. These files (`state/launch-requests/<name>` and everything under
  `lane-deliveries/`, the `.prepared` folder included) are written under
  their own locks (a launch request under the config and retirement locks, a
  committed delivery under its lane's transaction lock), not under the
  backup's message publication lock, so a backup can run while one is being
  written. The writer checks right after writing that the file has exactly
  one name. A link made by a backup in that moment would add a second name
  and make the writer fail, so the backup copies them (`store.
  is_copy_only_backup_path`). Only the store's real messages folder counts.
  On Windows and on a case-insensitive Mac volume it may be listed as
  `MESSAGES/`, and it is still linked, because the disk shows that it is the
  same folder. On a case-sensitive disk a `MESSAGES/` next to `messages/` is
  another, unknown folder, and its files are copied. If `messages` is not a
  real folder but a symlink or a junction to another folder, nothing is
  linked. When the backup cannot tell, it copies. Do not add another linked file to that rule without a test
  that shows nothing ever changes it in place.
- **This command does not restore, delete-protect, or detect a vanished
  store.** Those are #156 increments 2-4, designed (see the issue) but
  deferred to a later release. Today, `agenttalk backup` only writes the
  snapshot - getting a project back from one is done by hand: follow
  [Restore manually](OPERATIONS.md#restore-manually).
- **Hardlink mode requires the recovery directory to be on the same
  filesystem/mount as the project** (a hardlink cannot cross that
  boundary). When it isn't - or the filesystem doesn't support hardlinks
  at all - `agenttalk backup` falls back to a byte copy automatically
  (`hardlink_used: false` in `--json` output). Still correct, just
  slower, and the lock is held for as long as the copying takes, which grows
  with the amount of data - the same tradeoff #154 already describes. The
  files other than messages are always copied, and any file whose link fails
  is copied too; they add their copying time to the lock in the same way,
  even when the messages are linked. Measured for #1243 on a store with
  20,000 messages (79.9 MB) and 3,000 other files (140.0 MB): the lock was
  held about 2 seconds longer than when those files were linked (median of
  5 runs, 29.96 s instead of 27.94 s).

## When the store changes while it is copied

A file can be moved or removed after the backup listed the folder (a launch
request moving to its `archive/` folder is an example). When a path the backup
has already listed disappears, it throws that attempt away completely, empties
its staging folder and lists the store again, so nothing stale from the first
attempt stays in. A folder or file that cannot be listed or read for any other
reason, such as "access denied", is not retried: the backup refuses.

This does not make the snapshot a whole-store point in time. The backup only
notices a change when it runs into an error. A file that moves from a folder
the backup has not listed yet into one it has already listed is seen in
neither place, so the snapshot can hold neither copy. A lane delivery record
can do this: it is published into its parent folder and then removed from
`.prepared`. Only messages and their publication order are protected by the
backup's lock (see "What it guarantees"); other files can still change while
the backup runs, so check a snapshot of a busy store before relying on it, or
take the backup again when nothing is being delivered.

All attempts share one budget that starts inside the lock, before the first
listing, and is never reset: at most 3 attempts, and no new attempt starts
once 3 seconds have passed (throwing an attempt away counts). The budget
decides when a new attempt may start. It does not limit how long the lock is
held, and a file operation that is already running (a slow disk, a large file)
can take longer than the budget; senders waiting for the lock give up after 10
seconds as before. When the disappearances it detected use up the attempts,
`agenttalk backup` prints that the store kept changing, exits 2, publishes
nothing and releases the lock: run it again.

## Failure behavior

`agenttalk backup` either succeeds completely (prints a destination,
exits 0) or leaves nothing published (exits 2, prints the error, any
partial state is a discarded `.tmp-*` staging directory only). There is
no partial-success mode a script needs to detect.
