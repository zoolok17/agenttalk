- **You can now get a notice when an agent finishes its turn and your request is still open (#1019).** Before, you
  could be left waiting in silence. Now agenttalk checks the request after the turn. If the first check shows a reply
  is due, agenttalk waits five seconds and checks again. It sends a notice if a reply is still due or if either check
  is inconclusive. The notice gives the time of the first check, or says that agenttalk could not check. A message may
  already be there, for example an ordinary reply that does not close the request. So check your messages and the
  request before you ask again.
  - A warning about the same answer usually takes the place of the notice, but you can get both if agenttalk
    cannot release a lock just after saving the warning.
  - As before, you may hear nothing after a second question under the same number, if an agent accepts a task
    and then cannot send its answer, or if a run for a single request cannot send its finished answer.
