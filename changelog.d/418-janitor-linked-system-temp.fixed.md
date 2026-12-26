- **The cleanup command now runs on a Mac with its default settings (#418).** On macOS the system's temporary folder is
  reached through a link, and `agenttalk janitor` stopped before looking at anything. It now first finds the real place
  of the temporary folder the system names, and works there. A folder you saved in the settings is checked as you wrote
  it, so a link in it is still refused, and a link inside the temporary folder is still never followed. If `TMPDIR`,
  `TEMP` or `TMP` names a linked folder, the system passes that name on, so it is resolved too. On Windows this also
  applies to a temporary folder that is a junction.
