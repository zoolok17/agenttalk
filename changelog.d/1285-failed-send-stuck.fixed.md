- **For an agent whose answers are checked: if a reply fails before it is saved, and nothing else went wrong in that turn, the agent can now try again.** If both
  tries fail, the person waiting can check that delivery failed. If the connection to the model provider also broke,
  a Codex agent waits for a restart instead, so that a reply still on its way is not answered a second time; that also
  holds when a Codex conversation is being continued. **The provider's usage allowance no longer fails a question:** if it stops the last try and no answer was saved, the agent waits for
  the allowance and tries again. If the stopped try had sent another message, it gets one such extra try, once, and that
  message may be sent twice (three times if every try sent it). A Claude agent cannot yet tell whether it sent something, so its messages can repeat
  after every wait. Claude agents are not covered by the failed-send change yet. ([#1285](https://github.com/zoolok17/agenttalk/issues/1285))
