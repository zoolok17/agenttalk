- **Clean-up keeps a conversation together when it cannot read a message (#1276).** A locked file could leave a
  finished task looking unanswered because only the answer went to the archive. Clean-up now says how many
  conversations it kept, archives the others and tries again next time.
