- **Lane clean-up no longer records a checkout as removed while its folder is still there (#849).** When Git reported
  that it had removed a lane's checkout, `lane abandon` and `lane gc --delete` believed it (`lane deliver` already
  looked for a leftover folder). On Windows a checkout that held only a folder link (a junction) could stay behind as
  a folder, and agenttalk's records then said the clean-up was done. Now each of them looks at the exact folder
  afterwards, without following a link. If anything is still there, the clean-up stays pending with the reason "Git
  reported the checkout removed, but its folder is still there" and the folder's name. If the look itself fails, the
  reason says that whether the folder is gone could not be established. Either way, no command to delete the branch is
  offered.
  - While the folder is there, a `lane deliver` or `lane abandon` retry repeats that reason and does not try the
    removal again. If neither saved path gives the full location, do not remove the folder by hand. Check the saved
    path first. Inspect the folder and save anything you need, including ignored files and links, remove it
    yourself, then run the step `lane status` names.
  - `lane status` shows the saved reason as "Last check: …", because the folder may have been removed since, and says:
    "If the folder still exists, inspect it and save your files, including ignored files and links, before you remove
    it." It names the step:
    `lane deliver --id <lane> --from <you>` for a delivered lane, and says that `<you>` is your agent name, typed
    without `<` and `>` (copied as it is, PowerShell refuses it). For an abandoned one the step is
    `lane abandon --id <lane> --acknowledge-missing-worktree`. When a delivered lane's evidence is really missing or
    damaged, so `lane deliver` cannot finish it, status names `lane abandon --id <lane>` instead. When the evidence
    file cannot be read just now, for example because another program holds it open, status says: "The delivery
    could not be checked. Check that the file can be read, and try again before you give the lane up.", names the
    folder, and does not name `lane abandon`; `lane abandon` then refuses, as it does for a good delivery.
  - `lane abandon` refuses a delivered lane whose clean-up stopped at such a folder, because abandoning would relabel
    a delivered lane, and names the `lane deliver` step instead.
  - In its `--json` output, a later `lane gc` gives the reason that Git does not list the folder as a worktree; its
    ordinary output still says "registered worktree path". A lane whose saved checkout path is not a full path keeps
    its branch, and gc says why; the path is never looked up from the folder you run gc in. When gc finds such a
    folder, it saves the new reason in the lane record, in place of the earlier clean-up error, so `lane status` and
    `lane abandon` give that reason too.
  - Before `lane deliver`, `lane abandon`, `lane status` or `lane gc` tells you to remove such a folder yourself, it
    looks inside first, as agenttalk already does for other lane folders (#790). If the folder holds an agenttalk
    store or a link that leads out of it, or cannot be looked into, the message says not to remove the folder by hand
    and names what it found. `lane deliver`, `lane abandon` and `lane status` also say what to do first: move that out
    of the folder (for a link, remove only the link, not what it points at), then run the step again.
  - The clean-up sweep (`janitor --apply`) keeps such a folder, and what is in it, and names the lane that keeps it.
    It also keeps a parent folder that holds such a folder beside other checkouts, whole, and any folder inside such a
    folder, such as an old temporary folder when the project's temporary folder lies inside the checkout. This also
    holds when the lane's record has lost its short checkout path, or keeps it as a relative path, and knows the
    folder only by its full path. Before, Git no longer listed the folder, so the sweep could remove it with its
    ignored files before anyone looked at it. `janitor --release <folder>` keeps it too and names the lane, and
    `janitor --release-report` lists it as kept, with its lane, when the lane's record keeps its short checkout path
    as a full path (a folder known only by its full path is kept, but not listed). The sweep now reads the lane and
    launch records for every folder Git does not list, so any record that names such a folder keeps it, and so does a
    record that cannot be read. The same rule holds a checkout whose lane's delivery is still to be published: a
    folder inside it is kept, and `janitor --release-report` lists it even after somebody removed it from Git's list
    by hand.
  - A path the sweep must look at but cannot read, such as a link that leads nowhere, now stops the clean-up of old
    folders it would otherwise remove, also of folders that have nothing to do with that lane. Remove or repair such
    a path, and the sweep can clean them up again.
  - Nothing to do, apart from removing or repairing a path the sweep cannot read, as above.
