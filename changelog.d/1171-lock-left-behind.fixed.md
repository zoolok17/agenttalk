- **A process can recover a lock it could not release.** If a guard failure leaves its own lock marker behind,
  the process remembers the marker and can safely remove it on a later retry or cleanup. If the marker is still held
  open, a retry waits until it becomes available or the wait expires. The same wait applies to a held marker left by
  a process that has exited. (#1171)
