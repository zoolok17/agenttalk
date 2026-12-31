"""Middle-tier Phase 1: lane DELIVER-GATE (generic, opt-in).

A *lane* is an active, scoped assignment: one assignee works a subset of a domain
(repo-relative path prefixes) from a base SHA toward a target ref. `lane check` /
`lane deliver` aggregate the coordination signals — segment-aware path bounds vs the
domain registry, overlap with other active lanes, a `git merge-tree` clean check
against the current target head, epoch/registry staleness, and the assurance gate
verdict — into ONE advisory HOLD/GO for delivering that work.

Design (codex lane design, lead-gated; dev-2 review folded in):
  * State is ``.agenttalk/state/lanes.json`` — ACTIVE coordination state, CLEARED by
    `reset` (with a warning when active lanes exist). Missing = no lanes; a malformed
    file fails closed for LANE COMMANDS ONLY (it must never brick send/wait/status).
  * The verdict (:func:`compute_verdict`) is PURE over already-RESOLVED data (the
    lane record, the domain classification of each changed path, the changed-path
    evidence, the active-lane snapshot, the current epoch + registry hash, the merge
    evidence, and the gate verdict). The CLI/git adapter does ALL the I/O — so the
    verdict is unit-testable from synthetic inputs (mirrors gates/close compute_verdict).
  * Path bounds + disjointness are SEGMENT-AWARE and reuse the domains normalizer, so
    a lane classifies a path IDENTICALLY to domain ownership (``src/foo`` includes
    ``src/foo/x`` but NOT ``src/foobar``).
  * ADVISORY, point-in-time COORDINATION — not a file lock, not Git/OS authz, not a
    merge guarantee (a clean merge-tree is only clean as of the target head it was
    run against), and not a parallel gate (lanes CONSUME gate state, never set it).
  * A delivery writes a durable artifact OUTSIDE lanes.json (which reset clears);
    the artifact is the stable pointer for close/gate evidence.
"""

from __future__ import annotations

import errno
import hashlib
import hmac
import json
import ntpath
import os
import re
import secrets
import stat
from pathlib import PurePath
from typing import Any

from agenttalk import _atomic, barrier_advice
from agenttalk import domains as dom
from agenttalk import printed_commands as pc

SCHEMA_VERSION = 1
STATE_FILENAME = "lanes.json"          # under .agenttalk/state/
DELIVERIES_DIRNAME = "lane-deliveries"  # under .agenttalk/
PREPARED_DIRNAME = ".prepared"

STATUS_ACTIVE = "active"
STATUS_DELIVERED = "delivered"
STATUS_ABANDONED = "abandoned"
STATUS_CLEANUP_FAILED = "cleanup_failed"
STATUS_CLEANUP_PENDING = "cleanup_pending"
# A person said the lane's worktree is gone (`lane abandon --acknowledge-missing-worktree`); nothing was checked.
# Never read this as evidence that the lane's branch is unused.
STATUS_CLEANUP_ACKNOWLEDGED = "cleanup_acknowledged"
LEFTOVER = "Git reported the checkout removed, but "  # #849: begins the saved reason of a folder left for inspection

WORKTREE_MARKER_FILENAME = ".agenttalk-worktrees-root"
WORKTREE_DEFAULT_DIRNAME = ".worktrees"
WORKTREE_VERIFIER_VERSION = 1
INTEGRITY_KEY_FILENAME = ".worktree-integrity-secret"
LEGACY_INTEGRITY_VERSION = 2
INTEGRITY_VERSION = 3
LEGACY_EVALUATION_VERSION = 1
EVALUATION_VERSION = 3

ARTIFACT_PREPARED = "prepared"
ARTIFACT_COMMITTED = "committed"

VERDICT_GO = "GO"
VERDICT_HOLD = "HOLD"

# STABLE hold codes (the public verdict contract; tests assert each one).
HOLD_STALE_EPOCH = "stale_epoch"
HOLD_EPOCH_UNREADABLE = "epoch_unreadable"
HOLD_STALE_REGISTRY = "stale_registry"
HOLD_DIFF_UNAVAILABLE = "diff_unavailable"
HOLD_DIFF_PARSE_ERROR = "diff_parse_error"
HOLD_AMBIGUOUS_MERGE_BASE = "ambiguous_merge_base"
HOLD_CASEFOLD_COLLISION = "casefold_collision"
HOLD_OUT_OF_BOUNDS = "out_of_bounds_path"
HOLD_UNOWNED = "unowned_path"
HOLD_DOMAIN_OVERLAP = "domain_overlap_path"
HOLD_SHARED_MISSING_APPROVAL = "shared_path_missing_approval"
HOLD_SHARED_WRONG_APPROVAL = "shared_path_wrong_approval"
HOLD_ACTIVE_LANE_OVERLAP = "active_lane_overlap"
HOLD_MERGE_CONFLICT = "merge_conflict"
HOLD_MERGE_UNKNOWN = "merge_unknown_degraded"
HOLD_GATE = "gate_hold"
HOLD_MALFORMED = "malformed_lane"

_LANE_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_.-]{0,62}[A-Za-z0-9_-]\Z|\A[A-Za-z0-9]\Z")
_FULL_SHA_RE = re.compile(r"\A[0-9a-f]{40}\Z")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


class LaneError(ValueError):
    """Invalid lane input / state (CLI maps to a usage exit)."""


class ArtifactUnavailable(LaneError):
    """Delivery evidence or a validation dependency could not be inspected."""


class EpochUnreadable(LaneError):
    """Barriers cannot be checked, so no lane may be shown to be up to date."""


_UNSTORABLE = (
    "contains a character that cannot be written to lanes.json "
    "(an unpaired surrogate; the file is saved as strict UTF-8)"
)


def _can_be_stored(value: str) -> bool:
    """False for a text that strict UTF-8 cannot encode (an unpaired surrogate). A JSON escape for one is accepted when
    lanes.json is read, but the file is written as strict UTF-8, so any command that saves the registry with it
    would fail; it names no folder."""
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def unwritable_checkout_field(lane: dict) -> str | None:
    """The saved checkout field whose text strict UTF-8 cannot encode (see `_can_be_stored`), if any."""
    if isinstance(lane, dict):
        for field in ("worktree_path", "worktree_toplevel_canonical"):
            value = lane.get(field)
            if isinstance(value, str) and not _can_be_stored(value):
                return field
    return None


def _unwritable_advice(field: str) -> str:
    """No command can retire or change such a row (every one ends by saving lanes.json), so the only step is a hand
    edit; the acknowledgement is never named, because it would fail at its save."""
    return (f"Edit this lane's record in lanes.json and set {field} to the checkout's real absolute folder, or, if "
            'the checkout is really gone, to empty text (""). No command can save this lane while that character '
            "is there (the file is saved as strict UTF-8)")


def checkout_path_problem(lane: dict) -> tuple[str, str] | None:
    """Inspect stored checkout fields without trimming or resolving their values.

    Absent/None fields are allowed for waived and older lanes. Readers that need
    a checkout still enforce its presence separately. Relative spellings are valid:
    assignment can store a relative worktrees root.

    A row that is not an object (a hand-edited list, string or number) has no checkout fields to judge:
    it is not a checkout problem, and each caller's own shape check refuses it as it always did.
    """
    if not isinstance(lane, dict):
        return None
    for field in ("worktree_path", "worktree_toplevel_canonical"):
        value = lane.get(field)
        if value is None:
            continue
        if not isinstance(value, str):
            return field, "is not a string"
        if not value:
            return field, "is blank"
        if not value.strip():
            return field, "contains only whitespace"
        if "\x00" in value:
            return field, "contains an embedded NUL character"
        if not _can_be_stored(value):
            return field, _UNSTORABLE
    return None


def old_backslash_path(value: str, *, root) -> bool:
    """An older POSIX token may have turned a trailing backslash into a separator."""
    return os.name != "nt" and "//" in value.replace("{ROOT}", str(root))[1:]


def canonical_checkout_problem(lane: dict, *, root) -> tuple[str, str] | None:
    """The one lexical rule for a saved `worktree_toplevel_canonical`: it must be an absolute path.

    Only text is judged here (nothing is stripped, resolved, joined to a base folder or looked up on disk), and
    only release's own `{ROOT}` placeholder is expanded, with `root`. A relative, drive-relative or rooted-without-
    drive spelling has no single meaning, so guessing a base folder for it could retire a lane that release would
    still refuse. Absent, blank and non-text values are the other class (`checkout_path_problem`); a row that is not
    an object has nothing to judge. `worktree_path` keeps its own, older rule: relative spellings are legitimate there.
    """
    if not isinstance(lane, dict):
        return None
    value = lane.get("worktree_toplevel_canonical")
    if not isinstance(value, str) or not value.strip():
        return None
    if "\x00" in value:  # no folder can be named this way, and looking it up raises ValueError, not OSError
        return "worktree_toplevel_canonical", "contains an embedded NUL character"
    if not _can_be_stored(value):  # the same refusal and repair advice as a NUL: nothing is saved with it
        return "worktree_toplevel_canonical", _UNSTORABLE
    expanded = value.replace("{ROOT}", str(root))
    if old_backslash_path(value, root=root):
        return ("worktree_toplevel_canonical",
                "was saved by an older version for a folder whose name ends in a backslash")
    absolute = _windows_path_is_absolute(expanded) if os.name == "nt" else os.path.isabs(expanded)
    return None if absolute else ("worktree_toplevel_canonical", "is a relative path")


def checkout_issue(lane: dict, *, root) -> tuple[str, str] | None:
    """Any damage in the saved checkout fields, in the order every reader decides it: the canonical spelling first
    (it cannot be repaired by retiring the lane), then a blank or non-text field."""
    return canonical_checkout_problem(lane, root=root) or checkout_path_problem(lane)


def checkout_damage_acknowledged(lane: dict) -> bool:
    """A person's completed retirement, not proof that a checkout is unused."""
    return (lane.get("status") == STATUS_ABANDONED
            and lane.get("worktree_state") == STATUS_CLEANUP_ACKNOWLEDGED)


def path_is_absolute(text: str) -> bool:
    """The one test for "absolute" that every worktree-path reader uses: on Windows a drive-relative (`C:x`) or rooted
    (`\\x`) spelling is NOT absolute, and neither is a relative one anywhere."""
    return _windows_path_is_absolute(text) if os.name == "nt" else os.path.isabs(text)


def worktree_path_is_relative(lane: dict) -> bool:
    """The one rule for a non-absolute `worktree_path`, judged exactly as stored (never stripped): a non-empty text
    that is not a full absolute path. Whitespace only counts: Git allows a checkout folder named with a space, so
    " " is a non-absolute spelling like any other and no reader may treat it as blank, acknowledge it as missing or
    drop it. An empty, absent or non-text value is the other kind of damage, judged elsewhere."""
    wt = lane.get("worktree_path") if isinstance(lane, dict) else None
    return isinstance(wt, str) and wt != "" and not path_is_absolute(wt)


def acknowledgement_retires(field: str, value: object) -> bool:
    """True when a person's completed `lane abandon --acknowledge-missing-worktree` retires this saved field's damage.
    A `worktree_path` that is non-absolute as stored (whitespace only included) is never retired: it may still name a
    checkout, so it keeps blocking readers (the release among them) until it is replaced or emptied."""
    return checkout_path_problem({field: value}) is not None and not (
        field == "worktree_path" and worktree_path_is_relative({field: value}))


def acknowledged_damage_remains(lane: dict) -> bool:
    """A damaged checkout field that the acknowledgement does not retire (see `acknowledgement_retires`)."""
    return any(
        checkout_path_problem({field: lane.get(field)}) is not None
        and not acknowledgement_retires(field, lane.get(field))
        for field in ("worktree_path", "worktree_toplevel_canonical"))


