- **Agenttalk now explains how to keep cancelled work stopped when a message file is damaged (#1287).**
  A damaged file could be the message that cancelled a request. Before, a blocked send or retry could tell you
  to set the file aside without first stopping old requests. Now it tells you to try a repair first. If that
  fails, the lead must set a new reset marker (`agenttalk barrier bump`) before you set the files aside
  (`agenttalk prune --invalid`). Use a new request id for work you still want.
  If the repair was enough, send it again. If the warning says your answer
  was sent, you do not need to send it again.
