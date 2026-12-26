- **`agenttalk doctor` is faster on a large project.** Its check for damaged message files, and on a project without
  message signing also its signing check, read the whole message store once more than needed. In 0.109.0 one run
  read every message six times (five with signing on); now it reads every message four times. On a copy of a project
  without signing, with 23,838 messages, a run took about 41 seconds with 0.109.0 and takes about 28 seconds now.
  When a message file is busy and cannot be read, `doctor` reads the messages again, as 0.109.0 did.
  This speed change does not alter what `doctor` prints ([#1215](https://github.com/zoolok17/agenttalk/issues/1215)).
  The new line about half-finished sends in the same release comes from #1220.