def surviving_checkout_entry(lane: dict | None, *, root=None) -> tuple[str, str, str] | None:
    """What a SOUND saved checkout field still names on disk, as `(field, kind, detail)`, or None when no sound,
    absolute field names an entry. `kind` is "folder" (a real directory; a Windows junction counts, it reports as one),
    "link" (a symbolic link: never followed, see below), "file" (a regular file), "other" (anything else), or
    "unexamined" (the entry could not be looked at; `detail` is the reason). Only FileNotFoundError means "nothing is
    there", the same as `lane abandon --acknowledge-missing-worktree`, which refuses on anything else; so no case here
    ever lets the advice offer an acknowledgement the command would refuse.

    A link counts as a link even when it leads to a folder: the record must name the checkout's real folder (Git's
    checkout check compares real paths), so a link is never offered as the value to set, and following it would be a
    second look that can fail on its own. A relative `worktree_path` has no single meaning here (it is repaired first).
    `root` expands the `{ROOT}` placeholder. When both fields name something, a folder is reported before another
    entry, and another entry before one that could not be examined."""
    if not isinstance(lane, dict):
        return None
    found: list[tuple[str, str, str]] = []
    for field in ("worktree_path", "worktree_toplevel_canonical"):
        value = lane.get(field)
        if not isinstance(value, str) or checkout_path_problem({field: value}) is not None:
            continue
        if field == "worktree_toplevel_canonical" and canonical_checkout_problem({field: value}, root=root) is not None:
            continue
        if "{ROOT}" in value:
            if root is None:
                continue
            value = value.replace("{ROOT}", str(root))
        if not path_is_absolute(value):
            continue
        try:
            mode = os.lstat(value).st_mode
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as exc:
            found.append((field, "unexamined", getattr(exc, "strerror", None) or type(exc).__name__))
            continue
        kind = ("folder" if stat.S_ISDIR(mode) else "link" if stat.S_ISLNK(mode)
                else "file" if stat.S_ISREG(mode) else "other")
        found.append((field, kind, ""))
    for wanted in (("folder",), ("link", "file", "other"), ("unexamined",)):
        for entry in found:
            if entry[1] in wanted:
                return entry
    return None


def surviving_checkout_field(lane: dict | None, *, root=None) -> str | None:
    """The field `surviving_checkout_entry` reports, or None."""
    entry = surviving_checkout_entry(lane, root=root)
    return entry[0] if entry is not None else None


def _surviving_entry_advice(entry: tuple[str, str, str], *, damaged: str, lane_id: str) -> str:
    """What to say when the damaged field's neighbour still names something on disk (see `surviving_checkout_entry`).
    Each case names only what was established, and the step that then runs. The acknowledgement says "the worktree is
    gone": it is refused while the entry is there (and when it cannot be examined), and a plain `lane abandon` is
    refused while a field is damaged. So the record is repaired by hand first (no command writes it)."""
    field, kind, detail = entry
    row = f"lanes.json lane {lane_id!r}"
    if kind == "folder":
        return (f"the lane's other saved checkout path ({field}) names a folder that still exists, so retiring it as "
                f"missing is refused: inspect that folder, set {damaged} in {row} to its real absolute folder, then "
                f"run `lane abandon --id {lane_id}`")
    if kind == "unexamined":
        return (f"the lane's other saved checkout path ({field}) could not be examined ({detail}), so it is not known "
                "whether anything is there, and retiring it as missing is refused: check that the entry can be read "
                f"(permissions, disk) and repair the lane record in {row} if it is wrong, then repeat this command: "
                "it names the step that then runs")
    what = {"file": "a file", "link": "a link (the record must name the real folder, not a link to it)"}.get(
        kind, "an entry that is neither a file nor a folder")
    # Never tell the reader to move, delete or change the entry: the record only NAMES it, and a damaged record can name
    # an unrelated file (another project's data, a system file). Neither looking at it nor knowing that the lane has no
    # checkout shows that it belongs to the lane. The way out is to repair the RECORD, which is the lane's own.
    return (f"the lane's other saved checkout path ({field}) names {what}, not a folder, so retiring it as missing is "
            "refused. The record only names that entry and it may not belong to this lane: leave it as it is and "
            f"repair the lane record in {row} instead: if the lane has a checkout, set both worktree_path and "
            "worktree_toplevel_canonical to its real absolute folder and run "
            f"`lane abandon --id {lane_id}`; if it has none, set {field} to empty text (\"\") and repeat this "
            "command, which then names the retirement as missing")


def checkout_path_recovery(*, lane_id: str, lane: dict | None = None, owner: dict | None = None, root=None) -> str:
    """The step to take for a damaged checkout field of `lane`. `owner` is the live row that holds `lane` when `lane`
    is a saved copy inside it (the snapshot of a pending delivery): the delivery state is the live row's, so that is
    what decides whether the delivery must be recovered first. Without `owner`, `lane` is the live row. `root` is the
    store folder: it expands `{ROOT}` when the advice must know whether another saved path names an existing folder."""
    try:
        lane_id = validate_lane_id(lane_id)
    except LaneError:
        lane_id = "<lane-id>"
    unwritable = unwritable_checkout_field(lane)
    if unwritable is not None:
        return _unwritable_advice(unwritable)
    if lane is not None and checkout_damage_acknowledged(lane):
        if worktree_path_is_relative(lane):
            # The retirement did not clear this path, and it still blocks releases: say how to clear that exact row.
            return (f"this lane was already retired, but its saved worktree_path is still not an absolute path, "
                    f"which blocks releasing checkouts: replace worktree_path in lanes.json lane {lane_id!r} with "
                    "the checkout's real absolute folder (if a folder with exactly that name exists where the lane "
                    'ran), or, if no such folder exists anywhere, set it to empty text ("")')
        return "this lane was already retired; use a new lane id"
    retire = f"`lane abandon --id {lane_id} --acknowledge-missing-worktree`"
    # A relative worktree_path is never acknowledged as missing, so it has to be replaced first. (Removing the field
    # is no way round it: a lane with no worktree path has "no worktree to acknowledge" and stays active.)
    repair = ""
    if lane is not None and worktree_path_is_relative(lane):
        repair = (f"replace worktree_path in lanes.json lane {lane_id!r} with the checkout's real absolute folder "
                  "(a relative path cannot be acknowledged as missing; if no folder with exactly that name exists "
                  'anywhere, set worktree_path to empty text ("") instead), then ')
    live = owner if owner is not None else lane
    if live is not None and delivery_recovery_required(live):
        # `lane abandon` refuses a lane whose delivery is unfinished, so recover is the first step, whether `lane` is
        # the live row itself (its own checkout field is the damaged one) or only a SAVED COPY inside it (the snapshot
        # of the pending delivery; the live row's own fields are sound and were judged first). What is left afterwards
        # depends on what recover did, and on whether a checkout path still names a folder that exists, so no second
        # step is promised here: with a committed final recover names `lane deliver` and the delivery then clears a
        # damaged copy; with none it restores the lane to ACTIVE with its saved paths; an overlapping lane holds it. The
        # advice ends by sending the reader back to the same command, which prints what is true for the state left.
        return (f"this lane's delivery is not finished: run `lane recover --id {lane_id} --reason <why>` first "
                "(it restores the lane to ACTIVE, names `lane deliver` when a committed final exists, or says "
                "which other lane overlaps it and must be resolved first), then repeat this command: it names "
                "what is left, if anything")
    survivor = None if repair else surviving_checkout_entry(lane, root=root)
    if survivor is not None:
        return _surviving_entry_advice(survivor, damaged=checkout_path_problem(lane)[0], lane_id=lane_id)
    return f"to retire this lane without using its checkout, {repair}run {retire}"


# A row an older agenttalk saved can hold a relative canonical path. No command repairs it (a command would have to
# name a lane, and the row cannot be trusted to say which), so the advice is a hand edit of that row in lanes.json.
# The advice is to SET the field to the checkout's real absolute folder, never to remove it: a lane whose only saved
# checkout path was that field would then have no worktree to acknowledge, and `lane abandon` would refuse it.
_CANONICAL_ADVICE = ("it must be an absolute path. Edit this lane's record in lanes.json and set "
                     "worktree_toplevel_canonical to the checkout's real absolute folder. Retiring the lane would "
                     "not clear it: release still refuses it")


def checkout_issue_advice(lane: dict, *, lane_id: str, root) -> tuple[str, str, str] | None:
    """`checkout_issue`, with what to do about it: (field, reason, advice). `lane_id` names the row in the advice."""
    canonical = canonical_checkout_problem(lane, root=root)
    if canonical is not None:
        return (*canonical, _CANONICAL_ADVICE)
    problem = checkout_path_problem(lane)
    if problem is not None:
        return (*problem, checkout_path_recovery(lane_id=lane_id, lane=lane, root=root))
    return None


def require_writable_checkout(lane: dict, *, lane_id: str) -> None:
    """Refuse a row holding text the registry cannot be written with, before a command that would save it."""
    field = unwritable_checkout_field(lane)
    if field is not None:
        raise LaneError(
            f"lanes.json lane {lane_id!r}: checkout path {field} {_UNSTORABLE}; {_unwritable_advice(field)}")


def require_canonical_checkout(lane: dict, *, lane_id: str, root) -> None:
    """Refuse only a relative `worktree_toplevel_canonical`, for the readers that judge it before anything else."""
    canonical = canonical_checkout_problem(lane, root=root)
    if canonical is not None:
        raise LaneError(f"lanes.json lane {lane_id!r}: checkout path {canonical[0]} {canonical[1]}; "
                        f"{_CANONICAL_ADVICE}")


def require_checkout_paths(lane: dict, *, lane_id: str, root) -> None:
    """Refuse a row whose saved checkout fields are damaged, naming the registry row the person selected.

    `lane_id` is the key the row is stored under (or the validated id of the command or request that selected it),
    never the id written inside the row: that one can name another lane, and the hint is a runnable command.
    There is no default, so a caller that forgets the key fails at once instead of quietly using the embedded one."""
    issue = checkout_issue_advice(lane, lane_id=lane_id, root=root)
    if issue is not None:
        field, reason, advice = issue
        raise LaneError(f"lanes.json lane {lane_id!r}: checkout path {field} {reason}; {advice}")


# --------------------------------------------------------------- segment bounds

def _segments(path: str, *, casefold: bool) -> list[str]:
    """Normalized repo-relative path segments (reuses the domains normalizer so lane
    bounds and domain ownership split paths identically)."""
    norm = dom.normalize_repo_path(path, casefold=casefold)
    return [s for s in norm.split("/") if s]


def path_under_prefix(path: str, prefix: str, *, casefold: bool) -> bool:
    """SEGMENT-aware containment: ``path`` is under ``prefix`` iff it equals the
    prefix or extends it at a segment boundary. ``src/foo`` covers ``src/foo`` and
    ``src/foo/x`` but NOT ``src/foobar`` (the string-prefix bug). An empty prefix
    covers everything (a whole-repo lane)."""
    if not (prefix and prefix.strip()):
        return True            # empty prefix = whole repo, covers any path
    p = _segments(prefix, casefold=casefold)
    t = _segments(path, casefold=casefold)
    if not p:
        return True
    return len(t) >= len(p) and t[:len(p)] == p


def path_in_subset(path: str, prefixes: list[str], *, casefold: bool) -> bool:
    """An EMPTY prefix list means 'no path-prefix narrowing' — the whole domain —
    so every path is in subset and the per-path domain classification does the
    bounding. A non-empty list narrows to those segment-aware prefixes."""
    if not prefixes:
        return True
    return any(path_under_prefix(path, pre, casefold=casefold) for pre in prefixes)


