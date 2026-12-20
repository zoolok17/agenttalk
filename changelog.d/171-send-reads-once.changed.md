- **`agenttalk send` reads the stored messages once less (#171).** Before a plain send, the command read every stored
  message to see whether you still owe that member a decision, and then the send read them all again. The reminder now
  uses the read that the send makes anyway. In alternating measurements on a busy computer, with about 20,000 messages
  and the wrapper's record, a plain send fell from 32.4 to 24.5 seconds (medians). A review request also reads them once
  less. The time under the publication lock, the reminder's text and when it appears stay the same.
