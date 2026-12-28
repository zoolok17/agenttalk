- **A failed `lane assign` no longer removes a checkout or deletes a branch once Git has started making them; it keeps both and prints the steps to clear them yourself (#848).**
  Another store that shares the same repository can make its own checkout in the same folder, or a branch with the same
  name, while the assignment runs, and agenttalk cannot tell its own from that one. Before, the undo removed the checkout
  and deleted the lane branch when Git's records seemed to show they were its own, so it could delete another store's
  checkout, together with files Git ignores, such as an `.env` file. Now it removes nothing. The message says that
  agenttalk cannot tell whose checkout and branch they are, so you look first, and that a new lane id works at once. It
  prints the exact steps: list Git's checkouts, look at the folder including ignored files, remove the checkout (Git
  refuses one with changes), then check the branch tip and delete the branch. No lane records the kept checkout, but
  `git worktree list` and `agenttalk lane gc` still list it. If Git's add failed and left neither a folder nor a branch,
  nothing is said about leftovers. **This is a change you will notice:** a checkout whose post-checkout hook fails is now
  kept too, so a project with a hook that always fails gets one kept checkout and branch for each try until you clear
  them. If saving the lane list fails after the checkout was made, nothing is removed either, and the message says
  whether the lane is recorded, not recorded, or unknown because the list cannot be read back. A lane branch name that is
  a link to another branch, and a broken link at the planned folder, now count as taken, so the assignment is refused
  before anything is made. What you need to do: after a failed assignment, follow the printed steps or use a new lane id.
