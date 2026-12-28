- **A code scan that read none of your code no longer says "complete" (#496).**
  Before this, `agenttalk comprehension scan` on a Python project ended with `complete` although it had read nothing,
  because only Java is understood. Such a run now says `degraded`, and scan, status and report add one plain line
  saying why. It happens only when no Java file was read and the project has source files in another language from a
  fixed list. A Java project with a few Python scripts stays `complete`. The command still exits 0.
  `status` and `report` also show how many source files were read (`supported_source_files_parsed`).
  One limit: only the file name is looked at, so a Qt translation (`.ts`) or a FreeMind mind map (`.mm`) counts as
  code. A project with only such files and no code is also reported as `degraded`.
