- **Cleanup keeps Git history stored under any folder name.** Cleanup
  could mistake parts of a Git history for old tasks or remove a task
  that held the whole history. It now keeps the folder and reports it
  even when the history lives outside `.git`. If the folder you chose for
  cleanup is itself a Git history or lies inside one, cleanup stops before
  removing anything. Choose a separate folder for temporary work.
