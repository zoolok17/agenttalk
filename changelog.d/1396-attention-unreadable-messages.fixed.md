- **`agenttalk attention` warns when it cannot read a message (#1396).** If another program held a question's file open,
  the command could say nobody needed an answer. It now warns first that the list may be incomplete, also in `--json`,
  and still shows the questions it could read.
