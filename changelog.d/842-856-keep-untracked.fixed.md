- **Lane cleanup and the janitor now protect files that Git is told to ignore, and checkouts inside (#842, #856).**
  Examples of ignored files are a folder of downloaded packages or a settings file kept only on your computer.
  Ordinary `git status` does not show them, and when Git removes a checkout it deletes them with it, so they were
  lost without a word. A checkout made inside another one (a second lane whose folder lies inside the first) was
  deleted the same way.
  - Now `lane abandon`, the clean-up after `lane deliver` and `lane gc --delete` (and what its dry run reports)
    keep such a checkout and say what they found. For example: "the checkout holds
    2 ignored items that Git would delete with it: node_modules/ (a folder) and settings.local. Move or delete them,
    then run the command again". Up to three items are named, with the total; folders are marked "(a folder)". For a
    checkout inside: "the checkout holds another checkout at build/lane-2 (a nested repository), which removing it
    would delete". If the ignored files cannot be listed, or Git's list is not in the form agenttalk expects, the
    checkout is kept too, and the message says why. When ignored files or a nested checkout prevent removal,
    `lane gc` names them in `worktree_reason`, without advice to remove the folder by hand. The `reason` field may
    instead explain why the branch stays, for example when it has an extra commit. A delivery stays delivered; only
    its folder clean-up waits.
  - A failed `lane assign` keeps the folder and tells you how to inspect it.
  - Python's own cache folders (`__pycache__`, `.pytest_cache`, `.ruff_cache` and `*.egg-info` folders) do not count:
    a checkout that holds only those is removed as before. `worktree release` and the janitor use the same rule
    for ignored files; their other conditions differ.
  - The janitor (`agenttalk janitor --apply`), before it saves unsaved work in a checkout as a work-in-progress
    commit, now refuses when a file has a staged version and any newer change that is not staged, or a merge that is
    not resolved, because saving would overwrite the staged version or mark the merge resolved: commit, unstage or
    resolve it by hand. It also refuses when Git's status answer is not in the form agenttalk expects, because then it
    is not known what saving would change. After its commits it looks again at every checkout, because a commit hook
    can create ignored files or change another checkout. A checkout whose branch cannot be read is kept, and so is a
    repository whose `.git` folder is spelled differently (for example `.GiT`, which Windows reads as `.git`). A
    folder in `.worktrees` that holds files but no checkout (no `.git` file of its own and none inside it), for
    example a half-made or hand-pruned checkout, and the `.worktrees` folder itself, are kept for a person to look
    at, whatever setting selected them.
  - On Windows, Git's answers are now read as UTF-8, as Git writes them, and no longer with the console's code page.
    A file name with a character outside that code page is shown correctly, and if Git's answer cannot be read,
    the janitor keeps the checkout and says so. A hook message that is not
    UTF-8 no longer stops the janitor: a refusing hook keeps the checkout, and its message shows the byte that could
    not be read as, for example, `\xe9`.
  - Nothing to do. There is no new option or output field; a refused clean-up can be run again once the files are
    moved.
