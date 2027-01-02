# Scratch hygiene: where temporary work goes, and how it gets cleaned up

Applies to every seat (wrapped agents, subagents, the lead) and every batch
of work (a slice, a PR round, a review sweep, a release) in any project run
over agenttalk.

## Why this exists

Unmanaged scratch has the same shape everywhere agenttalk runs: pytest
base-temps, review clones, git worktrees, service data directories, and
reply-draft probes land in the repository root, in the OS temp root, or in
`.worktrees/`, and nothing owns their removal. Left alone for long enough
this produces hundreds of registered git worktrees nobody remembers,
thousands of scratch entries in the shared temp root, worktrees holding
uncommitted work, and directories created inside a sandboxed process whose
ACLs deny even a listing until an elevated shell takes ownership. Nothing
owned the cleanup, so it never ran - `agenttalk` owns it now, because every
project has the same sprawl.

## Rule 1: one scratch root per seat and task

Every piece of temporary work lives under

    <scratch_root>/<seat>/<task-id>/

`<scratch_root>` defaults to a sibling `atk-scratch/` directory next to the
project root (`<project>/../atk-scratch`), and is configurable in
`.agenttalk/config.json`:

```json
{"scratch": "D:/custom/scratch/root"}
```

or the long form (any key may be omitted):

```json
{"scratch": {"root": "D:/custom/scratch/root", "keep_days": 3}}
```

Resolve and create it with:

```
agenttalk scratch root --for <agent>              # the agent's OWN root: <scratch_root>/<agent>
agenttalk scratch root --for <agent> --task <id>  # a task-scoped subdirectory: .../<agent>/<task>
```

A wrapped agent also finds the agent's own root pre-resolved in
`$AGENTTALK_SCRATCH` (the wrapper exports it at launch; a dispatch that
predates this feature, or a project without a `"scratch"` config key,
still works). If the settings file is damaged, `agenttalk scratch root`
still gives the agent its standard folder. Cleanup stops until you fix
the file. The folder in `$AGENTTALK_SCRATCH` is
deliberately the AGENT root, not a task subdirectory: `$AGENTTALK_SCRATCH`
lives for the whole supervised session, so pinning it to one task
directory would make everything written there subject to that task's
staleness window even while the seat is still actively using it (a real
data-loss path measured during review - see the janitor's own staleness
rule below). Scope further with `--task <id>` explicitly for anything
that should age out on its own.

Uses:
- pytest: `--basetemp <scratch_root>/<seat>/<task-id>/pt`
- review clones and worktrees: `.../<task-id>/wt-<sha>`
- service data directories (databases, brokers): `.../<task-id>/data-<n>`
- reply drafts and probe outputs: `.../<task-id>/`

Never: the OS temp root directly, the repository root, `.worktrees/`, or
another seat's root. A dispatch that asks for a build, gate, review, or
probe names the scratch root explicitly; a close-out that created scratch
reports "scratch removed" or lists what is left and why (a worktree kept
for a follow-up, a preserved evidence tree).

`<scratch_root>` is SHARED: every seat's clone writes under the same
root (one directory per seat, per Rule 1 above), so a batch `--apply`
pointed at any one seat's repository walks every OTHER seat's task
directories too, as plain filesystem trees. The janitor accounts for
this - see Rule 3's ownership check - but it means "my scratch root" is
really "everyone's scratch root"; never assume a stale-looking task
directory under it belongs to nobody just because it isn't yours.

## Rule 2: worktrees are registered, short-lived, and never dirty at close

- `git worktree add --detach <scratch>/wt-<sha> <sha>` for reviews; a
  branch worktree only while the task is open.
- Before a task closes: commit or stash anything worth keeping on the
  task's own branch, then `git worktree remove <path>` and
  `git worktree prune`.
- Evidence that must outlive the worktree is copied OUT to wherever the
  programme keeps evidence; the worktree itself is disposable.

## Rule 3: `agenttalk janitor` runs at every batch close

### Release a merged checkout

