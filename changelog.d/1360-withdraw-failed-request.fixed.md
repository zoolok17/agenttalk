- **Withdrawing a request that already failed now tells you what to do (#1360).** `agenttalk rescind` still refuses, but
  when your request lies among the failed messages (the dead letters) it says so and prints the `agenttalk dead-letter
  resolve` command that closes it. When you may not close it yourself, it names who may.
  - The command closes only the failed copy it names. If another copy of the request is still open, it stays
    open, and `agenttalk threads --for <you>` shows it. When agenttalk finds such a copy, it adds nothing.
  - For a project path that cannot be written into a ready command (an apostrophe, for example), it prints a pattern
    and asks you to replace the placeholders.
