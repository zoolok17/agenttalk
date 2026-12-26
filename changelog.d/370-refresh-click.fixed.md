- **"Refresh live data" no longer does nothing while the page is waiting for an answer (#370).** On the classic
  dashboard, a click during a running request now leads to exactly one more request as soon as that one ends, however
  often you click. A click while the page only waits starts a request at once, and the next regular update comes ten
  seconds after the last one ends. Ownership, Learning and Onboarding stay as before: a click while one of them is
  loading does nothing.
