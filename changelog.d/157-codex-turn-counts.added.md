- **The turn log can now show how many tokens a Codex turn used (#157).** Before, only Claude turns
  showed counts. A missing count means unknown, not zero. If you continue a conversation after
  restarting the wrapper or after a timer turn, the first message has no count. It gives the wrapper
  a new starting point. If you already use the turn log, you need to change nothing. To turn it on,
  use `agenttalk wrap --loop --turn-events`.
