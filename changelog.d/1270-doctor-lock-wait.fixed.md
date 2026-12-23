- **`doctor` now warns about an agent stuck waiting for a busy lock (#1270).** Before, it only reported that the
  agent was alive. After 30 seconds it names the agent and how long, and the lock when the wrapper reports its name
  (today: a lead waiting to renew its hold on the mailbox).
