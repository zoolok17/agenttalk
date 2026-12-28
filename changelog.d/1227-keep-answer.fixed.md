- **Agents now keep finished answers when a busy file blocks sending (#1227).** A short delay could lose the answer.
  - **What changes for you.** The log names the busy file, and the wrapper (the program that runs the agent)
    retries sending the saved draft for up to five minutes. Restarting it during that wait can repeat the task. If it
    still cannot send, it tries to record where the answer is, so `agenttalk doctor` can use that place, and it tries to
    tell the lead who asked, what went wrong and where the text is. `agenttalk status` and `doctor`
    count answers not confirmed as sent. The note beside a kept draft no longer says the draft was not sent: its
    text may or may not be the text that was sent.
  - **What you do when you get this notice.** After five busy minutes delivery could not be confirmed, and the answer
    may already be there. Look at the request first, and send the text only when it still needs an answer.
  - **Rare cases.** If the draft could not be renamed and the task is tried again, the first record can name a file
    that is gone. The text is then in the `.earlier.md` file beside it, or in `.earlier-2.md` and later numbers. An
    agent started for just that request reports the failure and leaves the request open; an agent that keeps running
    moves on. A failure to write the agent's own status files
    (`<agent>.heartbeat`, `<agent>.wrapper-runtime.json` or `<agent>.wrapper-session.json` in the `state` folder) now
    gives a warning instead of losing the answer. The usual wait still applies if another program locks the message
    store during a continuous run.