def prefixes_disjoint(a: list[str], b: list[str], *, casefold: bool) -> bool:
    """True iff NO prefix of one set is under (or equal to / contains) a prefix of the
    other — segment-aware. Used to validate that two lanes do not claim overlapping
    scope. An empty prefix list (whole repo) is never disjoint from a non-empty set."""
    a = a or []
    b = b or []
    if not a or not b:
        # an empty subset means "the whole domain" — it overlaps any other set, so
        # the two are NOT disjoint.
        return False
    for pa in a:
        for pb in b:
            if (path_under_prefix(pa, pb, casefold=casefold)
                    or path_under_prefix(pb, pa, casefold=casefold)):
                return False
    return True


# --------------------------------------------------------------- lane record

def validate_lane_id(value: str) -> str:
    bad = (
        not isinstance(value, str)
        or not _LANE_ID_RE.match(value)
        or value in {".", ".."}
        or ".." in value
        or value.endswith(".")
        or value.lower().endswith(".lock")
        or any(ch in value for ch in "/\\: \t\r\n~^?*[")
        or bool(_CONTROL_RE.search(value))
        or value.startswith("-")
    )
    if bad:
        raise LaneError(
            f"lane id {value!r} is not a safe identifier (ASCII alphanumeric plus . _ -, "
            "starts alphanumeric, ends alphanumeric/_/-, max 64 chars, no path/ref metacharacters)")
    return value


def lane_branch(lane_id: str) -> str:
    return f"lane/{validate_lane_id(lane_id)}"


def lane_ref(lane_id: str) -> str:
    return f"refs/heads/{lane_branch(lane_id)}"


def _canonical_token(resolved: str, *, windows=None, pathmod=None) -> str:
    """Make an absolute token, normalizing case and separators on Windows only."""
    if windows is None:
        windows = os.name == "nt"
    if pathmod is None:
        pathmod = os.path
    path = pathmod.abspath(resolved)
    return pathmod.normcase(path).replace("\\", "/") if windows else path


def canonical_host_path(value: str | os.PathLike[str]) -> str:
    """Canonical host path token for persisted worktree provenance.

    The compare key is host-local: absolute + realpath, with case and separators
    normalized on Windows only. It is not a URL or a repo-relative path.
    """
    return _canonical_token(os.path.realpath(os.fspath(value)))


# `\\?\` (extended) and `\\.\` (device) spellings, any slash, either case.
_EXTENDED_PREFIX = re.compile(r"^[\\/]{2}[?.][\\/]")


def _is_link(path: str) -> bool:
    """A symbolic link or, on Windows, any reparse point (a junction is one). Raises what `lstat` raises."""
    info = os.lstat(path)
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _resolve_absent(raw: str) -> str:
    """The token for a path that strict resolution could not find. It is accepted as truly absent only when it is
    provable without emulating how links are followed: `lstat` of the path itself says "not found", no part of it is
    `..`, its parent resolves strictly to a folder that exists, and no component on the way down to that parent is a
    link or junction. The result is the strictly resolved parent plus the final name. In every other case (a dangling
    link or junction anywhere, a missing parent, a part that is a file, any other error) this raises, so that the caller
    says "could not be established": for this safety check a false refusal is acceptable and a false "idle" is not."""
    path = raw if os.path.isabs(raw) else os.path.join(os.getcwd(), raw)
    parts = PurePath(path).parts
    if len(parts) < 2:
        raise OSError(errno.EINVAL, "no name to look for", raw)
    if ".." in parts:
        raise OSError(errno.EINVAL, "cannot be proven absent: the path contains '..'", raw)
    for name in parts[1:]:
        # A component that reads as a drive or a root when taken alone (`C:ghost`, `\x`), or on Windows any ":" (a file
        # name cannot hold one; only a stream or a drive can), changes meaning once the path is put together again.
        alone = PurePath(name)
        if alone.drive or alone.root or (os.name == "nt" and ":" in name):
            raise OSError(errno.EINVAL, "cannot be proven absent: a component reads as a drive, a root or a stream",
                          raw)
    entry = str(PurePath(*parts))      # the exact entry that is returned: no trailing separators, no "." parts
    if os.path.normcase(os.path.normpath(entry)) != os.path.normcase(os.path.normpath(path)):
        # The guard for the next such case: taken apart and put together again, the path must read the same.
        raise OSError(errno.EINVAL, "cannot be proven absent: the path reads differently when taken apart", raw)
    try:
        os.lstat(entry)
    except FileNotFoundError:
        pass
    else:
        raise OSError(errno.ENOENT, "the entry exists but cannot be resolved (a link whose target is missing?)", raw)
    parent = str(PurePath(*parts[:-1]))
    base = os.path.realpath(parent, strict=True)
    if not stat.S_ISDIR(os.stat(base).st_mode):
        raise NotADirectoryError(errno.ENOTDIR, "cannot be proven absent: the parent is not a folder", raw)
    for count in range(2, len(parts)):
        if _is_link(str(PurePath(*parts[:count]))):
            raise OSError(errno.EINVAL, "cannot be proven absent: a link or junction is on the way", raw)
    return os.path.join(base, parts[-1])


def _windows_path_is_absolute(raw: str) -> bool:
    """A rooted Windows spelling needs a drive or UNC share, independent of Python's isabs version.

    A UNC share root is absolute with or without a trailing separator: `splitdrive` takes the whole share
    (`\\\\server\\share`, `//server/share`) as the drive and leaves an empty tail, so the tail test alone would call
    the bare root relative. This is a lexical test only; the share is never looked at."""
    drive, tail = ntpath.splitdrive(raw)
    if not drive:
        return False
    if drive[0] in "\\/" and drive[1:2] in ("\\", "/"):
        # A share (or an extended `\\?\C:` drive) is the root itself, but only when it names a server and a share.
        return len([part for part in re.split(r"[\\/]+", drive) if part]) >= 2
    return tail.startswith(("\\", "/"))


def canonical_host_path_checked(value: str | os.PathLike[str]) -> str:
    """`canonical_host_path`, but a failure other than a provable absence is raised instead of being absorbed.

    `os.path.realpath` without `strict=True` hides access-denied, sharing-violation and some network errors on
    Windows and returns a partial path, which a safety comparison would then read as "a different folder". This
    resolves strictly, once, and builds the token from that result; it never resolves again tolerantly. A path that
    is not there resolves only under the rule in `_resolve_absent`. (`strict=` exists since Python 3.10, the oldest
    version this project supports.)"""
    raw = os.fspath(value)
    if os.name == "nt" and not ntpath.splitdrive(raw)[0] and raw.startswith(("\\", "/")):
        raise OSError(errno.EINVAL, "a rooted Windows path without a drive is not compared", raw)
    if _EXTENDED_PREFIX.match(raw):
        raise OSError(errno.EINVAL, "an extended (\\\\?\\) or device (\\\\.\\) path spelling is not compared", raw)
    try:
        resolved = os.path.realpath(raw, strict=True)
    except FileNotFoundError:
        resolved = _resolve_absent(raw)
    token = _canonical_token(resolved)
    if _EXTENDED_PREFIX.match(resolved) or _EXTENDED_PREFIX.match(token):
        raise OSError(errno.EINVAL, "an extended or device path spelling is not compared", raw)
    return token


def normalize_prefixes(raw: object, *, casefold: bool = False) -> list[str]:
    """Normalize a path_subset to repo-relative prefixes (display form, not
    casefolded — casefolding is applied at COMPARE time). [] means the whole domain."""
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(isinstance(p, str) for p in raw):
        raise LaneError("path_subset must be a list of repo-relative path prefixes")
    out = []
    for p in raw:
        if not p.strip():
            raise LaneError("a path prefix must be non-empty")
        out.append(dom.normalize_repo_path(p))   # validates + normalizes; raises on unsafe
    return out


def validate_stored_prefixes(raw: object) -> None:
    try:
        canonical = normalize_prefixes(raw)
    except (LaneError, dom.DomainError):
        canonical = None
    # Stored prefixes must pass normalize_prefixes and equal its output:
    # exactly what assign would have stored, including display case.
    if not isinstance(raw, list) or canonical != raw:
        raise LaneError("lane record has an unknown shape (path_subset); nothing was changed")


def new_lane(lane_id: str, *, assignee: str, assigned_by: str, assigned_at: str,
             domain_id: str, path_subset: list[str], base_sha: str, target_ref: str,
             target_head_at_assign: str, epoch_at_assign: str | None,
             registry_hash_at_assign: str, notes: str | None = None,
             worktree: dict | None = None, waiver: dict | None = None,
             release_class: bool = True, instance_id: str | None = None,
             generation: int = 1) -> dict[str, Any]:
    """A freshly assigned, ACTIVE lane record (pure; the CLI persists it under lock)."""
    instance_id = instance_id or secrets.token_hex(16)
    if not re.fullmatch(r"[0-9a-f]{32}", instance_id):
        raise LaneError("lane instance_id must be 32 lowercase hex characters")
    if isinstance(generation, bool) or not isinstance(generation, int) or generation < 1:
        raise LaneError("lane generation must be a positive integer")
    lane = {
        "schema_version": SCHEMA_VERSION,
        "lane_id": lane_id,
        "instance_id": instance_id,
        "generation": generation,
        "status": STATUS_ACTIVE,
        "release_class": bool(release_class),
        "assignee": assignee,
        "assigned_by": assigned_by,
        "assigned_at": assigned_at,
        "domain_id": domain_id,
        "path_subset": list(path_subset),
        "base_sha": base_sha,
        "target_ref": target_ref,
        "target_head_at_assign": target_head_at_assign,
        "epoch_at_assign": epoch_at_assign,             # AUDIT + staleness
        "registry_hash_at_assign": registry_hash_at_assign,
        "shared_approvals": [],                         # [{path/glob, approved_by, reason, at, epoch, registry_hash}]
        "notes": notes,
    }
    if worktree:
        lane.update({
            "worktree_path": worktree.get("path"),
            "worktree_branch": worktree.get("branch"),
            "worktree_base_sha": worktree.get("base_sha"),
            "worktree_created_at": worktree.get("created_at"),
            "worktree_root": worktree.get("root"),
            "worktree_state": worktree.get("state") or STATUS_ACTIVE,
            "worktree_toplevel_canonical": worktree.get("toplevel_canonical"),
            "worktree_common_git_dir_canonical": worktree.get("common_git_dir_canonical"),
        })
    if waiver:
        lane.update({
            "worktree_waived": True,
            "worktree_waiver_reason": waiver.get("reason"),
            "worktree_waived_by": waiver.get("by"),
            "worktree_waived_at": waiver.get("at"),
            "worktree_waiver_authority": waiver.get("authority"),
        })
    else:
        lane["worktree_waived"] = False
    return lane


