- **For an agent whose answers are checked: if a reply fails before it is saved, and nothing else went wrong in that turn, the agent can now try again.** If both
  tries fail, the person waiting can check that delivery failed. If the connection to the model provider also broke,
  a Codex agent waits for a restart instead, so that a reply still on its way is not answered a second time; that also
  holds when a Codex conversation is being continued. Claude agents are not covered by this yet. ([#1285](https://github.com/zoolok17/agenttalk/issues/1285))
