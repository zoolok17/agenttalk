- **A refused task for an agent without a health record now always says how to go on (#508).** Once such an agent
  had given a sign of life (a heartbeat), the refusal of `agenttalk task` named only `--force`. It now names the same
  two ways as for an agent that has not started, each with what to check first. `agenttalk broadcast --kind task`
  says them too, adds that `--force` sends to every recipient, and after a refused resume tells you to resume again.
  Nothing else changes: the command still refuses, with the same exit code, and stores nothing.
