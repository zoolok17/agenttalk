- **An answer by request number goes to the new question again after an agent asked back.** When an agent asked
  back and got a new question in reply, `reply --to-request` linked its answer to the first question. A wrapped
  agent could then run the same turn twice and answer twice. The answer now goes to the new question, as in
  0.109.0. (Refs #1165)
- **An agent that is asked back now sees that it owes the answer.** When one agent asked a question and got a
  question back, both could be told to wait for each other. `sync`, `threads` and the dashboard now show that the
  asker moves next, with a command that answers the new question. A wrapped turn that asked back is not run a
  second time. Questions sent to a group work as before. (Refs #1165)
- **A task, review or proposal answer stays with the agent that sent the work.** When an agent asked a second
  agent a question under the same number, and that agent asked back, an answer by number could go to the second
  agent. The sender of the work then never got it. (Refs #1165)
