- **A checkpoint saved for another agent no longer records your own conversation's fill (#408).** A checkpoint is the
  note an agent reads after a restart, including how full its conversation was. Before, `agenttalk checkpoint save
  --for <other agent>` stored the figure of whoever ran the command under the other agent's name. Now the figure is
  recorded only when an agent saves its own checkpoint; otherwise it shows as unknown. This also applies when you save
  from a plain terminal that does not say who you are: to save your own checkpoint there, set `AGENTTALK_SELF` to your
  agent's name. The installed automatic saves work as before.