def restamp_history(lane: object) -> list[dict]:
    """Validate the stored inputs a restamp reads without repairing old records."""
    if not _is_wellformed(lane):
        bad = "lane"
        if isinstance(lane, dict):
            strings = (
                "lane_id",
                "assignee",
                "domain_id",
                "base_sha",
                "target_ref",
                "target_head_at_assign",
                "registry_hash_at_assign",
                "status",
            )
            checks = [("schema_version", lane.get("schema_version") == SCHEMA_VERSION)]
            checks += [(k, isinstance(lane.get(k), str) and bool(lane[k])) for k in strings]
            checks += [(k, isinstance(lane.get(k), list)) for k in ("path_subset", "shared_approvals")]
            instance, generation = lane.get("instance_id"), lane.get("generation")
            checks += [
                ("instance_id", instance is None or bool(re.fullmatch(r"[0-9a-f]{32}", str(instance)))),
                (
                    "generation",
                    generation is None
                    or (not isinstance(generation, bool) and isinstance(generation, int) and generation >= 1),
                ),
            ]
            bad = next((key for key, valid in checks if not valid), "lane")
        raise LaneError(f"lane record has an unknown shape ({bad}); nothing was changed")
    valid = {
        "path_subset": all(isinstance(p, str) for p in lane["path_subset"]),
        "epoch_at_assign": lane.get("epoch_at_assign") is None or isinstance(lane["epoch_at_assign"], str),
        "shared_approvals": all(
            isinstance(a, dict)
            and all(isinstance(a.get(k), str) for k in ("path_or_glob", "approved_by", "reason", "at", "registry_hash"))
            and (a.get("epoch") is None or isinstance(a["epoch"], str))
            for a in lane["shared_approvals"]
        ),
    }
    for key, accepted in valid.items():
        if not accepted:
            raise LaneError(f"lane record has an unknown shape ({key}); nothing was changed")
    validate_stored_prefixes(lane["path_subset"])
    history = lane.get("restamps", [])
    strings = {"by", "reason", "at", "from_registry_hash", "to_registry_hash"}
    epochs = {"from_epoch", "to_epoch"}
    if not isinstance(history, list) or any(
        not isinstance(e, dict)
        or set(e) != strings | epochs
        or any(not isinstance(e[k], str) for k in strings)
        or any(e[k] is not None and not isinstance(e[k], str) for k in epochs)
        for e in history
    ):
        raise LaneError("lane record has an unknown shape (restamps); nothing was changed")
    return history


def add_shared_approval(lane: dict, *, path_or_glob: str, approved_by: str, reason: str,
                        at: str, epoch: str | None, registry_hash: str) -> dict:
    if not (reason and reason.strip()):
        raise LaneError("a shared-path approval requires a reason")
    lane.setdefault("shared_approvals", []).append({
        "path_or_glob": dom.normalize_repo_path(path_or_glob),
        "approved_by": approved_by, "reason": reason, "at": at,
        "epoch": epoch, "registry_hash": registry_hash,
    })
    return lane


def _is_wellformed(lane: object) -> bool:
    if not isinstance(lane, dict):
        return False
    if lane.get("schema_version") != SCHEMA_VERSION:
        return False
    for key in ("lane_id", "assignee", "domain_id", "base_sha", "target_ref",
                "target_head_at_assign", "registry_hash_at_assign", "status"):
        if not isinstance(lane.get(key), str) or not lane.get(key):
            return False
    if not isinstance(lane.get("path_subset"), list):
        return False
    if not isinstance(lane.get("shared_approvals"), list):
        return False
    instance_id = lane.get("instance_id")
    if instance_id is not None and not re.fullmatch(r"[0-9a-f]{32}", str(instance_id)):
        return False
    generation = lane.get("generation")
    if generation is not None and (
        isinstance(generation, bool) or not isinstance(generation, int) or generation < 1
    ):
        return False
    return True


# --------------------------------------------------------------- pure verdict

def compute_verdict(lane: dict, *, changed: dict, classifications: dict,
                    active_lanes: list[tuple[str, dict]], current_epoch: str | None,
                    current_registry_hash: str, merge: dict, gate_check: dict,
                    casefold: bool, epoch_problem: str | None = None) -> dict[str, Any]:
    """PURE: derive HOLD|GO + stable hold codes for delivering ``lane``. All inputs
    are already RESOLVED by the CLI/git adapter:

      changed:          {"error": <None|"unavailable"|"parse_error">, "paths": [
                          {"path", "old_path"(rename), "status", "touched": bool}]}
                        — `touched` paths are the ones a delivery WRITES (M/A/D/T,
                        rename old+new, copy DEST; a copy SOURCE is evidence-only).
      classifications:  {display_path: domains.check_path(...) result} for touched paths.
      active_lanes:     (registry key, record) of the other reserving lanes, for real overlap (#834: the key names
                        a lane; a record's inside id never does).
      current_epoch / current_registry_hash: for staleness vs the lane's stamps.
      epoch_problem:    why current_epoch cannot be trusted (`epoch_state`), or None; replaces the epoch comparison.
      merge:            {"status": "clean"|"conflict"|"unknown", "detail": ...}.
      gate_check:       gates.check_gates(...) result for the lane's gate scope.

    No I/O. Returns ``{"verdict", "holds": [{code, detail}], "ok"}``."""
    holds: list[dict] = []

    def hold(code: str, detail: str) -> None:
        holds.append({"code": code, "detail": detail})

    if not _is_wellformed(lane):
        hold(HOLD_MALFORMED, "lane record is missing required structure")
        return _verdict(holds)

    # staleness — independent of the diff
    if epoch_problem:
        hold(HOLD_EPOCH_UNREADABLE, epoch_problem)
    elif current_epoch != lane.get("epoch_at_assign"):
        hold(
            HOLD_STALE_EPOCH,
            "a barrier moved the epoch since assign; re-stamp the lane: "
            + pc.cmd("agenttalk lane restamp --id {i} --reason <why>", i=lane["lane_id"]),
        )
    if current_registry_hash != lane.get("registry_hash_at_assign"):
        hold(
            HOLD_STALE_REGISTRY,
            "the domain registry changed since assign; re-stamp the lane: "
            + pc.cmd("agenttalk lane restamp --id {i} --reason <why>", i=lane["lane_id"]),
        )

    # diff availability / integrity
    err = changed.get("error")
    if err == "unavailable":
        hold(HOLD_DIFF_UNAVAILABLE, "could not compute the diff (git unavailable)")
        return _verdict(holds)
    if err == "parse_error":
        hold(HOLD_DIFF_PARSE_ERROR, "could not parse the diff output")
        return _verdict(holds)
    if err == "ambiguous_base":
        hold(HOLD_AMBIGUOUS_MERGE_BASE, "the lane and its target have several merge bases, so what a delivery "
             "would write cannot be worked out; merge the current target into the lane and check again")
        return _verdict(holds)

    touched = [p for p in changed.get("paths", []) if p.get("touched")]

    # casefold collisions among touched paths (two display paths, one casefold key)
    seen_keys: dict[str, str] = {}
    for entry in touched:
        disp = entry.get("path", "")
        key = dom.normalize_repo_path(disp, casefold=True)
        if key in seen_keys and seen_keys[key] != disp:
            hold(HOLD_CASEFOLD_COLLISION,
                 f"paths {seen_keys[key]!r} and {disp!r} collide under casefold")
        seen_keys.setdefault(key, disp)

    subset = lane.get("path_subset") or []
    domain_id = lane.get("domain_id")
    for entry in touched:
        disp = entry.get("path", "")
        # 1) must be inside the lane's declared subset
        if not path_in_subset(disp, subset, casefold=casefold):
            hold(HOLD_OUT_OF_BOUNDS, f"{disp!r} is outside the lane path subset {subset}")
            continue
        cls = classifications.get(disp) or {}
        shared = cls.get("shared_paths") or []
        domains = cls.get("domains") or []
        if shared:
            status = _shared_approval_status(
                lane, disp, cls, current_epoch=current_epoch,
                current_registry_hash=current_registry_hash, casefold=casefold)
            if status == "wrong":
                # Some matching shared entry HAS an approval but it is stale (epoch/
                # registry moved) or was recorded by someone not authorized for THAT
                # entry. Distinct from "missing" so a stale/forged approval is never
                # mistaken for a real one.
                hold(HOLD_SHARED_WRONG_APPROVAL,
                     f"shared path {disp!r} has an approval that is stale, forged, or "
                     "not authorized for a matching shared entry")
            elif status != "ok":
                # ALL-matching rule: every shared entry that matches the path must be
                # approved; at least one matching entry has no satisfying approval.
                hold(HOLD_SHARED_MISSING_APPROVAL,
                     f"shared path {disp!r} is missing a required approval - EVERY "
                     "matching shared entry must be approved by an authorized approver")
            continue
        if not domains:
            hold(HOLD_UNOWNED, f"{disp!r} is unowned (no domain) and not a shared path")
            continue
        if len(domains) > 1:
            hold(HOLD_DOMAIN_OVERLAP,
                 f"{disp!r} matches multiple domains {sorted(domains)} (never silently chosen)")
            continue
        if domains[0] != domain_id:
            hold(HOLD_OUT_OF_BOUNDS,
                 f"{disp!r} is owned by domain {domains[0]!r}, not this lane's {domain_id!r}")
            continue

    # real overlap with OTHER active lanes (recomputed from THIS lane's touched paths).
    # DOMAIN-AWARE: only a same-domain lane can legitimately claim a path this lane's
    # domain owns; a different-domain lane touching the same file would show up as
    # domain_overlap_path (path matches >1 domain) instead. Without this filter a
    # whole-domain lane (empty subset, which path_in_subset treats as "all paths")
    # would false-overlap every other lane regardless of domain.
    # #834: each other lane comes with its registry key, and only this lane's own key is skipped: a damaged record
    # whose inside id names this lane still counts (a conflict is never dropped because of damage).
    for key, other in active_lanes:
        if not isinstance(other, dict) or key == lane.get("lane_id"):
            continue
        if other.get("domain_id") != lane.get("domain_id"):
            continue
        other_subset = other.get("path_subset") or []
        for entry in touched:
            disp = entry.get("path", "")
            if path_in_subset(disp, other_subset, casefold=casefold):
                hold(HOLD_ACTIVE_LANE_OVERLAP,
                     f"{disp!r} also falls in active lane {key!r}")
                break

    # merge evidence (the conflict authority)
    mstatus = merge.get("status")
    if mstatus == "conflict":
        hold(HOLD_MERGE_CONFLICT, f"merge-tree reports a conflict: {merge.get('detail', '')}")
    elif mstatus != "clean":
        hold(HOLD_MERGE_UNKNOWN,
             f"merge evidence is degraded/unknown ({merge.get('detail', mstatus)}); "
             "not inferring clean")

    # assurance gate
    if gate_check.get("verdict") != VERDICT_GO:
        names = ", ".join(b.get("name", "?") for b in gate_check.get("blockers", [])) or "?"
        hold(HOLD_GATE, f"gate check is HOLD (blockers: {names})")

    return _verdict(holds)


def _verdict(holds: list[dict]) -> dict[str, Any]:
    return {"verdict": VERDICT_GO if not holds else VERDICT_HOLD,
            "holds": holds, "ok": not holds}


def _shared_approval_status(lane: dict, path: str, cls: dict, *,
                            current_epoch: str | None, current_registry_hash: str,
                            casefold: bool) -> str:
    """ALL-MATCHING-ENTRIES-MUST-APPROVE (lead decision D-11, 0.40.0): a touched shared
    ``path`` is approved only when EVERY shared entry that matches it has a valid
    approval - fresh (epoch + registry hash current) AND recorded against THAT entry by
    an approver authorized for it (its default_approvers, resolved by the CLI into
    ``cls['shared_entry_approvers']``, or a close lead).

    This is the ONLY provably fail-closed rule for overlapping shared entries: there is
    NO winner-picking, so there is no ordering/containment to get wrong - which is the
    unsound class that bit us twice (a string-prefix match, then a TOTAL-order tuple
    over what is really a PARTIAL order; both let one approver bypass another for
    cross-cutting / non-comparable globs). Stricter-is-safer: a path governed by two
    shared policies must satisfy BOTH; overlap is a deliberate registry choice.

    Returns ok|wrong|missing: "wrong" if some matching entry has an approval that is
    stale/forged/unauthorized (more actionable than a bare "missing"); "missing" if some
    matching entry has no approval at all; "ok" only when every matching entry is
    satisfied. The common case (exactly one matching entry) is unchanged.
    """
    per_glob = cls.get("shared_entry_approvers") or {}
    leads = set(cls.get("close_leads") or [])
    if not per_glob:
        return "missing"   # shared but no resolved entries -> fail closed
    approvals = [a for a in (lane.get("shared_approvals") or []) if isinstance(a, dict)]
    any_wrong = False
    any_missing = False
    for glob, entry_approvers in per_glob.items():
        try:
            glob_norm = dom.normalize_glob(glob, casefold=casefold)
        except (dom.DomainError, ValueError):
            any_wrong = True       # a registry glob we cannot normalize -> fail closed
            continue
        authorized = set(entry_approvers or []) | leads
        satisfied = False
        recorded_for_entry = False
        for appr in approvals:
            pg = appr.get("path_or_glob") or ""
            try:
                if dom.normalize_glob(pg, casefold=casefold) != glob_norm:
                    continue
            except (dom.DomainError, ValueError):
                continue           # a malformed stored token never matches (fail safe)
            recorded_for_entry = True
            if appr.get("epoch") != current_epoch:
                continue
            if appr.get("registry_hash") != current_registry_hash:
                continue
            if appr.get("approved_by") in authorized:
                satisfied = True
                break
        if satisfied:
            continue
        if recorded_for_entry:
            any_wrong = True       # an approval exists for this entry but is stale/unauth
        else:
            any_missing = True     # this matching entry has no approval at all
    if any_wrong:
        return "wrong"
    if any_missing:
        return "missing"
    return "ok"


