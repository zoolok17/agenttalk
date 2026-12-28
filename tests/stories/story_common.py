"""The part both story tests share: commands, the choice of steps, what was tried, and the report.

A story is a random series of team actions, the same every time for the same number. An area keeps its own
record of what the story did and compares it with what agenttalk says. The record is never built from what
agenttalk says.

A step has a key: what is done, to which kind of request, in which state that matters. A key offered rarely in
a story is chosen more eagerly, so that a rare step is not crowded out by the common ones.
"""

import collections
import contextlib
import functools
import hashlib
import io
import os
import random
import re
import shutil
import signal
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent.parent / "src"), str(HERE.parent)]  # the code this folder stands in

from agenttalk import cli  # noqa: E402

build_parser = functools.cache(cli.build_parser)  # the same parser every time; building it is most of a command

LEAD = "lead"
AGENTS = [LEAD, "ash", "birch", "cedar"]
KINDS = ["question", "task", "review-request", "proposal"]
ANSWER = {
    "question": ["--kind", "message"],
    "task": ["--kind", "task-response", "--meta", "status=done", "--meta", "verdict=done"],
    "review-request": ["--kind", "review-result", "--meta", "status=rejected"],
    "proposal": ["--kind", "proposal-response", "--meta", "status=accepted"],
}
BACK = {"question": ["--kind", "question"],
        "review-request": ["--kind", "review-result", "--meta", "status=needs-info"]}
STOPPED: list[int] = []  # Ctrl+C; a command turns the interrupt into an exit code, so it is remembered here


def interrupted(*signalled) -> None:  # the SIGINT handler, and the look after a command
    STOPPED.extend(signalled[:1])
    if STOPPED:
        raise KeyboardInterrupt


