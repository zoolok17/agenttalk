- **An agent that is stopped at one question is now shown as needing a person.** Before, it looked healthy:
  nothing on the screen said that it had stopped. `agenttalk attention` and the dashboard now name the agent,
  the question and who asked it, the reason, and the file or folder that could not be read; the overview shows
  the agent and the question. `agenttalk commit-gate status` counts the question as still open, and
  `agenttalk doctor` names it. No message is sent, and the entry goes away by itself once the question is
  released, or once the agent has moved past it (for example in a run with the commit gate switched off). One limit: if the whole quarantine folder cannot be read, `status` and `doctor` still stop with an
  error naming that folder; use `attention` then. (#1314)
