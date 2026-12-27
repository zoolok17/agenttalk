- **The missing-answer notice now says when an answer was started but not stored (#1019).** When an agent's send was
  cut off, or still waiting to be stored, the one who asked reads: "An answer was started, but it is not stored. It
  may still arrive; look before you ask again." Only a waiting message that goes to the one who asked and would end
  the request if stored counts, written after the turn began and found in both looks.
  - A withdrawal is no answer, so a waiting one does not count.
  - If the request itself cannot be read after the turn, the notice says that agenttalk could not check.
  - If the search for unfinished answers fails but sending works, you get the plain notice. While the message folder
    cannot be listed at all, there is no notice: sending needs that folder too.
