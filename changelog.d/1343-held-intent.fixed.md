- **A work order that another program holds open is no longer put aside as damaged (#1343).** On Windows, a
  program such as a virus scanner or a backup tool can hold a work order's file open for a moment, so that
  agenttalk cannot read it. Before this, agenttalk could move the valid work order to `control-audit/intents-invalid`
  and never carry it out, or warn that the file was damaged and advise deleting it. Now the work order stays in the
  queue, the warning says that the file is in use and that agenttalk tries again later, and once the other program
  lets go it is carried out exactly once. A file that can be read but holds damaged content is still put aside as
  before. Nothing to do.
