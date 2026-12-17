"""Changelog entry files: check a pull request, and gather the entries into CHANGELOG.md for a release.

    changelog_tool.py check  [--base SHA --head SHA] [--label NAME ...] [--against REF]
    changelog_tool.py gather --version X.Y.Z --date YYYY-MM-DD [--dry-run]

Exit codes: 0 fine; 1 a rule failed (check), or CHANGELOG.md could not be replaced (gather; nothing changed);
2 refused before anything changed; 3 a gather stopped partway (the message gives the one recovery).
Standard library only. Run `gather` in a disposable release checkout.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

SECTIONS = ("Added", "Changed", "Fixed", "Removed")
ENTRY = re.compile(r"(\d+)-([a-z0-9][a-z0-9-]*)\.(added|changed|fixed|removed)\.md")
# A released heading starts the line with `## [`; group 1 is the version, its identity whatever its date. Anything else
# that looks like one (LIKE) is refused by spacing_problem, never guessed at: fences and comments are not parsed.
RELEASED = re.compile(rb"^## \[(?!Unreleased\])([^\]\r\n]*)\]", re.M)
LIKE = re.compile(rb"^[ \t]*##[ \t]*\[(?!Unreleased\])[^\r\n]*", re.M)
README = "changelog.d/README.md"
LABEL = "no changelog"
RECOVER = "git restore --source=HEAD --staged --worktree -- CHANGELOG.md changelog.d"
INTERRUPTED = f" If a gather of this version was interrupted in this checkout, recover with: {RECOVER}"
# Paths whose change since the merge base may change what reads an entry or how it is judged.
READERS = ("tests/", "scripts/", ".github/")


class Refusal(Exception):
    def __init__(self, message: str, code: int = 2) -> None:
        super().__init__(message)
        self.code = code


def git(repo: Path, *args: str, ok: tuple[int, ...] = (0,)) -> subprocess.CompletedProcess:
    done = subprocess.run(["git", *args], cwd=repo, capture_output=True, timeout=60)
    if done.returncode not in ok:
        raise Refusal(f"git {args[0]} failed ({done.returncode}): {done.stderr.decode(errors='replace').strip()}")
    return done


def norm(raw: bytes) -> str:
    """The one line-ending rule for comparing bodies: CRLF and LF read the same, every other character counts."""
    return raw.decode("utf-8").replace("\r\n", "\n")


def split(raw: bytes) -> tuple[bytes, bytes]:
    """The part above the first released heading, and the released part from it on (never decoded or rewritten)."""
    first = RELEASED.search(raw)
    return (raw[: first.start()], raw[first.start() :]) if first else (raw, b"")


def spacing_problem(raw: bytes) -> str | None:
    """A version-like heading with other spacing (leading spaces, two spaces, a tab, none) is refused, anywhere."""
    odd = [m.group().decode(errors="replace") for m in LIKE.finditer(raw) if not m.group().startswith(b"## [")]
    return f"release heading spacing not supported: {odd[0]!r}; write '## [X.Y.Z]' at line start" if odd else None


def history_problem(old: bytes, new: bytes) -> str | None:
    """The released part is untouched: it is the exact tail of the new file, and no released version repeats."""
    if problem := spacing_problem(new):
        return problem
    found = RELEASED.findall(new)
    repeated = sorted({h for h in found if found.count(h) > 1})
    if repeated:
        return f"released version {repeated[0].decode(errors='replace')} occurs more than once (whatever its date)"
    tail = split(old)[1]
    if not new.endswith(tail) or (tail and len(new) > len(tail) and new[-len(tail) - 1 : -len(tail)] != b"\n"):
        return "the released part of CHANGELOG.md is not the same, byte for byte, as at the merge base"
    return None


def parse_entries(files: dict[str, bytes]) -> tuple[dict[str, str], list[str]]:
    """Valid entries as {path: body}, and a message for every file that is not one (README.md is not an entry)."""
    good, bad = {}, []
    for path, raw in sorted(files.items()):
        if path == README:
            continue
        try:
            body = norm(raw)
        except UnicodeDecodeError:
            body = ""
        if path.count("/") != 1 or not ENTRY.fullmatch(path.split("/")[-1]):
            bad.append(f"{path}: the name must be <issue>-<slug>.<added|changed|fixed|removed>.md (issue 0 for none)")
        elif not body.startswith("- **") or re.search(r"(?m)^#+ |^[ \t]*##[ \t]*\[", body):
            bad.append(f"{path}: the body must start with '- **' and hold no '#' heading or version-heading-like line")
        else:
            good[path] = body
    return good, bad


def twin(good: dict[str, str]) -> tuple[str, str] | None:
    """Two pending entries with the same whole body, whatever their file names or sections."""
    seen: dict[str, str] = {}
    for path, body in good.items():
        if body in seen:
            return seen[body], path
        seen[body] = path
    return None


def show(repo: Path, rev: str, path: str) -> bytes:
    return git(repo, "show", f"{rev}:{path}", ok=(0, 128)).stdout


def read_tree(repo: Path, rev: str) -> dict[str, bytes]:
    names = git(repo, "ls-tree", "-r", "-z", "--name-only", rev, "--", "changelog.d").stdout.split(b"\0")
    return {n.decode(): show(repo, rev, n.decode()) for n in names if n}


def commit(repo: Path, rev: str) -> str:
    return git(repo, "rev-parse", "--verify", "--end-of-options", f"{rev}^{{commit}}").stdout.decode().strip()


def exemption_refusal(repo: Path, mb: str, head: str, against: str, mine: dict[str, str]) -> str | None:
    """Why a stale entry-only head cannot be waved through against the current master, or None if nothing interacts."""
    names = git(repo, "diff", "--no-renames", "--name-only", "-z", mb, head).stdout.decode().split("\0")[:-1]
    if not names or any(not n.startswith("changelog.d/") for n in names):
        return "the head changes more than its own files in changelog.d/"
    moved = git(repo, "diff", "--no-renames", "--name-only", "-z", mb, against).stdout.decode().split("\0")[:-1]
    if any(m.startswith(READERS) for m in moved):
        first = next(m for m in moved if m.startswith(READERS))
        return f"{first} changed on master since the merge base: tests, helpers and checking rules are not scanned"
    merged = git(repo, "merge-tree", "--write-tree", head, against, ok=(0, 1))
    if merged.returncode:
        return "the merge with master is not clean"
    tree = merged.stdout.decode().split()[0]
    text = norm(show(repo, tree, "CHANGELOG.md"))
    pending, _ = parse_entries(read_tree(repo, tree))
    for path, body in sorted(mine.items()):
        if body in text:
            return f"{path}: its text is already in the merged CHANGELOG.md (released on master)"
        other = next((p for p, b in pending.items() if p != path and b == body), None)
        if other:
            return f"{path} and {other} have the same body (an entry renamed on master): both would be recorded"
    return None


def check(repo: Path, base: str, head: str, labels: set[str], against: str | None = None) -> list[str]:
    mb = git(repo, "merge-base", base, head).stdout.decode().strip()
    old, new = show(repo, mb, "CHANGELOG.md"), show(repo, head, "CHANGELOG.md")
    good, bad = parse_entries(read_tree(repo, head))
    if pair := twin(good):
        bad.append(f"{pair[0]} and {pair[1]} have identical bodies (whatever the section in the name): keep one")
    if problem := history_problem(old, new):
        bad.append(problem)
    text = norm(new)
    bad += [f"{p}: its text is already in CHANGELOG.md (a half-finished gather?)" for p, b in good.items() if b in text]
    release = RELEASED.findall(new)[:1] != RELEASED.findall(old)[:1]
    unreleased = [norm(split(raw)[0]).partition("## [Unreleased]")[2] for raw in (old, new)]
    if not release and unreleased[0] != unreleased[1]:
        bad.append("[Unreleased] was changed: put the entry in a file in changelog.d/ instead")
    diff = git(repo, "diff", "--name-only", "-z", "--diff-filter=AM", mb, head, "--", "changelog.d")
    added = diff.stdout.decode().split("\0")[:-1]
    if not (release or LABEL in labels or any(n in good for n in added)):
        bad.append(f"add changelog.d/<issue>-<slug>.<added|changed|fixed|removed>.md, or ask for the '{LABEL}' label")
    if against and not bad:
        mine = {p: good[p] for p in added if p in good}
        refusal = exemption_refusal(repo, mb, head, commit(repo, against), mine)
        bad += [f"no automatic exemption: {refusal}"] if refusal else []
    return bad


def build(raw: bytes, version: str, date: str, good: dict[str, str]) -> bytes:
    """The new file: pending entries released as one version above the untouched old tail."""
    top, tail = split(raw)
    eol = "\r\n" if b"\r\n" in top else "\n"
    before, marker, rest = top.decode("utf-8").replace("\r\n", "\n").partition("## [Unreleased]")
    parts = re.split(r"(?m)^### (.+)\n", rest)
    if not marker or parts[0].strip():
        raise Refusal("CHANGELOG.md needs '## [Unreleased]' followed by '###' headings: nothing is silently skipped")
    sections: dict[
        str, str
    ] = {}  # existing entries come first; a repeated subsection name is combined, never overwritten
    for heading, text in zip(parts[1::2], parts[2::2], strict=False):
        sections[heading] = "\n\n".join(filter(None, [sections.get(heading), text.strip("\n")]))
    for path in sorted(good, key=lambda p: (int(p.split("/")[1].split("-")[0]), p)):
        heading = ENTRY.fullmatch(path.split("/")[1]).group(3).capitalize()
        sections[heading] = "\n\n".join(filter(None, [sections.get(heading), good[path].strip("\n")]))
    order = [h for h in sections if h not in SECTIONS] + [h for h in SECTIONS if h in sections]
    block = "".join(f"### {h}\n\n{sections[h]}\n\n" for h in order if sections[h])
    text = f"{before}## [Unreleased]\n\n## [{version}] - {date}\n\n{block}"
    return (text.replace("\n", eol) if eol == "\r\n" else text).encode("utf-8") + tail


def dirty(repo: Path, on_disk: list[str]) -> list[str]:
    """Files or staged changes that differ from HEAD: working files by hash (Git's own rules), then the index."""
    listed = git(repo, "ls-tree", "-r", "-z", "HEAD", "--", "CHANGELOG.md", "changelog.d").stdout.split(b"\0")
    at_head = {e.split(b"\t", 1)[1].decode(): e.split()[2].decode() for e in listed if e}
    staged = git(repo, "ls-files", "-z", "--", "CHANGELOG.md", "changelog.d").stdout.decode().split("\0")
    names = sorted(set(at_head) | {s for s in staged if s} | set(on_disk))
    present = [n for n in names if n in on_disk]
    listing = git(repo, "hash-object", "--", *present).stdout.decode().split() if present else []
    hashes = dict(zip(present, listing, strict=True))
    out = [n for n in names if hashes.get(n) != at_head.get(n)]
    if git(repo, "diff", "--cached", "--quiet", "HEAD", "--", "CHANGELOG.md", "changelog.d", ok=(0, 1)).returncode:
        out.append("(staged changes)")
    return out


def gather(repo: Path, version: str, date: str, dry_run: bool) -> int:
    if not (re.fullmatch(r"\d+\.\d+\.\d+", version) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", date)):
        raise Refusal("give --version as X.Y.Z and --date as YYYY-MM-DD")
    path = repo / "CHANGELOG.md"
    raw = path.read_bytes()
    folder = repo / "changelog.d"
    files = {f.relative_to(repo).as_posix(): f.read_bytes() for f in sorted(folder.rglob("*")) if f.is_file()}
    good, bad = parse_entries(files)
    if version.encode() in RELEASED.findall(raw):
        raise Refusal(f"## [{version}] is already in CHANGELOG.md.{INTERRUPTED}")
    for name, body in good.items():
        if body in norm(raw):
            raise Refusal(f"{name}: its text is already recorded in CHANGELOG.md.{INTERRUPTED}")
    if git(repo, "rev-parse", "--verify", "--quiet", "HEAD", ok=(0, 1)).returncode:
        raise Refusal("there is no committed starting point: commit CHANGELOG.md and changelog.d first")
    if changed := dirty(repo, [*files, "CHANGELOG.md"]):
        raise Refusal(f"uncommitted changes ({', '.join(changed)}): commit them or set them aside, then run again")
    if bad or not good:
        raise Refusal("\n".join(bad) or "there are no entry files to gather")
    if pair := twin(good):
        raise Refusal(f"{pair[0]} and {pair[1]} have identical bodies (whatever the section in the name): keep one")
    new = build(raw, version, date, good)
    if problem := history_problem(raw, new):
        raise Refusal(problem)
    if dry_run:
        print(new[: len(new) - len(split(raw)[1])].decode("utf-8"))
        return 0
    tmp = path.with_name(path.name + ".tmp")
    made = False
    try:
        with tmp.open("xb") as out:  # exclusive: a file that is already there is refused and never touched
            made = True
            out.write(new)
        os.replace(tmp, path)
    except OSError as error:
        if made:  # only the file this run created is removed
            tmp.unlink(missing_ok=True)
        raise Refusal(f"CHANGELOG.md could not be replaced ({error}); nothing was changed", 1) from error
    left = list(good)
    for name in good:
        try:
            (repo / name).unlink()
        except OSError as error:
            raise Refusal(
                f"partial: CHANGELOG.md has {version} but these entry files remain: {', '.join(left)} ({error}). "
                f"Do not gather again. Recover with: {RECOVER}, then run the same command again.",
                3,
            ) from error
        left.remove(name)
    return 0


def main(argv: list[str] | None = None, repo: Path | None = None) -> int:
    parser = argparse.ArgumentParser(prog="changelog_tool.py", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    one = sub.add_parser("check")
    one.add_argument("--base")
    one.add_argument("--head")
    one.add_argument("--label", action="append", default=[])
    one.add_argument("--against")
    two = sub.add_parser("gather")
    two.add_argument("--version", required=True)
    two.add_argument("--date", required=True)
    two.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    repo = repo or Path.cwd()
    try:
        if args.command == "gather":
            return gather(repo, args.version, args.date, args.dry_run)
        base, head, labels = args.base, args.head, set(args.label)
        if not base:  # the workflow: ids and labels come from the event file only
            pr = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))["pull_request"]
            base, head, labels = pr["base"]["sha"], pr["head"]["sha"], {x["name"] for x in pr["labels"]}
        if not all(re.fullmatch(r"[0-9a-f]{40}", sha or "") for sha in (base, head)):
            raise Refusal("the base and head must be full commit IDs")
        problems = check(repo, base, head, labels, args.against)
    except Refusal as refusal:
        print(f"changelog_tool: {refusal}", file=sys.stderr)
        return refusal.code
    for problem in problems:
        print(f"changelog_tool: {problem}", file=sys.stderr)
    note = " (no interaction with master)" if args.against else ""
    print("changelog check: " + ("failed" if problems else "ok" + note))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
