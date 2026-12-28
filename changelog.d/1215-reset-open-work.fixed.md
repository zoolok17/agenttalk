- **A fresh start no longer loses open work without warning and deletes nothing. After it, agenttalk still refuses the
  requests it refused just before (#1215).** Before, `agenttalk reset` (with or without `--archive`)
  moved or deleted everything at once: open requests and unread messages silently dropped out of every list, and after
  `reset --archive` a request that was already completed or withdrawn was accepted again under its old number. Now the
  reset first lists the open work: open requests per agent, unread messages, unsent reply drafts, saved conversation
  states and active lanes, each with who has it, and in one line together the open work of agents no longer on the team
  (lanes used to get only a warning, and were gone after the reset). When there is any, it moves nothing and prints the
  whole command to go on, with a short mark of the list just shown. A script meets exit code 2, the list on the error
  output, and the option `--seen-list <mark>` in the printed command, which goes on with that list. The mark covers the
  content of everything listed, not only its name: each file by a checksum and each lane by its whole stored record. So
  a second question under the same number, a changed draft, or a lane assigned again under the same name counts as a
  change even though it shows the same line; if the list has changed by then and still has open work on it, that command
  stops again and shows the new list. When nothing is open any more, the reset goes on. The reset reads the messages
  before it takes the publication lock. Under the lock, at the moment it would move, it checks again exactly what the
  mark covers: the file names, the content of each listed file and the active lanes. If anything is new or changed since
  the list was read, nothing moves and the list is read again. A reset now deletes nothing at all: a plain `reset` moves
  the messages, `state/` (with the unsent reply drafts and the lanes) and the saved conversation states into
  `archived/<session id>/`, as `--archive` does; `--archive` also moves the exported transcripts (`sessions/`). The
  reset prints that folder's path. The old session needs disk space until a person removes that folder. Keep
  `.agenttalk/archived/<session id>/` and `.agenttalk/reset-index.json` together. If a listed message is missing or
  damaged, agenttalk refuses new requests, task responses, review results and proposal responses under that number. An
  ordinary message can still go through. After the move, the reset compares what it moved with the list the person
  confirmed: anything that was not on it, for example a reply draft written in the very last moment, is kept and named
  in one line with the place where it lies now. If a folder cannot be moved, the reset stops and says what was moved and
  what was not; nothing is deleted instead. With 24,000 messages the lock is held for less than a second. The help of
  `agenttalk reset` now says what moves, what stays, and warns. After a reset that stopped half-way, the next reset says
  that a reset was interrupted, names the folders that lie aside, and stops; starting an agent or going on finishes it.
  Every reset also writes a small index of which archived messages belong to which request number, before it moves
  anything, so whatever agenttalk refused just before the reset it still refuses just after it, and nothing more. If the
  index itself does not have exactly the shape agenttalk writes (for example a number with an empty list, an entry that
  is not a list, an id of the wrong length or shape, the same id twice, a request number that is empty or only blanks,
  or a session name agenttalk does not make), every send that carries a request number is refused, whatever its kind,
  and so is the next reset, because nobody can know which numbers are missing. The message names the file and says how
  to go on: restore it, or move it out, and then agenttalk no longer knows the numbers of the archived requests. A
  message without a request number still goes out. The protection starts with the first reset made by this version:
  archives of earlier resets have no index, and an earlier plain `reset` deleted the messages it would need. An
  older version does not read the index: after a step back it can accept such numbers again.
  `agenttalk check` still answers "unknown" for a number that only the archive knows.
