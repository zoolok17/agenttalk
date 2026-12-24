"""What to do when a reset marker (a barrier) may be damaged (#1271): one text for doctor, check and the lane commands.

It decides nothing; the reader does, in the safe order. A project used from another folder keeps its messages. A file
held open or repaired needs nothing more once doctor lists no invalid message file. Otherwise a new marker always comes
first, before the damaged files are set aside, so that no old order counts again while a damaged marker is gone: no
reader can safely tell that a marker is not needed (a file date or name says nothing, and a plain check may list fewer
damaged files). One that was not needed only costs asking again.
"""

from __future__ import annotations

ASK_AGAIN = "ask again for work that is still wanted"


def damaged_barrier_steps(ask_again: str = ASK_AGAIN) -> str:
    """The steps, each on its own line."""
    return (
        "Do these steps in order:\n"
        "1. If this project may have been moved or copied, stop here and keep the messages: use it from its original "
        "folder, with its key.\n"
        # "look again" names doctor: a plain check can still say current for a marker with a bad signature
        "2. Otherwise, if another program holds a message file open, close that program and look again with "
        "agenttalk doctor. Then try to repair the damaged file or put a good copy back into messages/ (from a backup, "
        "or from .agenttalk/quarantine/); agenttalk doctor and agenttalk prune --invalid --dry-run show what is wrong. "
        "When agenttalk doctor lists no invalid message file, nothing else is needed.\n"
        "3. If that is not possible: the lead must first set a new reset marker, always, with agenttalk barrier "
        "bump --from <agent>, where <agent> is the lead's own name (a damaged file may have been one, or a "
        "cancellation: the new marker keeps cancelled work from looking current again when checked with --epoch "
        "--gates). If that fails, stop here. If it worked, run agenttalk prune --invalid to set the damaged files "
        f"aside, then {ask_again}."
    )
