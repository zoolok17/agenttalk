- **`agenttalk backup` no longer copies Codex sign-in files.** An agent with its own Codex settings folder keeps its
  sign-in there (`codex-home/<agent>/auth.json`), and a backup held a real copy of it, also when the file was only a
  link. It is now left out, and the command says how many were left out. After a restore the supervisor makes the file
  again from your own Codex sign-in; `docs/BACKUP.md` says when you must sign in yourself. **Backups made by an older
  version can still contain a sign-in: protect them like a password, or delete them**
  ([#1347](https://github.com/zoolok17/agenttalk/issues/1347)).
