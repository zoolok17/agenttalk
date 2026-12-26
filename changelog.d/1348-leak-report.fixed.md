- **The assurance scan now says when it finds a password, and no longer writes it down.** Before: a password found
  by gitleaks (a tool that looks for passwords and keys) read as "the tool failed", the scan said 0 blocking
  findings, and bandit (a tool that checks Python code) saved a found password in clear text. Now: it is a blocking
  finding with file and line, the value is not shown or saved, and the screen and `summary.md` say what was not
  checked. bandit's other findings are now listed too, and can block. **Earlier scan folders
  (`.agenttalk/assurance/runs`) can hold a found password in clear text: delete them, or keep them private.**
  ([#1348](https://github.com/zoolok17/agenttalk/issues/1348))
