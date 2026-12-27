- **A busy file no longer costs an agent its finished answer during a short wait (#1227).** The wrapper warns
  if it cannot save a status update and retries sending the answer without running the task again. After five
  minutes it keeps the draft and tries to tell the lead where to find it. A one-shot run leaves the request
  open. If the wrapper restarts during the wait, the task can still run again. Store locks keep their usual waits.