# --------------------------------------------------------------- state I/O
#
# lanes.json lives under .agenttalk/state/ (reset clears it). The CLI wraps the
# read-validate-write of assign/deliver in store._config_lock() so two concurrent
# assigners cannot each validate a stale snapshot and create overlapping lanes.

def lanes_path(store):
    return store.dir / "state" / STATE_FILENAME


def deliveries_dir(store):
    return store.dir / DELIVERIES_DIRNAME


def worktrees_root(store, configured: str | None = None):
    from pathlib import Path

    if not configured:
        return store.root / WORKTREE_DEFAULT_DIRNAME
    raw = os.fspath(configured)
    typed, location = '"' + pc.line(raw) + '"', pc.line(str(store.root))
    drive, tail = ntpath.splitdrive(raw) if os.name == "nt" else ("", raw)
    parts = re.split(r"[\\/]" if os.name == "nt" else r"/", tail)
    if ".." in parts:
        raise LaneError(
            f'the worktrees root {typed} contains a ".." path component; nothing was created. '
            f'Write the folder without a ".." path component: a full path, or a path relative to '
            f"the store folder {location} (the folder that holds .agenttalk)."
        )
    if os.name == "nt":
        if any(part != "." and part.endswith((".", " ")) for part in parts):
            raise LaneError(
                f"the worktrees root {typed} contains a path component made only of dots and spaces "
                "or ending in a dot or space, other than a single dot; nothing was created. "
                "Write that component as an ordinary folder name."
            )
        if (drive and not tail.startswith(("\\", "/"))) or (not drive and raw.startswith(("\\", "/"))):
            raise LaneError(
                f"the worktrees root {typed} depends on a drive's current folder or on the current drive "
                "(such as C:x or \\x); nothing was created. Use a full path such as C:\\folder, or an ordinary "
                f"relative path, which is read from the store folder {location}."
            )
        if _EXTENDED_PREFIX.match(raw) or ":" in tail:
            raise LaneError(
                f"the worktrees root {typed} uses a Windows device, extended or stream spelling, "
                "which lane assign does not accept; nothing was created. Use a full path such as "
                "C:\\folder, or an ordinary relative path."
            )
    path = Path(raw)
    return path if path.is_absolute() else store.root / path


def resolve_creation_folder(path) -> str:
    """Resolve an existing directory ancestor strictly, then append missing creation names.

    Unlike the idle-check policy, creation can follow a live link and make several new levels.
    Only absence permits walking upward; other lookup errors must stop preparation.
    Return the resolved host spelling; callers canonicalize it only for comparisons.
    """
    from pathlib import Path

    try:
        entry = Path(path)
        missing = []
        while True:
            try:
                os.lstat(entry)
                break
            except FileNotFoundError:
                parent = entry.parent
                if parent == entry:
                    raise FileNotFoundError(errno.ENOENT, "no existing directory ancestor", str(path)) from None
                missing.append(entry.name)
                entry = parent
        base = os.path.realpath(entry, strict=True)
        if not stat.S_ISDIR(os.stat(base).st_mode):
            raise NotADirectoryError(errno.ENOTDIR, "the existing ancestor is not a folder", base)
        resolved = os.path.join(base, *reversed(missing))
        token = _canonical_token(resolved)
        if _EXTENDED_PREFIX.match(resolved) or _EXTENDED_PREFIX.match(token):
            raise ValueError("an extended or device path spelling is not accepted")
        return resolved
    except (OSError, ValueError) as exc:
        raise LaneError(
            f'where the worktrees root "{pc.line(os.fspath(path))}" is could not be established '
            f"({pc.line(str(exc))}); nothing was created."
        ) from exc


def _integrity_secret_path(store):
    return deliveries_dir(store) / INTEGRITY_KEY_FILENAME


def _integrity_secret(store, *, create: bool = True) -> bytes:
    path = _integrity_secret_path(store)

    def read_existing() -> bytes | None:
        try:
            raw = path.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return None
        except (OSError, UnicodeError) as exc:
            raise ArtifactUnavailable(f"could not read lane integrity secret {pc.line(str(path))}: {exc}") from exc
        if len(raw) < 32 or not re.fullmatch(r"[0-9a-f]+", raw):
            raise ArtifactUnavailable(f"lane integrity secret {pc.line(str(path))} is malformed")
        return raw.encode("ascii")

    existing = read_existing()
    if existing is not None:
        return existing
    if not create:
        raise ArtifactUnavailable(f"lane integrity secret {pc.line(str(path))} is missing; restore it from a backup. "
                                  "A new secret will not validate old deliveries")
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.with_name(f"{path.name}.lock")
    with store._exclusive_lock(lock, what="lane integrity-secret lock", short_prepare_name=True):
        existing = read_existing()
        if existing is not None:
            return existing
        raw = secrets.token_hex(32)
        _atomic.write_text(path, raw)
        return raw.encode("ascii")


_INTEGRITY_FIELDS_V1 = (
    "delivery_id", "lane_id", "worktree_branch", "delivered_head", "base_sha",
    "worktree_toplevel_canonical", "common_git_dir_canonical", "tracked_tree_clean",
    "verifier_version", "delivered_at", "detached_at_lane_tip", "worktree_waived",
    "isolation_status", "worktree_waiver_reason", "worktree_waived_by",
    "worktree_waived_at",
)

_INTEGRITY_FIELDS_V2 = (
    "schema_version", "integrity_version", "delivery_id", "lane_id", "domain_id",
    "assignee", "base_sha", "target_ref", "worktree_branch", "delivered_head",
    "delivered_by", "delivered_at", "verdict", "holds", "changed_paths", "merge",
    "gate_verdict", "path_subset", "epoch_at_assign", "registry_hash_at_assign",
    "evaluation_snapshot", "worktree_toplevel_canonical", "common_git_dir_canonical",
    "tracked_tree_clean", "verifier_version", "detached_at_lane_tip",
    "worktree_waived", "isolation_status", "worktree_waiver_reason",
    "worktree_waived_by", "worktree_waived_at", "worktree_waiver_authority",
)

_INTEGRITY_FIELDS_V3 = (
    *_INTEGRITY_FIELDS_V2,
    "artifact_state", "transaction_id", "lane_instance_id", "lane_generation",
    "release_class",
)


def _integrity_payload(artifact: dict) -> dict[str, Any]:
    version = artifact.get("integrity_version")
    if version == INTEGRITY_VERSION:
        fields = _INTEGRITY_FIELDS_V3
    elif version == LEGACY_INTEGRITY_VERSION:
        fields = _INTEGRITY_FIELDS_V2
    else:
        fields = _INTEGRITY_FIELDS_V1
    return {k: artifact.get(k) for k in fields if k in artifact}


def compute_integrity_token(store, artifact: dict, *, create_secret: bool = True) -> str:
    payload = json.dumps(
        _integrity_payload(artifact), ensure_ascii=True, sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hmac.new(_integrity_secret(store, create=create_secret), payload, hashlib.sha256).hexdigest()


def verify_integrity_token(store, artifact: dict) -> bool:
    token = artifact.get("integrity_token")
    if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{64}", token):
        return False
    try:
        expected = compute_integrity_token(store, artifact, create_secret=False)
    except OSError as exc:
        path = _integrity_secret_path(store)
        raise ArtifactUnavailable(f"could not read lane integrity secret {pc.line(str(path))}: {exc}") from exc
    return hmac.compare_digest(token, expected)


def load_lanes(store) -> dict:
    """Load lanes.json. Missing = empty. A malformed file FAILS CLOSED for lane
    commands (LaneError) but the caller must ensure this never bricks unrelated bus
    commands — only lane commands call this."""
    path = lanes_path(store)
    try:
        path.lstat()
    except FileNotFoundError:
        return {"schema_version": SCHEMA_VERSION, "lanes": {}}
    except OSError as e:
        raise LaneError(f"could not inspect {pc.line(str(path))}: {e}") from e
    try:
        return _atomic.read_recoverable(path, _parse_lanes)
    except (ValueError, OSError, RecursionError) as e:
        raise LaneError(f"{pc.line(str(path))} is unreadable/corrupt: {e}") from e


def _parse_lanes(text: str) -> dict:
    data = json.loads(text)
    if not isinstance(data, dict) or not isinstance(data.get("lanes"), dict):
        raise LaneError("lanes.json is malformed (expected {schema_version, lanes})")
    return data


def save_lanes(store, data: dict) -> None:
    path = lanes_path(store)
    path.parent.mkdir(parents=True, exist_ok=True)
    _atomic.write_text(path, json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), recovery=True)


def row_identity_reason(key: str, row: dict) -> str | None:
    """#834: the one rule for which lane a record is. The registry key (the name it is stored under in lanes.json) is
    the lane's identity; a record whose inside `lane_id` is missing, is not text, or differs from its key is damaged.
    None for a healthy record, else the plain reason every lane command refuses it with, before it changes anything.
    Nothing repairs it: the person corrects `lane_id` when only the id is wrong, or restores this lane's own record (or
    removes and provisions the lane again) when the row was copied from another lane. A row that is not an object has
    no inside id to judge: each caller's own shape check refuses it, as before."""
    if not isinstance(row, dict):
        return None
    inside = row.get("lane_id")
    if inside == key and isinstance(inside, str):
        return None
    if "lane_id" not in row or inside is None:
        found = "holds no lane id"
    elif not isinstance(inside, str):
        found = "holds a lane id that is not text"
    else:
        found = f"holds the lane id {pc.line(inside)}"
    return (f"lane row {pc.line(key)} {found}; the two must match before this lane is checked, changed or removed. "
            "If only the id is wrong, correct lane_id in that row of lanes.json; if the row was copied from another "
            "lane, restore this lane's own record or remove the lane and provision it again (changing only lane_id "
            "would point this lane at the other lane's checkout)")


def require_row_identity(key: str, row: dict) -> None:
    """`row_identity_reason` as a refusal (LaneError)."""
    reason = row_identity_reason(key, row)
    if reason is not None:
        raise LaneError(reason)


def active_lane_items(data: dict) -> list[tuple[str, dict]]:
    """(registry key, row) for every active lane: for readers that name a lane (the key, never its inside id)."""
    return [(key, ln) for key, ln in (data.get("lanes") or {}).items()
            if isinstance(ln, dict) and ln.get("status") == STATUS_ACTIVE]


