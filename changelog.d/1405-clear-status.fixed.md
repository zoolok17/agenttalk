- **Make status and close messages clearer when information is unavailable (#1405).** Health read failures and unverified checkouts are reported accurately, and comprehension status notes when the scan folder was not recorded.
  `agenttalk status` now says when a health record cannot be read. For a scan it shows, `agenttalk comprehension status`
  always says that the scan record does not keep the scanned folder.
