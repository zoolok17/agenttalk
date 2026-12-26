- **Activity hooks can use another Claude settings file (#1024).** Before,
  `agenttalk supervise --install-activity-hook` and `agenttalk doctor` used only the project's
  `.claude/settings.json`. Now both take `--settings-file PATH`, for example `.claude/settings.local.json`. The fix
  that `doctor` prints for a named file can be pasted into bash or PowerShell. A path with a character that cannot be
  quoted safely, such as an apostrophe or a parenthesis, is shown as `<p>` with a note, and you fill it in yourself.
