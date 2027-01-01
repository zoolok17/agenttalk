- **A stopped write in the Codex sandbox on Windows now leaves a way to recover the lane list or team settings (#1384).**
  Before, a write that stopped part-way could leave the only copy unreadable. Now agenttalk saves a complete copy
  before writing directly into either file. If the original is damaged when it is read later and the
  copy passes the usual checks, the error tells you where to find it. The copy can be old: check that it has the changes
  you want before copying it over the original. The operations guide shows how ("Recover team settings or lanes").
