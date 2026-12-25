- **Cleaning up old messages no longer stores a message twice (#1290).** If a clean-up stops halfway, or a
  message file cannot be removed, running it again does not add a second copy to the archive. The error now says
  which message it was and which step failed. Copies that are already there stay; you can delete them by hand in the
  folder `.agenttalk/archived/compacted`.
