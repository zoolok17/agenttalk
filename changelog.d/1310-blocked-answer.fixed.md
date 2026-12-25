- **A half-saved answer no longer leaves an agent stuck for good (#1310).** This is about agents whose answers are
  checked. If agenttalk had noted that an answer was on its way, but the answer never arrived and every new try failed,
  the agent stopped handling its messages and nobody was told. Now, when agenttalk can show that nothing was sent, it
  records the question as not delivered, tells the person who asked where the report is, and goes on with the next
  message. It sends nothing itself. A question that stays blocked is also let go when the answer turns up after all or
  when the person who asked withdraws it. Each time the agent's program starts, it also looks once more at a question
  that is still blocked, so one blocked before this upgrade, or by a problem that has since passed, is settled then.
  A copy of the answer counts as answered, also when a clean-up, a reset or quarantine has moved it. It stays blocked
  when agenttalk cannot tell, for example because a folder or file cannot be read. An answer that somebody sends by
  hand does not count as the agent's: the person who asked is still told the question was not delivered, and that
  notice gives the number of the message that did arrive. One case cannot be seen: if the answer did go out, agenttalk
  stopped before noting it, and someone then deleted the message outright, the person who asked is told it was not
  delivered.
