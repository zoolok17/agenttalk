- **A stuck agent now leaves programs that predate their supposed parent alone. Fixes #1374.**
  When the system reused a program number, the agent could mistake an unrelated program for its own tool and stop it.
  The agent now skips the program and everything it started if it predates its supposed parent or either start time
  is unknown. Programs that started in the same second can still look related. No action is needed.
