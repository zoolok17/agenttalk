- **On Windows, the supervisor tests no longer leave a program running that locks their test folder, when Windows lets
  them group it ([#697](https://github.com/zoolok17/agenttalk/issues/697)).** This affects only people who run the
  project's own tests; agenttalk itself is unchanged. Two tests start the supervisor script as a background program.
  Before, when such a test ended it stopped only that program, and a short task the program had just started could keep
  running for a few seconds and hold the test's log file open, so the test folder could not be deleted. Now each test
  starts the program in a Windows "job", a group that holds the program and everything it starts, and at the end it stops
  the whole group and fails if anything is still running or the group cannot be closed. If Windows refuses to make the
  group, the test runs and stops the program as before, so the folder can then still stay locked for a few seconds.
  Nothing to do.
