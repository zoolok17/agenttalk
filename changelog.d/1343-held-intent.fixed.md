- **A work order that another program holds open is no longer put aside as damaged (#1343).** On Windows, a
  program such as a virus scanner or a backup tool can hold a work order's file open for a moment, so that
  agenttalk cannot read it. Before this, agenttalk could move the valid work order to `control-audit/intents-invalid`
  and never carry it out, or warn that the file was damaged and advise deleting it. Now the work order stays in the
  queue, the warning says that the file may be in use, agenttalk tries it again on its next pass, and once the other
  program lets go it is carried out exactly once. A file that can be read but holds damaged content is still put
  aside as before. If agenttalk can never read a work order, for example because it has no permission to the file,
  the work order stays in the queue and the supervisor shows the warning again on every pass; the other work orders
  are carried out as usual. If the warning keeps coming back, check which program holds the file and whether
  agenttalk may read and change it.
  If another program, or a missing write permission, prevents a work order from being claimed, agenttalk skips it for now and carries out the others.
