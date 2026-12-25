- **A question stays open when the asked member only sends a question or a proposal back (#1165).** Before, anything
  that member sent under the same request ID counted as the answer. The question then looked answered while the asker
  was still waiting: reminders stopped, and a lead was told a result was ready to pass on. Now a question, proposal,
  task or review request sent back leaves the original question open until a real answer comes. This holds for one
  asker, for several askers under one ID, for questions to a group and for questions to the operator. Messages, notes
  and final review, proposal or task responses count as answers as before. What was sent back is not missed: until
  the asker has read it, its list (`agenttalk sync`, `agenttalk threads`) says that a reply landed and should be read
  first, as before; after that the asker waits for the answer again.
  For a question to a group, a member that only accepted a task, asked for more information in a review result, or
  sent a review result, proposal response or task response with no status no longer counts as having answered. Before, it did, and when a set number of answers was enough, another member could
  be excused although one answer was still missing. A question to one member already worked this way.
  Technical details: the rule is applied when the history is read, so an older question that got only such a message
  back is shown as open again after the update. A wrapped turn that asks back and ends normally is finished as before;
  one that fails after asking back is tried again, because the question is not answered.
  The same holds for a member whose turn an earlier version already finished on such a message: while the group is
  still open, it is not counted; a real answer that member sends later is. That later answer does not close the group
  on the answer of another member that is still working; the group then closes when that member finishes. A member that
  was already excused stays excused.
  After a member closes the group question by hand (`agenttalk ack --to-request`), only what it sends after the close
  can count as a later answer. If a message file cannot be read during the close, the command names the file, and that
  message does not count as a later answer. If the close cannot be recorded, for example because another program is
  busy with the message history, `ack` says so, closes nothing and exits with code 2; run it again. If the record file
  `.agenttalk/state/owed-action/ledger.json` is damaged, running it again does not help: `ack` then says that this file
  is damaged, and `agenttalk doctor` names it on its `wrapped_commit_gate` line; neither changes the file. Before, it closed
  the thread anyway, and then a message sent before the close could count as an answer. The close is the run that
  succeeds, so a message sent between a failed run and that run does not count as a later answer either. A run that
  fails does not finish the member's turn: until a run succeeds, what the member sends counts as if it had not closed.
  To tell the two apart, the wrapper reads whether the thread is closed. If that state cannot be read whole at that
  moment, for example while another command is writing it, the member's turn waits and is decided once it can be read.
  Before, such a moment counted a close that had succeeded as no close, and a message sent before it could count as
  the member's answer for good. While such a turn waits, its reason and `agenttalk doctor` name the agent and the
  thread-state file; doctor only reports it and never changes the file.
  The wrapper's saved record of a close by hand gets two new fields: the messages it could not read, and a mark that
  it counts only once the thread is closed. Older versions ignore both. The status is read from the response's own
  message file. If that file cannot be read at that moment, the response is not counted yet; it is counted when a
  member that still owes an answer is checked again, or when the asker next looks for the result or asks the group again. An
  older agenttalk process that keeps running next to the new one still counts the old way and can excuse a member too
  early, and the new version does not undo that. So restart all wrappers after updating.
