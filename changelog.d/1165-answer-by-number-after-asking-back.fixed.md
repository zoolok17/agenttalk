- **When an agent asks back, the one who asked now sees that it owes the answer.** One agent asked a question and got a
  question back. Before, that closed the first question for both, and no list said that somebody had to go on. Now
  `sync`, `threads` and the dashboard show that the asker moves next. `sync` also shows the command that answers the new
  question; add your text to it. Questions sent to a group work as before.
  Once such a conversation is finished, clean-up (`compact`) puts it away, also when the last answer named a
  message (`--to-id`) or the question had gone to a group. 0.109.0 could keep those for good. (Refs #1165)
