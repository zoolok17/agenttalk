- **Cleanup now keeps files that Git tracks at the top of the project (#1375).** A name like `.review-notes.md`
  could cause `agenttalk janitor --apply` to delete a file and lose edits you had not saved in Git.
  Preview and `--apply` now say why they keep the file or a whole folder containing tracked work.
  Files added with `git add` count even before the first commit. If Git cannot list the files, the command keeps
  the affected items and marks them as not checked. Fix the Git problem and try again.
