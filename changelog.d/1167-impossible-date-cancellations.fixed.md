- **A cancellation is no longer overlooked because its file name has an impossible date (#1167).**
  Before a send, agenttalk checks whether the request was cancelled, and it refuses if a message file
  it cannot read might be that cancellation. A file whose name had the shape of a message ID but an
  impossible date, such as month 13 or 31 February, was skipped, so an unreadable cancellation stored
  under such a name could be missed and a cancelled job sent anyway. Such files are now treated like
  any other unreadable message. What you will notice: one stray unreadable file with a message-shaped
  name that is newer than the request can now stop the next copy of a group question, a repeated task
  under the same request ID, or an answer to a task, and the refusal names the file. What to do: only
  if you are sure the file is not a real message, move it out of the messages folder and send again;
  if you are not sure, ask the sender whether the request was cancelled.
