- **Eight names that people also use for their own files are no longer on the clean-up list (#1418).**
  `agenttalk janitor --apply` used to count names such as `.agenttalk-notes.md`, `gateway-payments` or
  `probe-results` at the top of a project as leftovers and delete them without a copy. These eight patterns are no
  longer standard names: `gateway-*`, `probe-*`, `.probe-*`, `.qa-*`, `.task*-*`, `.agenttalk-*.md`,
  `.agenttalk-*.txt` and `.review-*.md` (a folder or link named `.review-something.md` still matches `.review-*`).
  The preview now names every item marked for removal and says why. It does not count what it keeps, and when Git
  cannot list the checkouts it counts nothing and says the items were not checked. It also says what is lost: ignored
  files inside a removed checkout, and everything else marked for removal, are deleted without a copy. If you have
  leftovers with the old names that you want removed, add them in `.agenttalk/config.json` under `scratch`, as
  `repo_dir_families` (for `gateway-*`, `probe-*`, `.probe-*`, `.qa-*`, `.task*-*`) or `repo_file_families` (for the
  three file names). Your list replaces the standard one, so include the standard names you still want (the guide
  lists them under "Clean up scratch files"); an empty list takes nothing by name.
