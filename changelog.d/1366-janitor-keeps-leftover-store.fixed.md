- **The cleanup command no longer deletes a leftover lane folder that holds agenttalk data (#1366).** A lane folder is
  the separate working copy an agent works in, below `.worktrees/`. When Git had lost track of such a folder,
  `agenttalk janitor --apply` deleted it, including an agenttalk data folder (`.agenttalk`) or a settings file
  (`.env`) inside it, without saying anything.
  - Now such a folder is kept, and the report says why, both in the preview and with `--apply`. Look inside it, save
    what you need, and remove it yourself when you are sure.
  - This holds for everything below `.worktrees/`, whichever cleanup rule or setting names the folder.
  - agenttalk looks again just before deleting. It protects what it sees when it looks: stop programs that write
    into these folders before you run the cleanup, because a file they add during the delete can still be lost.
  - A limit: a `.agenttalk` or `.env` inside a `.git` folder is not looked for.
  - Anything named `.env` counts, also a folder (some Python projects call their environment folder that). Such a
    leftover is now kept where it was deleted before.
  - Not changed: the temporary work folders of agents and tests are cleaned as before.
