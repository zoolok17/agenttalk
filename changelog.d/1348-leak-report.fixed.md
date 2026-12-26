- **The assurance scan now counts a found password as a blocking finding, and no longer saves the scanner's text
  about it.** Before: a password found by gitleaks (a tool that looks for passwords and keys) read as "the tool
  failed", the scan said 0 blocking findings, and bandit (a tool that checks Python code) saved a found password in
  clear text. Now: it is a blocking finding with file and line, and the screen and `summary.md` say what was not
  checked. Of what a security scanner (gitleaks, bandit, semgrep, osv-scanner, pip-audit) prints, the scan now keeps
  only names and places: the rule, the file and the line, or the package, its version and the number of the known
  weakness. It keeps them as the scanner gave them, so in a rare case such a name can itself hold a password, for
  example a file named after it: keep the scan folders private. The scanner's descriptions and error text are not
  saved; for a scanner that broke, the scan says how to run it by hand. A report file that a scanner writes because
  of a command you set yourself is not checked: keep it private. A gitleaks, bandit or semgrep report that cannot be
  read is no longer a clean result. bandit's other findings are now listed too, and can block. A password or key that
  moves to another line is reported again, also if it was accepted before; accepted osv-scanner and pip-audit entries
  are reported again too. **Earlier scan folders (`.agenttalk/assurance/runs`) can hold a found password in clear
  text: delete them, or keep them private.** ([#1348](https://github.com/zoolok17/agenttalk/issues/1348))
