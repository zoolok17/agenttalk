- **A notice about a blocked agent no longer prints a restart command that would be refused (#1359).** When an agent is blocked,
  agenttalk tells the person's contact agent or a lead. Where that reader may ask for a restart, the command is printed as
  before. Where not, the notice now says in words who can act and how: the person repairs the setup and starts the agent
  again by hand, or the contact agent decides about restarting a protected lead. Without a running supervisor no restart
  command is printed. (Refs #1359)
