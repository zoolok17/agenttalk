- **Backups stop when the store session changes during copying (#748).** If the session ID changes, the backup
  publishes nothing and asks you to run it again. A damaged or sessionless config can still be backed up if its bytes
  stay unchanged; a config that cannot be opened stops the backup and is named. A reset run by an older agenttalk that
  has deleted files but not yet written the new session number can still go unnoticed.
