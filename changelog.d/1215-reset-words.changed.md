- **The advice after an interrupted reset now tells you how to retry it (#1215).** It used to say that starting
  an agent would finish the reset. Start an agent with `agenttalk wrap` to retry it. If another program still
  has a file open, close it first.
