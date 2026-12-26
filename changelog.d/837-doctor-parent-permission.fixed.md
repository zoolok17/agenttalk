- **`agenttalk --root <folder> doctor` now prints its report when agenttalk may not look into a team folder above (#837).**
  When the folder has no project of its own, a refused look into such a team folder used to end the command, and the
  error was all you saw. Now doctor says which folder it could not look into and prints its whole report. Without
  `--root`, in a folder below such a team folder, the command still stops with the permission error.
