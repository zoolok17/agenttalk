- **A refused list of checks now says what is wrong with it (#1027).** This is about the checks you ask for in a review
  or task for a delivery outside the project (`required_gates`, and `no_gates_reason` when you ask for none). Before,
  every malformed list got the same vague message. Now the refusal names the rule and the position in the list, without
  showing the value. An empty list, and a list together with a reason for having none, each get a clearer message too.
