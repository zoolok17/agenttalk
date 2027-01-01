- **The web pages can show the "needs you" list in a project with a long message history (#251).** Before, a request
  for the list could read the messages three times or more, and a request for the lead chat could read them twice. Each
  request now reads them once and uses that reading for everything. Nothing is kept for the next request, so the answer
  is as current as before. The new page waits up to 60 seconds for this list and for the chat, says "Still putting
  together what needs you." until the first list arrives, and keeps showing the last list, marked as old, when a later
  one is late. Nothing else on the page waits for them. If the message folder is missing or the server cannot list its
  files, the list and the chat say that they could not be read, never that nothing needs you. If damaged settings stop
  agenttalk from reading the list of agents, a newly opened page does not show what needs you: the newer page says it
  cannot read the team, and the classic dashboard says “Degraded”. A classic dashboard that had already loaded the team
  can still show failed messages and blocking release checks, with a warning that messages could not be read.
  Otherwise, the classic dashboard (the older page) and the terminal command `agenttalk attention` read as before.
