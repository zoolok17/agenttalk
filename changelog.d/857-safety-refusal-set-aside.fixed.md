- **A request that the provider refuses for safety reasons is set aside at once (#857).** Before, a Codex agent tried
  such a request again and again until it gave up, and every try cost a turn. Now the agent sets it aside at the first
  refusal, with its full text, among the messages that could not be handled (the "dead letters"), and goes on with its
  next message. The lead gets the usual notice. It gives the reason in plain words and shows the two commands: one to
  look at the request, one to send it once more. A request sent once more as it is counts as a new message: it gets
  the ordinary number of tries, except that another refusal sets it aside at once. When the next requests are refused
  too, the conversation itself may be the reason, and `agenttalk session fresh` starts a new one; agenttalk does not
  do that by itself. agenttalk sets a request aside this way only when the record that Codex itself saved for this
  turn carries exactly the code `cyber_policy`. Without that, the agent behaves as before. A question whose answer is checked (a setting that
  is off unless you turn it on) is not changed: it is tried as often as before. If the computer stops
  between the refusal and the moment the request is set aside, it can be tried once more after the restart.
