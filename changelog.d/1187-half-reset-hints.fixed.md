- **Dashboard requests that could not be read are not treated as damaged (#1187).** An action you start in the dashboard
  waits in a queue as a request until the supervisor carries it out. A request that could not be read stays in the queue
  instead of being moved away as damaged; the output of `supervise --drain-intents` lists it.
