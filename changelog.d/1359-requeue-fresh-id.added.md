- **A test now guards that a requeued dead letter fails under a new message id (#1359).** This affects only
  people who run the project's tests: a resent message that fails again raises its own "keeps failing" question, which
  stays open when the old copy is resolved. No program behaviour changes.
