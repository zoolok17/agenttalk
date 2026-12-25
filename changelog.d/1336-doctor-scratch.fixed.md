- **`agenttalk doctor` no longer takes hours on a project with large task folders (#1336).** Before: `doctor` looked
  at every file inside the task folders of the scratch folder (the folder where agents do their temporary work) and
  used very little of what it found. One team stopped it after 2 hours and 20 minutes. Now it does not look through
  those files: on that team's project this check took 26 seconds, on ours 55 seconds. It still reports checkouts and
  leftover folders outside the scratch folder, and it says when the scratch folder or a task folder in it cannot be
  opened; for a recently used task folder that warning is new. One thing is now reported only by `agenttalk
  janitor`, which works as before: a problem deeper inside an old task folder, such as a subfolder that cannot be
  opened or another project's Git copy kept there. One limit: `doctor` still looks through old test folders in the
  computer's temporary folder, which can take a minute.
