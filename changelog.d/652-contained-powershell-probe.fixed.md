- **A fast PowerShell check no longer finishes before its safety net is ready (#652).** On Windows, the supervisor
  starts its candidate only after its starter is confirmed in the intended job. A launcher that cannot prove this is
  refused and starts no candidate. Other containment refusals remain errors; timeout and non-Windows behavior are
  unchanged.
