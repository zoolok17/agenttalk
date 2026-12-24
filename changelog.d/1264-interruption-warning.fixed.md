- **A one-time agent still gets a warning when it retries an interrupted turn (#1264).** Before, if agenttalk could
  neither verify its unfinished reply nor move it aside on the first try, it could miss the warning and repeat work.
  Now it still gets the reminder to check what it already did. The reminder names the saved reply only when
  agenttalk can verify it.
