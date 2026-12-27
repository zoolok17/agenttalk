- **A fresh start no longer loses open work without warning, and finished or withdrawn work stays refused after it
  (#1215).** Before, `agenttalk reset` (with or without `--archive`) moved or deleted everything at once: open
  requests and unread messages silently dropped out of every list, and after `reset --archive` a request that was
  already completed or withdrawn was accepted again under its old number. Now the reset first lists the open work:
  open requests per agent, unread messages, unsent reply drafts, saved conversation states and active lanes, each with
  who has it (lanes used to get only a warning, and were gone after the reset). When there is any, it moves nothing
  and prints the whole command to go on, with a short mark of the list just shown. The mark covers the content of
  everything listed, not only its name: each file by a checksum and each lane by its whole stored record. So a second
  question under the same number, a changed draft, or a lane assigned again under the same name counts as a change
  even though it shows the same line; if the list has changed by then, that command stops again and shows the new
  list. The reset reads the messages before it takes the publication lock. Under the lock, at the moment it would move
  or delete, it checks again exactly what the mark covers: the file names, the content of each listed file and the
  active lanes. If anything is new or changed since the list was read, nothing moves and the list is read again. With
  24,000 messages the lock is held for less than a second. The help of `agenttalk reset` now says what moves, what
  stays, and warns. After a reset that stopped half-way, the next reset says that a reset was interrupted, names the
  folders that lie aside, and stops; starting an agent or going on finishes it. `reset --archive` also writes a small
  index of which archived messages belong to which request number, before it moves anything, so whatever agenttalk
  refused just before the reset it still refuses just after it, and nothing more. If an archived file named there is
  missing or damaged, sending under that one number is refused. If the index itself does not have exactly the shape
  agenttalk writes (for example a number with an empty list, an entry that is not a list, an id of the wrong length or
  shape, the same id twice, a request number that is empty or only blanks, or a session name agenttalk does not make),
  every send that carries a request number is refused, whatever its kind, and so is the next `reset --archive`,
  because nobody can know which numbers are missing. The message names the file and says how to go on: restore it, or
  move it out, and then agenttalk no longer knows the numbers of the archived requests. A message without a request
  number still goes out. The protection starts with the first `reset --archive` made by this version: archives of
  earlier resets have no index, and a plain `reset` deletes the messages it would need. `agenttalk check` still
  answers "unknown" for a number that only the archive knows.
