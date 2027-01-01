- **After a partly undone reset, agenttalk explains how to continue and reports an error if it finds folders still
  outside the archive (#1381).** A reset sets folders aside before it moves them into the archive. When it is refused
  and one of those folders cannot be put back, the next reset names that folder and now says to close the program that
  holds it and to start an agent with `agenttalk wrap` first: that finishes the stopped reset on its own. In 0.112.0,
  confirming another reset finished the interrupted one and then reset once more. Starting an agent with
  `agenttalk wrap` finishes only the interrupted reset. If the reset finds folders still outside the archive after
  starting the new session, it returns 1 instead of 0. Nothing is deleted. Free the files, then start an agent with
  `agenttalk wrap`; that finishes the move. The help of `agenttalk reset` now begins with "Stop the agents first". When
  the list of open work has changed but its lines look the same, for example after a second question under a listed
  number, the reset now says that what changed lies behind the lines. The mark in the command it prints to go on is now
  12 characters long. If the list of archived requests is damaged, the reset now stops before it finishes a stopped
  reset, so its message that nothing moved is true; before, it finished the stopped reset first and then said so. The
  manual explains the extra archive folder that a reset leaves when it goes on after a stopped reset: it can hold saved
  conversations and new messages, so look in both. A mark that 0.112.0 printed is shorter; the refusal now says that it
  has the older form or that the list has changed.
