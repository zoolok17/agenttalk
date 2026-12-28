- **After a reset that could only partly be undone, agenttalk says what to do before going on, and a partly archived
  reset no longer ends as a success (#1381).** A reset sets folders aside before it moves them into the archive. When
  it is refused and one of those folders cannot be put back, the next reset names that folder and now says to close the
  program that holds it and to start an agent with `agenttalk wrap` first: that finishes the stopped reset on its own.
  Before this, it said that going on finishes it too.
  Going on did, but then reset once more, so the open requests were noted under two old sessions, and a new question
  under one of their numbers was refused for no visible reason. When a folder that was set aside cannot be moved into
  the archive, the reset now ends with exit code 1 instead of 0, so a script notices; nothing is deleted. Free the
  files, then start an agent with `agenttalk wrap`; that finishes the move. The help of `agenttalk reset` now begins with "Stop the agents first". When the list of
  open work has changed but its lines look the same, for example after a second question under a listed number, the
  reset now says that what changed lies behind the lines. The mark in the command it prints to go on is now 12
  characters long. If the list of archived requests is damaged, the reset now stops before it finishes a stopped
  reset, so its message that nothing moved is true; before, it finished the stopped reset first and then said so. The
  manual explains the extra archive folder that a reset leaves when it goes on after a stopped reset: it can hold
  saved conversations and new messages, so look in both. A mark that 0.112.0 printed is shorter; the refusal now says
  that it has the older form or that the list has changed. In a project whose settings hold no session number, a reset
  now saves one before it moves anything, so a stopped reset is finished and its request numbers can be used again.
