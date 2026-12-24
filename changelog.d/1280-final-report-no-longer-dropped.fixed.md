- **A wrapped agent's final report is no longer dropped after a question during the work (#1280).** A question,
  a note, a progress update or an "accepted" sent during the work is not taken for the answer any more, so the
  report is still sent. A plain message sent with `send` is not taken for the answer either: if you meant it as
  the answer, you may get a second one.
