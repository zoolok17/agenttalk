- **A progress note no longer disappears from `status` in the middle of a long turn (#369).** A note an agent wrote
  about the message it was working on was hidden as soon as its state changed inside that turn, for example after
  one odd piece of output, so a long, healthy run looked silent. The note now stays while the turn is on that
  message. An agent that runs the same message again may show the note of the earlier try, with its age.
