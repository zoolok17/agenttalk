- **An agent that waits for its usage limit no longer loses its planned new try (#351).** An agent that reached its usage limit
  waits, and tries again by itself when the limit ends. If it was restarted before that time and then met an ordinary error, the
  planned try was thrown away: when the same limit came back, the agent stood still until a person restarted it. The planned try
  now comes back, as long as it was never used and its time is still ahead. A try that was used is not repeated. Switching the usage-limit wait off forgets the planned try.
