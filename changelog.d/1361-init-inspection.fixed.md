- **`agenttalk init` no longer replaces a team's settings that it may not look at (#1361).** Before, on Python 3.14, a
  settings file or folder that the system refused to show counted as missing: `init` wrote new settings over those of an
  existing team and reported success. Now `init` stops, also with `--force`, names the file or folder and says that
  nothing was changed. Check your rights to it first. `agenttalk doctor` no longer advises `init` in that case.
