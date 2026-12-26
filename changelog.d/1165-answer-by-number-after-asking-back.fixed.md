- **An answer by request number goes to the new question again after an agent asked back.** When an agent asked
  back and got a new question in reply, `reply --to-request` linked its answer to the first question. A wrapped
  agent could then run the same turn twice and answer twice. The answer now goes to the new question, as in
  0.109.0. (Refs #1165)
