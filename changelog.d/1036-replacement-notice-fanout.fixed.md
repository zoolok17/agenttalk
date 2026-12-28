- **The reminder that a replacement does not cancel the old request now also appears for broadcasts (#1036).** Before, a
  replacement sent with `broadcast --kind task --meta supersedes=<old>` printed no reminder, and when the old request
  had gone to several seats at once, `threads` and `check` showed no reminder either, although both requests stayed
  open. Now the broadcast prints the same sentence as `task --supersedes`, once, and only after at least one copy is
  stored. The copies of one broadcast count as one request, so the requester and each seat that got a copy see the
  reminder. The sentence now gives the whole command to cancel the old request, `agenttalk --root '<project folder>'
  rescind --from <requester> --to-request <old>`. It names the project folder and the seat that sent the old request,
  the only seat that may cancel it, also when the lead sent the replacement. Copied as printed into bash or PowerShell,
  it runs from any folder. A project folder name with an apostrophe, parentheses, `&`
  or `$` is shown as `<root>` with a note. The name in that note is encoded (`\u005c` stands for `\`), so type your
  own folder path. In `threads`, a reminder can now appear for a seat that has no
  line of its own for the old request. Exit codes, JSON output and stored messages do not change.
