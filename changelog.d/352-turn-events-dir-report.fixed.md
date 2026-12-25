- **A wrong folder setting for the turn journal is now reported (#352).** The turn journal is an optional record of
  what each assistant did in a turn, and `AGENTTALK_TURN_EVENTS_DIR` chooses its folder. Before, a value that was not
  a full folder path (empty, for example, or a relative path) was silently ignored and the journal went to the shared
  per-user folder, mixed with other data. Now the journal is off and nothing is written there: the wrapper says so
  when the journal is switched on, and `agenttalk status` and `agenttalk doctor` warn. The agent keeps working.
  `status` and `doctor` also show a journal that failed to start, for example because the folder is a file; on macOS
  they cannot tell. If you have such a value today, set a full folder path or remove the setting. `status` and
  `doctor` judge the setting of the window you run them in, which can differ from the one the agents were started
  with.
