- **A fresh start no longer loses open work without warning, and finished or withdrawn work stays refused after it
  (#1215).** Before, `agenttalk reset` (with or without `--archive`) moved or deleted everything at once: open
  requests and unread messages silently dropped out of every list, and after `reset --archive` a request that was
  already completed or withdrawn was accepted again under its old number. Now the reset first lists the open work:
  open requests per agent, unread messages, unsent reply drafts and saved conversation states. When there is any, it
  moves nothing and prints the whole command to go on, with a short mark of the list just shown. The mark also covers
  the names of the message, saved-state and draft files, so a second question under the same number counts as a change
  even though it shows the same line; if anything has changed by then, that command stops again and shows the new
  list. The help of `agenttalk reset` now says what moves, what stays, and warns. `reset --archive` also writes a
  small index of which archived messages belong to which request number, before it moves anything, so whatever
  agenttalk refused just before the reset it still refuses just after it, and nothing more. If an archived file named
  there is missing or damaged, or the index lists nothing or something other than message ids for a number, sending
  under that one number is refused. An index that cannot be read at all refuses every request and every answer to one
  (the kinds that are checked against earlier messages), and the next `reset --archive`; a plain message or note under
  a request number is not checked against earlier messages, before a reset or after, so it still goes through. The
  protection starts with the first `reset --archive` made by this version: archives of earlier resets have no index,
  and a plain `reset` deletes the messages it would need. `agenttalk check` still answers "unknown" for a number that
  only the archive knows.
