- **The advice after an interrupted reset now tells you how to finish it (#1215).** It used to say that starting
  an agent would finish the reset. Close the program that holds the files, then start an agent with
  `agenttalk wrap`; an agent that you start by hand does not finish it. If a file is still held, `wrap` can stop and
  say why; when only the move into the archive is left, it starts and warns. Either way, free the file and run
  `agenttalk wrap` again. Running `agenttalk reset` again finishes it too, but then resets once more and also ends the
  session that runs now.
