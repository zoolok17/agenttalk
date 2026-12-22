- **Agenttalk now refuses a direct request if cancellation would prevent an answer (#1104).** A request number links a request to its answers. Before, such a task could arrive but its answer was refused. Now it is not delivered.

  What to do: use a new request number; the text can stay the same.

  Special cases:
  - Your cancellation covers everyone who got your earlier task, question, review request or proposal, across kinds.
  - Other senders, and first-time recipients, can normally reuse the number. A first direct task is still refused if its answer would be.
  - A cancellation can miss a send that has yet to take its first message number. Once the send takes that number, cancellation stops any copies still waiting to be published.
  - A new broadcast without work tags can reuse a cancelled direct task's number, but that member cannot answer it.
  - No cancelled broadcast can use `--resume`.
  - If the settings cannot be read, a copy may be refused. Questions to a group take longer on large stores.

  For scripts: a send blocked by cancellation exits 3, even before the first copy. A broadcast cancelled partway lists who received or missed it, and exits 3 instead of 5. A work-tag conflict before delivery exits 2. Other failures while delivering broadcast copies exit 5.
