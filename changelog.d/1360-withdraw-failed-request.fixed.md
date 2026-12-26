- **Withdrawing a request that already failed now tells you what to do (#1360).** `agenttalk rescind` still refuses, but
  when your request lies among the failed messages (the dead letters) it says so and prints the `agenttalk dead-letter
  resolve` command that closes it. When you may not close it yourself, it names who may.
  - It adds this only when it could read every message file and found no other copy of the request from you. One
    damaged or locked message file is enough for it to say nothing.
  - For a project path that cannot be written into a ready command (an apostrophe, for example), it prints a pattern
    and asks you to replace the placeholders.
