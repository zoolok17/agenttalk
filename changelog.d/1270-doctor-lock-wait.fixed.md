- **`doctor` now warns about an agent stuck waiting for a busy lock (#1270).** Before, it only reported that the
  agent was alive. Once the wrapper has reported the wait for 30 seconds, `doctor` names the agent, how long, and
  the lock when the wrapper reports its name (today: a lead waiting to renew its hold on the mailbox).
