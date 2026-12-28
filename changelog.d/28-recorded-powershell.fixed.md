- **The command that shows which PowerShell the supervisor uses now returns the recorded choice (#28).** Before,
  `agenttalk supervise --select-pwsh` without a path searched again, and failed for a PowerShell installed outside
  `Program Files` although a valid choice was on record. It now returns that choice while the program file is still
  the same one. When it is not, for example after an update, it says why and searches again. To choose again while
  the recorded one still works, name the path with `--pwsh`.
