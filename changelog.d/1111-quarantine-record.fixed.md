- **A rejected delivery file that was set aside can always be found again (#1111).** When `agenttalk lane recover`
  repairs an interrupted delivery, it moves a rejected delivery file to a quarantine folder and notes the new place in
  the list of lanes. The note was written only after the move. If that failed, for example because the disk was full, the
  file was safe but nothing said where it was, and a second try could not find out. Now the place is noted before the
  file moves: if the note cannot be saved, the file stays where it is, and if a later step fails, the next
  `lane recover` still names the file in the lane's record. It names a place only when the file is really there. If the
  file is at neither place, for example because somebody moved it by hand after a failed move, the lane is still
  recovered and the command says which two places it looked at. If one of the two places cannot be checked, for example
  because access is denied, the command stops with an error and keeps any place it has noted, so you can try again. You
  do not need to do anything. A file that was set aside without a note before this change stays in
  `.agenttalk/lane-deliveries/.recovery-quarantine/`.
  Technical details: the place is saved in the lane's existing `recovery_quarantined_final` field; no stored format
  changes.
