- **Withdrawing a request that already failed now tells you what to do (#1360).** `agenttalk rescind` still refuses, but
  when your request lies among the failed messages (the dead letters) it says so and prints the `agenttalk dead-letter
  resolve` command that closes it. When you may not close it yourself, it names who may.
