- **One failed check of an agent's heartbeat file no longer triggers a restart (#1379).**
  Before, a busy or damaged file could make the supervisor stop a healthy agent.
  Now the supervisor waits until the file has been unreadable for the agent's usual
  time limit. A successful check or a new copy of the agent resets the clock.
  A request to restart a protected agent stays pending during the wait unless you
  explicitly agreed to stop a running copy. A missing file still counts as a missed check-in.
