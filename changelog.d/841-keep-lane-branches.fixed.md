- **Lane clean-up no longer deletes lane branches; it prints the command for you to run (#841).** A lane branch name
  belongs to the whole repository, so another store or person can be using it, and agenttalk cannot prove otherwise.
  Before, `lane gc --delete` and `lane abandon --delete-branch` deleted the branch when their checks passed. Now they
  still remove a checkout they can prove is the lane's, but keep every branch. Where they would have deleted it, they
  print `git -C <repo> branch -d -- <branch>` for you to run after checking who uses the branch. Git then checks the
  branch's upstream if one is set, otherwise the current checkout, never `--target`, so it may refuse; success does
  not prove that nobody else uses the name. Older clients still delete branches, so update every client that cleans up
  the same repository.
  - In `lane gc --json`, `branch_delete_safe` is always false, `branch_delete_checks_passed` gives the old answer of
    the checks, and `branch_delete_command` holds the printed command. The text output drops `branch-delete=` and
    says "branch kept" with the reason instead.
  - A checkout that no lane records is now always kept, even when the branch checks pass.
  - For an unfinished delivery, `lane gc` now names only the step that works (#894): `lane deliver` when the final
    record is already written, and `lane recover` with no `lane deliver` when the delivery mark is damaged.
  - The help of `lane assign --force` now says what it checks: a reassign that makes a new checkout is refused while
    the lane branch exists, but the previous checkout is not checked; it is kept, not removed.
