- **A refused turn's unfinished answer is not offered to a later turn (#1076).** A leftover draft is offered only
  when a non-overlapping turn with a known safe outcome wrote the same bytes. Unproven drafts remain available to the
  lead through a stray-draft notice while they remain; a retry clears its old live draft before the turn starts.
  Good drafts from before the upgrade, from when the wrapper itself crashed or was stopped, and from overlapping turns
  also go to the lead rather than back to the seat when their origin cannot be proven, unless a retry of the same message clears them first:
  if the wrapper is killed while an answer is being written, the retry keeps the unfinished text as `<id>.interrupted.md`
  as before, but does not tell the seat about it. A turn still runs if its marker cannot be written;
  health shows the problem and overlapping turns in the same process prove nothing. If separate wrappers for one seat
  overlap while a marker fails and a turn is refused, a refused draft can still be offered. A damaged proof is kept
  aside, later safe turns can write a fresh proof, and a notice is retried for the lead chosen for that notice.
  If the process stops after the move but before choosing a lead, the next scan chooses the lead then.
  If a damaged proof cannot be moved, health warns too. The warning clears when a later turn proves a draft, or when
  the wrapper restarts even if the damage is still there (the marker warning behaves the same); a seat that always
  answers by command keeps it until then.
