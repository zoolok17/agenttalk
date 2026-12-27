- **A folder link in the place of a lane's folder can no longer get another lane's checkout removed (#790).** Before
  agenttalk removes a lane's checkout (its own working copy of the project), it now looks at the folder itself.
  - When the folder is a link or a Windows junction, it is not followed and nothing is removed. Before, the checkout the
    link pointed at was removed, together with files Git ignores, such as local settings. The message says to look at
    where the link points, remove the link itself, and run the cleanup again.
  - When the folder is replaced while agenttalk is checking it, nothing is removed either, and the message says to run
    the cleanup again.
  - Folders in a cloud-synced place (for example OneDrive) are ordinary folders and are removed as before.
  - After such a refusal, a failed `lane assign` and `lane gc --delete` show only that message. They no longer add
    advice to remove the folder with Git, which would have gone around the check. `lane deliver` now says why when its
    cleanup is stopped.
  - agenttalk now tells a person to remove a lane's folder by hand only after it has looked at that folder and found no
    link in its place, no store in it (a `.agenttalk` folder, agenttalk's own data) and no link that leads out of it.
    When it finds one, or cannot look, it says so and gives no removal command. Unsaved work alone gets the same advice
    as before. The refusals about a store or a link now say to deal with that one thing and run the cleanup again; if
    the folder is already gone, `lane abandon` and `lane status` name the command that closes the lane.
  - The same holds when `.git` in the folder is not the ordinary small file that such a checkout has, for example a
    folder (it may be a complete copy of a project, with data inside) or a link: agenttalk then does not remove the
    checkout itself either, and gives no removal command.
  - A limit: `agenttalk janitor` (the general cleanup command) is not covered. It deletes a leftover lane folder that
    Git no longer lists, together with a store inside it, without a warning. A link in such a folder is removed as a
    link; what it points at stays.
  - A limit: after a refused `lane assign`, "run the cleanup again" names no command, and when the warning about a link
    or a store is shown, no command for the leftover branch is given either.
  - A limit: a link that leads out of the folder counts on Windows only, as in the removal check itself. On Linux and
    macOS Git removes such a link without following it, so the advice is still given there.
  - A limit: the message names the first link or store found, so there may be more. It describes the folder at the
    moment of the message.
  - A limit: agenttalk looks at the folder just before Git removes it, and assumes that no other program swaps the
    folder in that short moment.
