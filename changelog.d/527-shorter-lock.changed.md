- **Agents wait less for each other in a project with many messages (#527).** Every message rewrites a record of all
  work while the other agents wait. agenttalk now prepares that text once instead of twice, and without line breaks. In
  a project with about 25,000 messages, preparing it took 0.2 seconds instead of 2.3 seconds per message.
