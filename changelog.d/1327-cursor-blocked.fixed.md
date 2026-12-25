- **An agent no longer stays stopped for good after a short problem with the disk (#1327).** This is about agents
  whose answers are checked. After sending an answer, such an agent records how far it has read. If that could not be
  saved for a few seconds, for example because the disk was full or another program held the file, the agent stopped
  handling messages, also after the problem had gone, and nobody was told. Now it tries once more each time its program
  starts: if saving works, it goes on with the next message. The answer is not sent again. Until then `agenttalk
  attention`, the overview, the dashboard, `commit-gate status` and `doctor` show the agent as stopped at that question
  and say what to do: free the disk or close the program that holds the file, then start the agent again. An agent that
  is already stuck from this is repaired at its next start after the upgrade. A case that remains: if the disk could not
  even record the failed attempt, the agent still stays stopped.
