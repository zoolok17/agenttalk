- **A process can recover a lock it could not release.** If a guard failure leaves its own lock marker behind,
  the process remembers the marker and can safely remove it on a later retry or cleanup. (#1171)
