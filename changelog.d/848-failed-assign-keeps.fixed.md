- **A failed `lane assign` no longer removes a checkout or deletes a branch once Git has started making them; it keeps both and prints the steps to clear them yourself (#848).**
  Another store that shares the same repository can make its own checkout in the same folder, or a branch with the same
  name, while the assignment runs, and agenttalk cannot tell its own from that one. Before, the undo removed the checkout
  and deleted the lane branch when Git's records seemed to show they were its own, so it could delete another store's
  checkout, together with files Git ignores, such as an `.env` file. Now it removes nothing. The message says that
  agenttalk cannot tell whose checkout and branch they are, so you look first, and that a new lane id helps only once the cause of the failure is gone. It
  prints the exact steps: list Git's checkouts, look at the folder including ignored files, remove the checkout (Git
  refuses one with changes), and only once the list shows no checkout on the lane branch, check the branch tip and
  delete the branch, so the steps also work when no checkout was made. When every folder name can be written safely,
  the steps are ready to copy and run as printed in PowerShell or a POSIX shell, also with a space in the folder name
  (on Windows, use PowerShell: the old command window does not read them);
  otherwise they show a stand-in such as `<folder>` and say so. An assignment that ran out of time gets the same
  message, after a reminder to wait until nothing still runs in the folder. The steps leave out repairing Git's
  index and bringing files back. Save all your work first: removing the folder also deletes ignored files. If Git refuses to
  remove a checkout that the stopped setup left half made, the message says to leave it as it is, use a new lane id,
  which helps only once the cause of the failure is gone, and ask for help. If it ran out of time before Git made
  anything, nothing is said; if no folder is there and Git cannot say whether the branch exists, the message says
  that this is not known. The failed attempt does not record the kept checkout or branch, but
  `git worktree list` and `agenttalk lane gc` still list it. If Git's add failed and left neither a folder nor a branch,
  nothing is said about leftovers. **This is a change you will notice:** a checkout whose post-checkout hook fails is now
  kept too, so a project with a hook that always fails gets one kept checkout and branch for each try until you clear
  them. If saving the lane list fails after the checkout was made, nothing is removed either, and the message says
  whether the lane is recorded, not recorded, or unknown because the list cannot be read back. When the lane was
  assigned again with `--force` and an earlier assignment is still recorded, it says: "The replacement was not
  saved. Check `lane status` for the earlier assignment." The steps then say that this attempt did not
  record the checkout or branch, and to check earlier assignments before deleting either. A lane branch name that is
  a link to another branch, and a broken link at the planned folder, now count as taken, so the assignment is refused
  before anything is made. What you need to do: after a failed assignment, follow the printed steps or use a new lane id.
