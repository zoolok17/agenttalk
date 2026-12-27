- **Cleanup now keeps files Git tracks in the main project, including edits you have yet to commit (#1375).**
  Previously, `agenttalk janitor --apply` could delete a file named `.review-notes.md` or an old folder of source
  files if you used `src` as the scratch folder.
  Preview and `--apply` now say why they keep the file or a whole folder containing tracked work.
  This includes scratch and temporary folders inside the project. Entries under `.worktrees/` have separate checks.
  Files added with `git add` count even before the first commit. If Git cannot list the files, the command keeps
  the affected items and marks them as not checked. Fix the Git problem and try again.
