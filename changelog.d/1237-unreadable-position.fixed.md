- **A read position that cannot be read no longer counts as "nothing read yet" (#1237).** Each agent has a small
  file that records how far it has read its inbox (its read position). Before, if that file could not be opened, was
  damaged, or was caught halfway through being written, agenttalk treated it as "nothing read yet". A wrapped agent
  could then be given messages it had already handled again, each one a paid turn, and a command could move the
  position back. Now commands that mark messages read (`ack`, `recv --ack`, `drain`, `wait`, `sync`) stop with "Cannot
  read this agent's position; nothing was marked read" and change nothing. `reply` stops before it sends and says
  that your answer was not sent and is still in its file. A wrapped agent does not start a turn. If the file only
  looks half-written, agenttalk looks again a few times within 150 milliseconds. When it is about to pick the next message
  or save a finished one, the wrapper then keeps trying once a second, without a turn, for up to 30 seconds. After that it stops and reports the error, so you can fix access or
  restore a copy you know is good. If a turn had already finished when this happens, the wrapper writes that down
  first, so after a restart it finishes saving that turn and never runs it again. A one-time reviewer (a wrapped
  agent started for one question) whose turn has finished still marks that question read, because the mark is its
  only note that the turn is done and it does not change the read position. It then stops with the error, which
  says that only that question was marked read, and after a restart it does not run the question again.
  After such a stop, repair the file and start the agent again the same way as before: as a one-time agent again,
  not as a continuous wrapper, which would run the finished question once more. A missing file still means "nothing read yet". An empty
  file gets one more look and, if it is still empty, also means "nothing read yet", as before.
  - Limits that stay for now: an empty file cannot tell a deliberate reset from a write that was cut off, so that
    case can still deliver messages again. Two programs that write the same agent's position at the same moment can
    still move it backward, as before. `status` and other views stop on a damaged position file, as they already did
    for one that is not text; now they also stop on one they cannot open or that does not hold a message id, where
    they used to carry on as if nothing was read. A later part will show "unknown" for that one agent instead.
    `ack --id` no longer repairs a position that an older fault (#1199) left damaged: it says so and changes nothing,
    and a person restores the position. A small follow-up is planned to bring that repair back.
