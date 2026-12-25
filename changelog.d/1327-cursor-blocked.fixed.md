- **An agent no longer stays stopped for good after a short problem with the disk (#1327).** This is about agents
  whose answers are checked. After sending an answer, such an agent records how far it has read. If that could not be
  saved, for example because the disk was full or another program held the file, the agent stopped handling messages,
  also after the problem had gone, and nobody was told. With a full disk, and sometimes with a held file, every other
  checked agent of the project stopped with it. Now the agent tries once more each time its program starts: if saving works, it goes on with the next
  message. The answer is not sent again. The other agents are no longer stopped by it. Until then `agenttalk
  attention`, the overview, the dashboard, `commit-gate status` and `doctor` show the agent as stopped at that question
  and say what to do: free the disk or close the program that holds the file, then start the agent again. Agents that
  are already stuck from this are repaired when one is next started after the upgrade. One limit: when the message the
  agent stopped at was not a question, only `commit-gate status` gives the reason; `doctor` just shows the agent as
  blocked.
