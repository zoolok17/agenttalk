- **A cancelled task can no longer be sent again under its old request id (#1104).** Before, a lead could cancel a task
  (`rescind`) and send it to the same member again with the same id. The send looked successful, but the member's answer
  was refused because the request stayed cancelled. Now a task to one member is refused whenever the member's answer
  would be refused: nothing is sent, the exit code is 3, and the message says to use a new request id. What to do: send
  the task again with a new request id; the text can stay the same. The same now holds for a question, a review request
  and a proposal to one member: each is refused, with the same message and exit code 3, when that member already got a
  request from the same sender under that id and the request was cancelled (when `agenttalk check` would say
  "superseded"). This is one rule for every kind: a task is refused too when the cancelled request under that id was,
  for example, a review request. Still sent as before: the same text under a new id, a request from another sender, and
  a first request to a member who never got a copy. For tasks this also holds after a cancelled broadcast that
  reached the member, for a requeued dead letter, and when the sender adds a `broadcast_id` of their own. A cancellation
  counts for every member who already had the task under that id, and for any request (task, review request, question,
  proposal or broadcast copy) that was prepared before the cancellation but not yet published. A cancellation that
  arrives before a send has taken its first message number does not stop that send, unless another rule here refuses
  it. A cancelled broadcast of a question or proposal is no longer resumed either, as for tasks and review requests
  (#1043). A rare case is closed too: when the settings could not be read at the very start of the cancellation check,
  a copy of a cancelled broadcast could still be sent; now nothing is sent and the message says that the check was not
  possible. **Exit code change, for scripts:** when a cancellation lands while `agenttalk broadcast` is still sending
  and some members already have a copy, the command now exits 3 instead of 5. It lists who got a copy and who did not,
  says that the batch was cancelled, and no longer advises `--resume`. Every other failed or partly sent broadcast
  still exits 5. Each copy of a question broadcast now reads the stored messages again while it holds the publication
  lock, as task and review-request copies already do, so sending takes longer as the store grows (#1105).
  Another id, or a rescind by someone else, does not block a task. Work-tagged tasks keep their own refusals.
  Broadcasts keep their own rules: after a cancelled task to
  one member, a broadcast under the same id is still sent, and that member's answer to it is refused.
  After a rescinded task broadcast, a plain task under the same request id is still a new ask only for a member
  that got no copy of the broadcast; for a member that did, it is refused as above (#1043).
