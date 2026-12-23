- **`agenttalk ack` now refuses a wrong message id instead of losing your place (#1199).** `ack` tells agenttalk which
  messages an agent has already read. With `--id` you name one message, and everything up to it counts as read. Before
  this, the command accepted any text and reported success. A cut-off id or a request id made every old message unread
  again, an empty id marked everything as read, and an unknown id from the future hid messages that nobody had read.
  Now the id must belong to an unread message to that agent. Any other id is refused with an explanation and exit code
  2, and nothing changes. An id at or before the last read message is still accepted and still moves nothing, so
  repeating an `ack` is harmless. Two more mistakes are refused in the same way: an empty `--to-request`, and `--id`
  together with `--to-request`; before, the id was ignored there and the request was closed for good. What to do:
  nothing, unless a script uses `--id ""` to mean "the newest message" (leave out `--id` instead) or gives both options
  (run two commands). Technical details: `Store.advance_cursor` now raises `ValueError` for text that is not a message
  id. The README's exit-code table now also lists exit code 7: `wait`, `recv`, `drain` or `ack` was refused because a
  running managed lead loop, the program that reads a lead's messages for it, owns that mailbox.