def recovery_lane_items(data: dict) -> list[tuple[str, dict]]:
    """(registry key, row) for every lane `recovery_lanes` returns, in the same order."""
    return [
        (key, lane) for key, lane in (data.get("lanes") or {}).items()
        if isinstance(lane, dict)
        and (delivery_recovery_required(lane) or cleanup_recovery_required(lane))
    ]


def active_lanes(data: dict) -> list[dict]:
    return [ln for ln in (data.get("lanes") or {}).values()
            if isinstance(ln, dict) and ln.get("status") == STATUS_ACTIVE]


def publication_pending(lane: dict) -> bool:
    return "publish_pending" in lane and lane["publish_pending"] is not False


def folder_kept_for_inspection(lane: dict) -> bool:  # #849: a saved leftover, or a delivery still to publish
    return (str(lane.get("worktree_cleanup_error")).startswith(LEFTOVER) or publication_pending(lane)
            or lane.get("worktree_state") == STATUS_CLEANUP_FAILED
            or (lane.get("worktree_state") in (STATUS_DELIVERED, STATUS_ABANDONED)
                and lane.get("worktree_state") == lane.get("status") and lane.get("cleanup_pending") is True))


def delivery_recovery_required(lane: dict) -> bool:
    return bool(
        (lane.get("status") == STATUS_DELIVERED and lane.get("publish_pending") is not False)
        or ("publish_pending" in lane and lane.get("publish_pending") is not False)
    )


def cleanup_recovery_required(lane: dict) -> bool:
    return bool(
        lane.get("status") == STATUS_DELIVERED
        and lane.get("publish_pending") is False
        and lane.get("cleanup_pending") is not False
    )


def reservation_lane_items(data: dict, *, exclude: str | None = None) -> list[tuple[str, dict]]:
    """(registry key, row) for every lane that reserves assignment paths, including incomplete delivery journals.

    A reservation belongs to the key its row is stored under: `exclude` is such a key, never an id read from a row
    (a row can say it is another lane). A row that is not an object never reserves anything; a damaged row that still
    reserves is kept, never dropped to make a conflict go away."""
    return [
        (key, lane) for key, lane in (data.get("lanes") or {}).items()
        if key != exclude
        and isinstance(lane, dict)
        and (
            lane.get("status") == STATUS_ACTIVE
            or delivery_recovery_required(lane)
        )
    ]


def reservation_lanes(data: dict) -> list[dict]:
    """The rows of `reservation_lane_items`, for readers that need no identity (it cannot recover one)."""
    return [lane for _key, lane in reservation_lane_items(data)]


def recovery_lanes(data: dict) -> list[dict]:
    return [
        lane for lane in (data.get("lanes") or {}).values()
        if isinstance(lane, dict)
        and (delivery_recovery_required(lane) or cleanup_recovery_required(lane))
    ]


def reservation_conflicts(data: dict, lane: dict, *, exclude: str | None = None) -> list[str]:
    """Return same-domain path reservations that conflict under assign semantics."""
    lane_domain = lane.get("domain_id")
    lane_prefixes = lane.get("path_subset") or []
    casefold = dom.default_casefold_paths()
    conflicts = []
    for key, other in reservation_lane_items(data, exclude=exclude):
        if other.get("domain_id") != lane_domain:
            continue
        if prefixes_disjoint(
                lane_prefixes, other.get("path_subset") or [], casefold=casefold):
            continue
        conflicts.append(key)  # the registry key names the conflicting lane, not the id inside its row
    return sorted(conflicts)


