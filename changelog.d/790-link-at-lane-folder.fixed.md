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
  - A limit: agenttalk looks at the folder just before Git removes it, and assumes that no other program swaps the
    folder in that short moment.
