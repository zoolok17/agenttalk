- **A state file with too many nested levels now counts as damaged (#959, #969).** Before, some of agenttalk's own files, if
  they held data nested too deeply for Python to read, ended a command or the supervisor with a program error. Now they are
  treated like any other unreadable file of the same kind. This covers launch request files and their archived copies, work
  orders waiting to be carried out (intents), the supervisor's "I am running" marker, the usage-limit pause record and the
  last-compaction record. A damaged work order is moved aside so you can inspect it.
