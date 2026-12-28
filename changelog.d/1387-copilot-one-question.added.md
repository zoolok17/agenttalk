- **GitHub Copilot CLI can now answer one plain question per start, on Windows only (#1387).** Nothing else works with it
  yet: tasks, reviews and the other loop modes are refused, and the messages stay in the queue. Start it with
  `agenttalk wrap --for <agent> --cli copilot --loop --one-shot --to-request <id> -- <full path of copilot.exe>`.
  The `copilot` script that npm installs is refused too: give the path of `copilot.exe`. Copilot can read the project
  folder and write one file, its answer, which agenttalk sends. It gets no shell, and your own Copilot settings,
  approvals and tool servers do not count. The sync of the session history is switched off. A question gets three
  attempts by default, and each can cost Copilot credits. The README, under "Limits to know", says how to find the
  program and what happens when an attempt fails.
