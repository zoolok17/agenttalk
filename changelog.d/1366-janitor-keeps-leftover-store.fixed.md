- **Cleanup keeps projects in the scratch folder and leftover lanes that hold agenttalk data (#1366).** A lane folder is
  the separate working copy an agent works in, below `.worktrees/`. When Git had lost track of such a folder,
  `agenttalk janitor --apply` deleted it, including an agenttalk data folder (`.agenttalk`) or a settings file
  (`.env`) inside it, without saying anything.
  - Now such a folder is kept, and the report says why, both in the preview and with `--apply`. Look inside it, save
    what you need, and remove it yourself when you are sure.
  - If the scratch folder was set one level too high, cleanup could delete a project's Git history and source files.
    When looking for old tasks, it now skips and reports each folder directly under scratch that is named
    `.git` or `.agenttalk` or contains either name directly. This also applies to the default scratch folder.
  - A folder setting could also put Git history or messages at risk. Preview and `--apply` now stop before listing
    work if `scratch.root` or `scratch.tmp_root` uses `\\?\` or `\\.\`, points to a project folder, names or leads into
    `.git`, `.agenttalk` or `.worktrees`, or cannot be checked. The message includes any system error.
    In `.agenttalk/config.json` under `scratch`, use an ordinary path to a separate folder.
  - agenttalk checks leftover lanes again just before deleting them. Stop programs that write into these folders
    before cleanup, because a file they add during deletion can still be lost.
  - The check for `.agenttalk` and `.env` skips the contents of `.git` folders.
  - Anything named `.env` counts, also a folder (some Python projects call their environment folder that). Such a
    leftover is now kept where it was deleted before.
  - A limit: leftover lanes are recognised only below the project's own `.worktrees/` folder. If you once had lanes in
    another place and that place is now the scratch folder, `--apply` can still delete a folder there that Git no longer
    knows, with its data. Read the preview first (#1380).
