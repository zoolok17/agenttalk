# Changelog entry files

**In plain words:** each change adds one small file here instead of editing the shared `Unreleased` lines of `CHANGELOG.md`, so two
pull requests never touch the same lines. At a release, one command gathers the files into `CHANGELOG.md`.

**Status:** the tool is in `scripts/changelog_tool.py`.

## The file

- **Name:** `<issue>-<short-slug>.<added|changed|fixed|removed>.md`, for example `285-entry-files.added.md`. Use the issue number, never the
  pull request number (it is not known at the first push), and `0` when there is no issue. Two pull requests on one issue use different slugs.
  The short slug uses only lowercase letters, digits and hyphens. A missing or unknown section is refused; there is no default.
- **Body:** exactly today's entry, in the house style of `CONTRIBUTING.md`. It starts with `- **` and holds no heading line (no line
  that starts with `#` and a space).
- This `README.md` is the only other file allowed in the folder. Anything else is refused, never skipped.

## Checking a pull request

`python scripts/changelog_tool.py check` (the workflow reads the base, head and labels from the event file only). It passes when the pull
request adds a valid entry file, is a release, or a maintainer added the `no changelog` label. Three things are checked even with the label:
the released part of `CHANGELOG.md` is unchanged (it is the exact tail, and no released heading repeats); no entry file repeats text that is
already in `CHANGELOG.md`; and a pull request that is not a release does not edit `Unreleased`.

Outside GitHub, pass `--base <base-commit> --head <head>`; without them the command expects the GitHub event file. Reviewers still check the wording: the tool does not.
Each author touches only their own entry file; the reviewer asks about every changed or deleted entry file already on the main branch.

By hand, for a stale head left behind by a release: `check --base <merge-base> --head <head> --against <master>`. It reports "no
interaction" only if the head holds only its own entry files, the merge is clean, none of its text is in the merged `CHANGELOG.md`, no
other pending entry has the same body, and nothing under `tests/`, `scripts/` or `.github/` changed on master since the merge base.
Anything else gets no automatic exemption, and the output says why.

## Releasing

`python scripts/changelog_tool.py gather --version X.Y.Z --date YYYY-MM-DD [--dry-run]`, in a disposable release checkout with a clean
folder. The entries already under `Unreleased` stay ahead of the gathered ones, in the order Added, Changed, Fixed, Removed (then by issue
number, then slug). The released part of the file keeps its exact bytes.

It refuses, with exit code 2 and nothing changed, when the version is already in the file; when an entry's text is already in it; when
`CHANGELOG.md` or any file here differs from `HEAD` in the folder **or in the index** (ignored files count); when a name or body is bad; or
when two entry files have **identical bodies, whatever their names or sections** (it never picks a winner: keep one).

**Bodies are compared as whole text, with CRLF and LF read the same and every other character counted.** Reworded text, a changed space or
a missing final newline are different bodies; this is not a check of meaning.

**Release headings.** A released section starts a line with exactly `## [X.Y.Z]`; its version, not its date, is its identity. Any other
line that looks like a version heading (leading spaces, two spaces, a tab, or no space after the hashes) is refused, in both `check` and
`gather`, with "release heading spacing not supported". An entry body may not contain any such line either, in any spacing, so an example
cannot reach `CHANGELOG.md` as a fragment. One limit remains, because no Markdown is parsed: a column-0 `## [x]` written by hand inside a
fenced example in `CHANGELOG.md` counts as a real heading, so do not write one.

If the replacement fails the command exits 1 and nothing changed. If a deletion fails afterwards it exits 3 and prints the one recovery:
`git restore --source=HEAD --staged --worktree -- CHANGELOG.md changelog.d`, then run the same command again. Do that before anything else
is edited or committed in that checkout.
