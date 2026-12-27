- **One failed check of an agent's heartbeat file no longer triggers a restart (#1379).**
  Before, a busy or damaged file could make the supervisor stop a healthy agent.
  Now the supervisor waits for repeated failures over the agent's usual time limit
  unless it can confirm that the program running the agent has stopped.
  It shows when the wait is likely to end and whether a restart request is waiting.
  A successful check, a new copy of the agent or a long pause between checks resets the clock.
  A request to restart a protected agent stays pending during the wait unless you
  explicitly agreed to stop a running copy. A missing file still counts as a missed check-in.
