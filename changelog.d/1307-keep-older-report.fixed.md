- **An agent whose answers are checked no longer writes over a finished report (#1307).** This happened when it tried
  the same question again after its usage allowance ran out. A copy of the earlier report is put aside first, and the
  notice "not delivered" names the reports it can find. If no copy can be made (disk full, a file held by another
  program or too large), the new try gets another file. Copies of earlier reports stay on the disk, in
  `.agenttalk/state/owed-action/drafts/<agent>/`.
