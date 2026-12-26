- **A Python path with `..` now starts the Python that agenttalk checked (#500).** On Linux and macOS, an
  `AGENTTALK_PY` path with `..` after a linked folder could previously start a different Python or load the wrong
  environment. Agenttalk now resolves the path through the last `..` while keeping later links, so Python can find its
  environment. Windows is unchanged, and no setup changes are needed.
