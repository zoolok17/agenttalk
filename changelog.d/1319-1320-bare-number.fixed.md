- **An answer by the request number alone no longer goes to the wrong question when one agent has two open (#1319,
  #1320).** One agent can ask two questions under the same request number before the first is answered. Before: an
  answer with only that number could go to the first question without a word, even when it was meant for the newer
  one. Now `reply` and `relay operator-answer` send nothing in that case. They print one complete command per open
  question, with that question's message id, ready to copy. For `reply` this also holds for two different ordinary
  questions, and for an ordinary question followed by one for the operator. When only one question was asked, the
  number alone still works. An ordinary question sent again with the same subject and text counts as one question,
  and a question that an agent sends as its reply to you is not counted beside the question it answers. Two
  questions for the operator always count as two, because each has its own card on the dashboard. In three cases
  `reply` with the number alone still goes where it went before, which may not be the question you mean: you
  answered the first of two questions by its message id (it goes to that first one again); the agent asked the same
  question again after your answer and then a new one (it goes to the repeated one); the agent sent you two
  questions as replies (it goes to the first of them). To be sure, answer with `reply --to-id` and the message id.
  Nothing to do.
