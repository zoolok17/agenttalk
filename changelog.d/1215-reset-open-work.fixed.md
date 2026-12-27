- **A fresh start no longer loses open work without warning (#1215).** Before, `agenttalk reset` (with or without
  `--archive`) moved or deleted everything at once: open requests and unread messages silently dropped out of every
  list. Now the reset first lists the open work: open requests per agent, unread messages, unsent reply drafts and
  saved conversation states. When there is any, it moves nothing and prints the whole command to go on, with a short
  mark of the list just shown; if the list has changed by then, that command stops again and shows the new list. The
  help of `agenttalk reset` now says what moves, what stays, and warns.
