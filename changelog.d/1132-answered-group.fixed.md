- **A new direct question can no longer hide behind an answered group question (#1132).** Before, a direct
  question under the number of a group question that the member had already answered was published but never
  shown as open, so nobody answered it. Now `send`, `escalate` and a wrapper operation refuse it with exit 3, publish
  no message and say why; send it under a new request ID instead. A question that was already hidden before the update
  stays hidden: check older follow-ups yourself, and ask again under a new number if you still need the answer.
