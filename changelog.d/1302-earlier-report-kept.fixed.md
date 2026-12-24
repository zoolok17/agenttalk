- **A saved report is no longer deleted when its turn has to be run again (#1302).** If the wrapper is stopped, or
  the turn fails, before a saved report is sent, the next try first renames it to a file ending in `.earlier.md` next
  to the other reply drafts. It is not sent from there, and nothing removes it. The agent is told where it is, at
  every try until the message is done, when the turn that wrote it ended in a way the wrapper can vouch for;
  otherwise the file is kept but not mentioned. If the file cannot be renamed, it is removed as before, so that the
  new answer is not lost, and the wrapper's log names it.
