- **A command or an agent's program no longer ends because a leftover copy of a lock file could not be deleted
  (#1334).** agenttalk uses small lock files so that two programs do not write the same data at once. To give one back,
  it first moves the file aside and then deletes that copy. Before: if the computer refused the deletion even once, for
  example because a virus scanner was reading the file or the project is on a shared folder, the command or the agent's
  program ended with an error, although the lock had been given back. Now it writes one warning that names the copy,
  and goes on. A copy left after a lock was given back does no harm and can be deleted later. One case can still end with
  an error, as before: agenttalk is creating a file that must not overwrite another one (it takes a lock, or it saves a
  launch request or a delivery record), and the computer refuses the deletion for longer than about 0.2 seconds. A new file
  that still has two names is not safe to use.
