- **`doctor` and a stopped agent:** `doctor` could say "ok" while the answer check of an agent was BLOCKED. It now warns.
  When the agent is stopped because its reading position could not be saved, `doctor` also names the agent and the message
  and says what to do. (#1342)
- **A lock file with two names:** the error "unsafe lock path ... hardlink count is 2" now names the second name when it is
  a leftover helper copy that agenttalk recognizes, and says when you may delete it: after all agenttalk programs of the
  project are stopped. agenttalk does not delete it itself. (#1342)