def _digest(value: Any) -> str:
    payload = json.dumps(
        value, ensure_ascii=True, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def fingerprint(lane: dict) -> str:
    """Hash every persisted lane field that can identify or affect a verdict."""
    return _digest(lane)


def build_evaluation_snapshot(*, lane: dict, active_lanes: list[dict],
                              context: dict, worktree_provenance: dict | None) -> dict:
    """Bind every resolved input used by one final lane-delivery verdict."""
    active = sorted(
        ({"lane_id": item.get("lane_id"), "fingerprint": fingerprint(item)}
         for item in active_lanes if isinstance(item, dict)),
        key=lambda item: str(item.get("lane_id") or ""),
    )
    return {
        "evaluation_version": EVALUATION_VERSION,
        "lane_instance_id": lane.get("instance_id"),
        "lane_generation": lane.get("generation"),
        "lane_fingerprint": fingerprint(lane),
        "active_lane_fingerprints": active,
        "current_epoch": context.get("current_epoch"),
        "current_registry_hash": context.get("current_registry_hash"),
        "config_digest": _digest(context.get("config_snapshot")),
        "gate_scope": context.get("gate_scope"),
        "candidate_head": context.get("head"),
        "target_head": context.get("target_head_now"),
        "gate_digest": _digest(context.get("gate_check")),
        "changed_digest": _digest(context.get("changed")),
        "classifications_digest": _digest(context.get("classifications")),
        "merge_digest": _digest(context.get("merge")),
        "worktree_digest": _digest(worktree_provenance),
        "cooperating_digest": context.get("cooperating_input_fingerprint"),
    }


def _content_token(path) -> dict[str, Any]:
    try:
        digest = hashlib.sha256()
        size = 0
        with path.open("rb") as handle:
            while chunk := handle.read(64 * 1024):
                digest.update(chunk)
                size += len(chunk)
    except FileNotFoundError:
        return {"exists": False}
    except OSError as exc:
        return {"exists": True, "error": type(exc).__name__}
    return {"exists": True, "sha256": digest.hexdigest(), "size": size}


def _epoch_evidence(store) -> tuple[str | None, list[str]]:
    """The current epoch and, from the same scan, the files that stop `check --epoch`: an invalid barrier, and a file
    that cannot be read as a message (it may be a barrier). Raises EpochUnreadable when nothing can be judged."""
    try:
        history, invalid_barriers = store._epoch_history_and_invalid_barriers()
    except Exception as exc:  # noqa: BLE001 - an unknown epoch history must not authorize a delivery
        raise EpochUnreadable(
            f"epoch barriers cannot be checked ({pc.line(str(exc))}); check the config and the signing key file, run "
            "agenttalk doctor, then try again"
        ) from exc
    files = sorted([str(path) for path, _, _ in history.raw_scan[1]] + invalid_barriers)
    return store.current_epoch(_history=history), files


def epoch_state(store) -> tuple[str | None, str | None]:
    """``(current epoch, None)``, or a second value that says why the epoch cannot be trusted and what to do."""
    try:
        current_epoch, files = _epoch_evidence(store)
    except EpochUnreadable as exc:
        return None, str(exc)
    if not files:
        return current_epoch, None
    return current_epoch, (
        "a barrier may be missing, because these message files are invalid or unreadable: "
        + ", ".join(pc.line(path) for path in files)
        + ".\n" + barrier_advice.damaged_barrier_steps(ask_again="review and restamp the lane")
    )


def _barrier_evidence_token(store) -> dict[str, Any]:
    """Bind the validated global barrier that contributes to the verdict, and any file that may hide another one."""
    current_epoch, files = _epoch_evidence(store)
    token: dict[str, Any] = {"current_epoch": current_epoch}
    if current_epoch is not None:
        token["message"] = _content_token(store.messages_dir / f"{current_epoch}.json")
    if files:  # only then, so that a delivery saved by an earlier version still matches
        token["invalid_barriers"] = files
    return token


def cooperating_input_fingerprint(store) -> str:
    """Content-bound optimistic token for inputs that contribute to delivery."""
    return _digest({
        "config": _content_token(store.dir / "config.json"),
        "registry": _content_token(store.dir / dom.FILENAME),
        "gates": _content_token(store.dir / "gates.json"),
        "barrier": _barrier_evidence_token(store),
    })


def active_lane_fingerprints(data: dict, *, exclude: str | None = None) -> list[dict]:
    # Only the exclusion is keyed. Each entry keeps its existing payload (the id inside the row, the hash of the raw
    # row), because signed snapshots and journals already carry it.
    return sorted(
        ({"lane_id": lane.get("lane_id"), "fingerprint": fingerprint(lane)}
         for _key, lane in reservation_lane_items(data, exclude=exclude)),
        key=lambda item: str(item.get("lane_id") or ""),
    )


def delivery_artifact_path(store, lane_id: str, head_sha: str,
                           transaction_id: str | None = None):
    safe_head = head_sha[:12] if _FULL_SHA_RE.match(str(head_sha)) else "nohead"
    suffix = f"-{transaction_id}" if transaction_id else ""
    return deliveries_dir(store) / f"{validate_lane_id(lane_id)}-{safe_head}{suffix}.json"


def _remove_in_managed_folders(deliveries, own) -> str:
    """Delete the prepared copy `own` through the two folders it lives in, held open after they were checked, and not
    through their names again: a program of the same user that swaps `.prepared` for a link between a check by name
    and a delete by name would otherwise have the delete follow the link (#843). Returns:

    - "removed": the file was deleted from the folder that was opened;
    - "absent": there was nothing to delete (a missing folder or file), or the delete itself failed as it always has
      without a word;
    - "refused": a managed folder is a link or not a folder, the held-folder delete is not available here, or anything
      else stopped the folders from being held. The file is left in place; it is never deleted by name instead.

    Linux and macOS open the two folders without following a link and delete relative to the second one. Windows has
    no folder-relative delete, so it holds both folders open (with list access and without delete sharing, which keeps
    them and every folder above them from being renamed or removed while they are held, on local NTFS) and deletes
    through the real path of the held `.prepared` folder."""
    deliveries, own = os.fspath(deliveries), os.fspath(own)
    prepared_name, name = os.path.basename(os.path.dirname(own)), os.path.basename(own)
    if prepared_name != PREPARED_DIRNAME or os.path.dirname(os.path.dirname(own)) != deliveries or not name:
        return "refused"
    if os.name == "nt":
        return _remove_held_windows(deliveries, prepared_name, name)
    return _remove_held_posix(deliveries, prepared_name, name)


def _held_folder_delete_available() -> bool:
    """Whether this platform can open a folder without following a link and delete relative to a folder that is held
    open: the two open flags exist, and `os.open` and `os.unlink` are among the functions the platform lists as taking
    `dir_fd` (`os.supports_dir_fd`, a set of the original function objects). The one guard of the POSIX route, shared
    with the test that records on every Linux and macOS run that this is the route taken."""
    return (
        getattr(os, "O_DIRECTORY", None) is not None
        and getattr(os, "O_NOFOLLOW", None) is not None
        and os.open in os.supports_dir_fd
        and os.unlink in os.supports_dir_fd
    )


def _remove_held_posix(deliveries: str, prepared_name: str, name: str) -> str:
    if not _held_folder_delete_available():
        return "refused"
    mode = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    held: list[int] = []
    opening = True
    try:  # every descriptor opened is closed on every way out, the early returns included
        held.append(os.open(deliveries, mode))
        held.append(os.open(prepared_name, mode, dir_fd=held[0]))
        opening = False
        os.unlink(name, dir_fd=held[1])
        return "removed"
    except FileNotFoundError:
        return "absent"  # a missing folder or file
    except OSError:
        # while opening: a link (ELOOP), not a folder (ENOTDIR), no permission, so not shown to be a real folder;
        # after that: as before, a delete that fails is not reported
        return "refused" if opening else "absent"
    finally:
        for fd in held:
            os.close(fd)


def _remove_held_windows(deliveries: str, prepared_name: str, name: str) -> str:
    try:
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)

        class _FileInformation(ctypes.Structure):
            _fields_ = [
                ("attributes", wintypes.DWORD),
                ("created", wintypes.FILETIME),
                ("accessed", wintypes.FILETIME),
                ("written", wintypes.FILETIME),
                ("volume", wintypes.DWORD),
                ("size_high", wintypes.DWORD),
                ("size_low", wintypes.DWORD),
                ("links", wintypes.DWORD),
                ("index_high", wintypes.DWORD),
                ("index_low", wintypes.DWORD),
            ]

        create = kernel.CreateFileW
        create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                           wintypes.DWORD, ctypes.c_void_p]
        create.restype = ctypes.c_void_p
        close = kernel.CloseHandle
        close.argtypes = [ctypes.c_void_p]
        close.restype = wintypes.BOOL
        information = kernel.GetFileInformationByHandle
        information.argtypes = [ctypes.c_void_p, ctypes.POINTER(_FileInformation)]
        information.restype = wintypes.BOOL
        final_path = kernel.GetFinalPathNameByHandleW
        final_path.argtypes = [ctypes.c_void_p, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
        final_path.restype = wintypes.DWORD
    except (OSError, AttributeError, ImportError):
        return "refused"
    held: list[int] = []

    def hold(folder: str) -> tuple[str, int]:
        # LIST access (an attribute-only handle takes no part in sharing checks and would not stop a rename), sharing
        # read and write but not delete, opened as the folder itself (BACKUP_SEMANTICS | OPEN_REPARSE_POINT) so that
        # a link is opened as a link and seen, not followed. 0x1 FILE_LIST_DIRECTORY | 0x80 FILE_READ_ATTRIBUTES.
        handle = create(folder, 0x1 | 0x80, 0x1 | 0x2, None, 3, 0x02000000 | 0x00200000, None)
        if handle in (None, ctypes.c_void_p(-1).value):
            error = ctypes.get_last_error()
            raise FileNotFoundError(error, "folder not found") if error in (2, 3) else OSError(error, "cannot open")
        held.append(handle)
        info = _FileInformation()
        if not information(handle, ctypes.byref(info)):
            raise OSError(ctypes.get_last_error(), "cannot read the folder's attributes")
        if not info.attributes & 0x10 or info.attributes & 0x400:  # must be a folder and not a reparse point
            raise OSError(0, "not a real folder")
        buffer = ctypes.create_unicode_buffer(32768)
        if not final_path(handle, buffer, len(buffer), 0):
            raise OSError(ctypes.get_last_error(), "cannot read the folder's real path")
        return buffer.value, handle

    try:
        first, _ = hold(deliveries)
        second, _ = hold(os.path.join(deliveries, prepared_name))
        if os.path.normcase(second) != os.path.normcase(first.rstrip("\\") + "\\" + prepared_name):
            return "refused"  # the second folder is not the one directly below the first
        target = second.rstrip("\\") + "\\" + name
        try:
            os.unlink(target)
            return "removed"
        except OSError:
            return "absent"  # as before: a delete that fails, or a file that is not there, is not reported
    except FileNotFoundError:
        return "absent"
    except OSError:
        return "refused"
    finally:
        for handle in held:
            close(handle)


def prepared_delivery_artifact_path(store, lane_id: str, transaction_id: str):
    validate_lane_id(lane_id)
    if not re.fullmatch(r"[0-9a-f]{32}", transaction_id):
        raise LaneError("delivery transaction id is malformed")
    return deliveries_dir(store) / PREPARED_DIRNAME / (
        f"{lane_id}-{transaction_id}.prepared.json"
    )


def _artifact_path(value: object, *, store, prepared: bool):
    from pathlib import Path

    if not isinstance(value, str) or not value:
        raise LaneError("delivery transaction artifact path is missing")
    path = Path(value)
    if not path.is_absolute():
        path = store.root / path
    expected_parent = deliveries_dir(store) / (PREPARED_DIRNAME if prepared else "")
    if canonical_host_path(path.parent) != canonical_host_path(expected_parent):
        raise LaneError("delivery transaction artifact path escapes its managed directory")
    return path


def _build_delivery_artifact(*, lane: dict, head_sha: str, verdict: dict,
                             changed: dict, merge: dict, gate_check: dict,
                             delivered_by: str, at: str,
                             evaluation_snapshot: dict,
                             worktree_provenance: dict | None,
                             transaction_id: str) -> dict:
    artifact = {
        "schema_version": SCHEMA_VERSION,
        "integrity_version": INTEGRITY_VERSION,
        "artifact_state": ARTIFACT_PREPARED,
        "transaction_id": transaction_id,
        "delivery_id": f"{lane['lane_id']}-{head_sha[:12]}-{transaction_id}",
        "lane_id": lane["lane_id"],
        "lane_instance_id": lane.get("instance_id"),
        "lane_generation": lane.get("generation"),
        "release_class": lane.get("release_class", True) is not False,
        "domain_id": lane.get("domain_id"),
        "assignee": lane.get("assignee"),
        "base_sha": lane.get("base_sha"),
        "target_ref": lane.get("target_ref"),
        "worktree_branch": lane_branch(lane["lane_id"]),
        "delivered_head": head_sha,
        "delivered_by": delivered_by,
        "delivered_at": at,
        "verdict": verdict["verdict"],
        "holds": verdict["holds"],
        "changed_paths": [
            item.get("path") for item in changed.get("paths", []) if item.get("touched")
        ],
        "merge": merge,
        "gate_verdict": gate_check.get("verdict"),
        "path_subset": lane.get("path_subset"),
        "epoch_at_assign": lane.get("epoch_at_assign"),
        "registry_hash_at_assign": lane.get("registry_hash_at_assign"),
        "evaluation_snapshot": evaluation_snapshot,
    }
    if worktree_provenance:
        artifact.update({
            "worktree_waived": False,
            "isolation_status": "verified",
            "worktree_toplevel_canonical": worktree_provenance.get(
                "worktree_toplevel_canonical"),
            "common_git_dir_canonical": worktree_provenance.get(
                "common_git_dir_canonical"),
            "tracked_tree_clean": bool(worktree_provenance.get("tracked_tree_clean")),
            "detached_at_lane_tip": bool(worktree_provenance.get("detached_at_lane_tip")),
            "verifier_version": WORKTREE_VERIFIER_VERSION,
        })
    elif lane.get("release_class", True) is False:
        artifact.update({
            "worktree_waived": True,
            "isolation_status": "advisory_unisolated",
            "worktree_waiver_reason": lane.get("worktree_waiver_reason"),
            "worktree_waived_by": lane.get("worktree_waived_by"),
            "worktree_waived_at": lane.get("worktree_waived_at"),
            "worktree_waiver_authority": "advisory_only",
        })
    else:
        artifact.update({"worktree_waived": False, "isolation_status": "unverified"})
    return artifact


def write_prepared_delivery_artifact(store, *, lane: dict, head_sha: str,
                                     verdict: dict, changed: dict, merge: dict,
                                     gate_check: dict, delivered_by: str, at: str,
                                     evaluation_snapshot: dict,
                                     worktree_provenance: dict | None = None) -> dict:
    """Write unique signed PREPARED evidence that normal validation never consumes."""
    from agenttalk.store import _publish_text_no_replace

    transaction_id = secrets.token_hex(16)
    artifact = _build_delivery_artifact(
        lane=lane, head_sha=head_sha, verdict=verdict, changed=changed, merge=merge,
        gate_check=gate_check, delivered_by=delivered_by, at=at,
        evaluation_snapshot=evaluation_snapshot,
        worktree_provenance=worktree_provenance, transaction_id=transaction_id,
    )
    artifact["integrity_token"] = compute_integrity_token(store, artifact)
    prepared = prepared_delivery_artifact_path(store, lane["lane_id"], transaction_id)
    final = delivery_artifact_path(store, lane["lane_id"], head_sha, transaction_id)
    prepared.parent.mkdir(parents=True, exist_ok=True)
    # No sweep of crash-left private names here: copies are prepared before any lock, so
    # another delivery may be publishing its own right now (#603). A leftover is never evidence.
    # Not _atomic.write_text: its temporary name repeats this long one (#593).
    _publish_text_no_replace(
        prepared, json.dumps(artifact, ensure_ascii=False, indent=2, sort_keys=True),
        prepare_token=secrets.token_hex(16), short_prepare_name=True,
    )
    validate_prepared_delivery_artifact(
        prepared, store=store, lane_id=lane["lane_id"], head_sha=head_sha,
        transaction_id=transaction_id, lane_instance_id=lane["instance_id"],
        lane_generation=lane["generation"],
    )
    return {
        "transaction_id": transaction_id,
        "delivery_id": artifact["delivery_id"],
        "lane_id": lane["lane_id"],
        "prepared_artifact": str(prepared),
        "committed_artifact": str(final),
        "head_sha": head_sha,
        "lane_instance_id": lane["instance_id"],
        "lane_generation": lane["generation"],
        "prepared_integrity_token": artifact["integrity_token"],
        "started_at": at,
    }


def _read_artifact(path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ArtifactUnavailable(f"could not read delivery artifact {pc.line(str(path))}: {exc}") from exc
    except ValueError as exc:
        raise LaneError(f"delivery artifact readback failed ({exc})") from exc
    if not isinstance(data, dict):
        raise LaneError("delivery artifact is not a JSON object")
    return data


def validate_prepared_delivery_artifact(path, *, store, lane_id: str, head_sha: str,
                                        transaction_id: str, lane_instance_id: str,
                                        lane_generation: int) -> dict:
    data = _read_artifact(path)
    expected = {
        "integrity_version": INTEGRITY_VERSION,
        "artifact_state": ARTIFACT_PREPARED,
        "transaction_id": transaction_id,
        "lane_id": lane_id,
        "delivered_head": head_sha,
        "lane_instance_id": lane_instance_id,
        "lane_generation": lane_generation,
        "verdict": VERDICT_GO,
    }
    for key, value in expected.items():
        if data.get(key) != value:
            raise LaneError(f"prepared delivery artifact {key} does not match transaction")
    if data.get("holds") != []:
        raise LaneError("prepared delivery artifact is not a clean GO")
    _validate_evaluation_snapshot(
        data.get("evaluation_snapshot"), head_sha=head_sha,
        integrity_version=INTEGRITY_VERSION,
    )
    if not verify_integrity_token(store, data):
        raise LaneError("prepared delivery artifact integrity token is missing or invalid")
    return data


def _delivery_transaction_paths(store, pending: dict) -> tuple[object, object]:
    transaction_id = pending.get("transaction_id")
    lane_id = pending.get("lane_id")
    prepared = _artifact_path(pending.get("prepared_artifact"), store=store, prepared=True)
    expected_prepared = prepared_delivery_artifact_path(store, lane_id, transaction_id)
    if canonical_host_path(prepared) != canonical_host_path(expected_prepared):
        raise LaneError("delivery transaction artifact path does not match its identity")
    final = delivery_transaction_final_path(store, pending)
    return prepared, final


def validate_committed_transaction_artifact(path, *, store, pending: dict) -> dict:
    """Validate exact current evidence for one recoverable publication transaction."""
    data = validate_delivery_artifact(
        path, lane_id=pending.get("lane_id"), head_sha=pending.get("head_sha"),
        store=store,
    )
    expected = {
        "integrity_version": INTEGRITY_VERSION,
        "artifact_state": ARTIFACT_COMMITTED,
        "transaction_id": pending.get("transaction_id"),
        "lane_instance_id": pending.get("lane_instance_id"),
        "lane_generation": pending.get("lane_generation"),
        "delivered_head": pending.get("head_sha"),
    }
    for key, value in expected.items():
        if data.get(key) != value:
            raise LaneError(f"committed delivery artifact {key} does not match transaction")
    expected_evaluation = pending.get("evaluation_fingerprint")
    if (not re.fullmatch(r"[0-9a-f]{64}", str(expected_evaluation or ""))
            or fingerprint(data.get("evaluation_snapshot")) != expected_evaluation):
        raise LaneError("committed delivery artifact evaluation does not match transaction")
    return data


def existing_committed_delivery_artifact(store, pending: dict):
    final = delivery_transaction_final_path(store, pending)
    try:
        os.lstat(final)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except (OSError, ValueError) as exc:
        raise ArtifactUnavailable(f"could not inspect delivery artifact {pc.line(str(final))}: {exc}") from exc
    validate_committed_transaction_artifact(final, store=store, pending=pending)
    return final


def delivery_transaction_final_path(store, pending: dict):
    transaction_id = pending.get("transaction_id")
    lane_id = pending.get("lane_id")
    head_sha = pending.get("head_sha")
    final = _artifact_path(pending.get("committed_artifact"), store=store, prepared=False)
    expected = delivery_artifact_path(store, lane_id, head_sha, transaction_id)
    if canonical_host_path(final) != canonical_host_path(expected):
        raise LaneError("committed artifact path does not match its transaction identity")
    return final


def publish_delivery_artifact(store, pending: dict) -> object:
    """Idempotently publish one committed artifact from a persisted pending record."""
    from agenttalk.store import _publish_text_no_replace

    existing = existing_committed_delivery_artifact(store, pending)
    if existing is not None:
        remove_private_names(existing)
        return existing
    prepared, final = _delivery_transaction_paths(store, pending)
    data = validate_prepared_delivery_artifact(
        prepared, store=store, lane_id=pending.get("lane_id"),
        head_sha=pending.get("head_sha"),
        transaction_id=pending.get("transaction_id"),
        lane_instance_id=pending.get("lane_instance_id"),
        lane_generation=pending.get("lane_generation"),
    )
    data["artifact_state"] = ARTIFACT_COMMITTED
    data["integrity_token"] = compute_integrity_token(store, data)
    # Written once, only while absent, under the lane's transaction lock. A short
    # private name keeps every file made after the delivery is recorded shorter than
    # the prepared copy made before it, so a too-deep folder fails early (#593).
    _publish_text_no_replace(
        final, json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True),
        prepare_token=secrets.token_hex(16), short_prepare_name=True,
    )
    validate_committed_transaction_artifact(final, store=store, pending=pending)
    return final


def remove_private_names(path) -> None:
    """Remove a private name (.<32 hex>.prepare) that a crash left as a second name of
    ``path`` (#603). Only a name that is still the very same file goes; anything else
    stays. Call it only under the lock every writer of ``path`` holds, so the name cannot
    be one still being published. Best effort: a leftover is never evidence anyway."""
    from agenttalk.store import _unlink_if_same_file

    try:
        identity = os.lstat(path)
    except OSError:
        return
    if identity.st_nlink < 2:
        return
    for alias in path.parent.glob(".*.prepare"):
        if re.fullmatch(r"\.[0-9a-f]{32}\.prepare", alias.name):
            try:
                _unlink_if_same_file(alias, identity)
            except OSError:
                pass


def _validate_evaluation_snapshot(snapshot: object, *, head_sha: str,
                                  integrity_version: int) -> None:
    if not isinstance(snapshot, dict):
        raise LaneError("delivery artifact has no evaluation snapshot")
    expected_version = (
        EVALUATION_VERSION if integrity_version == INTEGRITY_VERSION
        else LEGACY_EVALUATION_VERSION
    )
    if snapshot.get("evaluation_version") != expected_version:
        raise LaneError("delivery artifact evaluation snapshot version is unsupported")
    if snapshot.get("candidate_head") != head_sha:
        raise LaneError("delivery artifact evaluation candidate does not match delivered head")
    if not _FULL_SHA_RE.match(str(snapshot.get("target_head") or "")):
        raise LaneError("delivery artifact evaluation target_head is not a full SHA")
    if not isinstance(snapshot.get("gate_scope"), str) or not snapshot["gate_scope"].strip():
        raise LaneError("delivery artifact evaluation gate_scope is missing")
    epoch = snapshot.get("current_epoch")
    if epoch is not None and not isinstance(epoch, str):
        raise LaneError("delivery artifact evaluation current_epoch is malformed")
    digest_keys = [
        "lane_fingerprint", "current_registry_hash", "gate_digest",
        "changed_digest", "classifications_digest", "merge_digest",
        "worktree_digest",
    ]
    if integrity_version == INTEGRITY_VERSION:
        if not re.fullmatch(r"[0-9a-f]{32}", str(snapshot.get("lane_instance_id") or "")):
            raise LaneError("delivery artifact lane instance is malformed")
        generation = snapshot.get("lane_generation")
        if isinstance(generation, bool) or not isinstance(generation, int) or generation < 1:
            raise LaneError("delivery artifact lane generation is malformed")
        digest_keys.extend(("config_digest", "cooperating_digest"))
    for key in digest_keys:
        if not re.fullmatch(r"[0-9a-f]{64}", str(snapshot.get(key) or "")):
            raise LaneError(f"delivery artifact evaluation {key} is malformed")
    active = snapshot.get("active_lane_fingerprints")
    if not isinstance(active, list):
        raise LaneError("delivery artifact active-lane snapshot is malformed")
    for item in active:
        if (not isinstance(item, dict)
                or not isinstance(item.get("lane_id"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", str(item.get("fingerprint") or ""))):
            raise LaneError("delivery artifact active-lane fingerprint is malformed")


def _validate_delivery_marker(store, path, data: dict) -> None:
    lane = (load_lanes(store).get("lanes") or {}).get(data.get("lane_id"))
    if not isinstance(lane, dict):
        raise LaneError("committed delivery artifact has no lane state marker")
    if lane.get("status") != STATUS_DELIVERED:
        raise LaneError("committed delivery artifact lane is not delivered")
    if lane.get("publish_pending") is not False:
        raise LaneError("committed delivery artifact publication is still pending")
    if (lane.get("instance_id") != data.get("lane_instance_id")
            or lane.get("generation") != data.get("lane_generation")):
        raise LaneError("committed delivery artifact lane instance is stale")
    if lane.get("delivery_transaction_id") != data.get("transaction_id"):
        raise LaneError("committed delivery artifact transaction marker differs")
    marked = lane.get("delivery_artifact")
    if not isinstance(marked, str) or canonical_host_path(marked) != canonical_host_path(path):
        raise LaneError("committed delivery artifact path is not checkpointed")


def _reject_matching_pending_transaction(store, data: dict) -> None:
    lane = (load_lanes(store).get("lanes") or {}).get(data.get("lane_id"))
    if not isinstance(lane, dict):
        return
    matches = (
        lane.get("instance_id") == data.get("lane_instance_id")
        and lane.get("generation") == data.get("lane_generation")
        and lane.get("delivery_transaction_id") == data.get("transaction_id")
    )
    if matches and lane.get("publish_pending") is not False:
        raise LaneError("committed delivery artifact publication is still pending")


def validate_delivery_artifact(path, *, lane_id: str, head_sha: str,
                               store=None, require_isolation: bool = False,
                               require_live_marker: bool = False,
                               reject_pending_transaction: bool = False) -> dict:
    """Semantically validate durable delivery evidence.

    Committed v3 artifacts are historical, HMAC-bound pointers and do not depend on
    mutable lane state. Immediate publication/recovery callers may additionally require
    the live marker. Any structural, semantic, or integrity mismatch fails closed.
    """
    data = _read_artifact(path)
    for k in ("schema_version", "lane_id", "delivered_head", "verdict", "holds"):
        if k not in data:
            raise LaneError(f"delivery artifact is missing required field {k!r}")
    # Semantic, not just structural: the artifact must be the CURRENT schema, prove a GO
    # delivery (verdict==GO with NO holds), and describe THIS lane/head. Anything else is
    # corrupt/tampered/unsupported -> fail closed (lane stays active).
    if data.get("schema_version") != SCHEMA_VERSION:
        raise LaneError(
            f"delivery artifact schema_version {data.get('schema_version')!r} != "
            f"{SCHEMA_VERSION} (unsupported)")
    if data.get("verdict") != VERDICT_GO:
        raise LaneError(
            f"delivery artifact verdict is {data.get('verdict')!r}, not {VERDICT_GO} - "
            "refusing to clear the lane on non-GO evidence")
    holds = data.get("holds")
    if not isinstance(holds, list) or holds:
        raise LaneError("delivery artifact holds must be an empty list for a GO delivery")
    if data.get("lane_id") != lane_id or data.get("delivered_head") != head_sha:
        raise LaneError(
            "delivery artifact lane_id/delivered_head does not match the delivered lane "
            f"(got {data.get('lane_id')!r}@{str(data.get('delivered_head'))[:12]})")
    integrity_version = data.get("integrity_version")
    if integrity_version not in {None, LEGACY_INTEGRITY_VERSION, INTEGRITY_VERSION}:
        raise LaneError("delivery artifact integrity version is unsupported")
    if (store is not None
            and canonical_host_path(path.parent)
            != canonical_host_path(deliveries_dir(store))):
        raise LaneError("delivery artifact is outside the committed directory")
    if integrity_version in {LEGACY_INTEGRITY_VERSION, INTEGRITY_VERSION}:
        _validate_evaluation_snapshot(
            data.get("evaluation_snapshot"), head_sha=head_sha,
            integrity_version=integrity_version,
        )
        if store is None:
            raise LaneError("versioned delivery artifact validation needs a store secret")
        if not verify_integrity_token(store, data):
            raise LaneError("delivery artifact integrity token is missing or invalid")
    if integrity_version == INTEGRITY_VERSION:
        if data.get("artifact_state") == ARTIFACT_PREPARED:
            raise LaneError("prepared delivery artifact is nonconsumable")
        if data.get("artifact_state") != ARTIFACT_COMMITTED:
            raise LaneError("delivery artifact is not committed")
        if not re.fullmatch(r"[0-9a-f]{32}", str(data.get("transaction_id") or "")):
            raise LaneError("delivery artifact transaction id is malformed")
        if store is None:
            raise LaneError("committed delivery artifact validation needs lane state")
        # Evidence only under its own committed name, never under a second name such as
        # the private one a crash can leave beside it (#603).
        expected = delivery_artifact_path(store, lane_id, head_sha, data["transaction_id"])
        if canonical_host_path(path) != canonical_host_path(expected):
            raise LaneError("delivery artifact is not at its committed name")
        if require_live_marker:
            _validate_delivery_marker(store, path, data)
        if reject_pending_transaction:
            _reject_matching_pending_transaction(store, data)
    if require_isolation:
        if store is None:
            raise LaneError("delivery artifact isolation validation needs a store secret")
        status = data.get("isolation_status")
        if status == "verified":
            if (integrity_version == INTEGRITY_VERSION
                    and data.get("release_class") is not True):
                raise LaneError(
                    "non-release advisory delivery artifact cannot satisfy a release close"
                )
            if data.get("worktree_waived") is not False:
                raise LaneError("verified delivery artifact does not record worktree_waived=false")
            if data.get("worktree_branch") != lane_branch(lane_id):
                raise LaneError("delivery artifact branch does not match lane id")
            if data.get("base_sha") and not _FULL_SHA_RE.match(str(data.get("base_sha"))):
                raise LaneError("delivery artifact base_sha is not a full SHA")
            if data.get("tracked_tree_clean") is not True:
                raise LaneError("delivery artifact did not record a clean tracked tree")
            for k in ("worktree_toplevel_canonical", "common_git_dir_canonical"):
                if not isinstance(data.get(k), str) or not data[k].strip():
                    raise LaneError(f"delivery artifact is missing {k}")
            if data.get("verifier_version") != WORKTREE_VERIFIER_VERSION:
                raise LaneError("delivery artifact verifier_version is unsupported")
        else:
            raise LaneError(
                "delivery artifact has no verified worktree isolation; advisory and "
                "legacy waived artifacts cannot satisfy a release close"
            )
        if not verify_integrity_token(store, data):
            raise LaneError("delivery artifact integrity token is missing or invalid")
    return data
