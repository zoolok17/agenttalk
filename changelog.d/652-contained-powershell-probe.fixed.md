- **A fast PowerShell check no longer finishes before its safety net is ready (#652).** On Windows, the supervisor
  starts the PowerShell program it is checking only after the small program that starts it is confirmed to be inside
  the right Windows job object (a group of processes that can be stopped together). A launcher that cannot prove this
  is refused and starts nothing. Other containment refusals remain errors; timeout and non-Windows behavior are
  unchanged.
