- **A request that the provider refuses for safety reasons is set aside at once (#857).** Before, a Codex agent tried
  such a request again and again until it gave up, and every try cost a turn. Now the agent sets it aside at the first
  refusal, with its full text, among the messages that could not be handled (the "dead letters"), and goes on with its
  next message. The notice to the liaison or sole lead explains why and how to inspect the request. Even if it suggests a retry,
  `dead-letter requeue` refuses a task or review request while an earlier copy is still open. A task or review
  request with the same recipient and request id still counts in the message folder, even after an answer.
  A new copy gets the usual tries unless another safety refusal sets it aside at once. If later requests are refused
  too, you can start a new conversation with `agenttalk session fresh`. The agent does not do this automatically.
  Only `cyber_policy` in Codex's own record of this turn triggers this change. A question whose answer
  the wrapper checks (a setting that is off by default) keeps its usual retries. If the computer stops
  between the refusal and the moment the request is set aside, it can be tried once more after the restart.
