- **A test no longer fails only because the computer is busy (#1236).** The guard test that
  starts a second, small test run now gives it 300 seconds instead of 60. The limit only
  stops a run that hangs, so the test still fails when the guard it checks is switched off.
