- **A damaged health record no longer stops `agenttalk status` (#1207).** Each agent has a small health record, a
  file that says how the agent is doing. agenttalk promises to treat a record it cannot read as "no record" and carry
  on. That promise did not hold when the file held bytes that are not valid text (for example after a disk or copy
  problem): reading it failed with an error instead. Before this, one such file made `agenttalk status` stop with
  "'utf-8' codec can't decode byte ..." and show no agent at all, and the same error could reach the other places that
  read health records (the supervisor's report, the web dashboard, `doctor`, and the wrapper). Now that file reads as
  "no record", exactly like a missing one: `status` shows every agent, and the one with the damaged file shows its
  health as unknown. Nothing to do; the next health update from that agent's wrapper replaces the damaged file.
  Technical details: `Store.read_health_raw` now also returns None on `UnicodeDecodeError`, so `Store.read_health`
  returns its usual "unknown" view; no caller changed.
