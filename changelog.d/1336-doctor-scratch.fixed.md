- **`agenttalk doctor` no longer takes hours on a project with large task folders (#1336).** Before: `doctor` read every
  file inside the task folders of the scratch folder (the folder where agents do their temporary work) and then did not
  use what it found. One team stopped it after 2 hours and 20 minutes; on our own project this check had not finished
  after almost 10 minutes. Now it does not look through those files, and the same check took 55 seconds there. It still
  says when the scratch folder or a task folder in it cannot be opened, and it still reports checkouts and leftover
  folders outside the scratch folder. One thing is now reported only by `agenttalk janitor`, which checks as before: a
  problem deeper inside a task folder, such as a subfolder that cannot be opened or another project's Git copy kept
  there. One limit: `doctor` still reads old test folders in the computer's temporary folder, which can take a minute.
