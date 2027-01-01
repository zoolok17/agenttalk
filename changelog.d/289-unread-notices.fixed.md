- **Progress notices no longer prompt you to read an empty inbox (#289).**
  Before, `status` counted progress and typing notices as messages and could
  suggest reading the inbox when only notices were waiting. Now it shows the
  counts separately. Programs can use `unread_messages` to check for messages
  and `unread_control` to count notices. The JSON field `unread` still gives
  the total.
