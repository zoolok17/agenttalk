- **Code pull requests use seven test jobs instead of fourteen.** Linux, Windows and macOS each run
  the full suite once from source. Each system also checks the installed package and reads back a
  sample lesson. Pull requests no longer run the full suite against the installed package, so a
  package-only problem may first appear after merge. Master, scheduled and manual runs still test both ways.
