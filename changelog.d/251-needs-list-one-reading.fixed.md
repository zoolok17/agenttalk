- **The web pages can show the "needs you" list in a project with a long message history (#251).** Before, one request
  for the list read every message from disk three times, and the lead chat twice. Each request now reads them once and
  uses that reading for everything. Nothing is kept for the next request, so the answer is as current as before.
  The new page waits up to 60 seconds for this list and for the chat, says "Still putting together what needs you."
  until the first list arrives, and keeps showing the last list, marked as old, when a later one is late. Nothing else
  on the page waits for them. If the message folder is missing or the server cannot list its files, the list and the
  chat say that they could not be read, never that nothing needs you. If damaged settings prevent agenttalk from
  reading the team list, neither page shows what needs you when you open it. The newer page says it cannot read the
  team. The classic dashboard says “Degraded”. If the classic dashboard had already loaded the team, it can still
  show failed messages and blocking release checks alongside a warning that messages could not be read. The older
  page and the terminal command `agenttalk attention` read as before.
