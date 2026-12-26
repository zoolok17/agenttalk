- **`agenttalk lane deliver` no longer says a checkout was cleaned up while it is still there (#787).** The cleanup of a
  delivered lane is now recorded as done only when the folder is gone and Git no longer lists it.
  - When that cannot be confirmed, the cleanup stays pending and the message says to look with `git worktree list` in the
    store folder. A folder you deleted by hand stays listed until you run `git worktree prune`; then deliver again.
  - A saved folder name that is not a full path is no longer read from the folder you typed the command in. agenttalk
    uses the full path it saved, or, for a lane saved by an old version, reads the name from the project folder.
