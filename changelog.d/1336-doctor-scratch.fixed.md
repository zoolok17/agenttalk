- **`agenttalk doctor` no longer takes many minutes on a project with large task folders (#1336).** A team that had upgraded
  reported that `doctor` was still not finished after 25 minutes of processor time, and it was also slow on our own
  project. `doctor` was reading every file inside the task folders of the scratch folder (the folder where agents do
  their temporary work). It no longer looks through those files. It still says when the scratch folder or a task folder
  in it cannot be opened, and it still reports checkouts and leftover folders outside the scratch folder. One thing is
  now reported only by `agenttalk janitor`, which checks as before: a problem deeper inside a task folder, such as a
  subfolder that cannot be opened or another project's Git copy kept there.
