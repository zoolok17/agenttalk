- **`agenttalk backup` now leaves out the Codex sign-in and secret files.** An agent with its own Codex settings
  folder (`codex-home/<agent>/`) keeps them there, and a backup held real copies, also when the file was only a
  link. Now left out: `auth.json` (the sign-in), `.credentials.json` (sign-ins to connected tool servers) and the
  folder `.sandbox-secrets/` (Windows sandbox secrets). A second name of one of these files is left out too; a copy
  saved as another file is not recognised. If a possible second name cannot be checked, the backup stops. It also
  stops, and names the place, when a secret folder holds a link to a folder or a folder that may not be read. The command
  says how many items were left out; a linked folder is one.
  After restoring a new backup, the supervisor makes `auth.json` again from your own Codex sign-in; sign in to
  connected tool servers again. `docs/BACKUP.md` says what else may be needed. **A backup stays private:** settings,
  conversations and other files can still hold secrets. It holds the full conversations of agents with their own
  Codex folder, and copies of linked skills, plugins and rules. **Backups made by an older version can still contain
  the sign-ins and secrets: protect them like a password, or delete them**
  ([#1347](https://github.com/zoolok17/agenttalk/issues/1347)).
