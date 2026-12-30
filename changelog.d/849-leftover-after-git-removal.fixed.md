- **Lane clean-up no longer records a checkout as removed while its folder is still there (#849).** When Git
  reported that it had removed a lane's checkout, `lane deliver`, `lane abandon` and `lane gc --delete` believed it.
  On Windows a checkout that held only a folder link (a junction) could stay behind as a folder, and agenttalk's
  records then said the clean-up was done. Now each of them looks at the exact folder afterwards, without following
  a link. If anything is still there, the clean-up stays pending with the reason "Git reported the checkout removed,
  but its folder is still there" and the folder's name. If the look itself fails, the reason says that whether the
  folder is gone could not be established. Either way, no command to delete the branch is offered.
  - A retry repeats that reason and runs neither Git nor the checkout check again. Inspect the folder and save
    anything you need, including ignored files and links, remove it yourself, then run the step `lane status` names.
  - `lane status` names the folder and the step: `lane deliver --id <lane> --from <you>` for a delivered lane, and
    `lane abandon --id <lane> --acknowledge-missing-worktree` for an abandoned one. When a delivered lane's evidence
    is missing or invalid, so `lane deliver` cannot finish it, status names `lane abandon --id <lane>` instead.
  - `lane abandon` refuses a delivered lane whose clean-up stopped at such a folder, because abandoning would relabel
    a delivered lane, and names the `lane deliver` step instead.
  - A later `lane gc` says that Git does not list the folder as a worktree, instead of calling it a registered
    worktree. A lane whose saved checkout path is not a full path keeps its branch, and gc says why; the path is
    never looked up from the folder you run gc in. When gc finds such a folder, it saves the new reason in the lane
    record, in place of the earlier clean-up error, so `lane status` and `lane abandon` give that reason too.
  - The clean-up sweep (`janitor --apply`) keeps such a folder, and what is in it, and names the lane that keeps it.
    It also keeps a parent folder that holds such a folder beside other checkouts, whole, and any folder inside such a
    folder, such as an old temporary folder when the project's temporary folder lies inside the checkout. This also
    holds when the lane's record has lost its short checkout path, or keeps it as a relative path, and knows the
    folder only by its full path. Before, Git no longer listed the folder, so the sweep could remove it with its
    ignored files before anyone looked at it. `janitor --release <folder>` keeps it too and names the lane, and
    `janitor --release-report` lists it as kept, with its lane. The sweep now reads the lane and launch records for
    every folder Git does not list, so any record that names such a folder keeps it, and so does a record that cannot
    be read.
  - Nothing to do.
