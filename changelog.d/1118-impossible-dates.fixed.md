- **A stray file whose name is not a message ID no longer blocks a group task (#1118).** Before a
  group task (broadcast) sends its next copy, agenttalk checks that the batch was not cancelled, and it
  refuses if a message file it cannot read might be a newer cancellation. A file whose name does not
  have the shape of a message ID at all, such as one with no message number, was treated the same way
  and blocked every later copy. Such files are now skipped. An unreadable file whose name has the shape
  of a message ID and is newer than the request still stops the copy, also when its date is impossible
  (see #1167), and the refusal names that file rather than a harmless one. Nothing to do for such skipped files.
