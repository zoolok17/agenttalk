- **You can now find the last error after a wrapper you started by hand crashes (#181).**
  Before, closing the window could leave you with only a short reason for the stop.
  Now `agenttalk wrap` saves the error and the steps that led to it, up to the last 64 KiB per agent.
  The error message gives the file path. Run `agenttalk status` to see the path and when the report was saved
  in local time. Keep the report private because it may contain message text or personal paths.
  Reset archives it with the other records.
