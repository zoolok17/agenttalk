- **After you fix a setup problem, restarting the agent lets it try the waiting message again (#147).** Before,
  the first message could stay stuck even after a restart. Now the agent tries it again automatically. If the
  same problem remains, the agent stops again and sends the usual notice. If the request was already withdrawn
  or its history cannot be checked, the restart leaves it alone. Other failures follow the usual retry limits.
  A request already answered, closed or replaced can get another turn. One-request mode (`--one-shot`) is unchanged.
