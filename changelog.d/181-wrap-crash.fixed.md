- **You can now find the last error after a wrapper you started by hand crashes (#181).**
  Before, closing the window could leave you with only a short reason for the stop.
  Now `agenttalk wrap` saves the error and the steps that led to it, up to the last 64 KiB per agent.
  Look for the file path in the error message or run `agenttalk status`. Keep the file private because
  it may contain message text or personal paths. Reset archives it with the other records, and backups leave it out.