class Team:
    """An invented team in its own folder. An area adds ``moves`` (tuples of key, method name, arguments)."""

    steps = (5, 14)  # the shortest and longest story
    kinds = 0  # how many kinds of step the stories offer; fewer means that one has vanished
    always: dict = {}  # story number -> the rare step it reaches; played beside every range
    only = ""  # count only the steps whose first word starts so

    def __init__(self, root: Path):
        self.root = root
        self.log: list[str] = []
        self.present = list(AGENTS)
        self.wrong: list[str] = []  # differences between the record and agenttalk
        self.run("init", "--path", str(root), "--agents", ",".join(AGENTS), "--no-packs")
        self.run("roster", "set-role", LEAD, "lead")

    def run(self, *argv: str, ok: tuple = (0,)) -> tuple[int, str, str]:
        """One agenttalk command. An exit code outside ``ok`` stops the story; ``ok=()`` allows any."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(["--root", str(self.root), *argv])
            except SystemExit as exc:
                rc = exc.code or 0
        interrupted()
        if ok and rc not in ok:
            raise RuntimeError(f"step refused (exit {rc}): {' '.join(argv[:8])}: {err.getvalue().strip()[:300]}")
        return rc, out.getvalue(), err.getvalue()

    def after(self, args: tuple, new: set) -> None:
        """Compare after one step (``new``: request numbers the step added)."""

    def finish(self) -> None:
        """Compare at the end of the story."""


def story(area: type, seed: int, work: Path, offered: collections.Counter, taken: collections.Counter):
    """Play story ``seed`` up to its first difference. Returns ``(steps, differences)``."""
    rng = random.Random(seed)  # noqa: S311 - the same story every time
    root = work / f"story-{seed}"
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True)
    seen: collections.Counter = collections.Counter()
    team = None
    try:
        team = area(root)
        for _ in range(rng.randint(*area.steps)):
            moves = team.moves()
            keys = sorted({key for key, *_ in moves})
            seen.update(keys)
            offered.update(keys)
            key = rng.choices(keys, weights=[1 / seen[k] for k in keys])[0]
            _, verb, *args = rng.choice([m for m in moves if m[0] == key])
            taken[key] += 1
            team.log.append(" ".join([verb, *args]))
            before = set(getattr(team, "requests", ()))
            getattr(team, verb)(*args)
            interrupted()
            team.after(tuple(args), set(getattr(team, "requests", ())) - before)
            if team.wrong or key[0] == "out":  # after such a step the record says nothing more
                break
        else:
            team.finish()
    except RuntimeError as exc:
        if team is None:
            raise
        team.wrong.append(str(exc))
    shutil.rmtree(root, ignore_errors=True)
    wrong = sorted({re.sub(r"b-[0-9a-f]{12}|\d{8}-\d{6}-\d{6}-\w{4}|story-\d+", "N", w) for w in team.wrong})
    return team.log, wrong


def plain(steps: list[str]) -> str:
    """Group numbers are random; show them as they appear."""
    text = "; ".join(steps)
    for i, bid in enumerate(dict.fromkeys(re.findall(r"b-[0-9a-f]{12}", text)), 1):
        text = text.replace(bid, f"g{i}")
    return text


def play(area: type, first: int, last: int, work: Path) -> int:
    """Play the stories and print the report. Exit code: 1 a difference, 3 a step never tried, 0 neither."""
    offered, taken = collections.Counter(), collections.Counter()
    started, failed, shapes, seen = time.monotonic(), [], {}, hashlib.sha256()
    extra, lost = [seed for seed in area.always if not first <= seed <= last], []
    for seed in [*range(first, last + 1), *extra]:
        before = taken[area.always.get(seed)]
        log, wrong = story(area, seed, work, offered, taken)
        if seed in area.always and taken[area.always[seed]] == before:
            lost.append(seed)
        seen.update(repr((seed, plain(log), wrong)).encode())
        for shape in wrong:
            count, at, short = shapes.get(shape, (0, seed, None))
            example = (len(log), seed, plain(log))
            shapes[shape] = (count + 1, at, min(short or example, example))
        if wrong:
            failed.append(seed)
    print("offered  taken  step")
    for key in sorted(offered):
        print(f"{offered[key]:7}  {taken[key]:5}  {', '.join(key)}")
    counted = [key for key in sorted(offered) if key[0].startswith(area.only)]
    never = [key for key in counted if not taken[key]]
    print(f"{len(counted)} kinds of step offered, {len(never)} never taken")
    for key in never:
        print(f"  never taken: {', '.join(key)}")
    if gone := len(counted) < area.kinds:
        print(f"a kind of step is no longer offered: {len(counted)} of {area.kinds}")
    for seed in lost:
        print(f"story {seed} no longer reaches: {', '.join(area.always[seed])}")
    for shape, (count, at, (_, seed, steps)) in sorted(shapes.items(), key=lambda item: item[1][1]):
        print(f"{count:4} stories, first {at}: {shape}\n       shortest, story {seed}: {steps}")
    print(f"stories {', '.join([f'{first}-{last}', *map(str, extra)])}: {len(failed)} differ {failed[:30]}")
    print(f"fingerprint of every story and difference: {seen.hexdigest()}")
    print(f"seconds: {time.monotonic() - started:.1f}")
    return 1 if failed else 3 if never or gone else 0


def main(areas: dict[str, type], argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Play invented team stories against the code in this repository.")
    parser.add_argument("--area", required=True, choices=sorted(areas))
    parser.add_argument("--stories", default="1-400", help="first and last story number, for example 1-100")
    args = parser.parse_args(argv)
    bounds = re.fullmatch(r"(\d+)-(\d+)", args.stories)
    if not bounds or not 1 <= int(bounds[1]) <= int(bounds[2]):
        parser.error("--stories takes the first and last number, for example 1-400")
    for name in [n for n in os.environ if n.startswith("AGENTTALK")]:
        del os.environ[name]  # a story team never reaches the caller's own store
    cli.build_parser = build_parser
    previous = signal.signal(signal.SIGINT, interrupted)
    try:
        with tempfile.TemporaryDirectory(prefix="stories-", ignore_cleanup_errors=True) as work:
            return play(areas[args.area], int(bounds[1]), int(bounds[2]), Path(work))
    except KeyboardInterrupt:
        print("stopped by Ctrl+C")
        return 130
    finally:
        signal.signal(signal.SIGINT, previous)
        STOPPED.clear()
