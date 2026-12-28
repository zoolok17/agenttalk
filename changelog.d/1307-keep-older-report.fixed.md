- An agent whose answers are checked no longer writes over a finished report when it tries the same question
  again after its usage allowance ran out. A copy of the earlier report is put aside first, and the notice
  "not delivered" names every report once. If no copy can be made (disk full, another program holds the file),
  the new try gets another file. An earlier report that differs from the answer that was sent stays on the disk,
  in `.agenttalk/state/owed-action/drafts/<agent>/`.
