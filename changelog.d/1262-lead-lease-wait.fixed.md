- **The lead now logs a long wait to renew its hold on the mailbox (#1262).** Before, messages could sit unanswered
  while the lead kept trying without leaving a record of the delay. If the lock is still busy on the sixth try,
  the lead logs one warning and keeps trying. The busy status clears when the lead can continue.
