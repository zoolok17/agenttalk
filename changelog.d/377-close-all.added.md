- **You can now close a project whose required checks cover several parts (#377).**
  Previously, choosing one part left required checks from other parts blocking the close.
  Add `--all-gate-scopes` to `agenttalk close open` to include every part. Each required check must pass or have a valid waiver.
  The decision names waived checks and those last recorded for another version or with no version.
  GO does not mean every check ran again on the final version.
