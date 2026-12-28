- **A blocked agent's notice now tells you when to restart it by hand (#1359).** Before, the notice could suggest a
  command that would be refused or leave you waiting for a restart that would never happen. Now it shows the command
  only when the reader may ask and a running supervisor handles restarts for that agent. For a protected lead, the
  notice explains the choice. The request, made with
  `--force-protected`, waits while the supervisor sees a recent report from the lead (its heartbeat), and a blocked
  copy goes on reporting while it runs. Without a recent report, the supervisor may stop a copy that still runs and
  start the lead again; `--acknowledge-live-protected-kill` skips that wait. A parked notice also shows
  how to skip the message when a restart would leave it set aside. (Refs #1359)
