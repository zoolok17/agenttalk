- **GitHub Copilot CLI: a damaged or unreadable saved session is not replaced (#1387).** `agenttalk wrap --cli copilot`
  starts nothing then, names the file and ends with exit code 1. Before, the file counted as no session and was
  overwritten, although it could be the session of another CLI. Nothing changes for the other CLIs.
