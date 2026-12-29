- **`doctor` now names a request that nobody has opened when its receiver also shows no recent sign of work (#33).**
  A request counts when it still waits for an answer, nobody has opened it (neither the receiver's read position nor
  the request's own read mark reaches it) for at least the mail-age limit, and the receiver's last sign of life
  (its heartbeat) is older than that receiver's own limit. Doctor then looks once at the receiver's wrapper. If a
  turn is running or starting, nothing is said. If the wrapper is waiting or has finished its turn, or the wrapper it
  recorded is definitely gone (checked by its process number and start time, with the record read again), doctor
  names the request with its age and what it saw. Everything else is "unknown" with the request's age, never a
  silent "all right": a started program that ended, a missing or unreadable wrapper record, a check that cannot
  tell, a record that changed while it was checked, and a missing or unreadable sign of life. A read position or a
  read mark that cannot be read, or that does not hold a message id, never counts as "opened": each request it would
  decide is "unknown" with its age, whatever else doctor sees. If the messages could not all be read, or were not read
  at all because the team list could not be read, the whole check says "unknown". When doctor's one shared read of
  the messages could not read the team list, this check does not take it as "no messages": it reads them again.
  Doctor never says an agent is dead. Before, an unopened request to a stopped agent went unnoticed until someone
  looked.
  - The new line appears only when a request needs a look, so a healthy project's `doctor` output is unchanged. In
    `doctor --json` it is one more entry in `checks`, named `unopened_requests`, with `data.named` and
    `data.unknown`; everything else stays as it was. Like other warnings, it makes the overall result "warn".
  - It normally reads nothing new: it uses the messages `doctor` has already read, and it changes no file. Only when
    that shared read failed, or a message file was busy during it, does it read the messages again itself, as the
    other checks then do, so `doctor` prints the same either way.
