- **Shared temporary files are now shown and kept by default (#336).** `agenttalk janitor --apply` keeps old files,
  folders and links that match built-in names. If you relied on removal, add a list such as
  `"tmp_families": ["orchard-build-*"]` under `scratch` in `.agenttalk/config.json`. Setting the age alone does
  not enable removal. A broad pattern can delete another project's work. Use names or a temporary folder
  that only your project uses.
