- **You can now read one lesson or note by its id (#369).** Agents cite notes as `kn-...`, but there was no way to
  look one up. `agenttalk knowledge show <id>` prints its text and says when a newer entry of the same key exists.
  An entry that the normal reading rejects is shown with the reason, not as approved. The text output joins lines
  and spaces and shows control characters as codes; `--json` keeps the entry as stored, including the file
  reference. It only reads.
