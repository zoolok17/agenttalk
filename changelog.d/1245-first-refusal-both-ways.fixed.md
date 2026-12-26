- **A task to an agent that never ran is refused once, and that refusal now says both ways on (#1245).** Before, the
  refusal said "start it first, or use --force". Somebody who started the agent by hand and sent the same task again
  was refused a second time, because only agenttalk's own wrapper writes the health record that the check reads. Now
  the first refusal names both ways in full. If agenttalk runs the agent for you (`agenttalk wrap`), start it, wait
  until it is running, and send the same task again. If you start the agent by hand, check there with
  `agenttalk --version` that it shows the named version or a later one, then send the same task again with `--force`;
  it waits until the agent reads it. The check itself stays, because a sign of life does not say which agenttalk
  version an agent runs. Exit codes and stored messages do not change.
