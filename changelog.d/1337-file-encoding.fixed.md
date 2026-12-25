- **A message text saved in another encoding is now refused in plain words (#1337).** An encoding is the way letters
  are stored in a file; agenttalk reads UTF-8. Before: piped text that was not UTF-8 when it reached agenttalk was
  refused with words about "standard input", and a file given with `--file` in another encoding ended with a Python
  message about a "codec" and a "byte". Now both say that the text is not UTF-8, that nothing was sent, and what to
  do; for a file the message names it. What you do: save the text as UTF-8 and pass `--file <path>`.
