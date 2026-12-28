- **The supervisor tutorial no longer shows a setting that stops a Codex agent from being restarted when its
  heartbeat (the sign of life it records) goes stale.** Its example now uses 2400 seconds, the text says which
  values are too low, and `agenttalk supervise --bootstrap-check` warns about them (#26).
