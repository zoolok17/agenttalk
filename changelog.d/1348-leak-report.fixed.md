- **The assurance scan now says when it finds a password, and no longer writes it down.** Before: a password found
  by gitleaks (a tool that looks for passwords and keys) read as "the tool failed", the scan said 0 blocking
  findings, and bandit (a tool that checks Python code) saved a found password in clear text. Now: it is a blocking
  finding with file and line, and the screen and `summary.md` say what was not checked. What a security scanner
  (gitleaks, bandit, semgrep, osv-scanner, pip-audit) prints is no longer saved: the scan keeps the rule, the place
  and a sentence of its own, and for a scanner that broke, how to run it by hand. A report that cannot be read is no
  longer a clean result. bandit's other findings are now listed too, and can block. A password or key that moves to
  another line is reported again, also if it was accepted before; accepted osv-scanner and pip-audit entries are
  reported again too. **Earlier scan folders (`.agenttalk/assurance/runs`) can hold a found password in clear text:
  delete them, or keep them private.** ([#1348](https://github.com/zoolok17/agenttalk/issues/1348))
