- **A closed error stream no longer changes the exit code when the stream hides its file number but still gives access
  to the stream below its buffer (#1054).** Before, such a program ended with code 120 instead of its own code. A stream
  with nothing usable below its buffer still receives its lines, but can still end with 120 when its reader has gone.
