- **You can now get a notice when an agent finishes its turn without a stored answer (#1019).** Before, you could
  be left waiting in silence. Now agenttalk checks again after five seconds. The notice gives the time of the first
  check or says if agenttalk could not check. The answer may arrive before the notice, so use the command in it
  to check the conversation before you ask again.
  - A warning about the same answer usually takes the place of the notice, but you can get both if agenttalk
    cannot release a lock just after saving the warning.
  - As before, you may hear nothing after a second question under the same number or if an agent accepts a task
    and then cannot send its answer.
