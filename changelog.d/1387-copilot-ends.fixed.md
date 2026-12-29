- **GitHub Copilot CLI: an answer is sent only after a check of how the turn ended, and earlier attempts are not lost
  (#1387).** The answer file counts only when Copilot and every program that it started ended by themselves. To check
  for late changes by those programs, agenttalk requires that the last write and the last change of the file are both
  earlier than the end of Copilot. The README names the limits of this check. A locked answer file is read again for
  about five minutes. A usable answer that agenttalk cannot store is kept, its file is named, and no new attempt
  starts. An answer that is stored already ends the question, also when the turn failed. A damaged file with the
  counted attempts stops the start and is named; before, it counted as no attempts. After Ctrl+C or a write error the
  text says where the question really is. Environment variables that begin with `OTEL_` are not passed on to Copilot.
