- **A question stays open when the asked agent only sends a question or a proposal back (#1165).** When you ask an agent
  something and it replies with a question of its own ("Which month?"), a proposal, a task or a review request, your
  question has not been answered yet. Before, a question sent back closed yours, and in a question to a group anything
  sent back under the same request ID could count as the answer: reminders stopped, and a lead was told that a result
  was ready to pass on. Now only a real answer closes the
  question: a message, a note, or a review result, proposal response or task response with a final status. A task
  response that only accepts the task, a review result that asks for more information, and any of these three with no
  status do not. This holds for a question to one agent or to a group, for several agents asking under one request ID,
  and for questions to the operator.

  What you will notice: what was sent back is not missed. Until you have read it, your list (`agenttalk sync`,
  `agenttalk threads`) says that a reply landed and should be read first. After that, it says that the next move is yours
  when the one agent you asked sent a question back; in every other case it says that you still wait for the answer. In
  a question to a group, a member counts as having answered only when it sends a real answer. Before,
  when a set number of answers was enough, another member could be excused although one answer was still missing. A
  question to one agent already worked this way. An older question that got only such a reply back shows as open again
  after the update. When `agenttalk ack --to-request` cannot record a close, it says so, closes nothing and exits with
  code 2: run it again, unless it says that its record file is damaged; `agenttalk doctor` then names that file. What
  you need to do: restart the programs that run your agents (the wrappers) after updating. An older agenttalk program
  that keeps running beside the new one still counts the old way and can excuse a member too early, and the new version
  does not undo that.

  Technical details:

  - A turn that the wrapper runs, that asks back and ends normally, is finished as before. If it fails after its
    question back was stored, it is not run again when only two agents are involved, as before. In a question to a
    group it is tried again, because the question is not answered.
  - A member whose turn an earlier version already finished on such a reply is not counted while the group is open. A
    real answer it sends later counts, but does not close the group on the answer of another member that is still
    working; the group closes when that member finishes. A member that was already excused stays excused.
  - After a member closes a group question by hand (`ack --to-request`), only what it sends after the close can count as
    a later answer, and the close is the run that succeeds: a message sent between a failed run and that run does not
    count either. A message file it cannot read is named and does not count. When the close cannot be recorded, for
    example because another program is busy with the message history, nothing is closed; before, the thread was closed
    anyway, and a message sent before the close could count as an answer. A run that fails does not finish the member's
    turn. When the record file `.agenttalk/state/owed-action/ledger.json` or the epoch anchor beside it
    (`epoch-anchor.json`) is damaged, `ack` names the damaged file, or says that the two do not agree, and doctor names
    it on its `wrapped_commit_gate` line; neither changes a file.
  - To tell a close from no close, the wrapper reads whether the thread is closed. If the thread-state file cannot be
    read whole at that moment, for example while another command writes it, the member's turn waits until it can be
    read. Before, such a moment counted a close that had succeeded as no close, and a message sent before it could count
    as the member's answer for good. While the turn waits, its reason and doctor name the agent and the thread-state
    file; doctor never changes the file.
  - The wrapper's saved record of a close by hand gets two new fields: the messages it could not read, and a mark that
    it counts only once the thread is closed. Older versions ignore both.
  - A response's status is read from its own message file. If that file cannot be read at that moment, the response is
    counted later: when a member that still owes an answer is checked again, or when the asker next looks for the result
    or asks the group again.
