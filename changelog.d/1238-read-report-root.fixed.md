- **The commands that reading your messages prints now name the project you chose (#1238).** When you read messages
  and mark them read (`drain`, or `recv --ack`) with output going to a file or another program, agenttalk prints a
  command to read the same messages again. A plain `recv` prints a command to mark them read (`ack`). Before, if you
  had chosen the project with `--root`, these commands left that out, so running them from another folder acted on
  whatever project that folder belongs to. Now they carry `--root` with the project's folder, quoted when the path
  has a space. A folder whose name cannot be written safely in a command is shown as `<root>`, with a note that
  shows the real name, as other printed commands already do. Without `--root`, the commands are the same as before.
  - The help for `recv --limit` now says that `--ack` with a `--since` ahead of your read position marks the earlier
    unread messages read together with a later one, and marks nothing when no message comes after `--since`. The list of exit codes in the README now says that `wait --to-request` also ends
    with code 7 when the operator question on that thread was already resolved.
  - The warning about a message file with an odd id no longer speaks of a cancelled request, because the file can be
    any message: it now says to ask the sender about the message. The advice to move the file to a backup only when
    you are sure it is not a real message stays.
