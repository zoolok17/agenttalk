- **A message text that comes through a pipe is now read as UTF-8, exactly like a text file (#779).** Before, on Windows and
  under non-UTF-8 language settings on Linux and macOS, "Grüße €" piped into a command such as `send` or `reply` could arrive
  garbled, with no warning. Now UTF-8 text arrives as written. Text piped in another encoding, such as a Windows code page,
  could arrive correctly before; now it is refused with a message and nothing is sent: save it as UTF-8 and pass `--file <path>`. Windows PowerShell 5.1 may still turn
  characters into "?" before agenttalk receives them; agenttalk cannot detect or repair that.
