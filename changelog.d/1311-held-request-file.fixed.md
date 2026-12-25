- **A damaged dashboard request that another program keeps open no longer fills the disk.** Every 15 seconds
  agenttalk made one more copy of it. Now a move that is refused leaves nothing behind, the supervisor names the
  file once, and `doctor` mentions the folder where damaged requests are put. `prune --invalid` and
  `dead-letter purge` no longer leave an extra copy either, when a file is held open
  ([#1311](https://github.com/zoolok17/agenttalk/issues/1311)).
