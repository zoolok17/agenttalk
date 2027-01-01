- **You can now close a project whose required checks cover several parts (#377).**
  Previously, choosing one part left required checks from other parts blocking the close.
  Add `--all-gate-scopes` to `agenttalk close open` to include every part. Without any required checks, the result is HOLD.
  Each required check must pass or have a valid waiver.
  Even without this option, `gate set` and `gate waive` now refuse to move a required check to another part until it is green.
  Use different names for different parts. You can still update the same part or record a result under `global`.
  The decision names waived checks and those last recorded for another version or with no version.
  GO does not mean every check ran again on the final version.
