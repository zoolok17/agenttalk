- **On Windows, each agent now uses its own project's PowerShell choice to check for stuck tools. Refs #1339.**
  A setting inherited from another project could make the agent use the wrong copy of PowerShell or miss a stuck
  tool. If the choice is missing or unusable, `agenttalk doctor` and `agenttalk status` now explain why a stuck
  Codex agent won't stop automatically. Follow their instructions to run `agenttalk supervise --select-pwsh`.
