- **Four small things that made an upgrade, and going back from one, harder than needed.** (Fixes #1358)
  - The restore instructions in `docs/OPERATIONS.md` now say to keep the two folders they make out of Git, because they
    can hold the whole message history. They also say where to save the check script, and show how to see the sender,
    kind and subject of each newer message.
  - The answer command that `sync` prints for a question to the operator now names its sender.
  - After a `release` that reached only some agents, the printed commands carry your project folder (`--root`) and your
    reason. When one of them cannot be printed safely, the command holds a placeholder instead and says that it is not
    ready to copy, or asks you to type the reason again.
  - A repeated `rescind` that delivers the missing copies now says so.
