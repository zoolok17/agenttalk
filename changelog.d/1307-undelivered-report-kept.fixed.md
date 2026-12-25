- **A finished report is no longer deleted when agenttalk gives up on the answer (#1307).** This is about agents
  whose answers are checked. Each try saves its report in its own file, and the file of the last try was removed when
  the question was recorded as not delivered. Now a report file is removed only when the answer went out. When you
  wait on a question that was not delivered (`agenttalk wait --to-request`), the notice lists each report file of it
  that is still there, so you can open it. agenttalk never sends these files and never removes them, so they stay until
  you delete them. A try made after a used-up allowance can still write over the earlier report.
