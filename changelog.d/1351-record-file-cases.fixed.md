- **`ack` and `doctor` say the right thing in three rare cases about the wrapper's record files (#1351).** When another
  program held a record file for a moment, they called it damaged and said that running the command again would not help;
  now they say it is busy, and running it again works. A number far too big for the file (such as `1e999` or `Infinity`)
  stopped them with a Python error; now it counts as a damaged file. For a really damaged file they now also say that
  nothing was closed on purpose, and that a good copy can come from a backup made with `agenttalk backup`.
