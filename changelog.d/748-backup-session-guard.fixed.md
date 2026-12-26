- **A backup stops when somebody runs `agenttalk reset` while it is being made (#748).** The backup publishes nothing
  and asks you to run it again. It notices by the session number in the settings file, which a reset changes; other
  changes to the settings do not stop it. A settings file that is damaged or has no session number can still be backed
  up if nobody changes it meanwhile; if somebody does, or it cannot be opened (the message then names it), the backup
  stops. A reset run by an older agenttalk that has deleted files but not yet written the new session number can still
  go unnoticed.
