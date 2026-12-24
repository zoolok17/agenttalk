- **A saved report is no longer deleted when its turn has to be run again (#1302).** If the wrapper is stopped, or
  the turn fails, before a saved report is sent, the next try first renames it to a file ending in `.earlier.md` next
  to the other reply drafts. It is not sent from there, and nothing removes it. The agent is told once where it is,
  when the turn that wrote it ended in a way the wrapper can vouch for.
