- **A stray file with an impossible date in its name no longer blocks a group task (#1118).** Before a
  group task (broadcast) sends its next copy, agenttalk checks that the batch was not cancelled, and it
  refuses if a message file it cannot read might be a newer cancellation. A file whose name could never
  be a real message, such as one dated month 13 or 31 February, or with no message number at all, was
  treated the same way and blocked every later copy. Such files are now skipped, because agenttalk never
  gives a cancellation such a name. An unreadable file with a real, newer date still stops the copy, and
  the refusal now names that file rather than the harmless one. Nothing to do.
