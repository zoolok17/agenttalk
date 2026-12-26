- **The assurance scan now counts a found password as a blocking finding, and no longer saves the scanner's text about
  it.** Before, a password found by gitleaks (a tool that looks for passwords and keys) read as "the tool failed", the scan
  said 0 blocking findings, and bandit (a tool that checks Python code) saved a found password in clear text. Now it is a
  blocking finding with file and line. ([#1348](https://github.com/zoolok17/agenttalk/issues/1348))
  - **What you should do: earlier scan folders (`.agenttalk/assurance/runs`) can hold a found password in clear text.
    Delete them, or keep them private.**
  - Of what a security scanner (gitleaks, bandit, semgrep, osv-scanner, pip-audit) prints, the scan keeps only names and
    places: the rule, the file and the line, or the package, its version and the number of the known weakness. The
    scanner's descriptions and error text are not saved. For a scanner that broke, the scan says how to run it by hand.
  - Names and places stay as the scanner gave them. In a rare case such a name can itself hold a password, for example a
    file named after it. A report file that a scanner writes because of a command you set yourself is not checked. So keep
    the new scan folders private too.
  - The screen and `summary.md` say what was not checked. A gitleaks, bandit or semgrep report that cannot be read is no
    longer a clean result.
  - bandit's other findings are now listed too, and can block.
  - Findings that you accepted earlier can be reported again once: a password or key that moves to another line, and
    accepted osv-scanner and pip-audit entries.