For the lead: after merging and running `agenttalk board verify-merges`, confirm
that nobody is still using the worktree. From the main repository, first read
`agenttalk janitor --release-report`. It shows `WOULD RELEASE` with a size in bytes
for eligible checkouts, and `KEPT` with a reason for the others (`KEPT ... could not check`
means the check itself broke, and the report then exits 1). Then run
`agenttalk janitor --release <worktree-path>` for the one checkout you have finished
with (replace the placeholder with its path). Read the report again on the daily tick.
The report is a list to read, not a to-do list: a newly created checkout at the
remote tip also qualifies. Confirm its author has finished before naming a path.

The report is an estimate at the moment it checks, and it holds nothing for later.
Like the release, it looks once more at any path that a record names and that was
missing when the records were read, and keeps the checkout when that path exists
now. The release then repeats every check, so it can still keep a checkout the
report listed: a name, a link, a session, a record, the checkout or the remote can
change right after either look, and even the release's last look cannot close that
window entirely. The report takes no lane lock and keeps no claim; apart from its
fetch of the default branch, which updates Git's tracking ref for `origin`, it
writes nothing.

Both commands fetch `origin` and use its advertised default branch. Release requires
the checkout's exact HEAD to be an ancestor of that fetched branch; a squash merge
is refused even if its files match. The branch and commits survive. The checkout must
be registered here, inside the repository, configured scratch root or configured
temporary root, clean, and free of untracked files. Ignored files are kept unless
they belong to the janitor's shared cache list: `__pycache__`, `.pytest_cache`,
`.ruff_cache`, or `*.egg-info`. A `.env`, nested `.agenttalk`, database or other
evidence prevents removal; move evidence to its lasting home yourself.
Index flags that can hide edits (`assume-unchanged` or `skip-worktree`) also prevent
release. Clear them and inspect the files yourself before retrying. Local replacement
commits cannot stand in for the remote's real ancestry.

Links or junctions anywhere inside the checkout or on its path are refused, as are
folders without usable file identity. Configure physical paths instead of aliases
(for example the real directory behind a linked temporary folder). Active lanes,
launch requests and retained supervisor launch/configuration references also keep
the checkout; retire those references before retrying. Existing Windows file locks
are checked before deletion. On Linux or macOS the only in-use check is a lane's
token, held by a running `wrap --lane-id` session; confirm yourself that every
other user has stopped before releasing there. Relative or empty
working folders in launch records are ambiguous and prevent release; record the
absolute folders instead. Force reassignment keeps the old checkout linked to the
lane token: release refuses while the earlier session, or anything it started that
still holds the token, runs, even when the new generation has no worktree; it does
not wait. Remembered checkout links do not expire, so an old folder remains protected
while any newer session of the same lane holds the token. Older lanes can have relative worktree paths: release
checks those against both the main repository and the calling folder, and checks
any saved canonical worktree path too. Only `worktree_path` has these legacy
relative-path semantics: a stored `worktree_toplevel_canonical` must be absolute, and a relative one is
refused (by release and by `lane abandon --acknowledge-missing-worktree` alike), so repair it in
`lanes.json` first. A path relative to a different historical
starting folder cannot be inferred; record its absolute or canonical path before
release. An unrelated lane does not block release;
a refusal names the lane and its record. Both `.agenttalk/supervisor-state.json` and the alternate
`.agenttalk/state/supervisor-state.json` location are checked. A failed release
returns a non-zero exit code and never uses force or makes a WIP commit. A failed fetch refuses both modes; report mode
changes only Git's fetched metadata and removes nothing.

Release bypasses Git's file-system monitor and untracked-file cache so stale
answers cannot hide edits. It also hashes tracked files on both eligibility
passes, using Git's normal line-ending and clean conversions, so matching sizes
and timestamps cannot hide changed content. A nested repository is kept even
inside a cache folder, including `.GIT` metadata and bare repositories with
`HEAD`, `objects` and `refs` directly in their folder.

