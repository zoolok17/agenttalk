- **A scan stops before it can examine the wrong project (#144).**
  When `AGENTTALK_ROOT` points to another project or working copy, `agenttalk comprehension scan` shows both choices.
  Use `--root` to pick one. The scan prints the folder it examined and includes it as `root` in `--json` output.
