- **When `agenttalk lane deliver` undoes a delivery, it now says where it put the rejected delivery file (#1151).**
  Sometimes something changes just before a delivery is completed, for example the target branch moves. The delivery is
  then undone and the lane becomes active again. If a delivery file already existed, it was moved to a quarantine
  folder without a word. Now the command names the new place, and `agenttalk lane status --json` shows it too, as after
  `agenttalk lane recover`. This also works after a crash, after a failed save, and when the lane first has to wait for
  another lane on the same files. A place is named only when the file is really there. If the delivery file cannot be
  checked, for example because access is denied, the command stops with an error and changes nothing, so you can try
  again. Before, on Python 3.14, it could treat the file as missing and make the lane active again without it.
  What you may notice: the note makes the restored lane count as changed. If another lane's delivery was waiting during
  that whole time, its next `lane deliver` is refused once (exit code 3) and that lane goes back to active. Nothing is
  lost; run `lane deliver` for it again. `lane recover` already has the same effect.
  If the lane already had a note from an earlier recovery, the new note replaces it, as `lane recover` does. The older
  file stays in `.agenttalk/lane-deliveries/.recovery-quarantine/`.
  Technical details: the place is saved before the file moves, in the existing `recovery_quarantined_final` field, and
  then in the restored lane's existing `delivery_recovery.quarantined_final`; no stored format changes.
