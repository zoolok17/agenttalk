- **A test for stopping hung agents no longer fails just because the machine is busy (#1303).** It starts a second
  program first, and that start now has its own 60-second limit. The 5 seconds for the watchdog begin when the program
  under test is started. This changes a test only.
