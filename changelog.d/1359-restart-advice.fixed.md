- **A blocked agent's notice now tells you when to restart it by hand (#1359).** Before, the notice could suggest a
  command that would be refused or leave you waiting for a restart that would never happen. Now it shows the command
  only when the reader may ask and a running supervisor handles restarts for that agent. For a protected lead, the
  notice explains the choice. A lead that is blocked before it starts stops reporting, so a waiting request can act
  once its last report gets old. A lead that is blocked on a message keeps reporting while it runs, so the request
  waits until you stop it or the contact agent allows an immediate stop. (Refs #1359)
