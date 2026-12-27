- **You can now get a notice when an agent finishes its turn and your request is still open (#1019).** Before, you could
  be left waiting in silence. Now agenttalk checks again after five seconds. The notice says at what time no reply that
  closes the request was stored, or that agenttalk could not check. A reply may arrive before the notice, or an ordinary
  reply may be there that does not close the request, so use the command in the notice before you ask again.
  - A warning about the same answer usually takes the place of the notice, but you can get both if agenttalk
    cannot release a lock just after saving the warning.
  - As before, you may hear nothing after a second question under the same number, if an agent accepts a task
    and then cannot send its answer, or if a run for a single request cannot send its finished answer.
