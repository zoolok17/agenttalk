- **A team folder on a drive without hard links now says why it cannot work.** exFAT, the usual format of external
  USB drives, and FAT have no hard links (a second name for one file), which agenttalk needs. Before, `agenttalk init`
  and other commands stopped with "Incorrect function" or a similar system message. They now name the folder and say
  what to do: keep the team folder on a drive with hard links (NTFS on Windows) and pass it with `--root`.
  `agenttalk doctor` reports the same and no longer advises installing PowerShell for it. Such drives are still not
  supported. Commands that need no hard link, such as `send` and `ack`, go on working on a folder that was copied to
  such a drive; do not keep a team there. To find this out, `doctor` makes one empty file, gives it a second name
  and removes both. If it is stopped halfway, a later `doctor` tries to remove what stayed once it is an hour old, and
  `backup` leaves it out. (Fixes #1346)
