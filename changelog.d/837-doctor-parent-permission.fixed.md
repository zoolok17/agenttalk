- **`agenttalk doctor` still prints its report when it may not look into a team folder above (#837).** Before, when
  the system refused even the check for that folder's `config.json` (a permission error, say), that error hid
  doctor's report. Now doctor says that it could not look inside that folder and still prints its whole report.
