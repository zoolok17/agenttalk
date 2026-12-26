- **Installing the activity hook now fails when a settings file cannot be read.**
  `agenttalk supervise --install-activity-hook` skipped a damaged settings file and still reported success. It now ends
  with exit code 1 and names the file to repair; then run the command again. (#1365)
