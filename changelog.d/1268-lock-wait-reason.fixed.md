- **A message that gave up waiting now names the right reason on Windows** (#1268). With Python 3.10 to 3.12,
  an answer stopped by its time limit could instead say that nothing had moved for 20 seconds. It now says it
  stopped at the time limit. Nothing was lost either way, and no wait is longer than before.
