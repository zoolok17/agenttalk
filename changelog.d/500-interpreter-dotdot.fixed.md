- **A Python path with `..` now starts the Python that agenttalk checked (#500).** On Linux and macOS, an
  `AGENTTALK_PY` path with `..` after a linked folder could previously start a different Python or load the wrong
  environment. Agenttalk now resolves the path through the last `..` while keeping later links, so Python can find its
  environment. This concerns the check on agents' answers, which starts the
  Python that `AGENTTALK_PY` names. Windows is unchanged, and no setup changes are needed.
