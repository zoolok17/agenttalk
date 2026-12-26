- **"Refresh live data" no longer does nothing while the page is waiting for an answer (#370).** On the classic
  dashboard, a click during a running request now leads to exactly one more request as soon as that one ends, however
  often you click and however the running one was started. A click while the page only waits starts a request at once.
  After you choose another project, the page no longer waits for requests about the previous one.
  The regular update keeps its own rhythm, as before, so it can follow soon after a click.
