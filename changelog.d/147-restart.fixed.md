- **After you fix a setup problem, restarting the agent lets it try the waiting message again (#147).** Before,
  the first message could stay stuck even after a restart. Now the agent tries it again automatically. If the
  same problem remains, the agent stops again and sends the usual notice. A confirmed withdrawal prevents a retry.
  If the agent cannot check for a withdrawal, only this new retry waits. The older retry for a program that
  repeatedly failed to start still goes ahead (#205). Other failures follow the usual retry limits.
  A request already answered, closed or replaced can get another turn. One-request mode (`--one-shot`) is unchanged.
