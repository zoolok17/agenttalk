- **`agenttalk doctor` now says what a new team can do about its two first warnings (#1005).** Before, a team
  folder that is not a Git project got Git's own error, and a contact agent without a heartbeat (the sign of life
  an agent records) was said to "have never listened". Both are still warnings. Now the first one explains that
  there may be nothing to check if the folder is not a Git project, and the second one tells you to start the agent
  listening. Missing Git, refused access and ownership problems still warn, and Git's own text and paths are not
  shown. With a store fence (the setting that keeps tests inside one folder) doctor no longer asks Git for the list.
