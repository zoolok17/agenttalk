- **A saved report is no longer deleted when its turn has to be run again (#1302).** If the wrapper is stopped, or
  the turn fails, before a saved report is sent, the next try first renames it to a file ending in `.earlier.md` next
  to the other reply drafts. It is not sent from there, and nothing removes it. For an agent whose answers are not
  checked, every later try of the same message also says where the file is, but only if the try that wrote it ran to
  its end, or was stopped by the provider (a usage limit; for Claude also an outage). After a try that failed, was cut
  off or was killed with the program, the file is kept and not mentioned. If the file cannot be renamed, it is removed
  as before, so that the new answer is not lost, and the wrapper's log names it.
