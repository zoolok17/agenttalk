- **The clean-up no longer deletes your own new files because of their name (#1418).** `agenttalk janitor --apply`
  used to count names such as `.agenttalk-notes.md`, `gateway-payments` or `probe-results` at the top of a project as
  leftovers and delete them without a copy. These eight patterns are no longer standard names: `gateway-*`, `probe-*`,
  `.probe-*`, `.qa-*`, `.task*-*`, `.agenttalk-*.md`, `.agenttalk-*.txt` and `.review-*.md` (a folder or link named `.review-something.md` still
  matches `.review-*`). The preview now says why it lists each item, no longer counts what it keeps, and says that
  what is not a checkout is deleted without a copy. If you have leftovers with the old names that you want removed,
  add them in `.agenttalk/config.json` under `scratch`, as `repo_dir_families` (for `gateway-*`, `probe-*`,
  `.probe-*`, `.qa-*`, `.task*-*`) or
  `repo_file_families` (for the three file names). Your list replaces the standard one, so include the standard names
  you still want; the guide lists them under "Clean up scratch files".
