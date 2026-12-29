- **A task can ask for a fresh conversation: `agenttalk task --fresh` (#475).** The receiving agent starts a new
  conversation right before exactly that task. If that cannot be done for certain, the task waits and you are told; you do not
  send it again. It needs a wrapped agent on agenttalk 0.115 or later. Refs #475.
