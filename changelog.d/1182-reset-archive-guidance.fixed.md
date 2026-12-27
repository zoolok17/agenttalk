- **Know which dashboard requests the cleanup could not move (#1182).** An action you start in the dashboard waits in a
  queue as a request until the supervisor carries it out. The output of `supervise --drain-intents`, which empties that
  queue, counts and names the requests it could not move.
