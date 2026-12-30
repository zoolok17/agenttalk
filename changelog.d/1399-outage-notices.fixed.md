- **A continuing provider outage now sends fewer repeated notices (#1399).** The agent remembers
  a notice while it runs, including when it cannot save the wait, and keeps one outage notice when
  throttling and server errors take turns. A used-up quota and a final give-up still have their own
  notices. If the agent stops between sending a notice and saving it, the notice can come twice.
