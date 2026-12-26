- **Four small things that made an upgrade, and going back from one, harder than needed.** The restore
  instructions in `docs/OPERATIONS.md` now say to keep the two folders they make out of Git (they can hold the
  whole message history), say where to save the check script, and show how to see the sender, kind and subject
  of each newer message. The answer command that `sync` prints for a question to the operator now names its
  sender. After a `release` that reached only some agents, the printed commands carry your `--root` and the
  reason, or say to type the reason again. A repeated `rescind` that delivers the missing copies now says
  so. (Fixes #1358)
