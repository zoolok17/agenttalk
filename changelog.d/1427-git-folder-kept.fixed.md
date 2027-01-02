- **Cleanup now keeps your project's Git history.** A missing pair of
  brackets around a name such as `"probe-*"` could make cleanup select
  everything, including `.git`. Even a list such as `["*"]` now leaves
  `.git` alone. An empty list of project file or folder names now
  selects nothing by name. Before, an empty list meant the standard
  names. To keep those, delete the setting. `null` counts as leaving
  it out. If a list of files or folders to remove is invalid, the report
  skips that list and shows how to fix it. If cleanup cannot read which
  temporary items or branches to protect, it stops.

  A typing mistake could also send cleanup to the wrong folder or
  shorten the time it kept your work. Cleanup now stops if it cannot
  read your settings, finds an unknown name or cannot use a folder or
  day count. Check the setting it names. For example, write
  `"tmp_keep_days": 30` without quotes around the number. If you use
  the standard settings, you need to do nothing.
