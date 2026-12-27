- **The command for sending a saved answer by hand now closes the task it answers (#1377).** `agenttalk reply-refusal
  show` printed a command that sent the text as a plain message, so the task stayed open. For a task it now sends a
  task response with status `done`; change the status when the work is not finished. It also shows first how to check
  whether the request still needs an answer.
