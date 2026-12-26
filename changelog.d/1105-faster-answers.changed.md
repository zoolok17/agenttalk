- **Sending an answer to a task or a review reads the message history once less (#1105).** In a made-up store of
  13,000 messages on one Windows machine, such an answer took 2.4 to 4.1 s less (12.8 s instead of 16.9 s in the last
  series; medians of three runs). This helps projects with many messages; do not expect a difference in a small one.
  The two remaining history reads still stop an answer if they fail. A one-time read error that would have hit the
  removed read can no longer stop an answer, because that read is not made.
