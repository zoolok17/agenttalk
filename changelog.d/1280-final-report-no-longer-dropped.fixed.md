- **A wrapped agent's final report is no longer dropped after a question during the work (#1280).** An agent can
  ask a question, send a note, report progress or accept a task and still send its final report. If it sends a plain
  message without linking it as a reply and also writes a final report, the requester may receive both.
  The reply command an agent is shown for a task now marks the task done. If an agent leaves that mark out and also
  writes the same report as its final report, the requester gets it once; a different final report is sent as well.
