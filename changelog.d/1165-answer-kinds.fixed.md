- **A question stays open when the asked member only sends a question or a proposal back (#1165).** Before, anything
  that member sent under the same request ID counted as the answer. The question then looked answered while the asker
  was still waiting: reminders stopped, and a lead was told a result was ready to pass on. Now a question, proposal,
  task or review request sent back leaves the original question open until a real answer comes. This holds for one
  asker, for several askers under one ID, for questions to a group and for questions to the operator. Messages, notes
  and review, proposal or task responses count as answers as before.
  Technical details: the rule is applied when the history is read, so an older question that got only such a message
  back is shown as open again after the update. A wrapped turn that asks back and ends normally is finished as before;
  one that fails after asking back is tried again, because the question is not answered.
