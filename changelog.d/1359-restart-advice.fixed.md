- **A blocked agent's notice now tells you when to restart it by hand (#1359).** Before, the notice could suggest a
  command that would be refused or leave you waiting for a restart that would never happen. Now it shows the command
  only when the reader may ask and a running supervisor handles restarts for that agent. For a protected lead, the
  notice explains the choice. A waiting request can stop a program that is still running once the lead's last report
  gets old. The contact agent can also allow an immediate stop. (Refs #1359)
