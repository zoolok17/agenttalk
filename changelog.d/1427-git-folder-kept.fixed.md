- **Cleanup now keeps your project's Git history.** A missing pair of
  brackets around a name such as `"probe-*"` could make cleanup select
  everything, including `.git`. Even a list such as `["*"]` now leaves
  `.git` alone. An empty list selects nothing by name. If a list of file
  or folder names is invalid, the report skips that list and shows how
  to fix it. If cleanup cannot read which temporary items or branches
  to protect, it stops. Follow the example in the message before trying
  again. If you use the standard settings, you need to do nothing.
