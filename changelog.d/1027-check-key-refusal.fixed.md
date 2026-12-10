- **Check-key refusals say what is wrong (#1027).** Before, malformed check lists received the same vague message.
  Now a refusal identifies the rule and the key's position without showing its value. Empty checks and nonempty
  checks with a no-checks reason also receive two clearer messages.
