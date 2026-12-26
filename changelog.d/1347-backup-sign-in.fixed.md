- **`agenttalk backup` no longer copies Codex sign-ins and secrets.** An agent with its own Codex settings folder
  (`codex-home/<agent>/`) keeps them there, and a backup held real copies, also when the file was only a link. Now left
  out: `auth.json` (the sign-in), `.credentials.json` (sign-ins to connected tool servers) and the folder
  `.sandbox-secrets/` (Windows sandbox secrets). The command says how many files were left out. After a restore, the
  supervisor makes `auth.json` again from your own Codex sign-in; sign in to connected tool servers again.
  `docs/BACKUP.md` says what else may be needed. **A backup stays private:** it still holds the full conversations of
  agents with their own Codex folder, and copies of linked skills, plugins and rules. **Backups made by an older
  version can still contain the sign-ins and secrets: protect them like a password, or delete them**
  ([#1347](https://github.com/zoolok17/agenttalk/issues/1347)).