The hashing runs in bounded groups. One Git call hashes at most 1,024 files or
256 MiB, a file over 256 MiB goes alone, and a file with a clean filter (for
example Git LFS) goes alone in the first pass; the files with a filter are found
by one `git check-attr -z --stdin filter` call, and an answer that does not match
the files exactly keeps the checkout. Every call has its own minute, but the whole
check has no fixed total limit: a very large checkout can spend minutes here, and a
filtered file costs about 0.1 to 0.15 seconds per check on a Windows desktop, so
10,000 filtered files take tens of minutes. A targeted release checks twice (the
second time under the lane claims, just before removal); `--release-report` checks
each candidate once, so its time adds up across the checkouts and nothing is printed
until the checks return. Ctrl-C while the checks run, before removal begins, stops the
command and keeps the checkout; so does a failed or timed-out call, a file whose size
cannot be read, a file whose size or modification time changes during the check,
or an unexpected answer. An edit made after a file was hashed that preserves both its
size and modification time is not seen by this re-check.
Two earlier calls keep one fixed minute each
for the whole checkout: `git status --porcelain --untracked-files=all` and
`git ls-files -v -z` read the metadata of every file, so on a slow disk with very many
small files they can time out first, which also keeps the checkout. A single huge file,
a stuck filter or the filter query can still use up its own minute. None of this makes
large checkouts releasable in general.

As with the ordinary janitor, run while no process changes the tree or starts using
it. Checks are repeated just before `git worktree remove`, but cannot prevent a
concurrent filesystem change inside Git's deletion. A new lock or I/O failure at
that point can leave a partly removed checkout: inspect it, close its users, and
retry only after checking the remaining files. There is no force-delete fallback.
A concurrent path change during Git's deletion can also delete files outside the checkout.

### Batch scratch cleanup

Batch cleanup keeps a checkout when Git may be hiding tracked files or it contains
a materialized submodule: a repository checked out inside another repository.
Save or inspect that work before clearing the relevant
flags or removing the submodule yourself. A parent WIP commit cannot save changes
inside a submodule, including files in a submodule folder without its metadata.
Files deliberately omitted by sparse checkout do not trigger the new hidden-file
check. Present skipped files and assume-unchanged files are kept even if unedited;
cleanup does not change their flags or compare their contents.

To inspect a kept checkout, replace the placeholders in these command templates:

```text
git -C <folder> ls-files -v
git -C <folder> update-index --no-assume-unchanged -- <file>
git -C <folder> update-index --no-skip-worktree -- <file>
```

Lowercase tags mean assume-unchanged, uppercase `S` means skip-worktree, and
lowercase `s` means both. First save or inspect the work; clear only the flags you
have inspected, then retry. If the index could not be checked, inspect the listing
and resolve that failure before clearing anything. No command above runs automatically.

