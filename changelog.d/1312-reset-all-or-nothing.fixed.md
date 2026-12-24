- **`reset` now does all of it or nothing.** When another program had one message file open, `reset` stopped
  halfway: part of the old session was deleted and the rest stayed. Now nothing is changed, and the error says
  which file is in use; close that program and run the same command again. A reset that was cut short (a killed
  program, a power cut) is finished by the next `reset` or the next agent start, and `doctor` says so until then
  ([#1312](https://github.com/zoolok17/agenttalk/issues/1312)).
