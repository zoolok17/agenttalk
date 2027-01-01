- **The local test gate shows where it kept your files and uses less disk space (#338).**
  Previously, each run left a ZIP file beside each unpacked project copy.
  `agenttalk dev-gate` now discards those ZIP files after unpacking and shows the run folder in
  `run_root`, even when a check fails. By default, `agenttalk janitor` lists old run folders in
  the system temporary directory as `KEPT`. Running it with `--apply` leaves those folders in place.
