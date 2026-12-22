- **A cancelled request can no longer be sent again under its old request id (#1104).** A request id links a request to its answers. Before, the send looked successful, but the answer was refused. Now nothing is sent: use a new request id.

  A task is refused if the member's answer would be. A question, review request or proposal is refused when that member already got a cancelled request from you under that id. Someone who never got a copy can still receive it. Cancelled question and proposal broadcasts cannot be resumed. A broadcast reusing a cancelled one-member task's id is still sent, but that member's answer is refused. A cancellation made just as a send starts may not stop it. Broadcasting a question now slows as messages pile up.

  For scripts: refusal or cancellation exits 3 (a part-sent, cancelled broadcast used to exit 5). A work-tag refusal before any copy exits 2; other sending failures exit 5.