Live-checkout close records are also conservative: deliberately assumed files,
including those created with `core.ignoreStat=true`, cause HOLD without a dirty
artifact until inspected and their flags cleared, or a truthful dirty artifact is
recorded. Changed status reads show submodule changes even when project ignore
settings hide them; an untracked build file in a submodule can therefore cause
HOLD. Clean that submodule or record a truthful dirty artifact. Close inspects
nested submodules, using about five Git calls per initialized submodule with no overall limit. Lane and
acceptance attestation parity (#797) and old malformed close records (#798) remain
separate work. The stricter `janitor --release` flag and full-content checks above
retain their existing sparse-checkout limits.

Look first. This command removes nothing:

```
agenttalk janitor                          # report only (default)
```

**Check your settings before cleanup.** If `.agenttalk/config.json` is missing,
the janitor uses the standard settings. A missing setting or `null` also uses
its standard value. If the file exists but cannot be read as a JSON object,
the janitor stops before scanning (exit 2). Check that you can read the file
and that its contents are valid JSON.

Under `scratch`, use a folder path or a group of settings. Use nonblank text
for `root` and `tmp_root`. For `keep_days` and `tmp_keep_days`, use a whole
number of zero or more. For example, write `"tmp_keep_days": 30` without
quotes around the number. Unknown names stop cleanup. Start comment names
with `_`.

If a list of names to protect (`foreign` or `default_branches`) is invalid,
cleanup stops too. These checks also apply to `--release` and `--release-report`
because the folders limit which checkouts can be removed. If a list of names
to look for (`repo_dir_families`, `repo_file_families` or `tmp_families`) is
invalid, the preview and `--apply` explain how to fix it and skip that list.
Other rules can still select items for removal. Use a list of nonblank names
or patterns, such as `["my-project-*"]`.

The preview names up to 15 candidates for removal,
oldest first. "And N more marked for removal" means that
`--apply` looks at those too, although their names are missing here. A later check can still keep any of them.
The 15 places do not limit what is kept: the report says why it keeps a working folder, but a folder that
holds several checkouts can appear as one line. Old items kept in the temporary folder have up to 15
places of their own, and entries marked foreign are listed separately.
It keeps a leftover working folder under `.worktrees/` that holds agenttalk data
(`.agenttalk`) or a `.env` file. Other ignored files alone do not protect
a folder that Git no longer lists. When looking for old tasks, it skips
a folder directly under the shared scratch root if the folder itself is named `.git` or `.agenttalk` or
contains either name at its top level. A `.env` file alone does not protect the project there.
The janitor keeps the whole task folder if it holds Git history anywhere inside, so move or delete it by hand.
When you set `AGENTTALK_STORE_FENCE`, the janitor checks for Git history from the cleanup folder
up to and including the fence folder.
Only working folders Git still lists get the chance to save changes as a commit. An old lane folder in
another place can still be deleted with its data ([#1380](https://github.com/zoolok17/agenttalk/issues/1380)).
Do not use `--apply` while anything it could remove might contain work or messages you need.
Keep the scratch and temporary folders separate, with neither inside the other. If they overlap, one check
can say it kept a folder while another selects that folder or its contents for deletion. Do not run `--apply`
in that case.

Then, to clean up with the configured age window:

```
agenttalk janitor --apply                  # clean up
```

Or, to use seven days for the scratch root, first run `agenttalk janitor --keep-days 7`. This can show
folders the first preview missed. The same 15-item limit applies. Check the folders again. Run the following
command only if everything it could remove is safe to delete.

```
agenttalk janitor --apply --keep-days 7    # override the scratch-root staleness window
```

**Shared temporary files are shown and kept by default.** Starting in 0.113.0,
old files, folders and links matching built-in names such as `pytest-of-*` or
`surefire*` appear as `KEPT`. The preview lists up to 15 removal candidates
first, then up to 15 kept temporary items, oldest first in each group.
It reports missing names separately as “N more marked for removal” and
“N more kept in the temporary folder”. The limit does not hide why a working folder is kept.
Kept temporary items do not count toward removals or prompt
`agenttalk doctor` to suggest cleanup. Other cleanup rules still apply.

If you relied on automatic removal, add `tmp_families` to the `scratch` object
in `.agenttalk/config.json`. Use a nonempty list of case-sensitive name patterns.
For example, if only your project uses names starting with `orchard-build-`,
your settings could include this pair of entries.

```json
{"scratch": {"tmp_families": ["orchard-build-*"], "foreign": ["orchard-build-archive"]}}
```

Your list replaces the built-in patterns. The janitor protects entries that it finds in the
temporary folder and whose exact name is in `scratch.foreign`. If it cannot list that folder,
another check can still select them, as explained further below. A missing or empty list, a single string or a list with invalid
entries leaves the built-in matches protected. Changing `scratch.tmp_keep_days`
alone never permits removal. It sets the age threshold, one day by default.

**A broad pattern can delete another project's work.** Use only names your project
owns exclusively, or set `scratch.tmp_root` to a folder only your project uses
and list the patterns there. Review `agenttalk janitor` before using `--apply`.

Both the report and `--apply` keep a registered checkout that a lane, a launch or a
supervisor record still names, and a checkout whose lane session is running. They apply the
same activity rules as `janitor --release` (the eligibility rules differ: `--release` also
needs a merged branch). The line reads `REFUSED (kept) <path>: <reason>`. A kept checkout is
not a failure and does not change the exit code; a record that cannot be read is also kept,
and the reason says it could not be checked. A folder that holds several checkouts is kept
whole when any one is in use, and no work-in-progress commit is made on any of them. The
report is a preview: `--apply` reads the records again, takes the lanes' non-waiting
occupancy claims, and, just before the delete, compares the checkouts under the folder with the
ones it checked (a folder that held none is compared too, so a checkout registered after the
report keeps it). From then to the end of that folder's delete it holds the lock that every lane
writer takes, and makes its last read of the records, with a claim on any lane that names a
checkout only now. A lane command run during a large delete therefore waits for it (it gives up
after 10 seconds). The 15 places do not limit these lines, but a folder that holds several checkouts can appear as one line. Each `REFUSED (kept)` line for a checkout in use ends with what to do next: leave it until what uses it has finished (or the record that names it is retired), then run the sweep again. The list of checkouts compared at the delete is read as bytes with NUL boundaries, so non-ASCII names are handled; a list that cannot be read reliably keeps the candidate as FAILED (not checked). When Git cannot list the registered checkouts at the delete, a candidate that is not a link is kept and reported as FAILED (a failed listing is never read as "none registered"). Such candidates are listed under their own heading, which says not to remove them by hand: a folder whose checkout status could not be established may hold a live checkout. When the report's own list could not be had, nothing is removed, links included (see below). Limits: a record is evidence that something may be using the checkout, not
proof that a process is; a checkout registered in the instant after the last comparison is not
seen; `janitor --release` takes its lock only when a lane named the checkout at the first look,
so a lane record written after its last read is not seen there (follow-up); a checkout that Git does not list is not looked up; and a folder that
is renamed by another program in the instant between the last look and the delete cannot be
stopped by any check made by path.

In order:

1. **Report mode** (default): lists scratch candidates under the
   repository root (allow-listed name families only, configurable),
   `.worktrees/` (no name pattern is required there, unlike the repository
   root, but the janitor skips entries named `.agenttalk`, `.claude`, `docs` or `tools` and
   names starting with `launch-`, `MANUAL-` or `.wt-`), the
   temporary folder (only old matches of your explicit `scratch.tmp_families`
   list qualify for removal), and
   the scratch root (a task directory whose
   NEWEST file anywhere in its tree, not the directory's own mtime, is
   older than `keep_days` - a directory's mtime does not change when a
   file nested inside it is edited). Reports, for every registered git
   worktree, whether it has ANY uncommitted change (tracked or
   untracked - but NOT ignored: `git status --porcelain` never lists an
   ignored file, so ignored content is checked separately before removal).
   A location the
   janitor could not even list (e.g. an ACL-denied directory) is reported
   as `FAILED to list`, never silently skipped or swallowed, named
   relative to its scanned root, with the system's reason and no file
   name repeated from the error.
2. **`--apply`**: only for dirty worktrees inside a candidate that has passed
   the keep checks and is about to be removed, commits ALL changes (tracked
   and untracked) as a WIP commit on the worktree's OWN branch. Other registered
   worktrees are left alone. The main checkout is never WIP-committed, even
   when reached through a link or a path containing `..`. Worktree identity
   uses the physical folder; the original path is retained for link checks.
   Use real paths for folders you set yourself: a linked scanned root refuses deletion.
   The one exception is the system's default temporary folder, see Report mode.
   A candidate inside a registered worktree is kept unless the whole worktree
   is a removal candidate; the janitor does not commit an active checkout just
   to delete one folder inside it.

   In a working folder Git still lists, `--apply` keeps the folder if it finds
   `.agenttalk`, `.env` or an ignored file outside the known cache directories:
   `__pycache__`, `.pytest_cache`, `.ruff_cache`, or `*.egg-info`. This shared
   list lives in `janitor.IGNORED_CACHE_DIR_PATTERNS`. `.agenttalk` and `.env`
   count even inside a cache or when not ignored by Git. Under the project's own
   `.worktrees/`, it also checks unlisted folders for `.agenttalk` and `.env`.
   Other ignored files alone do not protect an unlisted folder. The search for
   `.agenttalk` and `.env` does not look inside `.git` and does not follow links.
   The report gives the keep
   reason, and no WIP commit is made there. An unreadable contents check also
   keeps the worktree. Cache names are an explicit cleanup policy: do not put
   irreplaceable files inside those directories.

   A dirty worktree is REFUSED
   OUTRIGHT (neither committed nor removed) on a default branch
   (`master`/`main` by default, configurable), a detached `HEAD`, or if
   the commit itself fails for any reason - `git` unresolvable, `git add`
   or `git commit` returning a non-zero exit code (a refusing pre-commit
   hook, `commit.gpgsign` without a key, no configured user identity), or
   the worktree still showing as dirty immediately after the commit. A
   directory is only ever removed once its worktree is confirmed CLEAN,
   never on the strength of "the commit command was run" - never
   `--no-verify`: a refusing hook should keep the work, not be bypassed.
   A detached-HEAD WIP commit would be reachable from no ref and become
   effectively lost the moment its directory is removed, so a detached
   worktree is refused the same way a default-branch one is, even though
   `git worktree add --detach` is Rule 2's own recommended form for a
   review worktree - commit it onto a real branch (or leave it) before
   closing the task if it must survive `--apply`. A CLEAN detached
   worktree is not automatically safe either: if its HEAD holds a commit
   that no branch, tag, or remote-tracking ref contains, it is refused
   too, dirty or not - pruning a clean-looking worktree like that would
   drop the only ref keeping that commit reachable. Remote-tracking refs
   count deliberately: Rule 2's own recommended review-worktree form is
   routinely detached at a fetched PR head that lives only under
   `refs/remotes/origin/*` until it lands on a local branch, and without
   crediting that, an ordinary, disposable review checkout would be
   refused on every single run for as long as it exists.

   A refusal applies in BOTH directions: a scratch task directory that
   itself looks stale by age but CONTAINS a refused worktree (exactly
   Rule 2's own recommended `<scratch>/wt-<sha>` layout, nested a level
   or two under a task directory) is refused right along with it, not
   removed out from under the worktree the moment the refusal line
   prints. Ownership matters too, not just discovery: ANY tree holding a
   `.git` entry (a clone's own `.git` directory, or a worktree's gitdir
   FILE) that is not a registered worktree of THIS repository is refused
   outright - another seat's dirty worktree living under the shared
   scratch root (Rule 1), a standalone clone nobody registered anywhere,
   or even this repository's OWN worktree if its `.git/worktrees/<name>`
   admin entry has separately gone missing, is invisible to `git
   worktree list` here and gets exactly the same protection as if it
   were. This ownership check is NOT limited to the scratch root or the
   repository root - it applies inside `.worktrees/` too: that location's
   "no name pattern is required" design (see
   Report mode, above) means the family filter is absent, not that
   ownership stops mattering; an unregistered tree dropped there is
   refused exactly like one found anywhere else. When git itself cannot
   be trusted (unresolvable, or `worktree list` failing) the same
   refusal applies even more broadly: any directory the janitor cannot
   ask git about at all is refused if its own tree contains a `.git`
   entry anywhere, or if any part of that tree could not even be listed
   - staleness age never overrides either check. Removes the allow-listed
   candidates - a symlink or junction candidate is removed AS THE LINK
   ITSELF; its target (and anything behind it, `.git` or otherwise) is
   never touched, entered, or overwritten. Runs `git worktree prune`.
3. **Removals that fail** (e.g. sandbox-restricted ACLs on Windows, or a
   link that resists even a plain unlink): the path is KEPT, never
   forced, and printed under `FAILED` with the reason, named relative to
   the scanned root it was found in (`[repo]`, `[tmp]` or `[scratch]`,
   the roots on the report's first line). The janitor only ever uses the
   ordinary delete:
   - For `scratch.root` and `scratch.tmp_root`, use ordinary paths without `\\?\` or `\\.\` — preview and `--apply`
     stop before listing anything (exit 2) if a setting uses either prefix, points to a folder containing
     `.git` or `.agenttalk`, names or leads into `.git`, `.agenttalk` or `.worktrees`, or cannot be checked.
   - **Before scanning,** it checks the repo, scratch and temp roots themselves
     and every parent, starting at the drive or filesystem root. Each existing
     root and parent must be a plain folder with a readable file identity.
     A linked ancestor is refused even
     when it was there all along, including a relocated profile reached through
     a junction. The report names the failed ancestor; no root is scanned and
     no cleanup runs when this check fails. Configure the actual destination
     path if cleanup there is intended, rather than a path through a link.
     The one exception is the temp folder the system names, used when
     `scratch.tmp_root` is not set. It is first resolved to its real place, so
     a macOS temp folder under the `/var` link, or a Windows temp folder that
     is a junction, is scanned there. The system takes that name from `TMPDIR`,
     `TEMP` or `TMP` when one is set, so a link named by one of those is
     resolved too. A path saved in `scratch.tmp_root` is checked as written,
     and so are the repo and scratch paths: give their real places. A link
     inside the temp folder is still never followed. A share that supplies no
     file identity is refused; choose a filesystem that provides stable file
     identities.
     A root that does not exist yet is recorded as absent; if it appears before
     apply, cleanup is refused. The default scratch location is the sibling of
     the physical repository, even when the repository path contains `..`.
     Explicitly configured paths stay as written so their links remain visible.
   - **Before changes,** it checks those same roots and parents again. A changed
     identity, link or unreadable folder keeps the candidates and reports `FAILED`.
     These checks run before worktree commits, each delete and worktree pruning.
     The scan records the device and file number (`st_dev`, `st_ino`), so
     replacing a root or parent with another plain folder is refused too.
   - **Before each delete,** it checks with lstat, never following a
     link, three things:
     - **The folders above the candidate:** the scanned root and every
       folder below it, down to the candidate's parent, must still be
       plain folders. A folder link (junction, symbolic link or other
       reparse point) there keeps the candidate.
     - **A candidate that became a link:** one that was not a link when it
       was found and is one now is kept and reported.
     - **A candidate that was already a link:** if it was a link when it
       was found, the link itself is removed, and what it points to is
       left alone. If it is no longer a link, it is kept.

     The scanned root itself is identity-checked. Strictly below that root,
     this check still compares link or not-link status, rather than file
     identities. A check that fails keeps the candidate.
   - **The ordinary delete** removes a folder link found inside the
     candidate as the link itself, without entering it.
   - **When a delete fails,** the remaining files are left as they are
     after the failed attempt. Files removed before the failure stay
     removed, and read-only flags may have been cleared, since the
     ordinary delete clears them first.
   - **No takeover:** the janitor never takes ownership, grants itself
     permissions or mirrors an empty folder over a stubborn one. Those
     steps walk into a folder link nested in the tree and act on whatever
     lies behind it ([#342](https://github.com/zoolok17/agenttalk/issues/342)).
   - **Absent and removed** are reported only for a confirmed not-found.
     A path whose details cannot be read is `FAILED`.

   **The limit:** these checks cannot see a folder swapped for a link by
   another process during the delete itself. agenttalk is a trusted,
   single-user local tool, and the janitor runs while no other process
   rewrites that tree, so such a swap is out of scope.

   Use `--apply` only on paths whose roots and parents pass these checks, while no
   other process is moving or replacing those folders. Review the report first.
   Use real paths for folders you set yourself. The janitor follows the system's
   default temporary folder to its real location. It never commits the main
   checkout through a link, and it does not commit active worktrees that are
   outside the removal candidates. Save ignored files yourself before cleanup.

   **Keep the scratch and temporary folders separate, with neither inside the other. If they overlap, one check
   can say it kept a folder while another selects that folder or its contents for deletion. Do not run `--apply`
   in that case.**

   A refused scan or any `FAILED` item returns a non-zero exit code, including
   a failure reported during apply. Expected keeps (such as ignored work) are
   reported as `REFUSED (kept)` and are not removal failures. An
   unlisted folder under `.worktrees/` that contains `.agenttalk` or `.env` (a
   file or a folder) is kept; the inside of `.git` is not checked. If the initial
   scan cannot list a subfolder, it leaves the folder in place, reports
   `FAILED to list` and exits 1.
   This protects only lanes under `.worktrees/`: an old lane elsewhere, used as
   the scratch folder, can still be deleted with its data (#1380). A folder
   directly under scratch that is, or directly holds, `.git` or `.agenttalk` is
   skipped and reported.
   The janitor protects what it sees when it looks, so
   stop programs that write there before you run `--apply` (#1366).
   Look at each `FAILED` path and do what the report says next to it: where it
   says not to remove something by hand, do not. The command is idempotent:
   re-running after fixing permissions removes what's left.

Throughout the main project except under `.worktrees/`, `agenttalk janitor` keeps items Git tracks and folders containing
tracked files (even ones just added with `git add`), and if Git cannot list them, it keeps every cleanup candidate
there and reports it as not checked.

The janitor never touches the main checkout's `.agenttalk/` (the bus) or the
target behind a symlink/junction candidate. The check of the temp root also
keeps and reports a configured `"foreign"` entry (`scratch.foreign` in config). Once it has found
that entry, no other check removes it, what lies in it or a folder above it. If the temporary folder
cannot be listed, another check can still select them. So keep the two folders separate, and solve a
`FAILED to list` line before you use `--apply`. Outside
`.worktrees/` (where no name pattern is required) and the scratch root (where old task folders can qualify without
matching a name family), it never removes something that doesn't match an
allow-listed name family.

`agenttalk doctor` warns when registered worktrees or scratch-family
candidates exist outside the scratch root, so this doesn't need to be
checked by hand.

Doctor does not look through the files inside the task folders of the scratch
root (`<scratch root>/<agent>/<task>`); on a large team folder that took many
minutes. It opens each task folder once, and says so if the scratch root, an
agent folder or a task folder cannot be opened. A problem inside an old task
folder (a subfolder that cannot be listed, or a `.git` entry of another clone,
also one directly in the task folder) is reported only by `agenttalk janitor`.
Neither command reports it for a task folder that was used recently.

**A list of checkouts that Git could not give is unknown, never zero (#901).**
The report, the sweep and doctor read one list of the registered checkouts,
`git worktree list --porcelain -z`, which needs Git 2.36 or newer. If it
cannot be had or read in full (Git missing or not runnable, a non-zero exit
whatever it printed, output cut short or not valid text, no checkout named)
the report prints `registered worktrees: unknown (<reason>)` and an unknown
dirty count, still lists the candidates it can safely find, and says what to do
(fix the Git problem for that repository, review `safe.directory` for a
repository you trust, or upgrade Git). `--apply` then fails and keeps every
folder, links included, with no commit and no prune, even when there is
nothing to remove; a count after the prune that cannot be read prints
`registered worktrees after prune: unknown (<reason>)` and fails the sweep.
Doctor warns that the checkouts could not be checked, and its JSON reports
`outside_worktrees` as `null` (not `0`); its other keys do not change. Under an
active store fence (`AGENTTALK_STORE_FENCE`), doctor does not ask Git for this
list at all: it always warns that the registered checkouts could not be checked
within the current store fence, with `outside_worktrees` `null`, and still
checks the scratch folders (#1005). Nothing
retries the list or falls back to the plain text form. A Git that fails to run in any way counts as a list that
could not be had: the same "unknown", never an error message of its own. The janitor sets no time limit on Git, so a
Git that hangs still makes it wait (#931).

**The exit codes of the report.** The report (`agenttalk janitor` without `--apply`) exits 0 when it could give a
useful report and no scan root had an access error: a partial report with an unknown list of checkouts is still a
report, and says so. It exits 1 when a scan root or one of its parents could not be read (an access error), and
`--apply` exits 1 when any item FAILED. Under `AGENTTALK_STORE_FENCE` a list that cannot be had cannot be fenced, and
a path the fence refuses before the work starts ends the command with exit 2, with no partial report. A refusal during
`--apply` is different: at the sweep's later checks it stops the sweep before the prune, and at the count after the prune it
makes the count unknown; both fail the sweep with exit 1, after the report and its summary are printed.

Two limits remain, because the check made at the delete looks only at the
checkouts *under* a candidate: a checkout registered after the first list
whose path *contains* the candidate is not seen, and neither is a
registration made during the delete itself. Both need someone to register a
checkout in the middle of a sweep.

**Cost.** The ownership check (the `.git`-in-tree walk above) runs for
every directory candidate, including every registered worktree under
`.worktrees/` - a full checkout, not just its metadata - on every
`agenttalk janitor` run and every `agenttalk doctor` run. Stale task folders
under the scratch root are walked by the janitor only.
Measured at roughly 1.8x the walk time of a build without it, on a
20,000-file stale task in one synthetic benchmark. Fine for ordinary
task/scratch sizes; worth revisiting (e.g. one shared walk instead of a
separate one per check) if `doctor` latency becomes noticeable on a
much larger tree.

**`refs/remotes` breadth.** A remote-tracking ref added from a
LOCAL-PATH remote (another seat's clone, added as a `git remote`) counts
toward reachability too. That local remote's own object store can later
be pruned or deleted, and a subsequent `fetch --prune` would drop the
only pointer keeping such a commit "reachable" as far as this check is
concerned. In the ordinary case - a real server remote (GitHub, etc.) -
the commit still exists upstream regardless of what happens locally, so
this is not a local data-loss path; it is called out here as a known
edge case of a local-only setup, not because it needs a different
default today.

## Rule 4: cleanup is part of "done"

A batch is not closed until the janitor report is empty (or its leftovers
are named in the close record). A close-out checklist for a slice or
release ends with: janitor run, worktree list short, `git status`
warning-free, and the OS temp root and repository root free of agenttalk
scratch.
