"""What to do when a reset marker (a barrier) may be damaged (#1271): one text for doctor, check and the lane commands.

It decides nothing; the reader does, in the safe order. A project used from another folder keeps its messages. A
repaired file needs nothing more. Only then comes a new marker, and it comes before the damaged files are set aside, so
that no old order counts again while a damaged marker is gone. A new marker that was not needed only costs asking again.
"""

from __future__ import annotations

ASK_AGAIN = "ask again for work that is still wanted"


def damaged_barrier_steps(latest_good: str | None = None, ask_again: str = ASK_AGAIN) -> str:
    """The steps as one paragraph. ``latest_good`` is the newest valid barrier the caller already found, if any."""
    newest = (
        f" The newest good reset marker is {latest_good}: if it is newer than every damaged file, "
        "step 3 needs no new marker."
        if latest_good
        else ""
    )
    return (
        "Do these steps in order. 1. If this project may have been moved or copied, stop here and keep the "
        "messages: use it from its original folder, with its key. 2. Otherwise, try to repair the damaged file or "
        "put a good copy back into messages/ (from a backup, or from .agenttalk/quarantine/); agenttalk doctor and "
        "agenttalk prune --invalid --dry-run show what is wrong. Then nothing else is needed. 3. If that is not "
        "possible: first set a new reset marker with agenttalk barrier bump --from <agent> (a damaged file may have "
        f"been one), then agenttalk prune --invalid to set the damaged files aside, then {ask_again}.{newest} "
        "If another program holds a file open, close it before setting files aside."
    )
