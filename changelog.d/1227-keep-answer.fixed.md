- **Agents now keep finished answers when a busy file blocks sending (#1227).** A short delay could lose
  the answer. Now the log names the file and the agent retries for up to five minutes without repeating the
  task. If sending still fails, the agent tries to record the answer's location for `agenttalk doctor`, then gives the lead the same
  task as for a refused answer: who asked, what went wrong and where the text is.\n  After five busy minutes it says delivery could not be confirmed: the answer may already be there, so look at the\n  request before you send it again. `agenttalk status` and `doctor` now count answers not confirmed as sent.
  If the file could not be renamed and the task is later tried again, the first record can name a
  file that is gone. The text is then in the `.earlier.md` file beside it, or in `.earlier-2.md`
  and later numbers when `.earlier.md` was already there. An agent started for just that request reports the failure and leaves the request open. An agent
  that keeps running moves on to the next task. Restarting during the wait can still repeat the task.
  A failed status update now gives a warning. The usual wait still applies if another program locks the
  message store during a continuous run. The note beside a kept draft no longer says the draft was not sent:
  its text may or may not be the text that was sent.
