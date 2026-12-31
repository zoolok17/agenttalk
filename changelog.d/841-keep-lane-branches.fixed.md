- **Lane clean-up (gc, abandon) no longer deletes lane branches; it prints the command for you to run (#841).**
  A lane branch name belongs to the whole repository, so another store or person can be using it, and agenttalk
  cannot prove otherwise.
  Before, `lane gc --delete` and `lane abandon --delete-branch` deleted the branch when their checks passed. Now they
  still remove a checkout they can prove is the lane's, but keep every branch. Where they would have deleted it, they
  print `git -C <repo> branch -d -- <branch>` for you to run after checking who uses the branch; a branch name or
  repository path with special characters gets no ready command, only the reason. Git then checks the
  branch's upstream if one is set, otherwise the current checkout, never `--target`, so it may refuse; success does
  not prove that nobody else uses the name. Older clients still delete branches, so update every client that cleans up
  the same repository. A failed `lane assign` can still delete the branch it was setting up; a later change
  (#848) keeps that one too.
  - In `lane gc --json`, `branch_delete_safe` is always false, `branch_delete_checks_passed` gives the old answer of
    the checks, and `branch_delete_command` holds the printed command. The text output drops `branch-delete=` and
    says "branch kept" with the reason instead.
  - A checkout that no lane records is now always kept, even when the branch checks pass: gc gives the reason, but
    no step. So is one whose lane record names no checkout folder (an older record can lack it), or names a
    different folder than the one Git shows for the lane: there gc says so and gives the step to remove it by hand,
    after saving any files Git ignores there. When the record names the folder only relative to another folder,
    with no full path saved, gc reads it from the folder you run gc in, as the rest of lane clean-up reads it, so
    running gc from another folder keeps the checkout instead of removing it.
  - When a lane record has lost its checkout folder's path but its saved full path still names a folder that is
    there, `lane deliver` keeps the clean-up open and says to put the path back. Before, it wrote the clean-up down
    as finished, and the folder then stayed behind for good.
  - When gc removes a checkout whose earlier clean-up had failed, it now writes down at once that the clean-up is
    finished. Before, a new checkout made later at the same folder and branch could be removed by the next gc or
    `lane abandon`, together with any files Git ignores there, such as `.env`. gc writes down that the removal has
    started before it removes the checkout, so this holds even when the save after the removal fails or is cut
    short: the next gc, `lane abandon` and a `lane deliver` retry then leave whatever stands in that folder alone. gc
    says that it may now be somebody else's, and a `lane deliver` retry also says to check it by hand; `lane abandon`
    keeps it without a word about the folder. When Git refuses the removal, or Git cannot even be started, the record
    is put back as it was, so the next gc can remove the checkout. When Git started but ran out of time, the record
    keeps the mark, because Git may still be working. A `lane deliver` retry
    that finds the folder gone keeps that mark until Git's list of checkouts can be read and no longer names it.
  - A checkout whose removal the lane record already shows as done is never removed again, by gc or by running
    `lane abandon` again (with or without `--delete-branch`): whatever stands in that folder now belongs to
    somebody else, so it is kept.
  - When Git refuses to remove a checkout (for example because of an untracked file or a lock), gc says that Git
    refused and why, and `--json` no longer calls the checkout safe to remove (`worktree_remove_safe` is false).
    After that reason it still says how to remove the checkout by hand, when nothing there would be lost.
  - A delivered lane whose publication entry is missing from the lanes file (an older record, or a damaged one) is
    now kept by gc, as `lane status` and `lane abandon` already treated it, until `lane recover` is run.
  - For an unfinished delivery, `lane gc` now names only the step that works (#894): `lane deliver` when the final
    record is already written, and `lane recover` with no `lane deliver` when the delivery mark is damaged or missing. When
    the written final names a checkout that cannot be found, it says that no step finishes it and to report it.
    Every printed `lane deliver` step is now complete, with the lane's `--id` and `--from <you>`: in gc, in
    `lane status`, after `lane recover` finds a written final, and where `lane assign --force`, `lane abandon` or a
    held delivery send you back to it.
  - The help of `lane assign --force` now says what it checks: a reassign that makes a new checkout is refused while
    the lane branch exists, but the previous checkout is not checked; it is kept, not removed.
