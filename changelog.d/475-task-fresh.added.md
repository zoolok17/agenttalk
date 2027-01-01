- **A task can ask for a fresh conversation: `agenttalk task --fresh` (#475).** The receiving agent starts a new
  conversation right before exactly that task. If that cannot be done for certain, the task waits and the wrapper tries to tell
  you; you do not send it again. If you cancel a waiting task, it is skipped and no new conversation starts. It needs a wrapped
  agent on agenttalk 0.115.0 or later.
