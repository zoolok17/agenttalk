- **`reset` now does all of it or nothing.** When another program had one message file open, `reset` stopped
  halfway: part of the old session was deleted and the rest stayed. Now nothing is changed, and the error names
  the file in use, or only its folder when agenttalk cannot tell which file it is; close that program and run the
  same command again. A stopped reset (by a killed program or a power cut) is finished when the next agent starts,
  and `doctor` says so until then. Another `reset` finishes it too, but also ends the session that runs then. A
  stopped reset that had not reached the new session yet
  keeps everything in the archive when it is finished
  ([#1312](https://github.com/zoolok17/agenttalk/issues/1312)).
  A stopped reset only deletes when the new session had already been saved; then starting an agent
  deletes what a plain reset was asked to delete. In every other case the old messages are kept.
