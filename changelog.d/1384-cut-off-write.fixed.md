- **A stopped write in the Codex sandbox on Windows now leaves a way to recover the lane list or team settings (#1384).**
  Before, a write that stopped part-way could leave the only copy unreadable. Now agenttalk saves a complete copy
  before writing directly into either file. If the original is damaged and the copy passes the usual checks, the
  error tells you where to find it. Check that it has the changes you want before copying it over the original.
