- **For an agent whose answers are checked: if a reply fails before it is saved, the agent can now try again, also when that turn was cut off.** If both
  tries fail, the person waiting can check that delivery failed. A first reply that was still on its way when the turn was
  cut off can arrive as a second answer. If the provider reports an outage, the program still stops as before and has to be
  started again. **The provider's usage allowance no longer fails a question:** if it stops the last try and no answer was saved, the agent waits for
  the allowance and tries again. If the stopped try had sent another message, it gets one such extra try, once, and that
  message may be sent twice (three times if every try sent it). A Claude agent cannot yet tell whether it sent something, so its messages can repeat
  after every wait. Claude agents are not covered by the failed-send change yet. ([#1285](https://github.com/zoolok17/agenttalk/issues/1285))
