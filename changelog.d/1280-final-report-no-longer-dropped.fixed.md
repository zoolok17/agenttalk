- **A wrapped agent's final report is no longer dropped after a question during the work (#1280).** An agent can
  ask a question, send a note, report progress or accept a task and still send its final report. If it sends a plain
  message without linking it as a reply and also writes a final report, the requester may receive both.
  The reply command an agent is shown for a task now marks the task done. A reply without that mark leaves the task
  open, so a saved final report is sent even if it has the same text. Once a task has a final answer, a different
  saved report stays on disk with a note saying it was superseded, unless the turn has to be run again; it is not
  sent as another final answer.
