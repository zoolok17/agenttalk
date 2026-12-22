- **A damaged health, heartbeat or waiting file no longer stops `agenttalk status` (#1207).** For each agent,
  agenttalk keeps three small files that `status` reads: the health record (how the agent is doing), the heartbeat
  (when it was last seen) and the waiting marker (what it is waiting for). agenttalk promises to treat any of them that
  it cannot read as missing and carry on. That promise did not hold when a file held bytes that are not valid text
  (for example after a disk or copy problem): reading it failed with an error instead. Before this, one such file made
  `agenttalk status` stop with "'utf-8' codec can't decode byte ..." and show no agent at all, and the same error could
  reach the other places that read these files (the supervisor's report, the web dashboard, `doctor`, and the
  wrapper). Now such a file reads exactly like a missing one: `status` shows every agent, and the one with the damaged
  file shows its health as unknown, no heartbeat, or not waiting. Nothing to do in most cases: the next time the
  agent's wrapper writes that file successfully, the damaged one is replaced. A wrapper that has stopped, or a write
  that fails, leaves it in place; it then keeps reading as missing until the agent runs again. `doctor` changes too:
  its turn-journal check used to give one warning for the whole check and now skips just that agent, while its
  stricter check of the health files still names the damaged one. Technical details: `Store.read_health_raw`,
  `Store.read_heartbeat` and `Store.read_waiting` now also return None on `UnicodeDecodeError`, so `Store.read_health`
  returns its usual "unknown" view; no caller changed.
