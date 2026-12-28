- **The command that shows which PowerShell the supervisor uses now returns the recorded choice (#28).** Before,
  `agenttalk supervise --select-pwsh` without a path searched again, and failed for a PowerShell installed outside
  `Program Files` although a valid choice was on record. It now returns that choice while the program file is still
  the same one. More than 24 hours after the choice was saved, it must also pass a fresh check. When either check
  fails, for example after an update, the command says why and searches again, even if the file is unchanged.
  To choose again while
  the recorded one still works, name the path with `--pwsh`.
