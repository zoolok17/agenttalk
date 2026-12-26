- **After a restart, a proposal, a task or a review request sent back no longer counts as the finished answer (#1289).**
  An agent can answer your question with a request of its own first, and its program can stop before the report is
  written. Before, the restart could take that request for the answer, and the agent got no turn. Now it gets its turn
  to write the report. When you asked one agent and it had asked you a question back, its turn is not run again, so that
  it does not ask twice: your list says that the next move is yours, and your answer brings the agent its next turn.
  When you asked a group, that agent's turn is run again, because the group's question is not answered yet.
