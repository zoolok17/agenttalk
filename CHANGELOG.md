# Changelog

All notable changes to agenttalk are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

[2026-08-31: client references genericized; entries otherwise unchanged]
[2026-10-10: another team's product name replaced with a neutral description; entries otherwise unchanged]

## [Unreleased]

## [0.115.0] - 2027-01-25

### Added

- **The turn log can now show how many tokens a Codex turn used (#157).** Before, only Claude turns
  showed counts. A missing count means unknown, not zero. If you continue a conversation after
  restarting the wrapper or after a timer turn, the first message has no count. It gives the wrapper
  a new starting point. If you already use the turn log, you need to change nothing. To turn it on,
  use `agenttalk wrap --loop --turn-events`.

- **A task can ask for a fresh conversation: `agenttalk task --fresh` (#475).** The receiving agent starts a new
  conversation right before exactly that task. If that cannot be done for certain, the task waits and the wrapper tries to tell
  you; you do not send it again. If you cancel a waiting task, it is skipped and no new conversation starts. It needs a wrapped
  agent on agenttalk 0.115.0 or later.

### Changed

- **Upgrade everyone together, restart the wrappers and update the lead skills.** Save your edits before running `agenttalk install-skills --force`. Start a new session. `task --fresh` needs a receiving wrapper on 0.115.0 or later. Before going back to 0.114.0, check for waiting tasks and review requests. Save unsent drafts and any `.recover` copies. Read “Roll a runtime or release back” in `docs/OPERATIONS.md`.

- **The lead guides now say what a lead checks after a restart (#695).** A restarted lead reads back over the time it was
  away, including messages it had read but not acted on, starting at its last full check when that is earlier. It names
  what it could not check, and the first pass has an end.

### Fixed

- **A code scan that recognises your code but can read none of it no longer says "complete" (#496).**
  Before this, `agenttalk comprehension scan` on a Python project ended with `complete` although it had read nothing,
  because only Java is understood. Such a run now says `degraded`, and scan, status and report add one plain line
  saying why. It happens only when no Java file was read and the project has source files in another language from a
  fixed list. A Java project with a few Python scripts stays `complete`. The command still exits 0.
  For new scans, `status` and `report` also show how many source files were read (`supported_source_files_parsed`).
  One limit: for most languages only the file name is looked at, so a Qt translation (`.ts`) or a FreeMind mind map
  (`.mm`) counts as code. A project with only such files and no code is also reported as `degraded`.

- **A refusal no longer calls the wrong folder your checkout (#808).** When the check for hidden changes could not find
  the top folder of a checkout, its advice named the folder it had looked at as the "Checkout folder". Now it says
  "Folder checked".

- **A second try of a delivery no longer rejects a valid result (#852).** Before, when a lane (one seat's work area) had
  its folder saved as `{ROOT}/...`, a retry started from another folder read it from the wrong place and set the result
  aside. A first delivery failed the same way. Now the path is read from the team's folder.

- **A test now catches more ways of building a seat file's name by hand (#877).** The test that keeps every such name in
  one place missed 77 spellings. This changes tests only; nothing changes in how agenttalk behaves.

- **A damaged stored review requirement now gives a plain refusal (#888).** Before, the command ended in an internal
  error or reported missing evidence. Now it names the damaged entry, says to
  restore that record from a backup first, and warns what is lost if you move it aside instead. The damaged record is not
  changed. A new attempt that was refused can leave an unfinished record that keeps its number: after restoring the
  original, try again under a new number.

- **One failed start of an acceptance no longer blocks every later one (#898).** Before, a start that stopped half way
  left an unfinished record behind, and every later start was refused, also for another project. Now such a record is
  passed over when agenttalk can verify that it was only an unfinished start, with no findings or answers of its own.
  A damaged record still blocks.

- **A removal that stopped half way is no longer reported as "kept" (#943).** Before, the cleanup command could say a
  folder was kept and not checked, although part of it was already deleted. Now it says the removal started and stopped.
  A removal that completed stays reported as removed, even when releasing its lock failed afterwards.

- **A closed error stream no longer changes the exit code when the stream hides its file number but still gives access
  to the stream below its buffer (#1054).** Before, such a program ended with code 120 instead of its own code. A stream
  with nothing usable below its buffer still receives its lines, but can still end with 120 when its reader has gone.

- **Claude tasks and review requests now wait through connection trouble (#1297).** A continuous connection outage allows at most three starts, at 0, 15 and 75 minutes; other failures keep their own retry rules. Work already saved in files stays in place, and an order that still fails is set aside with a notice. If agenttalk cannot read whether an answer was already sent, it may start the order again within those three starts. If it cannot save the number of starts, restarting the wrapper begins the count again; when the wait cannot be saved, an order can get more than three starts, also without a restart; a failed save no longer makes the lead get the same waiting notice again and again. A later, separate outage of the same order counts on from the earlier one, so it can get fewer than three starts.

- **A stopped write in the Codex sandbox on Windows now leaves a way to recover the lane list or team settings (#1384).**
  Before, a write that stopped part-way could leave the only copy unreadable. Now agenttalk saves a complete copy
  before writing directly into either file. If the original is damaged when it is read later and the
  copy passes the usual checks, the error tells you where to find it. The copy can be old: check that it has the changes
  you want before copying it over the original. The operations guide shows how ("Recover team settings or lanes").

- **Lessons no longer disappear from the search without a word after an area's description changes (#1388).**
  A lesson stored under an area that was described differently later still counts as out of date until somebody
  looks at it. What is new: `knowledge search` now says how many matching lessons it left out for that reason and
  how to see or confirm them, `knowledge pack list` says how many of a pack's lessons are out of date, and loading
  a pack again brings its own untouched lessons back. Lessons your team changed, confirmed or retired stay as they
  are.

- **Close open now says unknown when the worktree state cannot be checked (#1392).**

- **Damaged conversation and message-attempt files no longer stop an agent (#1393).** When a conversation file cannot be read at startup, agenttalk names it and explains why a new conversation begins.

- **The needs-you list now warns when a message file cannot be opened, because the list may then be incomplete (#1394).** A damaged file that opens gives no such warning; `agenttalk status` reports it as INVALID. Other cards remain visible after a partial reading, and the pages keep showing cards while team settings cannot be read; the old page no longer leaves “All clear” showing when the list gets too old.

## [0.114.0] - 2027-01-18

### Added

- **You can now read one lesson or note by its id (#369).** Agents cite notes as `kn-...`, but there was no way to
  look one up. `agenttalk knowledge show <id>` prints its text and says when a newer entry of the same key exists.
  An entry that the normal reading rejects is shown with the reason, not as approved. The text output joins lines
  and spaces and shows control characters as codes; `--json` keeps the entry as stored, including the file
  reference. It only reads.

- **You can now close a project whose required checks cover several parts (#377).**
  Previously, choosing one part left required checks from other parts blocking the close.
  Add `--all-gate-scopes` to `agenttalk close open` to include every part. Without any required checks, the result is HOLD.
  Each required check must pass or have a valid waiver.
  Even without this option, `gate set` and `gate waive` now refuse to move a required check to another part until it is green.
  Use different names for different parts. You can still update the same part or record a result under `global`.
  The decision names waived checks and those last recorded for another version or with no version.
  GO does not mean every check ran again on the final version.

### Changed

- **Upgrade everyone together, restart the wrappers and update the skills.** Preview the skills with `agenttalk install-skills --dry-run --force`, save your edits, run `agenttalk install-skills --force` and start a new session. Check scripts that count unread messages or record required checks. Save unsent reports and any decision covering the whole project before going back to 0.113.0. Read “Roll a runtime or release back” in `docs/OPERATIONS.md`.

- **See when an agent's program started and last reported progress (#255).**
  A long, quiet task could leave you wondering whether the program was
  still running. Now `status`, `doctor` and both dashboards show what
  agenttalk can verify. If the first program ends, another may still be
  doing the work. The display makes that uncertainty clear.

- **The list of what needs you now says at the top how much of it is a question (#267).** The line counts the questions
  waiting for an answer, the messages that failed and the held agents, in `agenttalk attention` and on both web pages.
  On the pages it leads to the first question. An automatic notice about a failed message is not counted as a question.
  An entry whose age is unknown is no longer treated as the oldest one. A notice whose answer could not
  be sent used to disappear from the list; it now stays until the answer is sent. You may therefore see old notices
  return. Nothing else is hidden or removed.

- **A builder now answers its order when its own review approves the finished work (#514).** The lead may not see such an
  approval, so the installed skills now say to answer in the same turn. An approval of an older commit, or half-done
  work, is not answered as done.

- **The operations guide says what long conversations and long pauses cost (#1390, #1389).** A new section tells you
  where to see a conversation's size, when to start an agent fresh, how long the cache lasts and how to count tokens per
  turn. The lead setup brief links to it.

### Fixed

- **The command that shows which PowerShell the supervisor uses now returns the recorded choice (#28).** Before,
  `agenttalk supervise --select-pwsh` without a path searched again, and failed for a PowerShell installed outside
  `Program Files` although a valid choice was on record. It now returns that choice while the program file is still
  the same one. More than 24 hours after the choice was saved, it must also pass a fresh check. When either check
  fails, for example after an update, the command says why and searches again, even if the file is unchanged.
  To choose again while
  the recorded one still works, name the path with `--pwsh`.

- **After you fix a setup problem, restarting the agent lets it try the waiting message again (#147).** Before,
  the first message could stay stuck even after a restart. Now the agent tries it again automatically. If the
  same problem remains, the agent stops again and sends the usual notice. A confirmed withdrawal prevents a retry.
  If the agent cannot check for a withdrawal, only this new retry waits. The older retry for a program that
  repeatedly failed to start still goes ahead. Other failures follow the usual retry limits.
  A request already answered, closed or replaced can get another turn. One-request mode (`--one-shot`) is unchanged.

- **You can now find the last error after a wrapper you started by hand crashes (#181).**
  Before, closing the window could leave you with only a short reason for the stop.
  Now `agenttalk wrap` saves the error and the steps that led to it, up to the last 64 KiB per agent.
  The error message gives the file path. Run `agenttalk status` to see the path and when the report was saved
  in local time. Keep the report private because it may contain message text or personal paths.
  Reset archives it with the other records.

- **The web pages can show the "needs you" list in a project with a long message history (#251).** Before, a request
  for the list could read the messages three times or more, and a request for the lead chat could read them twice. Each
  request now reads them once and uses that reading for everything. Nothing is kept for the next request, so the answer
  is as current as before. The new page waits up to 60 seconds for this list and for the chat, says "Still putting
  together what needs you." until the first list arrives, and keeps showing the last list, marked as old, when a later
  one is late. Nothing else on the page waits for them. If the message folder is missing or the server cannot list its
  files, the list and the chat say that they could not be read, never that nothing needs you. If damaged settings stop
  agenttalk from reading the list of agents, a newly opened page does not show what needs you: the newer page says it
  cannot read the team, and the classic dashboard says “Degraded”. A classic dashboard that had already loaded the team
  can still show failed messages and blocking release checks, with a warning that messages could not be read.
  Otherwise, the classic dashboard (the older page) and the terminal command `agenttalk attention` read as before.

- **Withdrawn tasks, reviews and proposals now tell the agent to end its turn without answering (#252).** Questions stay as they were because a plain answer to a withdrawn question is still accepted. A withdrawal that arrives after the look is noticed only in the next turn, as today; an agent that runs check despite the notice ends as today. The notice appears only when the withdrawal is in the agent's own messages; a request sent to a group is not covered yet.

- **A cancelled group request now reaches everybody who is still in the team (#287, part).** Before, `rescind` stopped
  at the first member who had left. Members after that one were never told, although the request already showed as
  withdrawn. Now the command goes on, names those who have left, and ends with success if nobody else was missed. If
  nobody can be told, it fails as before. A request to one person who has left, and a request that was handed on to
  someone else, behave as before.

- **Progress notices no longer prompt you to read an empty inbox (#289).**
  Before, `status` counted progress and typing notices as messages and could
  suggest reading the inbox when only notices were waiting. Now it shows the
  counts separately. Programs can use `unread_messages` to check for messages
  and `unread_control` to count notices. The JSON field `unread` still gives
  the total.

- **The local test gate shows where it kept your files and uses less disk space (#338).**
  Previously, each run left a ZIP file beside each unpacked project copy.
  `agenttalk dev-gate` now discards those ZIP files after unpacking and shows the run folder in
  `run_root`, even when a check fails. By default, `agenttalk janitor` lists old run folders in
  the system temporary directory as `KEPT`. Running it with `--apply` leaves those folders in place.

- **The refusal of an answer that names another commit no longer advises leaving the commit out (#369).** An answer
  without a commit counts for the commit the task names, so following that advice recorded an approval for a commit
  nobody had read. It now says to name the task's commit only if that is the one you read, and otherwise to ask the
  lead to send the task again. Which answers pass is unchanged.

- **A progress note no longer disappears from `status` in the middle of a long turn (#369).** A note an agent wrote
  about the message it was working on was hidden as soon as its state changed inside that turn, for example after
  one odd piece of output, so a long, healthy run looked silent. The note now stays while the turn is on that
  message and the agent counts as working; a note about another message is not shown. While the agent is shown as
  `degraded_output` no note appears, as before, and it comes back when the agent recovers. An agent that runs the same message again may show the note of the earlier try, with its age.

- **A request that the provider refuses for safety reasons is set aside at once (#857).** Before, a Codex agent tried
  such a request again and again until it gave up, and every try cost a turn. Now the agent sets it aside at the first
  refusal, with its full text, among the messages that could not be handled (the "dead letters"), and goes on with its
  next message. The notice to the liaison or sole lead explains why and how to inspect the request. It may suggest
  sending the request again. `dead-letter requeue` refuses a task or review request while another valid copy for
  the same recipient and request id is in the message folder, even an answered one.
  A new copy gets the usual tries unless another safety refusal sets it aside at once. If later requests are refused
  too, you can start a new conversation with `agenttalk session fresh`. The agent does not do this automatically.
  Only `cyber_policy` in Codex's own record of this turn triggers this change. A question whose answer
  the wrapper checks (a setting that is off by default) keeps its usual retries. If the computer stops
  between the refusal and the moment the request is set aside, it can be tried once more after the restart.

- **Hand-over instructions now explain how to handle an old interrupted composition (#1221).** They say what to check before moving the temporary file and when to ask for help.

- **Review refusals now show the allowed risk classes and the value sent (#1230).** Close commands show the same choices, and a close match can suggest the intended class.

- **The commands that reading your messages prints now name the project you chose (#1238).** When you read messages
  and mark them read (`drain`, or `recv --ack`) with output going to a file or another program, agenttalk prints a
  command to read the same messages again. A plain `recv` prints a command to mark them read (`ack`). Before, if you
  had chosen the project with `--root`, these commands left that out, so running them from another folder acted on
  whatever project that folder belongs to. Now they carry `--root` with the project's folder, quoted when the path
  has a space. A folder whose name cannot be written safely in a command is shown as `<root>`, with a note that
  shows the real name, as other printed commands already do. Without `--root`, the commands are the same as before.
  - The help for `recv --limit` now says that `--ack` with a `--since` ahead of your read position marks the earlier
    unread messages read together with a later one, and marks nothing when no message comes after `--since`. The list of exit codes in the README now says that `wait --to-request` also ends
    with code 7 when the operator question on that thread was already resolved.
  - The warning about a message file with an odd id no longer speaks of a cancelled request, because the file can be
    any message: it now says to ask the sender about the message. The advice to move the file to a backup only when
    you are sure it is not a real message stays.

- **An agent whose answers are checked no longer writes over a finished report (#1307).** This happened when it tried
  the same question again after its usage allowance ran out. A copy of the earlier report is put aside first, and the
  notice "not delivered" names the reports it can find. If no copy can be made (disk full, a file held by another
  program or too large), the new try gets another file. Copies of earlier reports stay on the disk, in
  `.agenttalk/state/owed-action/drafts/<agent>/`.

- **A request sent again under its old number is followed like a first one (#1386).** When a reviewer asked for more
  information and the sender sent the review request again, the next step stayed with the sender. It now goes back to
  the reviewer, for one reviewer and for a group. And when a turn ended without an answer to a request that had been
  sent again, nobody was told. Now the sender gets the "missing answer" note, once, as for a first request.

## [0.113.0] - 2027-01-11

### Added

- **You can see when an agent's AI program gives no output for two minutes at startup (#497).**
  The wrapper leaves it running and shows how to check it in `status`, `overview`, `attention` and the dashboard.
  The notice disappears at the first output.

### Changed

- **Upgrade everyone together, restart the wrappers and update the skills.** Preview the skills with `agenttalk install-skills --dry-run --force`, save your edits, run `agenttalk install-skills --force` and start a new session. Check scripts that clean up temporary files, scan another project or reset a session. Before going back to 0.112.0, stop automatic clean-up. Read “Roll a runtime or release back” in `docs/OPERATIONS.md`.

- **Shared temporary files are now shown and kept by default (#336).** `agenttalk janitor --apply` keeps old files,
  folders and links that match built-in names. If you relied on removal, add a list such as
  `"tmp_families": ["orchard-build-*"]` under `scratch` in `.agenttalk/config.json`. Setting the age alone does
  not enable removal. A broad pattern can delete another project's work. Use names or a temporary folder
  that only your project uses.

- **Agents wait less for each other in a project with many messages (#527).** Every message rewrites a record of all
  work while the other agents wait. agenttalk now prepares that text once instead of twice, and without line breaks. In
  a project with about 25,000 messages, preparing it took 0.2 seconds instead of 2.3 seconds per message.

- **The advice after an interrupted reset now tells you how to finish it (#1215).** It used to say that starting
  an agent would finish the reset. Close the program that holds the files, then start an agent with
  `agenttalk wrap`; an agent that you start by hand does not finish it. If a file is still held, `wrap` can stop and
  say why; when only the move into the archive is left, it starts and warns. Either way, free the file and run
  `agenttalk wrap` again. Running `agenttalk reset` again finishes it too, but then resets once more and also ends the
  session that runs now.

### Fixed

- **The supervisor tutorial no longer shows a setting that stops a Codex agent from being restarted when its
  heartbeat (the sign of life it records) goes stale.** Its example now uses 2400 seconds, the text says which
  values are too low, and `agenttalk supervise --bootstrap-check` warns about them (#26).

- **A first agent start is described as a first start and no longer uses a restart attempt (#27).** If someone has just started an agent by hand and it has not yet given a sign of life, the supervisor can still start it a second time, as before. An agent with an old health record still uses a restart attempt on its first start, as before.

- **A scan stops before it can examine the wrong project (#144).**
  When `AGENTTALK_ROOT` points to another project or working copy, `agenttalk comprehension scan` shows both choices.
  Use `--root` to pick one. The scan prints the folder it examined and includes it as `root` in `--json` output.

- **The instructions give one rule for the check before a step you cannot undo: always with `--gates`.** The short
  form could report success while a release was on hold. The lead skill also says where to find the entry for
  a second Claude agent (#402).

- **The downloaded source package now includes the work board guide (#453).** The user manual links to it. One of
  the package's own tests failed because the guide was missing.

- **A refused task for an agent without a health record now always says how to go on (#508).** Once such an agent
  had given a sign of life (a heartbeat), the refusal of `agenttalk task` named only `--force`. It now names the same
  two ways as for an agent that has not started, each with what to check first. `agenttalk broadcast --kind task`
  says them too, adds that `--force` sends to every recipient, and after a refused resume tells you to resume again.
  Nothing else changes: the command still refuses, with the same exit code, and stores nothing.

- **The "done" skill no longer asks to push work that must stay local, and its example pins the whole rule text.**
  It also gives own-code and secret findings their own check, links to a fixed version of its research
  notes, and says how to read back an overlay pinned by commit (#542). Because the rules changed, the label is now
  `definition-of-done@1.1`; tasks already running keep `@1`.

- **The instructions for trying a change by hand no longer let the trial reach the team's own copy.** They clear
  `AGENTTALK_PY`, name the agents of the trial store, and say how to try `init` (#572).

- **Command messages now distinguish priority from severity (#615).** `attention` shows the item's priority.
  `overview` shows the severity assigned to its source. A high source severity can appear even when nobody chose
  a priority. Help now explains which close options apply, how onboarding records work, when retracted notes appear,
  what `doctor` and `status` read or write, and why marking an item answered elsewhere leaves the conversation
  unchanged. Acceptance errors now list the allowed row policies and comparators.

- **The guide for a restricted Claude agent names traps it did not mention.** With the Claude Code version
  tried (2.1.358), a rule that ends in `:*` and has a `*` earlier matched nothing. A team also saw a broken rules
  file ignored without a message in its test runs, and agent logs can hold secrets. A withdrawn claim about two
  path spellings is corrected, and the lead skill says to use the command form from your instructions (#823).

- **The set-up guide and the README no longer send a newcomer two ways (#1003).** Before, a newcomer who followed both
  had the second attempt refused, and joining an existing team led into commands that replace its lead.
  Now both say which one route to take, and how to treat a team that already exists. The guide also says what to do
  when a program is installed but not found, what a separate user account does not protect, and which release to install.
  It now looks on the disk for an existing team before it makes one, and its scripts clear a leftover Codex setting.

- **`agenttalk doctor` now says what a new team can do about its two first warnings (#1005).** Before, a team
  folder that is not a Git project got Git's own error, and a contact agent without a heartbeat (the sign of life
  an agent records) was said to "have never listened". Both are still warnings. Now the first one explains that
  there may be nothing to check if the folder is not a Git project, and the second one tells you to start the agent
  listening. Missing Git, refused access and ownership problems still warn, and Git's own text and paths are not
  shown. With a store fence (the setting that keeps tests inside one folder) doctor no longer asks Git for the list.

- **A saved message is identified if giving back its lock fails (#1233).** The error gives the message number and a way to check it before sending again. Group command reports count the saved copy as delivered and identify recipients still missing; queued sends record the saved copy. A failure before saving does not claim that a message was sent. Close publish, end, and rescind explain how to finish any remaining work.

- **Acknowledging a message is safer in two rare cases (#1237).** After a brief disk error, acknowledging a message you had already read could move your read position back, so read messages came up as new again. When the first look at your saved position shows that you have read the message, agenttalk now stops there. It neither reads nor writes the position again. Acknowledging a message file ending in `.JSON` in capitals, which the inbox does not show, could mark older unread messages as read. That is now refused. Stored messages are not changed. A read position that cannot be read or lies in the future, and messages with impossible dates, are handled in a later change.

- **When the AI provider cannot be reached, agenttalk no longer calls it a usage limit (#1297).** The notice,
  `agenttalk attention` and both web consoles now say that the provider could not be reached or answered with a
  server error. Before, they spoke of a possible usage limit, which sent people to the wrong place.

- **Checked Claude questions now wait through a known connection outage (#1297).** When Claude reports a failed connection, the question stays available. After three failed tries the wrapper tries to tell the lead, so a short outage can pass without a notice. A wrong address or broken DNS can look the same, so this wait lasts at most two hours from the first failure before ordinary handling. If the computer sleeps past that limit, after waking the failure gets the usual handling, with up to two paid dispatches in total. An older Claude program without the connection failure field behaves as before; the field is known from version 2.1.347 in stored conversations and 2.1.358 in live output. Checked Codex agents behave as before: Codex reconnects, with logs showing limits of two or five attempts, and agenttalk permits up to two paid dispatches in total. Codex connection errors are not covered yet.

- **After a partly undone reset, agenttalk explains how to continue and reports an error if it finds folders still
  outside the archive (#1381).** A reset sets folders aside before it moves them into the archive. When it is refused
  and one of those folders cannot be put back, the next reset names that folder and now says to close the program that
  holds it and to start an agent with `agenttalk wrap` first: that finishes the stopped reset on its own. In 0.112.0,
  confirming another reset finished the interrupted one and then reset once more. Starting an agent with
  `agenttalk wrap` finishes only the interrupted reset. If the reset finds folders still outside the archive after
  starting the new session, it returns 1 instead of 0. Nothing is deleted. Free the files, then start an agent with
  `agenttalk wrap`; that finishes the move. The help of `agenttalk reset` now begins with "Stop the agents first". When
  the list of open work has changed but its lines look the same, for example after a second question under a listed
  number, the reset now says that what changed lies behind the lines. The mark in the command it prints to go on is now
  12 characters long. If the list of archived requests is damaged, the reset now stops before it finishes a stopped
  reset, so its message that nothing moved is true; before, it finished the stopped reset first and then said so. The
  manual explains the extra archive folder that a reset leaves when it goes on after a stopped reset: it can hold saved
  conversations and new messages, so look in both. A mark that 0.112.0 printed is shorter; the refusal now says that it
  has the older form or that the list has changed.

## [0.112.0] - 2027-01-04

### Added

- **You can now get a notice when an agent finishes its turn and your request is still open (#1019).** Before, you
  could be left waiting in silence. Now agenttalk checks the request after the turn. If the first check shows a reply
  is due, agenttalk waits five seconds and checks again. It sends a notice if a reply is still due or if either check
  is inconclusive. The notice gives the time of the first check, or says that agenttalk could not check. A message may
  already be there, for example an ordinary reply that does not close the request. So check your messages and the
  request before you ask again.
  - A warning about the same answer usually takes the place of the notice, but you can get both if agenttalk
    cannot release a lock just after saving the warning.
  - As before, you may hear nothing after a second question under the same number, if an agent accepts a task
    and then cannot send its answer, or if a run for a single request cannot send its finished answer.

- **Activity hooks can use another Claude settings file (#1024).** Before,
  `agenttalk supervise --install-activity-hook` and `agenttalk doctor` used only the project's
  `.claude/settings.json`. Now both take `--settings-file PATH`, for example `.claude/settings.local.json`. The fix
  that `doctor` prints for a named file can be pasted into bash or PowerShell. A path with a character that cannot be
  quoted safely, such as an apostrophe or a parenthesis, is shown as `<p>` with a note, and you fill it in yourself.

- **`agenttalk doctor` now says when a message file stayed half-finished (#1220, #1233).** Every send writes such a file for a moment, so doctor looks twice with a short pause and warns only about files that were there both times; otherwise it says "nothing half-finished". The warning says that a send may still be running or may have stopped, and gives one step: look at every stored message with `agenttalk tail --from-start --timeout 1` before you send again. If the folder cannot be listed at all, doctor says that this check is incomplete. The warning about an ordered message that is not found gains one sentence: it may also be a send that never finished, and doctor cannot tell which. This check only reads: it takes no lock, changes and removes nothing, and never says that an answer was lost.

### Changed

- **Upgrade every agent and program of a project at once, then restart the programs that run your agents (the wrappers).** A script that runs `agenttalk reset` now meets exit code 2 while there is open work. After a fresh start with 0.112.0, do not go back to an older version with the same request numbers: it can accept finished and withdrawn ones again (see the start of "Roll a runtime or release back" in `docs/OPERATIONS.md`). On Windows, run `agenttalk doctor` after the upgrade. After upgrading, preview the skill updates with `agenttalk install-skills --dry-run --force`, back up any local edits you want to keep, run `agenttalk install-skills --force`, and start a new session.

- **On Windows, each agent now uses its own project's PowerShell choice to check for stuck tools. Refs #1339.**
  A setting inherited from another project could make the agent use the wrong copy of PowerShell or miss a stuck
  tool. If the choice is missing or unusable, `agenttalk doctor` and `agenttalk status` now explain why a stuck
  Codex agent won't stop automatically. Follow their instructions to run `agenttalk supervise --select-pwsh`.

- **The lead now says what it will make, and what you may not have seen (#1382).** When you ask for something new,
  the lead first checks what exists already. If that already meets your need, the lead shows you how to use it and
  stops. Otherwise, it opens with one sentence about what it will make, how big the job is and what it leaves out.
  It names what you may have missed, such as a cost or a simpler way, in at most three short points; you have the
  last word. It starts what it can, while required checks and approvals still apply.
  - For work that is not trivial, builders compare a simpler way before they write code and say so when the choice
    matters to you.

### Fixed

- **The work board shows each review verdict under the commit its own reviewer named (#415).** When a review
  request named no commit and went to two reviewers, a HOLD that named no commit was shown under the commit the
  other reviewer named, as if it had been about that commit, and the card listed that reviewer as a reviewer of it.
  The HOLD now stands under "no commit named" (`null` in the `/api/work-board` data). It still blocks the work item
  as before, and the work item's candidate commit still comes from the finished answers.

- **The cleanup command now runs on a Mac with its default settings (#418).** On macOS the system's temporary folder is
  reached through a link, and `agenttalk janitor` stopped before looking at anything. It now first finds the real place
  of the temporary folder the system names, and works there. A folder you saved in the settings is checked as you wrote
  it, so a link in it is still refused, and a link inside the temporary folder is still never followed. If `TMPDIR`,
  `TEMP` or `TMP` names a linked folder, the system passes that name on, so it is resolved too. On Windows this also
  applies to a temporary folder that is a junction.

- **A fast PowerShell check no longer finishes before its safety net is ready (#652).** On Windows, the supervisor
  starts the PowerShell program it is checking only after the small program that starts it is confirmed to be inside
  the right Windows job object (a group of processes that can be stopped together). A launcher that cannot prove this
  is refused and starts nothing. Other containment refusals remain errors; timeout and non-Windows behavior are
  unchanged.

- **The manuals now explain when backup and reset wait for each other (#739).** They share a lock, and either operation fails if it cannot take the lock within 10 seconds; a reset that times out leaves the store unchanged.

- **`agenttalk lane deliver` no longer says a checkout was cleaned up while it is still there (#787).** The cleanup of a
  delivered lane is now recorded as done only when the folder is gone and Git no longer lists it.
  - When that cannot be confirmed, the cleanup stays pending and the message says to look with `git worktree list` in the
    store folder. A folder you deleted by hand stays listed until you run `git worktree prune`; then deliver again.
  - A saved folder name that is not a full path is no longer read from the folder you typed the command in. agenttalk
    uses the full path it saved, or, for a lane saved by an old version, reads the name from the project folder.

- **A folder link in the place of a lane's folder can no longer get another lane's checkout removed (#790).** Before
  agenttalk removes a lane's checkout (its own working copy of the project), it now looks at the folder itself.
  - When the folder is a link or a Windows junction, it is not followed and nothing is removed. Before, the checkout the
    link pointed at was removed, together with files Git ignores, such as local settings. The message says to look at
    where the link points, remove the link itself, and run the cleanup again.
  - When the folder is replaced while agenttalk is checking it, nothing is removed either, and the message says to run
    the cleanup again.
  - A lane's folder in a cloud-synced place (for example OneDrive) counts as an ordinary folder, not as a link. It is
    removed as before, unless agenttalk cannot safely check a folder inside it (#972).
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
  - A limit: after a refused `lane assign`, "run the cleanup again" names no command, and when the warning about a link
    or a store is shown, no command for the leftover branch is given either. The message
    still names the branch setup asked for and says this cleanup did not delete it.
  - A limit: a link that leads out of the folder counts on Windows only, as in the removal check itself. On Linux and
    macOS Git removes such a link without following it, so the advice is still given there.
  - A limit: the message names the first link or store found, so there may be more. It describes the folder at the
    moment of the message.
  - A limit: agenttalk looks at the folder just before Git removes it, and assumes that no other program swaps the
    folder in that short moment.

- **Three hints about damaged lane records now match what the command does (#793).** These records are only damaged
  when somebody edited them by hand.
  - A cleanup mark such as `"yes"` or `1`: `lane status` said no command could repair it, but `lane deliver` does, and
    removes the lane's working folder. It now says so, and how to keep the folder.
  - A delivered lane whose publication record is lost: `lane status` suggested `lane deliver`, which refuses. It now
    suggests only `lane recover`.
  - A saved folder path holding a character that cannot be saved: `lane deliver` could stop with an unreadable
    encoding error. It now names the field to correct.
  - A record stored under one lane's name but holding another's: every lane command refuses it, so `lane status`
    now shows only the warning and no next step, and with `--json` it also gives the name the record is stored under
    and why it is damaged (`record_key`, `identity_problem`).

- **On Windows, agenttalk keeps a lane’s working copy when it cannot safely check a folder inside it (Refs #972).**
  Previously, cleanup could skip a cloud folder and remove a message store inside it. Now cleanup stops when Windows
  marks a folder as special and it is not a link, or says some contents may be missing from this computer.
  Fully local folders that Windows shows as ordinary folders are checked as before.

- **A waiting gateway service operation is told to wait and retry while another one is still changing the lock (#986).** Before, an operation that reached its time limit while another one was still taking or giving back the gateway's lifecycle lock could be told that the lock had no valid owner and that the lock file should be removed. Now it says to wait for any lifecycle operation to finish and then retry; the lock still keeps it out. Removing the lock file is advised only for a lock that looks abandoned or damaged, and then the message names the file and says to remove it only if no lifecycle operation is running. Error messages omit exception details and private paths except the lock file path when removal is advised. Some messages name the operating-system cause with a short fixed phrase, such as "access was refused"; others give no cause at all.

- **The reminder that a replacement does not cancel the old request now also appears for broadcasts (#1036).** Before, a
  replacement sent with `broadcast --kind task --meta supersedes=<old>` printed no reminder, and when the old request
  had gone to several seats at once, `threads` and `check` showed no reminder either, although both requests stayed
  open. Now the broadcast prints the same sentence as `task --supersedes`, once, and only after at least one copy is
  stored. The copies of one broadcast count as one request, so the requester and each seat that got a copy see the
  reminder. The sentence now gives the whole command to cancel the old request, `agenttalk --root '<project folder>'
  rescind --from <requester> --to-request <old>`. It names the project folder and the seat that sent the old request,
  the only seat that may cancel it, also when the lead sent the replacement. Copied as printed into bash or PowerShell,
  it runs from any folder. A project folder name with an apostrophe, parentheses, `&`
  or `$` is shown as `<root>` with a note. The name in that note is encoded (`\u005c` stands for `\`), so type your
  own folder path. In `threads`, a reminder can now appear for a seat that has no
  line of its own for the old request. Exit codes, JSON output and stored messages do not change.

- **A reply hint no longer leads to a retry that is refused (#1040).** When `reply` or `send` refused an answer, its hint could name a form that was then refused as well: for a `send` linked to a review request only by `--meta in_reply_to` (for example `send --kind task-response --meta status=rejected --meta in_reply_to=<id>`), it named the task-reply form; for a request that was already withdrawn (rescinded), it named a typed answer that is then refused. Now such a `send` gets the review form, and a withdrawn request gets a hint that says that typed answer is refused and shows the plain reply that still goes through, also when `reply --to-request` was given a `--kind` that fits no work under that number.

- **A new direct question can no longer hide behind an answered group question (#1132).** Before, a direct
  question under the number of a group question that the member had already answered was published but never
  shown as open, so nobody answered it. Now `send`, `escalate` and a wrapper operation refuse it with exit 3, publish
  no message and say why; send it under a new request ID instead. A question that was already hidden before the update
  stays hidden: check older follow-ups yourself, and ask again under a new number if you still need the answer.

- **Plain wraps protect overlapping drafts from being offered without verification (#1134).** A plain wrap (`agenttalk wrap` without `--loop`) now refuses to start if it cannot write its small record in `.agenttalk/state/draft-proofs/`. The message names the folder; check access to it and disk space, then retry. Unverified drafts from an overlapping looping turn go to the lead.

- **The clean-up report identifies an older withdrawn request when a newer request shares its number (#1163).**
  It names the older message, so a person can tell why messages are kept without mistaking the newer request for it.

- **A wake, release or end message no longer counts as the answer to a question (#1168).** Before, such a
  signal from the member who was asked closed the question, although nobody had answered. Now it stays open
  until a real answer comes, for one member and for a group. An older question that got only such a signal
  is shown as open again after the update. For a question to one member, `threads` shows the asker a reply
  waiting to be read until the asker has read the signal.

- **A fresh start no longer loses open work without warning and deletes nothing. After it, agenttalk still recognises
  finished and withdrawn requests by their number (#1215).** Before, `agenttalk reset` (with or without `--archive`)
  moved or deleted everything at once: open requests and unread messages silently dropped out of every list, and after
  `reset --archive` a request that was already completed or withdrawn was accepted again under its old number. Now the
  reset first lists the open work: open requests per agent, unread messages, unsent reply drafts, saved conversation
  states and active lanes, each with who has it, and in one line together the open work of agents no longer on the team
  (lanes used to get only a warning, and were gone after the reset). When there is any, it moves nothing and prints the
  whole command to go on, with a short mark of the list just shown. A script meets exit code 2, the list on the error
  output, and the option `--seen-list <mark>` in the printed command, which goes on with that list. The mark covers the
  content of everything listed, not only its name: each file by a checksum and each lane by its whole stored record. So
  a second question under the same number, a changed draft, or a lane assigned again under the same name counts as a
  change even though it shows the same line; if the list has changed by then and still has open work on it, that command
  stops again and shows the new list. When nothing is open any more, the reset goes on. The reset reads the messages
  before it takes the publication lock. Under the lock, at the moment it would move, it checks again exactly what the
  mark covers: the file names, the content of each listed file and the active lanes. If anything is new or changed since
  the list was read, nothing moves and the list is read again. A reset now deletes nothing at all: a plain `reset` moves
  the messages, `state/` (with the unsent reply drafts and the lanes) and the saved conversation states into
  `archived/<session id>/`, as `--archive` does; `--archive` also moves the exported transcripts (`sessions/`). The
  reset prints that folder's path. The old session needs disk space until a person removes that folder. Keep
  `.agenttalk/archived/<session id>/` and `.agenttalk/reset-index.json` together. If a listed message is missing or
  damaged, agenttalk refuses new requests, task responses, review results and proposal responses under that number. An
  ordinary message can still go through. After the move, the reset compares what it moved with the list the person
  confirmed: anything that was not on it, for example a reply draft written in the very last moment, is kept and named
  in one line with the place where it lies now. If a folder cannot be moved before the new session is saved, the reset
  stops and says what was moved and what was not. If only the move into the archive fails, it warns and leaves the
  folder aside. Nothing is deleted in either case. With 24,000 messages the lock is held for less than a second. The help of
  `agenttalk reset` now says what moves, what stays, and warns. After a reset that stopped half-way, the next reset says
  that a reset was interrupted, names the folders that lie aside, and stops; starting an agent with `agenttalk wrap`, or going on, takes up
  the rest.
  Every reset also writes a small index of which archived messages belong to which request number, before it moves
  anything. With it, agenttalk still checks for finished and withdrawn work by request number after the reset. For
  example, it refuses a repeat of a withdrawn request, or of a finished task or review with work tags, to the same
  agent under the same number. It also refuses a task response, review result or proposal response from the assigned
  agent to the requester when it matches the withdrawn request and carries its number. A plain message can still go
  through. Other checks look only at the messages of the new session. So some messages that were refused before the
  reset can go out after it, for example an answer that only names the old message (`in_reply_to`) and no number, an
  answer to a tagged task or review from the wrong agent or of the wrong kind, and a repeat of a request when a
  damaged message or a withdrawal without a number came after it. The other way round, an answer that repeats the work
  tags of a task or review from before the reset is refused. If the
  index itself does not have exactly the shape agenttalk writes (for example a number with an empty list, an entry that
  is not a list, an id of the wrong length or shape, the same id twice, a request number that is empty or only blanks,
  or a session name agenttalk does not make), every send that carries a request number is refused, whatever its kind,
  and so is the next reset, because nobody can know which numbers are missing. The message names the file and says how
  to go on: restore it, or move it out, and then agenttalk no longer knows the numbers of the archived requests. A
  message without a request number still goes out. The protection starts with the first reset made by this version:
  archives of earlier resets have no index, and an earlier plain `reset` deleted the messages it would need. An
  older version does not read the index: after a step back it can accept such numbers again.
  `agenttalk check` still answers "unknown" for a number that only the archive knows.

- **Agents now keep finished answers when a busy file blocks sending (#1227).** A short delay could lose the answer.
  - **What changes for you.** The log names the busy file, and the wrapper (the program that runs the agent)
    retries sending the saved draft for up to five minutes. Restarting it during that wait can repeat the task. If it
    still cannot send, it tries to record where the answer is, so `agenttalk doctor` can use that place, and it tries to
    tell the lead who asked, what went wrong and where the text is. `agenttalk status` and `doctor`
    count answers not confirmed as sent. The note beside a kept draft no longer says the draft was not sent: its
    text may or may not be the text that was sent.
  - **What you do when you get this notice.** After five busy minutes delivery could not be confirmed, and the answer
    may already be there. Look at the request first, and send the text only when it still needs an answer.
  - **Rare cases.** If the draft could not be renamed and the task is tried again, the first record can name a file
    that is gone. The text is then in the `.earlier.md` file beside it, or in `.earlier-2.md` and later numbers. An
    agent started for just that request reports the failure and leaves the request open; an agent that keeps running
    moves on. A failure to write the agent's own status files
    (`<agent>.heartbeat`, `<agent>.wrapper-runtime.json` or `<agent>.wrapper-session.json` in the `state` folder) now
    gives a warning instead of losing the answer. The usual wait still applies if another program locks the message
    store during a continuous run.

- **The check of the security scan's settings now says which lines differ (#1244).** When the top of `.github/workflows/security.yml` no longer matches, the message names each changed, extra or missing line with its line number, and says that blank lines and comments at the end of a setting line count; only whole comment lines are skipped. Two tests that start a shell script now allow 120 seconds instead of 10, so a busy computer does not fail them.

- **`agenttalk task` to an agent that never ran now says both ways on when it refuses, and what to check before
  you send the task again (#1245).** Before, the refusal said "start it first, or use --force". Somebody who
  started the agent by hand and sent the same task again was refused a second time, because only agenttalk's own
  wrapper writes the health
  record that the check reads. Now the first refusal names both ways in full. If agenttalk runs the agent for you
  (`agenttalk wrap`), start it, check with `agenttalk status --json` that its health shows the named agenttalk version
  or a later one, and then send the same task again. If the version is older, upgrade agenttalk there and restart
  the agent; `--force` is not the way for it. If there is no health record, restart the agent so that its wrapper
  writes a fresh one, and check again. If there is still none (the wrapper does not say why it could not save it),
  check with `agenttalk --version`, where the wrapper runs, that it shows the named version or a later one, then
  send the same task again with `--force`. If you start the agent by hand, check there with `agenttalk --version` that
  it shows the named version or a later one, then send the same task again with `--force`; it waits until the agent
  reads it. The check itself stays, because a sign of life does not say which agenttalk version an agent runs. Exit
  codes and stored messages do not change. `agenttalk broadcast --kind task` is not changed and still names only
  `--force`.

- **Agenttalk now explains how to keep cancelled work stopped when a message file is damaged (#1287).**
  A damaged file could be the message that cancelled a request. Before, a blocked send or retry could tell you
  to set the file aside without first stopping old requests. Now it tells you to try a repair first. If that
  fails, the lead must set a new reset marker (`agenttalk barrier bump`) before you set the files aside
  (`agenttalk prune --invalid`). Use a new request id for work you still want.
  If the repair was enough, send it again. If the warning says your answer
  was sent, you do not need to send it again.

- **The card for a held-back lead, or for the agent that talks to the person, now warns what the restart command can do.** Before, the card gave the command without that warning. (#1342)
  - The card now puts the choice first: repair what it names, and only if you want the agent to restart, run the command.
  - It says that as long as the agent has reported in lately (its heartbeat), only the liaison (the agent that talks to the person) can allow an immediate stop, with `--acknowledge-live-protected-kill`. Without that option the request is refused, but it stays waiting. Once the agent's last report gets old, the same request may stop the agent's program, if one still runs, and start the agent again. A recent restart or another wait can delay that. The option is left out of the command the card shows, so a person decides.
  - In a team with only a lead and no liaison, the card also says to name a liaison and then use that agent after `--from`.

- **`ack` and `doctor` say the right thing in three rare cases about the wrapper's record files (#1351).** When another
  program held a record file for a moment, they called it damaged and said that running the command again would not help;
  now they say it is busy, and running it again works. A number that no record file can hold (one far too big, such as
  `1e999` or `Infinity`, or a negative one) stopped them with a Python error or was taken as healthy; now it counts as a
  damaged file. For a really damaged file they now also say that nothing was closed on purpose, and that a good copy can
  come from a backup made with `agenttalk backup`.

- **The classic dashboard's status label now agrees with the freshness note (#1355).** Recently retained data has a
  neutral label, and both warn when it is over a minute old. The note no longer repeats “showing data”.

- **A blocked agent's notice now tells you when to restart it by hand (#1359).** Before, the notice could suggest a
  command that would be refused or leave you waiting for a restart that would never happen. Now it shows the command
  only when the reader may ask and a running supervisor handles restarts for that agent. For a protected lead, the
  notice explains the choice. The request, made with
  `--force-protected`, waits while the supervisor sees a recent report from the lead (its heartbeat), and a blocked
  copy goes on reporting while it runs. Without a recent report, the supervisor may stop a copy that still runs and
  start the lead again; `--acknowledge-live-protected-kill` skips that wait. A parked notice also shows
  how to skip the message when a restart would leave it set aside. (Refs #1359)

- **`agenttalk init` no longer replaces a team's settings that it may not look at (#1361).** Before, on Python 3.14, a
  settings file or folder that the system refused to show counted as missing: `init` wrote new settings over those of an
  existing team and reported success. Now `init` stops, also with `--force`, names the file or folder and says that
  nothing was changed. Check your rights to it first. `agenttalk doctor` no longer advises `init` in that case.

- **Assurance scan:** SECURE now stays unknown when a started security check
  does not finish or its report cannot be read. The summary names each check.
  For a JavaScript or TypeScript project, the summary no longer says that a check ended with an error when
  agenttalk has none of its own yet; it says exactly that.

- **The supervisor names finished dashboard requests it cannot move and explains read errors (#1363).**

- **Doctor now reports when it cannot read the messages folder and continues with other checks (#1365).**

- **The dashboard's header no longer says "Current" over old data.** When the dashboard could not read a project, the
  banner said that the data was out of date while the header still said "Current" in green. The header now says "Last
  known" while the data shown is recent, and "Stale" once the banner warns that it is out of date. (#1365)

- **Installing the activity hook now fails when a settings file cannot be read.**
  `agenttalk supervise --install-activity-hook` skipped a damaged settings file and still reported success. It now ends
  with exit code 1 and names the file to repair (for a Claude file it also offers `--settings-file`, to use another
  one); then run the command again. (#1365)

- **Approving a withdrawn review now reports the withdrawal before asking for evidence (#1365).**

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

- **A stuck agent now leaves programs that predate their supposed parent alone. Fixes #1374.**
  When the system reused a program number, the agent could mistake an unrelated program for its own tool and stop it.
  The agent now skips the program and everything it started if it predates its supposed parent or either start time
  is unknown. If a tool's own start time is unknown, the agent leaves the tool itself running. Programs that
  started in the same second can still look related. No action is needed.

- **Cleanup now keeps files Git tracks in the main project, including edits you have yet to commit (#1375).**
  Previously, `agenttalk janitor --apply` could delete a file named `.review-notes.md` or an old folder of source
  files if you used `src` as the scratch folder.
  Preview and `--apply` now say why they keep the file or a whole folder containing tracked work.
  This includes scratch and temporary folders inside the project. Entries under `.worktrees/` have separate checks.
  Files added with `git add` count even before the first commit. If Git cannot list the files, the command keeps
  the affected items and marks them as not checked. Fix the Git problem and try again.

- **The command for sending a saved answer by hand now closes the task it answers (#1377).** `agenttalk reply-refusal
  show` printed a command that sent the text as a plain message, so the task stayed open. For a task it now sends a
  task response with status `done`; change the status when the work is not finished. It also shows first how to check
  whether the request still needs an answer.

- **One failed check of an agent's heartbeat file no longer triggers a restart (#1379).**
  Before, a busy or damaged file could make the supervisor stop a healthy agent.
  Now the supervisor waits for repeated failures over the agent's usual time limit
  unless it can confirm that the program running the agent has stopped.
  It shows when the wait is likely to end and whether a restart request is waiting.
  A successful check, a new copy of the agent or a long pause between checks resets the clock.
  A request to restart a protected agent stays pending during the wait unless you
  explicitly agreed to stop a running copy. A missing file still counts as a missed check-in.

## [0.111.0] - 2026-12-31

### Changed

- **Upgrade every agent and program of a project at once, then restart the programs that run your agents (the wrappers).** Until all are upgraded, send one review request per reviewer. Before you go back to 0.110.0, finish the open group reviews, while the agents still run (see the start of "Roll a runtime or release back" in `docs/OPERATIONS.md`). After upgrading, preview the skill updates with `agenttalk install-skills --dry-run --force`, back up any local edits you want to keep, run `agenttalk install-skills --force`, and start a new session.

- **Sending an answer to a task or a review reads the message history once less (#1105).** In a made-up store of
  13,000 messages on one Windows machine, such an answer took 2.4 to 4.1 s less (12.8 s instead of 16.9 s in the last
  series; medians of three runs). This helps projects with many messages; do not expect a difference in a small one.
  A failed read of the history still stops an answer. A one-time read error that would have hit the
  removed read can no longer stop an answer, because that read is not made.

- **Agents are told to wait until their answer is stored, and what to do when it may not have gone out (#1350, #1357).** Every turn's rules, for a message and for the lead's routine sweep, and also when a caller gives its own rules, now end with: "When you send an answer, wait until the command prints the number of the stored message. Do not end your turn before that." If the command did not print that number, they say: "Your answer may not have gone out. Check first whether it is stored, and send it again only if it is not." The wrapper's record of a failed answer uses the same words, in place of "retry with a corrected durable write". No command is named for the check yet: none of today's commands is allowed in a turn and also tells a stored answer from a missing one. Only the words changed: when a turn is run again is the same as before.

### Fixed

- **Janitor now also keeps a checkout when its lane's publication mark is empty or damaged (#428).** Before, it could take
  such a lane for a finished one. A missing mark or an explicit false still allows finished lanes to be cleaned up.
  Lane GC now asks you to run `lane status`, then `lane recover`, then `lane deliver` or `lane abandon` (#894).

- **A Python path with `..` now starts the Python that agenttalk checked (#500).** On Linux and macOS, an
  `AGENTTALK_PY` path with `..` after a linked folder could previously start a different Python or load the wrong
  environment. Agenttalk now resolves the path through the last `..` while keeping later links, so Python can find its
  environment. This concerns the check on agents' answers, which starts the
  Python that `AGENTTALK_PY` names. Windows is unchanged, and no setup changes are needed.

- **A backup stops when the project's session number changes while its files are copied (#748).** The backup
  publishes nothing and asks you to run it again. A reset during the later checks can leave you with a complete copy
  from before the reset. The session number is in the settings file, and a reset changes it; other
  changes to the settings do not stop it. A settings file that is damaged or has no session number can still be backed
  up if nobody changes it meanwhile; if somebody does, or it cannot be opened (the message then names it), the backup
  stops. A reset run by an older agenttalk that has deleted files but not yet written the new session number can still
  go unnoticed.

- **When `agenttalk lane assign` fails and leaves a branch behind, its instructions now check the actual branch (#800).**
  They explain how to protect a base that nothing else refers to, and what to do when Git refuses the deletion.

- **`agenttalk --root <folder> doctor` now prints its report when agenttalk may not look into a team folder above (#837).**
  When the folder has no project of its own, a refused look into such a team folder used to end the command, and the
  error was all you saw. Now doctor says which folder it could not look into and prints its whole report. Without
  `--root`, in a folder below such a team folder, the command still stops with the permission error.

- **Lane cleanup keeps a checkout and branch while delivery is unfinished or its publication marker is damaged.** It asks you to run `lane status`, then `lane recover`, then `lane deliver` or `lane abandon`. Finished deliveries and older lanes without a marker are cleaned up as before. (#894)

- **A refused list of checks now says what is wrong with it (#1027).** This is about the checks you ask for in a review
  or task for a delivery outside the project (`required_gates`, and `no_gates_reason` when you ask for none). Before,
  every malformed list got the same vague message. Now the refusal names the rule and the position in the list, without
  showing the value. An empty list, and a list together with a reason for having none, each get a clearer message too.

- **The work board no longer shows a bad check key's text (#1063).** Before, a check key that broke the naming rule
  (for example a file path or a pasted secret) was shown on the board as written. Now the board names it only by its
  position and the rule it breaks, and it still counts toward the item's required checks.

- **Check now names a damaged message containing an unusually long number.** It reports the file as unreadable in both text and JSON, without changing the store. (#1218)

- **Group review requests** sent with `agenttalk broadcast` now wait for every reviewer (#1349). This holds for requests sent with this version; one that was sent before the update still works as before: only the first reviewer it went to is tracked, and that reviewer's approval or rejection closes it, even if nobody else has answered. Upgrade all agents together, or continue sending one request per reviewer until then. Before you go back to an older version, finish the open group reviews: 0.110.0 tracks only the first reviewer of each, whose approval or rejection closes the review even if nobody else has answered. A group review assembled by hand with several `send` commands, without the new marker, keeps the previous behavior: only the first member owes it; use `agenttalk broadcast` to ask every member. When one reviewer asks for more information, the sender's list of requests (`agenttalk threads`) shows that the next step is the sender's and names that reviewer, until the sender answers, also after the others have approved. The reply command that `agenttalk sync` suggests answers the reviewer who has waited longest.

- **The assurance scan now says when scanner results could not be read (#1356).** Projects without Python can now see
  blocking findings from security tools for the first time. If your project would otherwise use bandit, pip-audit, semgrep, gitleaks or osv-scanner, switching that tool off now lists it as not checked. If required, it counts toward `required_skipped`. Before, the report left it out. A scanner's own errors remain visible as an incomplete
  result, and the summary says when ruff, mypy or pyright reports problems that the scan does not read.

- **A failed request still cannot be withdrawn (#1360).** The refusal of `agenttalk rescind` can now show how to
  close the failed copy, among the failed messages (the dead letters). If it shows `agenttalk dead-letter resolve`,
  the person named by `--from` can close that copy. Otherwise check `agenttalk dead-letter list` and who can close it.
  - The command closes only the failed copy it names. Another copy of the request may still be open;
    `agenttalk threads --for <you>` shows it, if its message file can be read. When agenttalk finds such a copy, it
    adds nothing.
  - For a project path that cannot be written into a ready command (an apostrophe, for example), it prints a pattern
    and asks you to replace the placeholders.

- **Smaller points in what agenttalk prints (#1363).** The notice about a message an agent keeps failing at now says what to run once that message was put aside. The dashboard no longer says that something needs you in a folder that is not a project. A refused restart shows the whole command, with your reason in it, or says in plain words why the reason is left out. The scan's "run by hand" command works in PowerShell when the path has a space. `doctor` names three waiting questions and says how many more there are. The advice to use a group shows how to make one. The printed command that answers a question says who answers and where your text goes. A backup that left nothing out no longer says "left out: 0".

## [0.110.0] - 2026-12-27

### Added

- **The operations guide now says how to move a team to another computer.** It lists what belongs to a team, what
  you must never copy, how to copy and compare every file, and how to start on the new computer. A team with signed
  messages keeps signing only at the same folder path; otherwise a person decides whether it goes on unsigned. It is a guide, not a command, and it cannot promise that nothing is
  missing. (#1341)

### Changed

- **Upgrade every agent and program of a project at once, and clear away old scan reports before you make the backup.** Stop running scans first. Old scan reports can hold a found password in clear text, and a backup copies the ones under `.agenttalk`. Look under `.agenttalk/assurance/runs` and in every folder you gave `--out`. A finished scan has a folder named after its date and time, like `20261226T214253.698191Z`, with `artifact.json` in it. A scan that was stopped may leave no folder, or such a folder with or without that file. Check every scan folder you find: its `raw` folder can already hold a password. Move reports you still need to a private place outside the project. Delete only folders that you know are scan output, never the folder around them. An older program left running beside the new one can count a member of a group question as answered too early. Keep the backup from before the upgrade private: made with 0.109.0 or older it can hold Codex sign-ins. Before you go back to an older version, read "Going back one version" under "Roll a runtime or release back" in `docs/OPERATIONS.md`. After upgrading, preview the skill updates with `agenttalk install-skills --dry-run --force`, back up any local edits you want to keep, run `agenttalk install-skills --force`, and start a new session.

- **After going back to an older copy, the operations guide now gives you a command that finds what was written
  since then.** Before, it only said to account for later work. Comparing the `messages` folders is not enough,
  because agenttalk moves finished work to other folders. (#1341)

### Fixed

- **An agent that waits for its usage limit no longer loses its planned new try (#351).** An agent that reached its usage limit
  waits, and tries again by itself when the limit ends. If it was restarted before that time and then met an ordinary error, the
  planned try was thrown away: when the same limit came back, the agent stood still until a person restarted it. The planned try
  now comes back, as long as it was never used and its time is still ahead. A try that was used is not repeated. Switching the usage-limit wait off forgets the planned try.

- **"Refresh live data" no longer does nothing while the page is waiting for an answer (#370).** On the classic
  dashboard, a click during a running request now leads to exactly one more request as soon as that one ends, however
  often you click and however the running one was started. A click while the page only waits starts a request at once.
  After you choose another project, the page no longer waits for requests about the previous one.
  The regular update keeps its own rhythm, as before, so it can follow soon after a click.

- **When an agent asks back, the one who asked now sees that it owes the answer.** One agent asked a question and got a
  question back. Before, that closed the first question for both, and no list said that somebody had to go on. Now
  `sync`, `threads` and the dashboard show that the asker moves next. `sync` also shows the command that answers the new
  question; add your text to it. In a group, you still wait: a member who
  only asks a question back no longer counts as having answered.
  Once such a conversation is finished, clean-up (`compact`) puts it away, also when the last answer named a
  message (`--to-id`) or the question had gone to a group. 0.109.0 could keep those for good. (Refs #1165)

- **A question stays open when the asked agent only sends a question or a proposal back (#1165).** When you ask an agent
  something and it replies with a question of its own ("Which month?"), a proposal, a task or a review request, your
  question has not been answered yet. Before, a question sent back closed yours, and in a question to a group anything
  sent back under the same request ID could count as the answer: reminders stopped, and a lead was told that a result
  was ready to pass on. Now the question stays open when only these come back: another
  question, a proposal, a task or a review request, a task response that only accepts the task, a review result that
  asks for more information, or a review result, proposal response or task response with no status. Everything else
  still counts as an answer, as before: a message, a note, one of those three replies with a final status, and also
  `wake`, `release` and `end` on the same request ID
  ([#1168](https://github.com/zoolok17/agenttalk/issues/1168)). This holds for a question to one agent or to a group, for several agents asking under one request ID,
  and for questions to the operator.

  What you will notice: what was sent back is not missed. Until you have read it, your list (`agenttalk sync`,
  `agenttalk threads`) says that a reply landed and should be read first. After that, it says that the next move is yours
  when the one agent you asked sent a question back; in every other case it says that you still wait for the answer. In
  a question to a group, the same messages do not count as a member's answer. Before,
  when a set number of answers was enough, another member could be excused although one answer was still missing. A
  question to one agent already did not count a reply that only takes the task on, that asks for more information on a
  review, or that leaves out its result. An older question that got only such a reply back shows as open again
  after the update. When `agenttalk ack --to-request` cannot record a close, it says so, closes nothing and exits with
  code 2: run it again, unless it says that its record file is damaged; `agenttalk doctor` then names that file. What
  you need to do: restart the programs that run your agents (the wrappers) after updating. An older agenttalk program
  that keeps running beside the new one still counts the old way and can excuse a member too early, and the new version
  does not undo that.

  Technical details:

  - A turn that the wrapper runs, that asks back and ends normally, is finished as before. If it fails after its
    question back was stored, it is not run again when only two agents are involved, as before. In a question to a
    group it is tried again, because the question is not answered.
  - A member whose turn an earlier version already finished on such a reply is not counted while the group is open. An
    answer that counts, sent later, is counted, but does not close the group on the answer of another member that is still
    working; the group closes when that member finishes. A member that was already excused stays excused.
  - After a member closes a group question by hand (`ack --to-request`), only what it sends after the close can count as
    a later answer, and the close is the run that succeeds: a message sent between a failed run and that run does not
    count either. A message file it cannot read is named and does not count. When the close cannot be recorded, for
    example because another program is busy with the message history, nothing is closed; before, the thread was closed
    anyway, and a message sent before the close could count as an answer. A run that fails does not finish the member's
    turn. When the record file `.agenttalk/state/owed-action/ledger.json` or the epoch anchor beside it
    (`epoch-anchor.json`) is damaged, `ack` names the damaged file, or says that the two do not agree, and doctor names
    it on its `wrapped_commit_gate` line; neither changes a file.
  - To tell a close from no close, the wrapper reads whether the thread is closed. If the thread-state file cannot be
    read whole at that moment, for example while another command writes it, the member's turn waits until it can be
    read. Before, such a moment counted a close that had succeeded as no close, and a message sent before it could count
    as the member's answer for good. While the turn waits, its reason and doctor name the agent and the thread-state
    file; doctor never changes the file.
  - The wrapper's saved record of a close by hand gets two new fields: the messages it could not read, and a mark that
    it counts only once the thread is closed. Older versions ignore both.
  - A response's status is read from its own message file. If that file cannot be read at that moment, the response is
    counted later: when a member that still owes an answer is checked again, or when the asker next looks for the result
    or asks the group again.

- **Automatic cleanup waits before retrying a failed attempt.** This concerns you only when your settings switch automatic cleanup on (`compact.enabled`); it is off by default. A busy store now says the earliest time cleanup can try again; it tries only when an agent next starts to wait. When a message cannot be archived, for example because the archive folder cannot be made, the warning names the step that failed and its cause, but does not yet say what to do next. Any other unexpected failure names its cause and says to check the archive and run agenttalk compact. A failed manual move lets automatic cleanup retry. (#1166)

- **Know which dashboard requests the cleanup could not move (#1182).** An action you start in the dashboard waits in a
  queue as a request until the supervisor carries it out. The output of `supervise --drain-intents`, which empties that
  queue, counts and names the requests it could not move.

- **Dashboard requests that could not be read are not treated as damaged (#1187).** An action you start in the dashboard
  waits in a queue as a request until the supervisor carries it out. A request that could not be read stays in the queue
  instead of being moved away as damaged, when its file name is valid (a request file with an invalid name is still
  moved aside); the output of `supervise --drain-intents` lists it.

- **`agenttalk doctor` is faster on a large project.** Its check for damaged message files, and on a project without
  message signing also its signing check, read the whole message store once more than needed. In 0.109.0 one run
  read every message six times (five with signing on); now it reads every message four times. On a copy of a project
  without signing, with 23,838 messages, a run took about 41 seconds with 0.109.0 and takes about 28 seconds now.
  When a message file is busy and cannot be read, `doctor` reads the messages again, as 0.109.0 did.
  What `doctor` prints is unchanged ([#1215](https://github.com/zoolok17/agenttalk/issues/1215)).

- **Withdrawn proposals:** The dashboard and command line now refuse to accept, reject or counter a proposal after its sender withdraws it, so an old decision cannot be mistaken for approval. An ordinary reply to the withdrawn proposal still goes through.

- **After a restart, a proposal, a task or a review request sent back no longer counts as the finished answer (#1289).**
  An agent can answer your question with a request of its own first, and its program can stop before the report is
  written. Before, the restart could take that request for the answer, and the agent got no turn. Now it gets its turn
  to write the report. When you asked one agent and it had asked you a question back, its turn is not run again, so that
  it does not ask twice: your list says that the next move is yours, and your answer brings the agent its next turn.
  When you asked a group, that agent's turn is run again, because the group's question is not answered yet.

- **Giving `--to` twice is now refused before anything is sent.** `agenttalk send --to bob --to carol` used to send only to carol, without a word, and `task` did the same. Now every command that takes one receiver (send, task, propose, composing, release, escalate, roster forward, relay operator-command and relay result) stops with a message that names both names and says what works instead. Task group advice keeps the task kind. For send, groups work for messages, notes and questions; use one command for each receiver for other kinds, including review requests. Release can use a group or one command for each receiver. Commands that go to one place say so: for example, a request can be forwarded only once, so `roster forward` says to choose one receiver. (#1324)

- **A card for an agent that is held back now says what to do.** The card "config-blocked hold" showed no command, also after the question that had one was withdrawn. When the hold comes from the safety stop (the compliance breaker), the card now gives the command that resets it, to run once its cause is repaired; for any other hold it says to repair what the card names and then restart the agent. The web page shows this advice on the card too. (#1342)
- **A notice about a message that was set aside a second time now points at that copy.** When an older copy of the same message was already among the messages set aside, the commands in the notice brought back the older copy. They now name the copy that was just set aside. (#1342)
- **The tip under `dead-letter list` now also says who resolves the message.** Before, that part was missing, so the command was refused. The tip fills in the liaison, or the only lead when there is no liaison. Before you run it, put the agent in place of `A`, the message id from the list in place of `ID`, and your reason in place of `...`. If it shows `<liaison>`, name a liaison first and use that name. Resolving keeps the message. (#1342)
- **The notice "repeatedly FAILING" now shows how to read the message that fails, and says what to do.** Before, it only said "Inspect", with a command that found nothing. The notice now names the message's own file, `.agenttalk/messages/<id>.json` in the project folder: opening it is the sure way to read exactly this message, and it marks nothing as read. There is also a quicker command, which marks nothing as read either. It shows the first unread message, which can be another one by then. For a lead run by agenttalk it shows an overview instead, with at most ten recent messages that need no answer. (#1342)
- **The card now gives the protected restart command for a lead, or the agent that talks to the person.** As long as that agent has reported in lately, the restart also needs `--acknowledge-live-protected-kill`, given by the agent that talks to the person. A restart that was asked for without it looks refused, stays waiting and can still stop and restart the agent's program later, when the last report gets old. These agents are protected: the supervisor (the program that starts agents again) restarts them only when the request says `--force-protected`. Before, the card "config-blocked hold" showed no command, and a restart asked without that word said "queued", but the supervisor refused the request, and the agent stayed stopped. (#1342)
  - The card now gives the command with `--force-protected` for these agents. It also names the agent that may ask for the restart: the liaison (the agent that talks to the person), or the only lead when there is no liaison. When there is neither, the card says to name a liaison first. After you name another agent as the one who talks to the person, that agent's name goes after `--from`: the card shows the new name, and a command printed earlier still has the old one.
  - The card says that a restart request needs a running supervisor, and that without one you start the agent again the way it was started.
  - `agenttalk request-restart` for such an agent without `--force-protected` now refuses at once, stores nothing and shows the command to use, with the `--acknowledge-live-protected-kill` you gave. A reason of more than one word is shown as `<reason>`: put your text there, in quotes. As long as the agent has reported in lately, the agent that talks to the person must add `--acknowledge-live-protected-kill`.
  - Re-arming only the restart budget (`--clear-restart-budget`) needs no flag, as before.
- **The older notices "wrapper config-blocked" and "wrapper launch config-blocked" now name an agent that asks for the restart.** Before, their command stopped in a plain terminal with "no agent identity". Three limits stay (#1359): for a protected agent the command is refused at once, and the refusal shows the right one, to which you add `--acknowledge-live-protected-kill` as long as the agent has reported in lately; when the stopped agent is itself the liaison, the command is refused; and the same happens when there are two leads and no liaison. In the last two cases the card "config-blocked hold" has the right command. (#1342)
- **Resolving a message set aside a second time also closes the earlier "repeatedly FAILING" question.** Since the notice about a second copy names that copy, resolving it left open the question that was sent before, while the message was still failing and not yet set aside. Resolving now closes that question too, as before, but only a question sent before that copy was set aside: if the message came back and fails again, the new question stays open. A question that says the agent is held back by its setup ("wrapper config-blocked") is not closed by this: resolving a copy never closes a config-blocked question, whichever copy it is. (#1342)

- **`doctor` and a stopped agent:** `doctor` could say "ok" while the answer check of an agent was BLOCKED. It now warns.
  When the agent is stopped because its reading position could not be saved, `doctor` also names the agent and the message
  and says what to do. (#1342)
- **A lock file with two names:** the error "unsafe lock path ... hardlink count is 2" now names the second name when it is
  a leftover helper copy that agenttalk recognizes, and says when you may delete it: after all agenttalk programs of the
  project are stopped. agenttalk does not delete it itself. (#1342)

- **A work order that another program holds open is no longer put aside as damaged (#1343).** On Windows, a
  program such as a virus scanner or a backup tool can hold a work order's file open for a moment, so that
  agenttalk cannot read it. Before this, agenttalk could move the valid work order to `control-audit/intents-invalid`
  and never carry it out, or warn that the file was damaged and advise deleting it. Now the work order stays in the
  queue, the warning says that the file may be in use, agenttalk tries it again on its next pass, and once the other
  program lets go it is carried out exactly once. A file that can be read but holds damaged content is still put
  aside as before. A work order file whose name is not valid is still moved
  aside, also when it cannot be read. If agenttalk can never read a work order with a valid file name, for example because it has no permission to the file,
  the work order stays in the queue and the supervisor shows the warning again on every pass; the other work orders
  are carried out as usual. If the warning keeps coming back, check which program holds the file and whether
  agenttalk may read and change it.
  If another program, or a missing write permission, prevents a work order from being claimed, agenttalk skips it for now and carries out the others.

- **Waiting questions stay visible.** When an agent's safety stop is on, each new question gets a card with the way to end the stop. The commit-gate status count includes these waiting questions.

- **A team folder on a drive without hard links now says why it cannot work.** exFAT, the usual format of external
  USB drives, and FAT have no hard links (a second name for one file), which agenttalk needs. Before, `agenttalk init`
  and other commands stopped with "Incorrect function" or a similar system message. They now name the folder and say
  what to do: keep the team folder on a drive with hard links (NTFS on Windows) and pass it with `--root`.
  `agenttalk doctor` reports the same and no longer advises installing PowerShell for it. Such drives are still not
  supported. Commands that need no hard link, such as `send` and `ack`, go on working on a folder that was copied to
  such a drive; do not keep a team there. To find this out, `doctor` makes one empty file, gives it a second name
  and removes both. If it is stopped halfway, a later `doctor` tries to remove what stayed once it is an hour old, and
  `backup` leaves it out. (Fixes #1346)

- **`agenttalk backup` now leaves out the Codex sign-in and secret files.** An agent with its own Codex settings
  folder (`codex-home/<agent>/`) keeps them there, and a backup held real copies, also when the file was only a
  link. Now left out: `auth.json` (the sign-in), `.credentials.json` (sign-ins to connected tool servers) and the
  folder `.sandbox-secrets/` (Windows sandbox secrets). A second name of one of these files is left out too; a copy
  saved as another file is not recognised. If a possible second name cannot be checked, the backup stops. It also
  stops, and names the place, when a secret folder holds a link to a folder or a folder that may not be read. The command
  says how many items were left out; a linked folder is one.
  After restoring a new backup, the supervisor makes `auth.json` again from your own Codex sign-in. For an agent that you start by
  hand, set `CODEX_HOME` to its folder and run `codex login`. Sign in to
  connected tool servers again. `docs/BACKUP.md` says what else may be needed. **A backup stays private:** settings,
  conversations and other files can still hold secrets. It holds the full conversations of agents with their own
  Codex folder, and copies of linked skills, plugins and rules. **Backups made by an older version can still contain
  the sign-ins and secrets: protect them like a password, or delete them**
  ([#1347](https://github.com/zoolok17/agenttalk/issues/1347)).

- **The assurance scan now reports a found password as a finding, and no longer saves the scanner's text about
  it.** Before, a password found by gitleaks (a tool that looks for passwords and keys) read as "the tool failed", the scan
  said 0 blocking findings, and bandit (a tool that checks Python code) saved a found password in clear text. Now it is a
  finding with file and line, and with the default settings it normally counts as blocking. ([#1348](https://github.com/zoolok17/agenttalk/issues/1348))
  - **What you should do: earlier scan folders can hold a found password in clear text. Clear them away.**
    Look under `.agenttalk/assurance/runs` and in every folder you gave `--out`. A finished scan has a folder named after
    its date and time, like `20261226T214253.698191Z`, with `artifact.json` in it. A scan that was stopped may
    leave no folder, or such a folder with or without that file. Check every scan folder you find: its `raw` folder can
    already hold a password. Move reports you still need to a private place. Delete only folders that you know are scan output, never the folder around them.
  - Of what a security scanner (gitleaks, bandit, semgrep, osv-scanner, pip-audit) prints, the scan keeps only names and
    places: the rule, the file and the line, or the package, its version and the number of the known weakness. The
    scanner's descriptions and error text are not saved. For a scanner that broke, the scan says how to run it by hand.
  - Names and places stay as the scanner gave them. In a rare case such a name can itself hold a password, for example a
    file named after it. A report file that a scanner writes because of a command you set yourself is not checked. So keep
    the new scan folders private too.
  - The screen and `summary.md` say what was not checked. A gitleaks, bandit or semgrep report that cannot be read is no
    longer a clean result.
  - bandit's other findings are now listed too, and can block.
  - Findings that you accepted earlier can be reported again once: a password or key that moves to another line, and
    accepted osv-scanner and pip-audit entries.

- **Sending a failed message again no longer brings back work that was called off (#1354, part of #706).** When a lead
  withdraws a request (`agenttalk rescind`) and the agent's turn then fails, `agenttalk dead-letter requeue` now refuses to
  send it again and stores nothing. Before, the withdrawn request became valid again and the agent worked on it.
  - This holds for every kind of request: a task, a review request, a question, a proposal, and a copy of a request sent
    to a group. The refusal says who withdrew the request and when, and shows how to send the work as new work under a new
    request id.
  - The command also refuses when it cannot check, and names the file. When another program holds the file, run the same
    command again once the file can be read. A damaged file may itself be a withdrawal, of this request or of another one:
    `agenttalk prune --invalid --dry-run` lists all damaged files. Follow "A message file is damaged" in
    `docs/OPERATIONS.md`: repair or restore the file if you can. Otherwise pause work, and let the lead run
    `agenttalk barrier bump --from <lead>` before any file is set aside. Then ask again, under new request numbers,
    for the work that is still wanted. The message that the program prints is shorter and leaves out the `barrier bump`
    step; follow the guide.
  - The notice about a failed message suggests `agenttalk dead-letter resolve` for a withdrawn request, with `--from`
    already filled in, and says why. When the withdrawal cannot be read, it says that it could not check.
  - A refusal of a repeated requeue no longer tells you to try an earlier copy that would be refused too. It shows the way
    to send new work instead.
  - One limit stays (#1360): a request to one agent that is already among the failed messages (the dead letters) cannot be
    withdrawn. `agenttalk rescind` does not find it.

- **Four small things that made an upgrade, and going back from one, harder than needed.** (Fixes #1358)
  - The restore instructions in `docs/OPERATIONS.md` now say to keep the two folders they make out of Git, because they
    can hold the whole message history. They also say where to save the check script, and show how to see the sender,
    kind and subject of each newer message.
  - The answer command that `sync` prints for a question to the operator now names its sender.
  - After a `release` that reached only some agents, the printed commands carry your project folder (`--root`) and your
    reason. When one of them cannot be printed safely, the command holds a placeholder instead and says that it is not
    ready to copy, or asks you to type the reason again.
  - A repeated `rescind` that delivers the missing copies now says so.

## [0.109.0] - 2026-12-26

### Changed

- **Upgrade every agent and program of a project at once.** An agent on an older version still has the faults that this release repairs. To go back, the safe way is to restore the backup made before the upgrade ("Roll a runtime or release back" in `docs/OPERATIONS.md`); what was written since then is lost, and the repaired faults come back. Never run a version older than 0.108.0 on a project that 0.108.0 or later has opened. After upgrading, preview the skill updates with `agenttalk install-skills --dry-run --force`, back up any local edits you want to keep, run `agenttalk install-skills --force`, and start a new session.

- **The features page now also covers what 0.107.0 and 0.108.0 added.** `docs/FEATURES.md` has it in the
  section where you would look for it, instead of listing it at the top as not yet described.

- **The security page now describes the program as it is today.** `SECURITY.md` was last brought up to date at 0.22.0.
  It now says who may give out work and release a team member, that the web pages can be given two write actions, what
  happens to message signing when a project is moved or copied, and where each automated check runs. Delivered plans are gone.

- **`agenttalk compact` now says why old messages stay (#1215).** It names what holds them back, such as a
  withdrawn or unfinished request or an agent that has never read anything, says how many messages that keeps
  and what you can do, if anything. It archives the same messages as before.

- **The operations guide gives two hints where you first need them** (#1253). "Install a fixed runtime" now says
  to use `--copies` for a Linux runtime that will run a paid gateway, and "Restore manually" now starts by
  setting `$ToolPy`, with the form for macOS and Linux.

- **Answer each operator question separately.** Answering a later question leaves earlier ones waiting, and accepted operator answers name the question they answer. When several questions from one person are open under one request number and a reply by number would land on one of them, the reply stops and lists their message IDs. Use `reply --to-id` with the question's own ID, even after another question has been answered: once one of them has been answered, a reply by number can be linked to that answered question instead. Before this, `reply --to-request` linked such a reply to the first question, even when it answered the second; the first question then dropped off the list and its real answer was refused. A reply by number to another message under that number, such as an ordinary question or the reply to a reviewer's request for more information, still works when the reply is unambiguous. So does a reply by number to a task, proposal or review request marked as needing the operator when it is that request's own kind of answer (a task response, a proposal response or a review result): it answers that request, not a later question. If two or more people asked the operator under the same number, a plain reply by number is refused even if only one question is still open, and the refusal lists the questions still waiting. A task, proposal or review request marked as needing the operator still gets its card and takes only its own kind's answer, as before: a plain reply or note such as "still working" leaves it waiting. When such a marked request went to several people, it counts as answered for each person only after an answer to that person's own copy; until then it waits, as before. A request someone sent to themselves waits too. When an older answer cannot be matched safely, use `relay operator-answer --to-id` with the question message ID. A wrapped agent is shown the reply command with its question's own message ID from the start, so it answers the right question the first time. If it sends the plain reply anyway, it is told in a fixed sentence to use `--to-id`, and an agent whose answers are checked gets its second turn instead of the wrapper stopping. A request with only one question works as before. An answer by request number after the same person asked again is refused when it would select ambiguously; use the complete command with --to-id.

- **Installing and upgrading on macOS and Linux:** the operations guide now has commands for bash and zsh, beside the PowerShell ones, for installing, backing up, switching to another version and going back. Going back also has commands for putting a backup in place, in both. The bash commands were run on Linux. They were not tried on macOS, with zsh or with a real paid gateway.

### Fixed

- **A wrong folder setting for the turn journal is now reported (#352).** The turn journal is an optional record of
  what each assistant did in a turn, and `AGENTTALK_TURN_EVENTS_DIR` chooses its folder. Before, a value that was not
  a full folder path (empty, for example, or a relative path) was silently ignored and the journal went to the shared
  per-user folder, mixed with other data. Now the journal is off and nothing is written there: the wrapper says so
  when the journal is switched on, and `agenttalk status` and `agenttalk doctor` warn. The agent keeps working.
  `status` and `doctor` also show a journal that failed to start, for example because the folder is a file; on macOS
  they cannot tell. If you have such a value today, set a full folder path or remove the setting. `status` and
  `doctor` judge the setting of the window you run them in, which can differ from the one the agents were started
  with.

- **Fewer wrong-name messages:** When an agent is working in a turn started by agenttalk, it is now stopped from sending messages or handling a mailbox under another agent's name in its own team's store. The message says which name to use; work in a separate test store still works as before. This does not cover a lead working in an ordinary window or an agent that removes its own name from its settings.

- **A checkpoint saved for another agent no longer records your own conversation's fill (#408).** A checkpoint is the
  note an agent reads after a restart, including how full its conversation was. Before, `agenttalk checkpoint save
  --for <other agent>` stored the figure of whoever ran the command under the other agent's name. Now the figure is
  recorded only when an agent saves its own checkpoint; otherwise it shows as unknown. This also applies when you save
  from a plain terminal that does not say who you are: to save your own checkpoint there, set `AGENTTALK_SELF` to your
  agent's name. The installed automatic saves work as before.

- **A message text that comes through a pipe is now read as UTF-8, exactly like a text file (#779).** Before, on Windows and
  under non-UTF-8 language settings on Linux and macOS, "Grüße €" piped into a command such as `send` or `reply` could arrive
  garbled, with no warning. Now UTF-8 text arrives as written. Piped text that is not valid UTF-8 is now
  refused with a message and nothing is sent, also where a Windows code page arrived correctly before. Text in
  another encoding can sometimes look like valid UTF-8 and is then not refused, so save it as UTF-8 and pass `--file <path>`. Windows PowerShell 5.1 may still turn
  characters into "?" before agenttalk receives them; agenttalk cannot detect or repair that.

- **A state file with too many nested levels now counts as damaged (#959, #969).** Before, some of agenttalk's own files, if
  they held data nested too deeply for Python to read, ended a command or the supervisor with a program error. Now they are
  treated like any other unreadable file of the same kind. This covers launch request files and their archived copies, work
  orders waiting to be carried out (intents), the supervisor's "I am running" marker, the usage-limit pause record and the
  last-compaction record. A damaged work order is moved aside so you can inspect it.

- **A rejected delivery file set aside during recovery can now be found on the next try (#1111).** Before, if saving the lane record failed after the file was moved, the record did not say where it went. Now the planned place is saved before the move. After a failed or interrupted move, the noted place can be empty until the next try; a place is named in the recovered lane only when the file is there. If the file is at neither place, recovery says where it looked. If a place cannot be checked, recovery stops so you can try again. Files set aside without a note before this change remain where they were.

- **Questions from different people stay separate (#1122, #1174, #1216, #1217).** When people used the same request number, answers, cancellations and checks could be attributed to the wrong person. Questions, review follow-ups and waits now stay with the right person, and a safety check stops when a received request was withdrawn. Someone who received a later copy of a withdrawn request now hears superseded instead of unknown. A request the check called unknown before can now be called current, and your own withdrawal does not stop a request that you received, though a question asked back by the person you sent it to does not count as received. Every reply command that agenttalk shows now names one message, so it still reaches the right person when someone else asks under the same number later, for example when you are asked for details about work you sent. A typed answer to a task, review or proposal by its number goes to the person who sent that work, or it is refused; it no longer goes to someone who only asked a question. A plain answer by number alone no longer guesses: it goes to the one person who waits for your answer under that number, and if several people wait, nothing is sent and agenttalk shows a ready command for each of them. While someone waits, a person you gave work that is still open, and who wrote to you last, counts as waiting too. A question asked after you closed its number by hand (`ack --to-request`) waits again, also when it was asked to you directly. If the person who asked then withdraws the request (`rescind`), it no longer shows as waiting for your answer. On the dashboard, an answer typed on one person's row now goes to that person, also from Active threads and the archive, and the stall check now sees a wait on your own question when someone else asked you under the same number. If several people ask under one number, use `--to-id` to select the question you mean. Otherwise, no action is needed. For the detailed behavior and limitations, see the shared request IDs section of the agent manual.

- **Damaged cancellations:** Warn when sending an answer if a newer message file could hide a cancellation. A request under a number you already used, a repeat, a replacement, or a later broadcast copy that version 0.108.0 sent is now refused because a damaged file may be the order's withdrawal; doing work twice costs more than one refused command. Doctor lists valid rescinds missing a request ID, which remain outside `prune --invalid`. The named limits for earlier hidden requests and rescinds, and for a missing pinned opener, remain.

- **A plain answer under a shared request number is refused when it could be meant for either of two people:** somebody waits for your answer, and somebody you wrote to has written back. agenttalk then shows a ready command for each. When only one person waits, it goes to that person unless the number has been used by multiple people to ask the operator; in that case, choose a waiting message by ID. A wrapped agent whose answers are checked and that sends a refused reply by number gets a second turn instead of the wrapper stopping.

- **An undone delivery now says where it put the rejected delivery file (#1151).** When a delivery is undone, the lane becomes active again. If a finished delivery file was set aside, the command and lane status name its place. If the file cannot be checked, the command stops so you can try again. When another lane was waiting during the undone delivery, its next delivery is refused once and its finished delivery file is also set aside. Run its delivery again to make the file again. An earlier file set aside by recovery stays where it was, although the new recovery note replaces the old one.

- **Invalid epoch barriers stop action checks:** `check --epoch` now names a barrier that cannot be validated and asks you to repair it or create a replacement before removing it. (#1156) If signing is switched on later, an older unsigned barrier stops epoch checks until a new barrier is bumped and the invalid one is pruned; requests made before the new barrier must be asked again. The 0.108.0 note for #1155 said that a file rejected only for its team, signature or unknown kind does not stop a check yet. That stays true for a file that is not a barrier (run `agenttalk doctor` to find it), but an invalid barrier now stops `check --epoch`.

- **Recovery keeps a finished delivery when its evidence cannot be read (#1158).** If a delivery file or its verification data cannot be checked, recovery stops and names the problem instead of setting the delivery aside. Restore access before retrying; if the integrity secret is missing, restore it from a backup. A new secret cannot validate old deliveries.

- **Lane clean-up no longer treats live lanes as gone when the file that lists the lanes cannot be read (#1159).** Clean-up and recovery now stop and report the problem instead of treating the lanes as missing. If the list file is absent, it still means there are no lanes. Lane status now reports an unreadable delivery file as unknown.

- **A damaged barrier now holds lanes back (#1186).** `lane check` and `lane deliver` ignored a barrier file that could not be validated, so work from before the barrier could still be delivered. They now stop with `epoch_unreadable`, name the file and say what to do, by the same rule as `check --epoch`: a message file that cannot be read at all also stops them, because it may be a barrier. `lane status` marks the active lanes; its exit code and JSON output do not change.

- **Operator questions now show the relay command in sync and, for the operator's contact, in wrapped turns.** Use it to send the operator's answer with its audit details. A wrapped turn shows it only to the operator's contact and only while the relay accepts that exact question; group and role messages and every other agent keep the ordinary reply command. The command names the question the turn is about, so when one request has two open questions, the answer goes to the right one and the other stays open; if that question's id is not safe to put in a command line, the turn explains the steps in words and shows no command. A question answered or withdrawn before the turn says so in the turn. (#1193)

- **Codex agents whose answers are not checked retry a failed operator relay.** When the single `relay operator-answer` command printed in the turn reports that the question was already answered or withdrawn, the turn finishes. Checked agents continue to answer through their fixed reply. (#1193)

- **A question waiting for you usually no longer counts toward stopping an agent.** When agenttalk is set to make sure an agent answers every question, three unanswered ones in a row stop that agent. A question that your contact agent is holding for you normally no longer counts toward those three. When two questions share one request number, only the first gets this exception; an unanswered later question can count toward the limit. An excepted question still gets two turns and is then set aside with the reason "waiting for the operator". It stays on your list, and your answer still reaches the person who asked.

- **An operator answer given before the operator's contact gets its turn is no longer answered a second time (#1202).** Operator answers now name the question they answer. For an agent whose answers are checked, this lets the check see an answer that was already given and skip the turn that could send a second one. An agent whose answers are not checked still gets the turn, which now says the question is already answered. The relay still checks that the question is waiting and stamps the answer. Dashboard answers use the same question link; the asking lead still receives the operator's answer as an incoming message.

- **Stopped-agent notices:** When the operator's contact stops, a single other lead now receives the warning. If no available lead can be chosen, a stop warning remains waiting and the hold stays visible; warnings about an agent that cannot start or is parked are not kept for retry.

- **The supervisor no longer prepares a temporary reviewer in another lane's folder (#1206).** A lane record names
  its lane inside, and that name must match the name it is saved under; if they differ, or the name is empty or not
  text, the record may be a copy of another lane's record and point at that lane's folder. Since #834 every lane
  command refuses such a record, and now the supervisor does too: its list of lane folders leaves the record out and
  says why once, and a queued temporary reviewer for that lane is refused before the reviewer is added, sent its
  review request or started. The request is closed as denied with the reason recorded, like every other refused lane
  launch, and the record is not changed. A record from an older version, with no lane name inside at all, still
  starts in the supervisor as before, but only when its branch is exactly `lane/<the lane's name>` and its folder
  belongs to no other lane. A branch that is missing, empty, not text or any other name, or a folder that another
  lane holds, makes it a possible copy, and it is refused in the same way. `wrap --lane-id` is unchanged: as in 0.108.0, it
  refuses a record whose lane name is missing or does not match. Before, the seat's own start caught the mismatch,
  but only after the reviewer had been added and sent its request.

- **Another agent's question under the same number is no longer mistaken for a question asked back (#1234).** Before, when Carol had asked Dave a question and Alice then asked Carol something under the same number, agenttalk took Alice's question for a question asked back about Carol's own: Carol was never shown that she owed Alice an answer, and once Carol's question was answered or withdrawn, Alice's request could look finished. Now a question counts as asked back only when its sender received the asker's own question before, so Alice's question waits for Carol's answer like any new one; and on the operator's card, an answer to the explanation clears the question. Nothing to do.

- **Damaged-message advice keeps cancelled work blocked (#1241).** Doctor, cleanup, the guides and the agent skills now say to repair the file if possible, or have the lead set a new barrier before moving invalid files aside. A damaged file may be a cancellation, so an epoch check uses the barrier to keep old work from looking current again.

- **Backups now copy every included file except messages, which can still be linked (#1243).** Before this, a backup shared most files with the live project instead of copying them (a hard link: one file under two names). A file that was later edited in place, such as `config.json` or `supervisor.json` edited by hand or by a tool, or a log that agenttalk adds lines to, such as `knowledge/lesson-exposures.jsonl`, then changed inside the backup too, and its check code in the backup's list no longer matched. Now only the messages are shared, because agenttalk writes each message once and never changes it; every other file is copied, also a file the backup does not know. The `mode:` line counts the other files, which are copied, not linked, for example `hardlink (150 other files copied, not linked)`, and `hardlink_used` in `--json` is now practically always false, because it means every file was linked. Copying takes a little longer: on a store with 20,000 messages and 3,000 other files (220 MB) the backup kept new messages waiting about 2 seconds longer (it held the message lock for 29.96 s instead of 27.94 s, median of 5 runs). Nothing to do. The one rule is `store.is_copy_only_backup_path`; see docs/BACKUP.md. The backup guide now warns that settings, read positions and health files can be copied half-written while other programs are writing them; the backup's check codes can still match. Stopping the other writers first, as the upgrade steps do, prevents such a new half-written copy, if the files were whole before. It cannot repair a file that was already damaged before the backup started: that file is copied as it is. The check codes prove that the backup holds exactly the bytes that were copied, not that those files are healthy. A message can change inside a finished backup only when a person or a tool changes it in place, and messages are shared with the live project only when the messages folder is a plain folder and the disk supports it.

- **agenttalk now warns when a signed project seems to have been moved or copied (#1249).** With signing on, every message carries a signature tied to the project's folder. In another folder agenttalk does not recognise those signatures, and the old messages could seem to be gone, without a word about why. Before, `doctor` called signing that had gone off "ok", and `status` and `doctor` suggested setting the refused messages aside with `prune --invalid`, which would have put the whole history away. Now `doctor` and `status` say that the project was probably moved or copied, and that you can see the messages again by using the project from its original folder, with its key, for example by restoring its backup there. They no longer suggest setting those messages aside. `doctor` also warns when signing is off here but stored messages carry signatures from another folder, and `hmac-init` says that turning signing on would hide those earlier messages. The only sign of a move is what the message files say about themselves, and anyone who can write them can fake that, so this is a warning and never stops anything. `threads`, `sync`, how messages are read and checked, and which key is used stay as they were. A project that was never moved prints exactly what it printed before. Nothing to do; until a signed project can be moved safely, restore a backup into its original folder.

- **Know when a message was not sent.** If another program is using the message store, a failed single-message send now says nothing was sent and you can try again in a minute. Partial group sends say which copies were sent and how to handle the rest.

- **Keep dashboard answers with the question shown.** Each operator question has its own card and draft. If the question changes before an answer is sent, the dashboard refuses it and keeps the draft available to copy or discard. A draft whose question card is gone stays on screen so you can copy its text, but it is hidden while either list cannot be loaded. A missing card does not prove that the question is closed, so discarding the text asks once more: "This question may still be open. Discard the text?"

  Answers queued before the upgrade without a question ID are not sent; their text is shown so you can answer again.

- **The lead's chat on the dashboard now reads the operator mark on a question the same way as the list of open decisions (#1256).** An agent can mark a question for the operator with the value true or with the text "true" in any letter case. The list of open decisions accepted every form, but the chat beside it showed the question only when the mark was exactly the lower-case text "true". Before, a question marked in another form appeared as an open decision but was missing from the conversation, so someone who read only the chat did not see that a decision was waiting. Now the chat reads the mark the same way as the list. The chat shows such a marked question when its request number starts with "esc-" or is the chat's own number (the one number under which the operator and the lead write to each other in the chat); a question under any other request number still appears only in the list of open decisions, as before. Like every message in the chat, the question is shown only while it is among the chat's latest 100 messages. Nothing to do.

- **A Codex agent whose answers are checked usually no longer stops after one refused reply or send (#1257).** Before this, a small mistake such as a mistyped request number, an unknown recipient or an empty text made the wrapper of such an agent stop with "captured operation retry is not durably reserved" after the first turn; the agent stayed silent until it was started again. Now that turn counts as an ordinary failed turn: it is recorded, the agent gets its usual second turn and is told which command was refused and why, in a fixed sentence per kind of mistake (an unknown request number, an unknown recipient, an empty text, a `--meta` value that is not `key=value`, or a reply that names only the request number when two or more questions for the operator are open under it). It never sees the command's own error message, because that message can repeat what the agent typed, such as part of its answer. And if that turn fails too, the existing limit gives the question up in the open instead of answering it. The reason is given only when the agent's adapter reports the command and its result. A Codex turn that starts a new conversation does. Two cases do not yet: a Codex turn that continued an earlier conversation and failed, and every Claude turn, because the Claude adapter reports neither the command nor its exit status. In those cases the wrapper does not learn which command was refused, so the agent is not told the reason and the turn keeps the existing handling (#1267). This applies only when the turn really ran a reply or send that agenttalk refused for one of those mistakes before saving anything; the wrapper reads that from the command's real exit status and the start of its own output, so text inside the output cannot imitate it. It also counts only when the recorded line is exactly one agenttalk command, for example the form the agenttalk skills give for Linux and macOS, `"$AGENTTALK_PY" -m agenttalk reply ...`, or a command that the agent's tool recorded as a plain list of words, which no shell reads; a line that first changes folder or runs another command keeps the existing handling, as in 0.108.0. Everything else keeps its existing handling: a turn that failed for another reason, such as an outage at the model provider; a reply or send that failed for a reason agenttalk does not recognise as such a mistake, such as a full disk; and a saved, damaged or possibly already sent answer. Agents without answer checking keep their current behaviour. If the saved record of a refusal is damaged (a field holds something other than text), it is left out and the agent gets its next turn without the reason. Nothing to do.

- **An agent whose answers are checked now waits when its usage allowance runs out, instead of stopping (#1258).** Before this, when such an agent ran out of allowance on a question it had to answer (Codex's own sentence that its usage limit is reached, or Claude's five-hour limit), its wrapper stopped with "captured operation retry is not durably reserved". After the first restart the wrapper tried once more when one of the question's two paid turns was left; if the allowance was still gone, that try met the limit too and the wrapper stopped again. After the next restart the question was marked as failed without being tried again, and the person who asked got no answer. Now the question stays open and unread, and the wrapper uses the wait that agents without answer checking already have: the lead is told that the agent is waiting; for Codex the wrapper tries again after 15, 30 and then 60 minutes, normally no sooner, including after a restart when the wait was saved; for Claude it tries again at the reset time Claude stated, and once after every restart, which is the only way out when Claude gave no usable reset time. When the allowance is back, the question is answered once. A turn that met the limit is not counted against the agent's two paid turns for that question when nothing came of it: the answer is not in the message log, no answer was saved for sending, and no send was seen. Such a turn is set back and used again, so the count of paid turns never goes down and never goes up for it. This needs the file that keeps the paid-turn counts: while another program, such as a virus scanner or a backup, holds that file, a turn that met the limit cannot be set back and stays counted, and the wrapper start that cannot read the file stops with an error, as before this change. The question can then use both of its paid turns, and when both are used it fails without an answer, as before this change. An answer the turn had written but not sent yet is kept and sent later. One thing can repeat: work the agent did in a turn before it met the limit, such as another message it sent, can happen again after the wait. Messages without answer checking accept the same today. A stop request during the wait still stands the agent down without another turn, and a question that is answered or withdrawn during the wait ends without another turn. If both paid turns were really used, the question gives up in the open as before. A reply that was already saved for sending but is damaged, or whose text is gone, keeps its current handling at the limit too: the wrapper stops before anything else is sent, and the question stays open and unread. Another program, such as a virus scanner or a backup, can hold the small helper file in which the wrapper keeps a saved wait. That file only serves the waiting; it never decides whether a question gets its turn. If it cannot be written when a turn starts, the turn starts anyway, as before this change; if the file is free before the limit comes back, no wait is written and a restart tries again at once; if it cannot be written after a turn that met the limit, the wrapper keeps that wait in memory and goes on. What this costs: while the file is held, a saved wait can be cut short by one early try, and a try that meets the limit then keeps its wait only in memory, so a restart before the file is free can bring one more early try; nothing is lost, and no paid turn is used unless the file with the paid-turn counts is held as well. Claude reporting that it is overloaded keeps its current handling, unless it comes with a server error number (see the note for #1260). Nothing to do.

- **Checked Claude agents wait through provider outages that report a server error.** When the provider answers with a server error number from 500 to 599, questions stay waiting while the provider recovers. The first new try comes after 15 minutes, and the lead is told if the outage continues. If waiting is switched off, the program stops at such an outage as before and has to be started again. Other provider failures, Codex's included, are handled as before.

- **With message signing on, the note that a failed message was dealt with is recognised (#1261).** A failed message is one that agenttalk gave up on (a dead letter). The note telling an agent it was dealt with was not recognised in a project that signs its messages, so an agent that still failed could turn the note into a new failed message and send more alerts. The signature fields are now left out of the comparison; everything else must still match the saved decision exactly. Nothing to do.

- **The lead now logs a long wait to renew its hold on the mailbox (#1262).** Before, messages could sit unanswered
  while the lead kept trying without leaving a record of the delay. If the lock is still busy on the sixth try,
  the lead logs one warning and keeps trying. The busy status clears when the lead can continue.

- **A one-time agent still gets a warning when it retries an interrupted turn (#1264).** Before, if agenttalk could
  neither verify its unfinished reply nor move it aside on the first try, it could miss the warning and repeat work.
  Now it still gets the reminder to check what it already did. The reminder names the saved reply only when
  agenttalk can verify it.

- **Failed continued Codex turns keep their send details.** When a continued conversation fails, the wrapper remembers whether the agent tried to send a message and what happened, making the failure easier to handle.

- **A message that gave up waiting now names the right reason on Windows** (#1268). With Python 3.10 to 3.12,
  an answer stopped by its time limit could instead say that nothing had moved for 20 seconds. It now says it
  stopped at the time limit. Nothing was lost either way, and no wait is longer than before.

- **`doctor` now warns about an agent stuck waiting for a busy lock (#1270).** Before, it only reported that the
  agent was alive. Once the wrapper has reported the wait for 30 seconds, `doctor` names the agent, how long, and
  the lock when the wrapper reports its name (today: a lead waiting to renew its hold on the mailbox).

- **After a damaged reset marker, `doctor`, `check` and the lane commands now give the same steps, in the safe order (#1271).** A reset marker (a barrier) tells every agent that older orders no longer count. When a message file may be a damaged marker, these commands now all say the same thing, one step per line. First, if the project may have been moved or copied, stop and keep the messages. Second, if another program holds a file open, close it and look again with `agenttalk doctor`; otherwise try to repair or restore the damaged file. When `doctor` lists no invalid message file, nothing else is needed. Third, if that is not possible: always set a new marker first. If that fails, stop there. If it worked, set the damaged files aside and ask again for work that is still wanted. Before, `doctor` suggested only setting the files aside, and whoever followed it could see an old order count as current again. Exit codes stay the same, and no command stops in more or fewer cases than before. Nothing to do.

- **Backups now include linked message and archive folders.** The saved copy has normal folders where those links were. A backup that used to report success may now be refused if another symbolic link to a folder is present anywhere inside the project's `.agenttalk` folder, or if a link is broken, also a broken link to a single file (see #1286 for what to do in each case). A working Windows junction is followed and copied, not refused. (#1272)

- **Clean-up keeps a conversation together when it cannot read a message (#1276).** A locked file could leave a
  finished task looking unanswered because only the answer went to the archive. Clean-up now says how many
  conversations it kept, archives the others and tries again next time.

- **`agenttalk serve --enable-actions` no longer says it is serving a read-only page (#1277).** With that option the page can send messages and queue actions, and the line in the terminal now says that actions are switched on. Without the option the line is as before. Nothing to do.

- **A wrapped agent's final report is no longer dropped after a question during the work (#1280).** An agent can
  ask a question, send a note, report progress or accept a task and still send its final report. If it sends a plain
  message without linking it as a reply and also writes a final report, the requester may receive both.
  The reply command an agent is shown for a task now marks the task done. A reply without that mark leaves the task
  open, so a saved final report is sent even if it has the same text. Once a task has a final answer, a different
  saved report stays on disk with a note saying it was superseded; it is not
  sent as another final answer.

- **A successful retry can now settle an earlier failed send in the same Codex turn (#1282).** If the agent repeats the exact same line and it succeeds, the agent can finish without repeating its work. This also applies to replies and escalations. It works only when the wrapper can recognize the line as one single agenttalk command. On Windows, Codex records the line through PowerShell. Recognized forms, in PowerShell 7 or in Windows PowerShell, include running agenttalk directly or through Python, including with the interpreter in the `AGENTTALK_PY` environment variable, written as `& "$env:AGENTTALK_PY"`, or without the quotes as `& $env:AGENTTALK_PY` or `& ${env:AGENTTALK_PY}` (#1299). One `2>&1` at the end only joins the two outputs, so such a line is still one command. A line run by bash or sh, directly or as `bash -lc '...'`, is recognized too, written as `agenttalk ...` or `"$AGENTTALK_PY" -m agenttalk ...`, and so is a command given as a list of parts when the same parts are repeated exactly. A line with two commands; in a bash or sh line, any other redirection or a `$` or backtick outside single quotes; a list of parts that only reads the same when joined; a line that differs in even one letter; and any form the wrapper cannot judge do not settle the failure. PowerShell reports only how the last command on a line ended, so this keeps an earlier refusal or a check that said stop from being overlooked. Other failures and setup blocks still count: a send held because of a setup problem, such as agenttalk missing from the agent's Python, stays held. Changing a file or variable can change who receives the message or what they get, even when the line is identical. Claude is unchanged.

- **Printed replies:** The suggested reply to a question or task now names that message, so it reaches the right person when several people share a request number.

- **For an agent whose answers are checked: if a reply fails before it is saved, the agent can now try again, also when that turn was cut off.** If both
  tries fail, the person waiting can check that delivery failed. A first reply that was still on its way when the turn was
  cut off can arrive as a second answer. **The provider's usage allowance no longer fails a question:** if it stops the last try and no answer was saved, the agent waits for
  the allowance and tries again. If the stopped try had sent another message, it gets one such extra try, once, and that
  message may be sent twice (three times if every try sent it). A Claude agent cannot yet tell whether it sent something, so its messages can repeat
  after every wait. Claude agents are not covered by the failed-send change yet. ([#1285](https://github.com/zoolok17/agenttalk/issues/1285))

- **A backup stopped by a broken link now names the link and says what to do.** Before this, on Windows a folder link (a junction) whose folder was gone, for example on a disk that is not plugged in, made `agenttalk backup` try three times and then say that the store kept changing and that you should run the backup again, which could never help; a junction that looped ended with a raw Windows error. The first message did not name the link. Now the message names the link inside the store. For a link to a folder it says to replace the link with a normal folder before retrying, or to save that folder separately. For a broken link it says that the link points nowhere, and for a looping one that it loops back on itself; for both it says to put back the file or folder it pointed to, to replace the link with a normal copy of it, or to remove the link if nothing is left to copy. For a link that cannot be read, for example because you may not read what it points to, it says so and asks you to check that you may read the link and what it points to; it does not call such a link broken. On a disk that tells upper and lower case apart (Linux), a working link spelled `Messages` with no real `messages` folder gets the folder advice, not the broken-link advice. What is refused and the exit code stay the same (see the entry for #1272), no backup is made in these cases, and the project is not changed. Nothing to do. (#1286)

- **On Windows, a Codex agent's refused command is now recognised.** An agent whose answers are checked is now told why its command was refused. An agent whose answers are not checked no longer gets an extra turn when the question it relays an answer to was already answered or withdrawn. This applies when the recorded line contains exactly one agenttalk call; a line with multiple commands is not treated as a known refusal (#1288).

- **Cleaning up old messages no longer stores a message twice (#1290).** If a clean-up stops halfway, or a
  message file cannot be removed, running it again does not add a second copy to the archive. The error now says
  which message it was and which step failed. Copies that are already there stay; you can delete them by hand in the
  folder `.agenttalk/archived/compacted`.

- **An agent's program no longer ends when it cannot put a failed message aside.** After too many failed
  tries, agenttalk moves a message out of the way so the agent can go on. If the shared store was busy just
  then, or the message file was in use, the whole program could stop. Now it waits and tries again, without
  spending another model turn. The message stays first in line until it has been put aside, and the
  program's own error output says what is wrong. If a write fails after the message was already moved (a full
  disk), the program still stops; the next start finishes the move, oldest first. Only a move that was cut short
  is finished this way: older set-aside messages are left alone, also after a reset or a restored backup,
  and also an older copy of the very same message that already lies in the folder. If that
  next start cannot finish it, agenttalk names the message and goes on, and tries again at a later start. A disk that is full while a failed turn is being recorded
  can still stop the program
  ([#1294](https://github.com/zoolok17/agenttalk/issues/1294)).

- **A late reply from an earlier attempt no longer becomes a second answer (#1295).** Before: an agent's attempt could fail while its reply command was still running; agenttalk gave the question a second attempt, both commands sent, and the asker got two answers. Now the first answer that agenttalk counts as the answer closes the question, whichever attempt it comes from. The other attempt is told when the question was answered and by which message, and nothing more is sent; the question then counts as answered, not as failed. An answer is never refused unless another attempt's answer is already there. A question asked back, and a reply typed without the attempt's number, work as before. Two limits, both as before: when agenttalk cannot read its record of attempts at that moment, or finds it damaged, or when the first answer was already moved out of the message folder, both answers still go out.

- **`agenttalk compact` no longer gives advice about a damaged reset marker that can bring old work back.** It now
  shows the same steps as `doctor` and `check`: see first whether the project was moved, then repair, and
  otherwise set a new marker before the damaged file is set aside. While a marker is damaged it no longer says
  "nothing to do", and when it could not check the markers it says so and points to `doctor`. What it keeps and
  archives is unchanged. The manuals and skills now say to set invalid files aside only when the steps `doctor`
  shows tell you to ([#1298](https://github.com/zoolok17/agenttalk/issues/1298)).

- **A failure after a message was already sent is no longer read as "nothing was sent".** The wrapper now recognises a refused command by the opening words the command itself prints, not by a word anywhere in its output, and knows more of today's refusals. It says so only when the line was surely one command, also for Codex on Windows; a line with a second command, or with `;`, `|`, `&`, `<` or `>` in it on other systems, is treated as an unknown failure. A single `2>&1` at the end of the line does not count. ([#1299](https://github.com/zoolok17/agenttalk/issues/1299))

- **A saved report is no longer deleted when its turn has to be run again (#1302).** If the wrapper is stopped, or
  the turn fails, before a saved report is sent, the next try first renames it to a file ending in `.earlier.md` next
  to the other reply drafts. It is not sent from there, and nothing removes it. For an agent whose answers are not
  checked, every later try of the same message also says where the file is, but only if the try that wrote it ran to
  its end, or was stopped by the provider (a usage limit; for Claude also an outage). After a try that failed, was cut
  off or was killed with the program, the file is kept and not mentioned. If the file cannot be renamed, it is removed
  as before, so that the new answer is not lost, and the wrapper's log names it.

- **A test for stopping hung agents no longer fails just because the machine is busy (#1303).** It starts a second
  program first, and that start now has its own 60-second limit. The 5 seconds for the watchdog begin when the program
  under test is started. This changes a test only.

- **Open work stays during clean-up:** When several pieces of work share a request number, clean-up now keeps their messages while any of the work is still open. Finished work can be archived when it is safe to do so. If the same request is sent more than once, one answer finishes all the copies sent before that answer.

- **A finished report is no longer deleted when agenttalk gives up on the answer (#1307).** This is about agents
  whose answers are checked. Each try saves its report in its own file, and the file of the last try was removed when
  the question was recorded as not delivered. Now a report file is removed only when the answer went out. When you
  wait on a question that was not delivered (`agenttalk wait --to-request`), the notice lists each report file of it
  that is still there, so you can open it. agenttalk never sends these files and never removes them, so they stay until
  you delete them. A try made after a used-up allowance can still write over the earlier report.

- **A half-saved answer no longer leaves an agent stuck for good (#1310).** This is about agents whose answers are
  checked. If agenttalk had noted that an answer was on its way, but the answer never arrived and every new try failed,
  the agent stopped handling its messages and nobody was told. Now, when agenttalk can show that nothing was sent, it
  records the question as not delivered, tells the person who asked where the report is, and goes on with the next
  message. It sends nothing itself. A question that stays blocked is also let go when the answer turns up after all or
  when the person who asked withdraws it. Each time the agent's program starts, it also looks once more at a question
  that is still blocked, so one blocked before this upgrade, or by a problem that has since passed, is settled then.
  A copy of the answer counts as answered, also when a clean-up, a reset or quarantine has moved it. It stays blocked
  when agenttalk cannot tell, for example because a folder or file cannot be read. An answer that somebody sends by
  hand does not count as the agent's: the person who asked is still told the question was not delivered, and that
  notice gives the number of the message that did arrive. One case cannot be seen: if the answer did go out, agenttalk
  stopped before noting it, and someone then deleted the message outright, the person who asked is told it was not
  delivered.

- **A damaged dashboard request that another program keeps open no longer fills the disk.** Every 15 seconds
  agenttalk made one more copy of it. Now a move that is refused leaves nothing behind, the supervisor names the
  file once, and `doctor` mentions the folder where damaged requests are put. `prune --invalid` and
  `dead-letter purge` no longer leave an extra copy either, when a file is held open
  ([#1311](https://github.com/zoolok17/agenttalk/issues/1311)).

- **`reset` no longer leaves a session half deleted.** When another program had one message file open, `reset` stopped
  halfway: part of the old session was deleted and the rest stayed. Now what was already moved is put back, and the error names
  the file in use, or only its folder when agenttalk cannot tell which file it is; close that program and run the
  same command again. If something could not be put back, the error names it: nothing is deleted then, and
  starting an agent finishes the reset and keeps the old session in the archive. A stopped reset (by a killed program or a power cut) is finished when the next agent starts,
  and `doctor` says so until then. Another `reset` finishes it too, but also ends the session that runs then. A
  stopped reset that had not reached the new session yet
  keeps everything in the archive when it is finished
  ([#1312](https://github.com/zoolok17/agenttalk/issues/1312)).
  A stopped reset only deletes when the new session had already been saved; then starting an agent
  deletes what a plain reset was asked to delete. In every other case the old messages are kept.

- **A sent answer is no longer sent again after its message was moved (#1313).** This is about agents whose answers are
  checked. If the answer went out but agenttalk could not write that down, its automatic new try looked only among the
  current messages. When the answer had meanwhile been archived, set aside or quarantined, or its file could not be
  read, the person who asked got it a second time. Now every one of those places is searched first. A copy found counts
  as sent. If something cannot be read, nothing is sent and the warning names the file or folder. What stays: if someone
  deleted the message outright before agenttalk wrote down that it was sent, it can still be sent again.

- **An agent that is stopped at one question is now shown as needing a person.** Before, it looked healthy:
  nothing on the screen said that it had stopped. `agenttalk attention` and the dashboard now name the agent,
  the question and who asked it, the reason, and the file or folder that could not be read; the overview shows
  the agent and the question. `agenttalk commit-gate status` counts the question as still open, and
  `agenttalk doctor` names it. No message is sent, and the entry goes away by itself once the question is
  released, or once the agent has moved past it (for example in a run with the commit gate switched off). One limit: if the whole quarantine folder cannot be read, `status` and `doctor` still stop with an
  error naming that folder; use `attention` then. (#1314)

- **An answer by the request number alone no longer goes to the wrong question when one agent has two open (#1319,
  #1320).** One agent can ask two questions under the same request number before the first is answered. Before: an
  answer with only that number could go to the first question without a word, even when it was meant for the newer
  one. Now `reply` and `relay operator-answer` send nothing in that case. They print one complete command per open
  question, with that question's message id, ready to copy. For `reply` this also holds for two different ordinary
  questions, and for an ordinary question followed by one for the operator. When only one question was asked, the
  number alone still works. An ordinary question sent again with the same subject and text counts as one question,
  and a question that an agent sends as its reply to you is not counted beside the question it answers. Two
  questions for the operator always count as two, because each has its own card on the dashboard. In three cases
  `reply` with the number alone still goes where it went before, which may not be the question you mean: you
  answered the first of two questions by its message id (it goes to that first one again); the agent asked the same
  question again after your answer and then a new one (it goes to the repeated one); the agent sent you two
  questions as replies (it goes to the first of them). To be sure, answer with `reply --to-id` and the message id.
  Nothing to do.

- **An agent no longer stays stopped for good after a short problem with the disk (#1327).** This is about agents
  whose answers are checked. After sending an answer, such an agent records how far it has read. If that could not be
  saved, for example because the disk was full or another program held the file, the agent stopped handling messages,
  also after the problem had gone, and nobody was told. With a full disk, and sometimes with a held file, every other
  checked agent of the project stopped with it. Now the agent tries once more each time its program starts: if saving works, it goes on with the next
  message. The answer is not sent again. The other agents are no longer stopped by it. Until then `agenttalk
  attention`, the overview, the dashboard, `commit-gate status` and `doctor` show the agent as stopped at that question
  and say what to do: free the disk or close the program that holds the file, then start the agent again. Agents that
  are already stuck from this are repaired when one is next started after the upgrade. One limit: when the message the
  agent stopped at was not a question, only `commit-gate status` gives the reason; `doctor` just shows the agent as
  blocked.

- **A refused sign-in or an early "too many requests" message no longer stops an agent (#1329).** This is about agents whose answers are checked. A Claude sign-in that the provider refuses (it answers with error number 401, or with 403 and says that the sign-in is the reason), or a "too many requests" message before the model program starts, used to stop the agent's program or to mark its waiting questions "not delivered". The long-running agent program now waits and tries again after 15, then 30, then every 60 minutes, its questions stay waiting, and the lead is told. What to do: for a refused sign-in, sign in again. The next try can then be up to 60 minutes away; to try at once, stop the agent and start it once with `AGENTTALK_STOP_RETRIES_AT_LIMIT=0`, then start it normally again after it has answered. With waiting switched off, the program stops. Sign in first, then start it again: each start while the provider still refuses uses one of a question's two tries, and the next start marks it not delivered. An agent whose answers are not checked now also holds a message longer before giving it up after a refused sign-in. A Codex sign-in refusal is handled as before.

- **A command or an agent's program no longer ends because a leftover copy of a lock file could not be deleted
  (#1334).** agenttalk uses small lock files so that two programs do not write the same data at once. To give one back,
  it first moves the file aside and then deletes that copy. Before: if the computer refused the deletion even once, for
  example because a virus scanner was reading the file or the project is on a shared folder, the command or the agent's
  program ended with an error, although the lock had been given back. Now it writes one warning that names the copy,
  and goes on. A copy left after a lock was given back does no harm and can be deleted later. One case can still end with
  an error, as before: agenttalk is creating a file that must not overwrite another one (it takes a lock, or it saves a
  launch request or a delivery record), and the computer refuses the deletion for longer than about 0.2 seconds. A new file
  that still has two names is not safe to use.

- **The commands that agenttalk prints for an answer can be copied as they stand (#1335).** When a request number
  could mean more than one question, agenttalk prints one command per question. When different agents asked, the name
  of each stands on its own line above the command. So a copied line holds only the command; add your answer to it.
  The dashboard shows the same text. When an agent's own program had given the refused answer a number for its try
  (`--operation-nonce`), each printed command carries that number too, so the answer counts for that try and the
  agent is not asked to answer again. Nothing to do.

- **`agenttalk doctor` no longer takes hours on a project with large task folders (#1336).** Before: `doctor` went
  through everything inside each old task folder of the scratch folder (the folder where agents do their temporary
  work) and used very little of what it found. One team stopped it after 2 hours and 20 minutes. Now it does not go
  into those folders: on that team's project this check took 26 seconds, on ours 55 seconds. It still reports
  checkouts and leftover folders outside the scratch folder, and it says when the scratch folder or a task folder in
  it cannot be opened; for a recently used task folder that warning is new. One thing is now reported only by the
  command `agenttalk janitor`, which works as before: a problem deeper inside an old task folder, such as a
  subfolder that cannot be opened or another project's Git copy kept there. One limit: `doctor` still goes through
  old test folders in the computer's temporary folder, which can take a minute.

- **A message text saved in another encoding is now refused in plain words (#1337).** An encoding is the way letters
  are stored in a file; agenttalk reads UTF-8. Before: piped text that was not UTF-8 when it reached agenttalk was
  refused with words about "standard input", and a file given with `--file` in another encoding ended with a Python
  message about a "codec" and a "byte". Now both say that the text is not UTF-8, that nothing was sent, and what to
  do; for a file the message names it. What you do: save the text as UTF-8 and pass `--file <path>`.

## [0.108.0] - 2026-12-24

### Added

- **Lesson search can signal unreviewed matches without showing their text (#1023).** A fixed
  hint gives the count and how to read the lessons deliberately. Leads also see a count of
  eligible lessons unverified for more than a day in `lead-routine status`.
- **A project-setup wizard for an existing project (first part, #1058).** Before, your assistant had no fixed way to learn how your code is organised, and a team's seats started with nothing of your project. Now you can ask your assistant to run the project-setup wizard. It tells you first that the AI assistant you use, and the company behind it, reads your code under its own terms, and that agenttalk publishes nothing. It then reads the project without building or running it, writes a short map of how the code is organised today, and has a second reader check the map against the code. You confirm, correct or drop each row; agents then write new code to fit the confirmed rows and do not rearrange old code because of the map. Every map also says who may see or change what, where input is checked and where a change to stored data begins and ends, and any change that adds a way to reach data must say who may use it and show one allowed and one refused case. If you have a team, the assistant then puts the project into each builder's and the reviewer's folder, keeping the team's rules next to the project's own, and a repeat run changes nothing. A seat in a strict mode, or one whose mode cannot be confirmed, is left to the manual route. This part covers existing projects; the next entry covers new ones. Technical details: `docs/PROJECT-SETUP-WIZARD.md` (marked PowerShell blocks for the hand-over, the target-rules record and the confirm check, and the templates); one added line in the lead set-up brief's hand-over guide; the project-profile reference and the `craft-code`, `review-code` and `definition-of-done` skills gain the X rows and the `access:` handoff line; the page ships in the wheel and both lead skills name it; no product code changed.
- **The project-setup wizard now starts a new project too (second part, #1058).** Before, it only helped with a project you already had. Now you can ask your assistant to run the project-setup wizard for an empty folder. It asks six groups of questions, each with a proposed answer: the technology, how the code is grouped, one program or several, who must be able to read the code, which checking tools to use, and how tests are written. It shows you the smaller set of checks it can set up (format, structure rules and tests) and asks about it on its own, because saying "accept all defaults" does not answer it; if you keep the full set you get the map without a starter. Only after you confirm the map does it write a small working Java starter that passes its own checks, and a test proves that a class which breaks a structure rule really makes the build fail for that rule. A choice the starter does not support, such as Python or Gradle, gets the map and your choices, no starter, and a plain sentence saying nothing was substituted. If you have a team, every seat then receives the starter. Your own Maven folder is not used or changed. Technical details: `docs/PROJECT-SETUP-WIZARD.md`, sections 10 and 11 (marked blocks `new-project`, `starter-java`, `starter-check` and the `template-choices` record); needs a JDK 17 or newer, Maven and PowerShell 7; no product code changed.

### Changed

- **Upgrade every agent and program of a project at once, and never use an older version on a project that 0.108.0 has opened.** 0.107.0 can still deliver cancelled group work and accept its answer. To go back, follow "Roll a runtime or release back" in `docs/OPERATIONS.md`: restore the backup made before the upgrade into the same folder; what was written since then is lost. After upgrading, preview the skill updates with `agenttalk install-skills --dry-run --force`, back up any local edits you want to keep, run `agenttalk install-skills --force`, and start a new session.

- **Pull requests test one Python version instead of four (#1103).** Code changes run the tests once on Python 3.14 on Linux,
  Windows and macOS, from source; the installable package is still built and checked, but the tests are not run a second time against it. Master and scheduled runs test
  Python 3.10 through 3.14. A failure specific to 3.10–3.13 now shows up on master after merge.

- **Lesson lookup guidance now distinguishes hints from findings (#1023).** The wrapper's turn text and both listen skills say a hint is not a finding, so one retry remains available, and ask for a trial self-report line; `knowledge.unverified_lessons=hidden` opts out of hints, mixed search JSON may add `unverified_count`, and lead-routine status JSON may add `unverified_lessons_over_day`.

- **Windows gate jobs have more room to finish (#1070).** Each package mode now runs in five
  groups, while new test files automatically join group B. The gate checks that all groups
  together cover the suite and that every part reports evidence.

- **A broadcast member's reply answers the broadcaster's newest message (#1031, #1067).** When one active group send has its own number, a reply by number goes to the sender's newest message to you, even after another member's side note. If requests share a number, or the group send was cancelled or replaced, your reply can go to someone else.

- **Pull requests that change code now use seven test jobs instead of fourteen.** This concerns people who contribute code. A pull request is a proposed change. Linux, Windows and macOS each run all the tests once, from the program's source files. Each system also builds the installable package, installs it, compares its files and reads back a sample lesson. Before, each system also ran all the tests a second time against that package. A fault that shows only in the package may now first appear after the change is merged. The main version, the scheduled runs and runs started by hand still test both ways. Nothing to do.

- **When the output of `drain` or `recv --ack` goes to a file or another program, agenttalk now also says how many messages it marked as read, which were the first and last, and how to read them again (#37).** `drain` and `recv --ack` print a receipt on standard error, including with `--quiet`, with a command to read those messages again; `wait` prints no receipt. The instructions for leads and listening agents have changed.

- **When several agents answer at the same moment, an answer now waits for its turn instead of giving up after 10 seconds (#171).** It goes on waiting while other answers get through, for up to 60 seconds, and stops after 20 seconds in which nothing moves, as a send already does. If agenttalk repeats a saved answer in a process that has a time limit, the waiting ends before that limit, and an answer that did not get its turn is tried again. There is still no queue, so an answer can still give up when the store stays very busy.

- **`agenttalk send` reads the stored messages once less (#171).** Before a plain send, the command read every stored
  message to see whether you still owe that member a decision, and then the send read them all again. The reminder now
  uses the read that the send makes anyway. In alternating measurements on a busy computer, with about 20,000 messages
  and the wrapper's record, a plain send fell from 32.4 to 24.5 seconds (medians). A review request also reads them once
  less. The time under the publication lock, the reminder's text and when it appears stay the same.

- **A busy send waits longer before it gives up (#171).** Before, a send that found the message store busy failed after about 10 seconds. Now, for each busy lock (a marker that makes others wait), a send normally waits up to six times for about 10 seconds each, at most about 60 seconds per lock. It stops after two waits in a row without progress, about 20 seconds. A send already holding another store lock waits only once, and the caller can set a shorter limit. There is still no queue, so with many senders and very slow agents a send can still give up; send it again.

- **Changelog entries now use separate files (#285).** Contributors add an entry file in `changelog.d/`, reducing conflicts when pull requests are merged. At release, the gather command collects them into the changelog.

- **The operations guide now gives the upgrade steps in a safe order and covers a damaged message file (#1243).** Before, the paid gateway could still be running when the new version first touched the project, the web page and the skills were not mentioned, and your own backup could change after you made it. Now everything stops first, the backup is copied to another drive and checked, and the team comes back one agent at a time. The backup page no longer says that a backed-up file can never change.

### Fixed

- **Windows test jobs can compress the same package differently (#1103).** The CI summary now compares
  the files inside each wheel, including their names, order and permissions. Different compression
  alone passes. Each job still records the exact wheel file it tested.

- **A damaged knowledge-area list no longer stops the lead's status command (#1093).** Before, if the team's domain list file had been edited by hand into an unusable state (for example an owner name with a space, a list where one word belongs, or extremely deep nesting), `agenttalk lead-routine status` stopped with an error and showed nothing, because the unverified-lesson count added in #1023 could not be worked out. Now it shows the lead's routine record as before, plus one short line saying the lesson count is unavailable and why. Other commands that read the domain list behave as before.

- **A damaged lane record is kept intact during delivery recovery (#996).** Before, a late change to its ID could be silently undone or move delivery evidence. Now the operation refuses the damaged record before changing it or moving the evidence, so a person can repair the record and retry.

- **The gateway recognises its own scheduled task when `USERDOMAIN` is not set (#1077).** Before, to name the
  Windows account that owns the task, the gateway used `USERDOMAIN` and `USERNAME`, and wrote `.\<user>` when
  `USERDOMAIN` was missing, for example when a launcher passed only a short list of settings. Windows cannot turn
  that name into an account, so gateway start and status could treat the product's own task as someone else's. Now,
  on Windows, when `USERDOMAIN` is missing or empty, the gateway asks Windows which account it runs as, which is
  right for a local and a domain account alike. If that question cannot be asked or gets no answer (for example the Windows
  library that answers it cannot be loaded), the gateway uses the bare user name, which Windows looks up itself.
  Whenever `USERDOMAIN` is missing or empty, the task counts as the product's own only when Windows can give the
  account id (SID) of both names and they are equal; equal-looking names alone are not enough, and an unknown id
  means "not ours". `gateway status` now compares the saved owner by account id too, so the same account written
  differently (for example in other letter case, or saved without `USERDOMAIN` and read with it) is accepted. It
  asks Windows for the account ids when the two names differ, or when `USERDOMAIN` is missing or empty; the checks
  on all other saved details are unchanged. When `USERDOMAIN` is set, the account name is built as before; on other
  systems nothing changes.
  Technical: `_current_account` (`GetUserNameExW`, `NameSamCompatible`), `_principal_matches`, `task_xml_matches`
  and `gateway_status` in `src/agenttalk/ovh_gateway_service.py`; a loader `OSError` or a missing entry point
  (`AttributeError`) takes the bare-name fallback.

- **A seat whose output agenttalk cannot read now says so, and the brief's manual route no longer treats a growing
  log as proof that a seat works (#1004).** Before, a wrapped turn whose assistant printed nothing agenttalk
  recognised left an empty log and no explanation, and the manual route of the setup brief told the lead to judge
  a seat stuck or working by whether its log kept growing. Now the wrapper writes one line to the seat's error log
  the first time a turn ends with no recognised events, naming the assistant and asking to check that its version
  is supported; a failure to write that line never ends the turn. The manual route says what the wizard already
  said: `status` shows that a seat is alive, and a fresh question answered under its name shows that it works.
  Technical: `make_drive` in `src/agenttalk/wrapper/run.py`; tests in `tests/test_wrapper_log_1004.py`.

- **Two Windows tests no longer fail on a slow start or a short list of settings (#1075).** Before, one test gave a
  starting child process only 5 seconds, which a busy or freshly started Windows machine can miss, and the gateway
  test built the expected owner of the scheduled task from `USERDOMAIN`, which is not always set. Now the child gets
  the same start-up allowance as the other tests, and the expected owner comes from Windows itself (`whoami`). A
  separate test still checks the default account when `USERDOMAIN` is missing. Nothing changes for users; only the
  tests changed. Technical: `tests/test_checkpoint.py`, `tests/test_ovh_gateway_service.py`.

- **The console heartbeat test skips when Node.js is not installed (#1046).** Before, on a machine without `node`,
  that one test failed while its neighbouring console tests skipped. Now it skips too, with the reason. Nothing changes
  for users; only the test changed. Technical: `tests/test_web.py`.

- **A failing test no longer prints the values of your environment settings when it shows the environment (#1097).**
  Before, a test failure that displayed the live environment printed every setting with its value, which could
  expose a secret in a test log. Now it shows only the names. This covers the case seen in a real log; a copy of the
  environment, lists made from it (such as `list(os.environ.items())`), a comparison with another dictionary, values
  a test prints itself and the document-read guard's own message are not covered. Nothing changes for users; only the test setup changed. Technical: `pytest_configure` and
  `pytest_unconfigure` in `tests/conftest.py`; test in `tests/test_environment_names.py`.

- **Completed work-tagged tasks need a fresh request id when asked again (#1069).** Before, asking the same member
  again with the same id left the board and threads in conflict. Now the send is refused; send a new task with a fresh
  id for the same work item. This also applies after a declined answer, a verdict without a status, or an answer that
  identifies the request only through its reply anchor. When neither task has work tags, it reopens as before.
  Older ambiguous
  histories stay Unknown. Refusals that already existed keep their message
  and exit code. One change: if a file write would also have failed for such a re-ask, this refusal now comes first and
  nothing is written, so `agenttalk broadcast` exits 2 instead of 5 in that case.

- **A second work-tagged send that nobody could answer is now refused (#1102).** Before, sending another task or
  review request under a request id that was still in use was accepted, but the members' replies were then refused as
  ambiguous, and neither a rescind nor a replacement helped. Now the send itself is refused when the new message or a
  live one under that id has work tags. The sender sees "request <id> would have ambiguous work openers; nothing was
  published; send new work with a fresh request id" and exit code 2. What to do: send the work again with a new
  request id. This covers the same or another member, a task after a review request or the other way round, and a
  send after a rescind. To reach several members under one id, use one `agenttalk broadcast`; separate sends never
  match, because each records the model company of its own recipient. To send one lost copy again under the same id, use
  `--resume` or a dead-letter requeue, not a send by hand. A broadcast checks everyone before the first copy; if a
  conflicting message lands while it is sending, it still stops with exit code 5 and lists who got a copy.
  You can still resume a group send or retry a failed copy if the copies match one original request. A conflicting copy is refused. This check leaves requests sharing a number alone when none has work tags. If an older store holds a partly sent broadcast with work tags but no recorded model
  companies, a `--resume` that would send copies to members who are still active is now refused with exit code 5;
  before, it sent the missing copies, but then nobody could answer. Send that work again with a new request id. Requests
  that were already ambiguous are not changed: they now also show a warning in `agenttalk threads`, and get no further
  copies.

- **A Codex seat that is out of allowance now waits instead of losing its tasks, and resolving a dead letter no
  longer makes new ones (#879, safety part).** Before, the wrapper did not understand Codex's message "You've hit
  your usage limit.", in any of the wordings Codex uses for its different plans (the README lists them): it
  retried quickly, gave up, and moved one task after the other to the dead letters. When the wrapper recognises the limit, the task stays first in line. The wrapper normally sends one notice for the whole wait and tries again after 15 minutes, then 30, then every 60. A restart does not make it try sooner, and
  `AGENTTALK_STOP_RETRIES_AT_LIMIT=0` switches the wait off. Also before, when a seat could not read the note that
  says "this dead letter is resolved", that note became a dead letter itself. Now the seat moves past it and writes
  one line to its error log. It does so only when the note matches the saved decision exactly and the file with the
  saved decisions has no damaged line; any other message is handled as before. During a long provider outage you
  still get the usual notice, also when such a note is first in the queue. A Codex error with a wording that is not in
  the list leaves one line in the seat's error log: a short check code and the length of the text, and no word of
  it. The exact sentence has to be taken from Codex's public source or from the seat's Codex session file. Not
  included yet: showing when the allowance comes back, naming Codex on the screens, and an outer limit for the
  wait. One-time launches do not wait, and neither do messages that the seat's rules require an answer to. If Codex reaches its limit on a question the agent must answer, the wrapper can stop and leave the question unread. The first restart can give it another turn. If that turn also hits the limit, the wrapper can stop again and the next restart can mark delivery as failed without trying the question again (#1258).

- **A partial broadcast resumes the right batch (#1053).** Before, a partly sent review request after a cancelled task could be reported complete, leaving its missing copies unsent. Now the one live incomplete batch resumes; if more than one has missing active recipients, resume refuses and sends nothing. With a cancelled incomplete task or review request and no live batch under the id, resume now refuses with exit 3 instead of re-sending an earlier question copy. A complete live batch still reports exit 0 even if a cancelled partial question shares its id.

- **Ordinary sends hold the publication lock for less time (#171, #1114).** A send reads old message files before taking the lock, then normally checks every stored message again with the current settings and asks for each file's size and time under the lock. In measurements with about 2,000 messages the time under the lock fell from 672 to 184 ms; with 10,000 it fell from 3.261 to 0.857 seconds. A single sender without competition took longer, from 681 to 876 ms with about 2,000 messages. Messages overtaken while waiting are given a later number so a reader does not miss them. This protects ordinary message numbers among updated senders, and a future-dated message file pushes later numbers into the future. A file changed or briefly unreadable during the early read may need another read under the lock. If an outside program rewrites a message in place with the same size and puts its old times back between the start of a send and its lock, that send may not see the change; the next send reads it. The wrapper's existing record of an already indexed message is not revised by that later read. Task answers, review results, broadcast copies, replacement tasks and requeues can still read old messages while holding it (#1105), so a waiting sender can still time out behind those operations. A message file that is not valid text (UTF-8) no longer stops a send; `agenttalk check` still stops on such a file (#1153, #1155).

- **A wrapper whose standard error pipe was closed exits with its own exit code again (#1050).** Before, when the
  wrapper's standard error was a pipe whose reader had gone, one ordinary diagnostic line was enough to make the
  wrapper exit with code 120 at the end, instead of its own code: its log copy kept the refused bytes and Python
  tried to write them again on the way out. Now the copy hands those bytes straight to the operating system, and
  drops them if the stream refuses, so nothing is left over; the log files and their size limit are unchanged. A wrapper
  also closes an output that it cannot write to when it ends (#1087), so text written before its logging starts no
  longer causes code 120 in a normal start from the command line. An unusual kind of standard error, one that
  hides what it is connected to, may still end with code 120; not every kind has been tested.

- **`broadcast --resume` no longer sends a cancelled task again, and a late task answer or review result is refused (#1043).** Before,
  a task or review request sent to several seats that reached only some of them, then rescinded, could still be
  resumed: the missing seats got fresh copies of cancelled work, and the store accepted their answers. Now the store
  refuses any new copy of such a batch, whether it comes from `--resume`, a hand re-send or a dead-letter requeue.
  If `--resume` selects a cancelled group send, it sends no more copies. It exits 3 if active recipients still lack copies. If everyone received a copy or only retired recipients are missing, it can exit 0. If this attempt sent a copy before it stopped, it also lists who received one and who missed out, unless you used `--quiet` without `--json`. A task answer or a review result for a copy stored before this fix is refused too
  (exit 3); an ordinary answer, for example to a group question, can still go through. A complete batch still has nothing to resume. Use a new request id for a single task too: to someone who
  got the cancelled one, a task under the old id is refused (#1104). A broadcast uses its request id as its batch id, so the same request id stays cancelled for broadcasts of the
  same kind from the same requester: a rescinded task broadcast cannot be broadcast again as a task by the same sender
  under its id (exit 3, before any copy is sent), so use a new request id for that work; a broadcast of another kind
  or from another requester is a different request.

- **Wrappers recover from more busy locks (#154).** A brief lock hold no longer stops the affected wrapper. Once the loop is running, unexpected exits appear in its health; a busy lock during startup is handled separately in #1198. When a lead stops, its health is written before it gives up its lease, so it cannot normally overwrite its replacement's health. If the lease was already lost, a small gap remains between the check and the health write. The launcher examples keep per-seat logs.

- **A slow computer is now told that Git was too slow (#510).** When Git takes too long to read a project's revision, changes or history during open, attach, check or publish, the message now names the time limit. Each of these Git calls gets 10 seconds while the caller holds the writer lock and 60 otherwise. The separate checks of the Git index and of submodules work as before and do not name their limit.

- **`agenttalk lane status --json` no longer shows an old checkout error as if it were current (#778).** If someone repaired a lane's record by hand and an earlier `checkout_path_error` was still saved in it, the JSON output kept showing that error, although the checkout was fine and the text output said so. The field now appears only when this run finds a problem. Reading the status changes nothing in the saved record, and the history of a failed clean-up (`worktree_cleanup_error`) is still shown. If you kept your own note under the name `checkout_path_error`, it stays in the file but is no longer printed.

- **Project setup: a recovery file is reused only when its marker names this run (#1059).** Anything else is kept and reported.

- **The project-setup page now says more clearly how to fill in four parts of the project map (#1060).** Previously these cases were easy to misread; now the page explains what to write when a project stores no data, why the first draft assumes that a newcomer will read the code, how to name Python modules, and how to record a module that uses another one its build file does not list.

- **Project-setup hand-over explains recovery and accepts equivalent Windows paths (#1061, #1062).** Previously recovery files were hard to identify and alternate spellings could stop a resume; now the message names the files and equivalent Windows paths resume.

- **Agenttalk checks an unfinished answer before offering it again (#1076).** A turn is one run of an agent; a draft is an answer written but not sent. Before, the unfinished answer of a refused turn could be offered again. Now a draft is offered only if its task is still waiting for an answer and agenttalk has proof that a turn which ran alone and ended safely wrote exactly that text.

  While an unproven draft remains, agenttalk alerts the lead with a "stray draft" notice. This includes drafts from before the upgrade. Trying a message again removes its old draft. If the earlier try was recorded as interrupted, agenttalk tries to keep the text as `<id>.interrupted.md`, without suggesting unproven text to the agent.

  A turn still runs if agenttalk cannot record its start. One gap remains: if two programs run the same agent at once and that record is missing, a refused answer can still be offered. Agenttalk warns in the agent's health report if it cannot mark a turn, save proof or set damaged proof aside. The warning clears when another draft is proven or the program running the agent restarts.

- **The wrapper keeps its own exit code when its output closes (#1087).** Previously, output waiting to be written could make the wrapper exit with code 120 instead. Other commands keep their existing behavior.

- **Agenttalk now refuses a direct request if cancellation would prevent an answer (#1104).** A request number links a request to its answers. Before, such a task could arrive but its answer was refused. Now it is not delivered.

  What to do: use a new request number; the text can stay the same.

  Special cases:
  - Your cancellation covers everyone who got your earlier task, question, review request or proposal, across kinds.
  - Other senders, and first-time recipients, can normally reuse the number. A first direct task is still refused if its answer would be.
  - A cancellation can miss a send that has yet to take its first message number. Once the send takes that number, cancellation stops any copies still waiting to be published.
  - If you cancel a direct task and reuse its number for a group task without work tags, the original recipient can receive the task but cannot submit a task answer. A group question or review under that number can still get an answer.
  - If `--resume` selects a cancelled group send, it sends no more copies. It exits 3 if active recipients still lack copies. If everyone received a copy or only retired recipients are missing, it can exit 0.
  - If the settings cannot be read, a copy may be refused. Questions to a group take longer on large stores.

  For scripts: a send blocked by cancellation exits 3, even before the first copy. A fresh broadcast cancelled partway lists who received or missed it, and exits 3 instead of 5. A work-tag conflict before delivery exits 2. Other failures while delivering broadcast copies exit 5.

- **Clean-up keeps a withdrawn request together with its messages (#1107).** Clean-up (`agenttalk compact`, or the automatic clean-up if it is switched on) moves old messages into an archive. Before, once a withdrawal was acknowledged, clean-up could archive it apart from the messages it withdrew. Now they stay together. If a message cannot be read, clean-up stops and lists up to five affected files; `agenttalk compact --dry-run --json` gives the full list. Inspect them with `agenttalk doctor` and `agenttalk prune --invalid --dry-run`, and repair or restore them if possible. If you cannot, follow the steps of the #1140 entry before running `agenttalk prune --invalid`.

- **A stray file whose name is not a message ID no longer blocks a group task (#1118).** Before a
  group task (broadcast) sends its next copy, agenttalk checks that the batch was not cancelled, and it
  refuses if a message file it cannot read might be a newer cancellation. A file whose name does not
  have the shape of a message ID at all, such as one with no message number, was treated the same way
  and blocked every later copy. Such files are now skipped. An unreadable file whose name has the shape
  of a message ID and is newer than the request still stops the copy, also when its date is impossible
  (see #1167), and the refusal names that file rather than a harmless one. Nothing to do for such skipped files.

- **A team's conversation now opens at the newest message (#1121).** Before, the first tap on "Lead" on a phone showed the oldest messages, and so did opening the conversation from the board on a computer. Now the page shows the newest message the first time the conversation appears, and each team keeps its own place when you switch between teams, tabs or pages. Nothing to do.

- **The warning about drafts that cannot be proven now stays visible while an agent is paused (#1126).** A draft is an answer written but not yet sent. Before, the warning disappeared from the agent's health report when a turn started or failed, or the agent was paused. Now it stays until a later turn proves a draft or the wrapper (the program running the agent) restarts. Nothing to do.

- **An agent's health report keeps its details when a conversation-size warning changes (#1126).** Before, when the warning that the size of the conversation could not be saved appeared or cleared, the report kept the general reason for a failure or pause but could lose the details and other warnings. Now they stay. Nothing to do.

- **A finished action no longer waits past its time limit to tidy up (#1133).** While agenttalk works on the message store, a small "lock file" tells other programs to wait. Before, removing that file at the end could take longer than the time the program had been given. Now, if another program still blocks access when time runs out, agenttalk leaves the lock file for later, logs its name and the owner's process number, and does not repeat the finished work. If it gets access but still cannot remove the file, it reports an error.

- **An epoch check now stops when it cannot read part of the message history (#1140).** An epoch check asks whether a request was sent before the latest "barrier", a message that says older requests must no longer be acted on. Before, a damaged or locked message file could be passed over. Now agenttalk looks at the files ending in `.json` in `messages/` and tries a briefly unreadable one again. If a file still cannot be read, is not readable text or a proper message, or its name does not match the message number, `agenttalk check --epoch` names it and stops. A sender who is not on the team, or a wrong signature, leaves that message out without stopping the check; `agenttalk doctor` shows such messages.

  What to do: run `agenttalk doctor` and `agenttalk prune --invalid --dry-run` to look at the file. Repair it. If it was set aside, put it back into `messages/` under its original `.json` name (take off a date added after it), and never over another file. Close any program that holds it open. If it cannot be repaired, run `agenttalk barrier bump --from <agent>`, then `agenttalk prune --invalid`, and ask older requests again.

  For scripts: the stopped check exits 3. When sending a request, agenttalk can read the history up to three times to find the latest readable barrier. It can still stop if it cannot tell whether the request was cancelled.

- **Clarify lock cleanup warnings (#1141).** When agenttalk cannot open the small file that protects a lock while giving the lock back, it now warns, names the lock and gives the process number of the agenttalk program that owns it. When only a renamed copy cannot be deleted, the warning says this lock is released.

- **Replies are less likely to time out on a large message store (#1149).** Only one program at a time may add a message. Before, an agent's wrapper (the program running the agent) could keep everyone waiting while it read the whole history, so a reply gave up. Now it reads most of the history before it makes others wait. If a send or reply still cannot get its turn there, the error says how long it waited; send it again.

- **Damaged message text no longer crashes `doctor` or `prune --invalid`; safety checks still stop on such a file (#1153).** Doctor names invalid files, and `prune --invalid` can move them aside for recovery.

- **On a large message store, other agents wait less while one agent takes its next piece of work (#1154, part 1).** Only one program at a time may add a message, and the others wait. Before, an agent that handles one message per run read the whole history a second time while they waited, to check that its work was still wanted. Now it reuses what it has just read. In single measurements under load with 20,000 messages, the agent held the lock for about 3.5 seconds instead of 23.7 if it had read no messages yet, and 6.7 instead of 13.4 if it had read some. Nothing to do.

- **Checks stop for unreadable or malformed message files (#1155).** A check names these files and explains how to inspect or set them aside. A file rejected only for its team, signature or unknown kind does not stop a check yet (#1156); run `agenttalk doctor`. A withdrawal message that is too damaged to be read cannot make cancelled work look current as long as its file stays in the message folder; setting the file aside lifts that stop.

- **Wait between automatic cleanup attempts when a message file is damaged (#1160).** Cleanup reports the problem once and waits for the configured interval before trying again. Pruning invalid files or a manual cleanup that stops allows an immediate retry; a completed manual cleanup starts the normal wait. Previews leave the wait unchanged. The wait starts when a failed cleanup ends, even if reporting the problem fails; a cleanup that gives up because another program holds the store lock too long tries again at the next wait.

- **An epoch check now considers every relevant request that shares a number (#1161).** An epoch check asks whether a request was sent before the latest "barrier", a message that says older requests must no longer be acted on. When several requests share one number, the check now stops if any of those that concern you is from before the barrier, even if another is newer. The message says why. What to do: ask the current question again under a new request number.

- **Automatic clean-up waits before retrying when it cannot move a file (#1164).** Clean-up moves old messages into an archive. Before, a locked or protected file made it retry on every wait, without saying anything. Now it warns and waits its usual interval. If it cannot save when to retry, it warns again and may retry immediately. The warning gives the reason, the number of messages already moved, and the name of the message file it was moving. That name also appears when the real problem is that the archive folder cannot be created, so check the folder too.

- **A cancellation is no longer overlooked because its file name has an impossible date (#1167).**
  Before a send, agenttalk checks whether the request was cancelled, and it refuses if a message file
  it cannot read might be that cancellation. A file whose name had the shape of a message ID but an
  impossible date, such as month 13 or 31 February, was skipped, so an unreadable cancellation stored
  under such a name could be missed and a cancelled job sent anyway. Such files are now treated like
  any other unreadable message. What you will notice: one stray unreadable file with a message-shaped
  name that is newer than the request can now stop the next copy of a group question, a repeated task
  under the same request ID, or an answer to a task, and the refusal names the file. What to do: only
  if you are sure the file is not a real message, move it out of the messages folder and send again;
  if you are not sure, ask the sender whether the request was cancelled.

- **Doctor reports missing ordered messages.** If a message is absent from the store and its archives, doctor names it and suggests checking a backup without changing the order.

- **A process can recover a lock it could not release.** If a guard failure leaves its own lock marker behind,
  the process remembers the marker and can safely remove it on a later retry or cleanup. If the marker is still held
  open, a retry waits until it becomes available or the wait expires. The same wait applies to a held marker left by
  a process that has exited. (#1171)

- **A refused send now explains what to do with a stray file.** If an unreadable file might be a cancellation,
  the refusal still asks you to make it readable. Only if you are sure the file is not a real message, move
  it out of the messages folder and try again; if you are not sure, ask the sender whether the request was
  cancelled, because an unreadable file can also be a damaged real cancellation. (#1175)

- **Doctor's report about lost ordered messages is more exact (#1176).** When `agenttalk dead-letter purge` had to rename a note file because its name was taken in the archive, that note counted as the message itself, so a lost message could go unnoticed; it no longer does, also not in the dead-letter lists and the checks before a requeue. The text names at most five missing messages and says how many more there are; `agenttalk doctor --json` still lists all of them. On a store in use, doctor looks once more for just the messages it did not find, so it names a lost message or finds a moved one instead of saying "inspection incomplete" whenever something changed. It still says so if the third look does not agree with the second.

- **Briefly held lock guards now wait:** If another program briefly holds a lock guard, AgentTalk waits and tries again. If the wait ends, the error names the guard and explains that it may be read-only or held by another program. A readable and non-empty lock marker that cannot be opened for writing gets the same explanation. (#1179)

- **Saved work is no longer reported as "retry" when only the lock could not be cleaned up (#1184).** In a rare case another program blocks a lock's guard file just after a command has saved its work. `agenttalk gate set` and `agenttalk close open` then said `HOLD ... retry`, and `agenttalk relay operator-answer` said that no answer was sent, although it was. Now such a command reports its result as usual and ends with success. A warning names the blocked file and the likely reason, and says that the lock will be cleaned up later. When the command saved its result (a gate, a close record or an operator answer), the warning also says that what was saved is kept and that you should not repeat the work; a command that ended with a refusal, such as an operator answer that was not sent or a GO that `close publish` refused, does not get that advice. If the operating system itself fails while the outer lock is given back (for example a network drive that does not answer), `gate` and `close` still end with an error (exit 2), but when the work was saved it now says so and that it must not be repeated; the relay reports the answer as sent and logs the error. A command that needs the same lock again while the file is still blocked can still stop at that next step. If the file is blocked before the work starts, nothing is saved and the command still says so. That message for `gate` and `close` now starts with "could not take the lock" instead of "concurrent ... conflict", because the file may simply be read-only or held by another program.

- **Avoid a false damaged-store warning when the message order file is briefly unavailable during a replacement (#1185).** Doctor tries the read once more before reporting the file as unreadable.

- **Doctor names a damaged publication-order file** when its text cannot be decoded or its JSON is nested too deeply. (#1191)

- **You can publish a note or lesson without Git by giving the full commit ID (#1192).** `agenttalk knowledge publish --verified-against` with the full 40-character ID, written in lower case, no longer starts Git; the ID is stored as given, so give the ID of the commit, not of an annotated tag. A short ID, an ID with capital letters, a branch name or `HEAD` still needs Git, and if Git cannot look it up, the refusal now says so and names the full ID as the way out. Without the option, the note is still published when Git cannot read the current commit, but a warning now says that it has no base commit. The help of `knowledge publish`, `pull`, `search` and `onboard` says when Git is used.

- **Wrapper startup lock failures are recorded.** A busy startup lock now gives a specific exit reason, and a partially acquired lead-loop lease is released when possible. (#1198)

- **`agenttalk ack` now refuses a wrong message id instead of losing your place (#1199).** `ack` tells agenttalk which
  messages an agent has already read. With `--id` you name one message, and everything up to it counts as read. Before
  this, the command accepted any text and reported success. A cut-off id or a request id made every old message unread
  again, an empty id marked everything as read, and an unknown id from the future hid messages that nobody had read.
  Now the id must belong to an unread message to that agent. Any other id is refused with an explanation and exit code
  2, and nothing changes. An id at or before the last read message is still accepted and still moves nothing, so
  repeating an `ack` is harmless. Two more mistakes are refused in the same way: an empty `--to-request`, and `--id`
  together with `--to-request`; before, the id was ignored there and the request was closed for good. What to do:
  nothing, unless a script uses `--id ""` to mean "the newest message" (leave out `--id` instead) or gives both options
  (run two commands). Technical details: `Store.advance_cursor` now raises `ValueError` for text that is not a message
  id. The README's exit-code table now also lists exit code 7: `wait`, `recv`, `drain` or `ack` was refused because a
  running managed lead loop, the program that reads a lead's messages for it, owns that mailbox.

- **A backup into a deep folder no longer fails while the finished backup would have fit (#1200).** A backup is
  first built in a temporary folder next to the finished one, and only renamed to its final name once it has been
  checked. The temporary folder's name was 17 characters longer than the final name. Windows systems that enforce
  short paths refuse a path longer than about 260 characters, so there a backup whose finished files would just fit
  failed halfway while it was being copied. On such a system, before this, with a store whose longest inner path is
  43 characters, a backup failed once the backup folder's path was longer than 112 characters. Now, it works up to
  129 characters, exactly as far as the finished backup can go.
  The short test file that checks whether a backup can use hard links (a second name for the same file, which saves
  space) was 48 characters long. A backup folder that was too deep for that test made the backup copy every file
  without saying so. Its name is now short too, so on such a folder backups keep using hard links. The length of
  the store's own folder never counted: the backup folder is named after a fixed-length code made from it.
  When two backups of the same store start in the same thousandth of a second, the second one cannot take the
  first one's name. Before this, it got 9 more characters added to its name, so a backup that only just fit could be
  finished with files too long to open. Now, it is named after the next thousandth of a second that is still free, a
  name just as long, so it fits wherever the first one fits; its saved list of files keeps the real time. When a
  third backup takes that name just before it, it moves on to the next free one too, so all of them finish and no
  earlier backup is touched. Nothing to do. Technical details: `recovery._make_staging_dir` names the staging folder
  `.tmp-` plus random hex, cut to the length of the timestamp name (20 characters, 56 random bits), and draws again
  up to 5 times if that name is taken; `recovery._publish_backup` renames the checked backup to its timestamp name or
  the next free millisecond, also when another backup takes a name between the look and the rename, up to 1000 of
  them, and refuses the backup after that; the hard-link probe is now `.link-probe`; the fence checks are unchanged.

- **A lead that is stood down stays down when its lease lock is busy (#1201).** Before, a busy lock at the end of a deliberate stop could prevent the stop marker from being written, so the supervisor could restart the lead. Now the wrapper records the stop before it tries to release the lease. If the release cannot finish, health records why and the supervisor still respects the stop; an operator can deliberately restart the lead later.

- **A damaged health, heartbeat or waiting file no longer stops `agenttalk status` (#1207).** For each agent,
  agenttalk keeps three small files that `status` reads: the health record (how the agent is doing), the heartbeat
  (when it was last seen) and the waiting marker (what it is waiting for). agenttalk promises to treat any of them that
  it cannot read as missing and carry on. That promise did not hold when a file held bytes that are not valid text
  (for example after a disk or copy problem): reading it failed with an error instead. Before this, one such file made
  `agenttalk status` stop with "'utf-8' codec can't decode byte ..." and show no agent at all, and the same error could
  reach the other places that read these files (the supervisor's report, the web dashboard, `doctor`, and the
  wrapper). Now such a file reads exactly like a missing one: `status` shows every agent, and the one with the damaged
  file shows its health as unknown, no heartbeat, or not waiting. Nothing to do in most cases: the next time the
  agent's wrapper writes that file successfully, the damaged one is replaced. A wrapper that has stopped, or a write
  that fails, leaves it in place; it then keeps reading as missing until the agent runs again. `doctor` changes too:
  its turn-journal check used to give one warning for the whole check and now skips just that agent, while its
  stricter check of the health files still names the damaged one. Technical details: `Store.read_health_raw`,
  `Store.read_heartbeat` and `Store.read_waiting` now also return None on `UnicodeDecodeError`, so `Store.read_health`
  returns its usual "unknown" view; no caller changed.

- **On Windows, automatic cleanup no longer runs twice because the clock and the file round the same time differently.** With Python 3.10 to 3.12, a tiny rounding difference could make the last attempt look as if it happened in the future, so cleanup skipped the wait and ran a second time. You do not need to do anything.

- **Security scan settings get a stronger check (#1225).** The check now catches
  hidden settings sections and changes that could stop a scan of the main branch.

- **A test no longer fails only because the computer is busy (#1236).** The guard test that
  starts a second, small test run now gives it 300 seconds instead of 60. The limit only
  stops a run that hangs, so the test still fails when the guard it checks is switched off.

## [0.107.0] - 2026-12-11

This release adds a guided first-team set-up, a first project profile that the coding skills point to, and a way to stop and restart a seat through your lead. A task sent to several seats now gives each seat its own thread, and a replacement task reaches every seat. Installed wrapper and supervisor commands now run in isolated Python, so a local `agenttalk` file can no longer take the place of the installed package. Checks of a checkout no longer pass work that Git hides or that an inherited Git setting makes look clean, and `doctor` reports a damaged generated script instead of stopping. An answer now attaches to the request it answers, even after a reminder or another seat's note. The macOS test jobs no longer run close to their time limit.

After upgrading, preview the skill update with `agenttalk install-skills --dry-run --force`, back up any local edits you want to keep, then run `agenttalk install-skills --force`; this release changes several skills, so every seat needs the update. A seat with strict Claude permissions needs its agenttalk allow and deny rules rewritten to the command form printed at startup, and a supervisor script generated before this release keeps its old setting until you generate it again.

### Added

- **A changed check or workflow is now examined for ways to pass without doing its job (#1047).** Before, the
  coding skills asked whether tests fail when the code breaks, but not whether a changed check, gate or workflow step
  could be satisfied, by mistake or by a shortcut, while the real goal stayed unmet. Now `craft-code` asks the
  builder of such a change to look for one plausible way to get a passing result without the outcome. If the change
  already closes it, or none is found after a bounded look, the builder says what was inspected; otherwise the
  correct way is made the simpler one, or one proportionate check is added. `review-code` asks the reviewer to look
  for the same, and to report a finding only for a path that can be shown and was left open. Where no tool can
  enforce the outcome, the remaining judgment is written down, which is an accepted result, and a refusal must still
  let legitimate work through and say how to proceed. It applies only to the changed check or workflow, adds no new
  step, field or review round, and changes no product code. Technical: one bullet each in
  `skills/devkit/craft-code/SKILL.md` (WHILE) and `skills/devkit/review-code/SKILL.md` (VERIFY).
- **A warning helps spot a missing waiting request (#1022, #1049).** Before, a `waiting_on` value with no live request was
  accepted silently and could leave an unresolved reminder. Now the message still sends and a warning points out values
  not found in live history; an unopened or archived request can also cause the warning.

- **A first-team wizard: your assistant sets up the first team with you in one guided conversation (#866, #1011, #1057; pull requests #1010, #1055).** Before,
  a newcomer had two routes that collided: the README's "Get started" ran `init --here`, and the lead set-up brief then
  ran its own `init --path`, which refused with a nested-store error. Now "Get started" sends you one way: start
  Claude Code or Codex in the folder where the team should live, tell it that it is the human-facing lead, and ask it
  to run the brief's new section "Run the first-team wizard". The lead asks before it runs any outside program to
  check versions (version commands only: no conversation with a model, no sign-in or credential file read), asks which
  of Claude Code and Codex you can use signed in, asks ten team questions that each come with a proposed default,
  and shows you every command, file and launch line. It changes nothing before you say yes. It then builds the team
  with the existing commands, never writes over an instruction file, and never moves an existing store or uses
  `init --force`. With only one of the two assistants, it proposes a Claude-only or Codex-only team, reviewed under
  the single-vendor rule and marked "not verified". To stop one seat, it relays your decision with
  `release --relay-human` and tells you exactly what `status` shows, without claiming that the seat has stopped. It
  shows you a table of the company whose model runs behind each seat, yours included, and records it only after you
  confirm that table yourself ("accept all defaults" does not; "not sure" is recorded as unverified), so every order
  shows it; when one company runs behind both tools, or a seat's company is unverified (it may be the same one), the
  team counts as single-vendor until you confirm different companies. It is
  made for Windows with PowerShell 7. Technical details: `docs/LEAD-SETUP-BRIEF.md`, section "Run the first-team
  wizard" (steps W1 to W14, with the templates and the start and check scripts); no product code changed; each lead
  skill points to the section, and the two user manuals now stop at the README's new lead-in line.
- **A first project profile for agenttalk itself, and four skills that point to it (#998).** The profile (`docs/profile/PROJECT-PROFILE.md`) says how the code is organised, where a new piece of code should go and which part may use which, lists the known breaches, and says for whom the code is written; every row is still a proposal until the maintainer confirms it. `craft-code`, `review-code`, `refactor-code` and `definition-of-done` now ask a builder to read a project's profile, if it has one, before adding a new function, class, module or cross-area import, and a reviewer to cite it; changes to documentation or tests only are left out. Nothing checks it automatically yet. Technical: new shared reference `_shared/references/project-profile.md`, pinned with the skill text under PINNING; one new test file.

### Changed

- **Linux test jobs are shorter and show progress in their logs (#1070).** Each Python version now runs source and
  wheel tests in separate jobs, and the gate reports each test file as it starts.

- **The macOS test jobs no longer run close to their time limit (#1064, #1065).** Each macOS check used to run the whole
  test suite twice, from the source and from the built package, in one job with a 120-minute limit. On master those
  jobs took 90 to 115 minutes and Python 3.12 was stopped at the limit in 3 of the last 5 runs, which turned the run
  red although no test failed. Now each macOS check is two jobs, one per way of running the tests, as the Windows
  checks already are. Each takes 30 to 58 minutes and has a 90-minute limit, and the final check still requires every
  job: a missing, stopped or repeated one blocks it. Nothing about which tests run changes. Technical:
  `checks.pytest.macos_parts` (`source`, `wheel`) in `dev-gate.json`, `MACOS_PARTS` and the macOS case of
  `parse_ci_part` and `expected_ci_inputs` in `src/agenttalk/dev_gate.py`, the `macos` matrix entries and the
  comment in `.github/workflows/tests.yml`, and the macOS parts section in `docs/DEV-GATE.md`. The aggregate now
  expects 36 inputs, not 32.

- **The first-team wizard stops before any change when something would leave you with a half-built team, and its
  checks and hand-over now match what the team can do (#1055).** Before, several problems were found only after the
  wizard had made the team's message store, and from then on every retry was refused, because the wizard builds only
  in an empty folder: an agenttalk version other than the README's release, a Git that answers its version but cannot
  really work, a Git setting in your terminal that sends Git to another project, and a lead name long enough to make
  the team folder too long. Now the wizard checks these first and stops before any change. It goes on only with
  exactly the README's release. For a team with a Codex seat it first tries Git in a throwaway folder inside the
  computer's temporary folder and removes that folder again. It stops on any of agenttalk's Git repository settings,
  even an empty one, and names the setting but never its value; the team's start script does the same. Its length
  check counts the deepest folder the team builds, your own name included. Each build command must now succeed, or
  the wizard names the failed command and starts nothing, and the start script checks every seat's folder before it
  starts any seat. Before the plan, a read-only check lists instruction files such as `CLAUDE.md` in the folders
  above the team folder (Claude Code reads them too); it follows no link, reports a place it could not read as "not
  checked", changes no file, and leaves the choice to you. Each seat's instructions now carry your own answer to
  "what may agents do without asking", word for word. The guide names every place a Codex seat may write: its own
  folder, the folders its launch line adds and the computer's temporary folders. The final check counts only the
  seats the start script starts, not you, the lead. The hand-over says what to do after a reboot: first start the
  lead, then the team, then ask the lead to check it. Technical details: `docs/LEAD-SETUP-BRIEF.md`, section "Run the
  first-team wizard"; no product code changed.

- **You can stop and restart a seat through your lead (#1066).** Before, the manual route in the lead set-up brief
  supplied stop scripts and taught stopping a seat by its process number. Now the lead relays your decision and
  reason through agenttalk, as in the wizard's W11: the seat exits on its own, and you confirm it ended before a
  restart. Status alone cannot prove an exit; if the exit cannot be established, wait instead of restarting. A frozen
  seat has no supplied stop tool, so you must end it by hand. Never end programs by name or pattern: other assistants,
  including the lead, could end too. Ending only the wrapper can leave its assistant and a command running. A release
  the frozen seat did not read can still make it stand down after restarting; the lead checks with a fresh request,
  and if it stood down, you confirm it ended and start it once more. The manual route now starts the dashboard
  separately with the team's own Python.

- **Wrapped seats can see an older unsent task draft on a later turn (#1015, #1034).** Before, a completed draft written during a later turn could stay unsent while the operator received an alert. Now a continuous wrapper can remind the seat on its next eligible ordinary turn, so the seat can inspect and send the completed answer itself. The reminder is snapshot advice; unknown evidence gets no ready command. An ignored draft or one unresolved for 30 minutes can still prompt an operator notice. A same-turn draft written alongside an accepted reply remains a superseded trace, and a later broadcast recipient's draft still falls back to an operator notice.

- **Replacement work stays open (#1015, #1035).** Thread and currentness views now point to an open replacement while reminding you that the old request remains open. A replacement task also reminds its requester to rescind the old request if the old work must stop.

- **A late answer to a withdrawn request is refused (#1015, #1032).** Before, a seat could go on working on a request that its requester had already withdrawn with `rescind`, send a "done" answer, and have it accepted, so the requester saw a finished task they had cancelled. Now a task answer or review result to a withdrawn request is refused before it is published, and nothing is stored. The sender sees a refusal with exit code 3 that names the request, who withdrew it and when, and says nothing was published. This is the same whether the answer comes from `reply`, `send`, a wrapper delivering a seat's draft, a captured operation or a message requeued from the dead-letter folder; a withdrawal that lands just before the answer wins. A wrapped seat whose draft is refused keeps the draft's text, records why, sends its lead one notice, and shows `reply_refused` in its health. An answer published before the withdrawal stays as it is. Sending that answer again after the withdrawal returns the original only when the repeat carries the same operation nonce (`--operation-nonce`); without one, an identical repeat is refused like any new answer. Plain messages, answers to questions, consults, challenges, `--na` and proposal responses are unchanged. Replaced (not withdrawn) requests are not covered here; see the entry above. A script that answers a request without checking whether it was withdrawn must now handle this refusal. Technical details: one check in `store.py` inside the final publication lock, mapped to exit code 3 in `cli.py`; tests in `tests/test_1015_rescinded_reply.py`.

- **Acceptance reads original Git objects (#887, #1000).** Project verification ignores replacement refs and legacy graft files when reading files and history. Shallow clones still work; identity mismatch guidance now notes shallow history. Plans prepared with replacement refs or grafts must be prepared again.

- **Agent startup and supervisor checks now share the gateway's model name (#1009).** Before, changing
  the gateway's model name in code left these two checks using the old name. Now they read the shared
  name. The current model and profile stay the same; no configuration changes are needed.

- **Each Windows test leg in CI now runs as six jobs instead of four, so no job gets near its time limit
  (#378, #970).** On Windows, CI runs the whole test suite twice for each Python version, once from the source and
  once from the built package, and each run was split into two groups of test files, one job each. One group
  kept growing: in scheduled run 46253439182 it took 8,636 seconds (about 144 minutes) against a limit of
  150 minutes, and no other way of dividing the files into two groups could keep both under the 120-minute
  target, because together they took 14,423 seconds in that run. Now each run is split into three groups:
  two fixed lists of files, and a third holding every other file, which is where new test files land.
  Measured against five recent runs, the slowest group would take at most 5,219 seconds (about 87 minutes).
  The required `dev-gate aggregate` check now expects all six jobs of every Windows leg. As before, it fails
  when a job is missing, doubled or from another commit, when a run's three groups do not add up to the
  whole suite, or when the three package jobs tested different packages. Linux and macOS are unchanged.
  Nothing to do; `agenttalk dev-gate --ci-leg windows/<python> --part <part>` accepts the two new parts.
  Technical details: the new parts are `source-c` and `wheel-c` (`checks.pytest.windows_parts`); group C is
  `checks.pytest.windows_group_c` in `dev-gate.json`, and `tests/test_lane_checkout_paths.py` moved there
  from group A; group B is still every file not listed in A or C; group C's log is `logs/<check-id>-C.log`.
  The run IDs and the projection are recorded in `windows_timeout_reason`; see `docs/DEV-GATE.md`.

### Fixed

- **A replacement task broadcast reaches every seat (#1038, #1052).** Before, only the first seat got the replacement and
  `--resume` failed. Now every seat gets its copy, and an interrupted delivery can be resumed.

- **A task broadcast now gives every seat that got a copy its own thread (#1037, #1042).** Before, only the first seat had
  one: every later seat saw nothing in `threads`, owed nothing, and its `check --to-request` answered "unknown" (exit
  4), so it could never pass the pre-action check. The sender's view also followed the first seat only, and the
  lead's result showed the request as answered as soon as that first seat said done. Now each seat that got a copy
  has its own thread, which only its own answer closes. The sender sees one row for the request, shaped like a
  question broadcast's, with who was sent a copy, who has finished and who is still owed. A seat has finished when
  it answers done or declined, or gives a verdict without a status; "accepted" can show the sender that an answer
  arrived but does not count, and other messages never do. The lead's result comes only when every seat that got a
  copy has finished. A rescind closes every seat's thread and leaves no result. You will notice: a later seat can no
  longer answer a task broadcast with `reply --na` (a task needs a typed answer, as for any task), and the sender's
  `threads --json` row for a task broadcast now carries `is_broadcast`, `audience`, `responded` and `pending`.
  Technical details: `threads._task_copies` and `_task_broadcast_replay`, used by `derive_threads` and
  `terminal_responses`; nothing new is stored.

- **The dashboard keeps a task broadcast's progress row (#1044, #1048).** Before, once the lead had read one seat's
  answer to a task sent to several seats, the dashboard showed the task as an ordinary one-seat task, and a lead
  watching it lost track of which seats still owed it. Now the sender's row stays, with who was sent the task, who has
  answered and who is still pending; the same holds for a task broadcast to a single seat. In the agent task view an
  open task broadcast now shows as current work for every seat that still owes it, not only the first. Question
  broadcasts and plain tasks look as before. Technical details: `web._derive_root_thread_sets`.

- **The turn journal keeps recording when a stream history line is too deeply nested to read (#997, #1008).**

- **`reply` now reminds you when an answer to your own question is still marked unread (#990, #999).** The reminder names the question on stderr; the reply still goes through, and wrapped agents leave delivery to their wrapper.

- **An answer to a request now lands on the request it answers, even after a reminder or another seat's note (#1017, #1016, #1028).**
  Before, `reply --to-request` attached the answer to the newest message about the request. After the requester sent
  "Any update?" or another seat sent a note about the task, the answer attached to that message. It could be refused,
  so the seat could not finish the task (#1017); or, if the seat's turn then failed, the wrapper did not see the task as
  answered and delivered it again, so a seat could do the work twice (#1016, one cause of it). Now the answer attaches to
  the message that gave the seat its current job: the request itself, the same request sent again after it was
  answered, or the answer to a question the seat asked. Messages to many seats, replaced requests and
  `--to-id` work as before; a withdrawn request is the one exception (#1015, #1032: a late answer to it is now refused), and a reply still only answers a request addressed to the seat replying. Known limit: a task
  sent a second time before the seat has answered it at all is covered by one answer for only one of the two
  deliveries, as before. #1016 stays open for its other causes. Technical details: `threads.reply_anchor`, used by
  `cli._resolve_reply_anchor` and `intents.resolve_reply_anchor`; the agent manual says a reply without an anchor
  still answers the most recent message.

- **A task answer with the wrong verdict or status now says which form is accepted (#1018, #1039).** Before, a task
  answer with a verdict its stage does not take (for example `verdict=FIX` on a `design` task, which takes only
  `done`) was stored as "unrecognized verdict" and nothing more was said; and an answer refused for a review status
  such as `status=rejected` listed the allowed statuses but not the right form, so the seat tried again. Now `reply`
  and `send` print one note after the message is sent: the verdict does not fit the stage, which verdicts that stage
  takes, that GO, FIX and HOLD are review verdicts and which stages take them, and that the answer was sent and is
  stored as unrecognized. The refusal also shows the accepted forms (`status=done` with `verdict=FIX`, GO or HOLD for a
  review task; `verdict=done` for a design, build or fix task), and when the request being answered is a review request
  it names `--kind review-result` with the status and verdict pairs that kind accepts. The lead skills and
  `docs/STEP-WORK-BOARD.md` now say which stages take GO, FIX or HOLD and which take `done`. What is stored, the
  normal output, which answers pass and the exit codes are unchanged. Technical details: `work_tags.py` and `cli.py`.

- **Doctor now reports a damaged generated script instead of stopping, and checks a launch folder the way a launch uses
  it (#1007).** Before, if `bin/agenttalk.cmd` held bytes that are not UTF-8 (for example a script saved as UTF-16),
  doctor stopped with a codec error and printed no report, with or without `--json`. And the check of
  a profile's working folder, in doctor and in source-mode supervisor setup, refused a folder it could not list,
  although a launch only needs to enter it. Now doctor names the damaged script as a `powershell_artifacts` error with
  the fix (`agenttalk supervise --refresh-scripts`), prints none of its contents, and finishes the report. The working
  folder is checked by entering it, as the launch does: a folder a launch can use is no longer refused, and one it
  cannot enter still is.

- **Source-mode supervisor setup now checks the source checkout (#976, #984, #991).**
  Doctor also checks wrapped Claude profiles and identifies inaccessible launch folders.
  Its probe does not reproduce launch-time values such as the nonce, per-launch log paths or `AGENTTALK_SCRATCH`.
  `supervise --init --source-checkout` refuses when its Python cannot resolve
  `src/agenttalk`, rather than recording source mode while using an installed copy.
  Doctor also reports an error when older source-mode scripts resolve another copy.
  For a console launcher, doctor reports that its Python source origin was not checked.
  It checks the wrapper's Python options and reports invalid probe settings.
  Use a source checkout or omit `--source-checkout` to use the installed package.
  If the selected Python cannot run, use a working Python to run
  `python -m agenttalk supervise --init --force --source-checkout`. Script
  refresh preserves the recorded source mode without repeating this check; run
  doctor after refreshing if the checkout may have changed.

- **An agent that asked a question is now told to read the answer before it carries on or reports (#988, #989).**
  An agent that asked the lead a question in the middle of a task could keep working and report that no
  answer came, while the answer sat unread in its inbox. `status` and `threads` already showed that an
  answer was waiting, and `wait` printed its text, but nothing told the agent to look. The send and listen skills now say: do not
  continue the work that depends on the answer, and do not send your task-response, until you have read it.
  An agent that is not wrapped reads the answer with `wait --to-request <q-id>`, which prints it; `threads`
  only shows which questions have an answer waiting, not the answer. A wrapped agent sends the question with
  `--await-reply`, ends its turn, and matches the answer's request id when it arrives in a later turn.
  Nothing to do. A reminder from `reply` when such an answer is still unread is tracked separately (#990).
  Technical details: the rule is in `agenttalk.send.md` and `agenttalk.listen.md` and their Codex versions.
  `tests/test_skill_own_question_answer.py` checks that the four copies match and runs the documented steps
  in a throwaway store. A scoped wait leaves the answer marked unread for `status` and `threads`. The four
  skills keep their 0.105 review stamp, because only this rule was added; the stamp records a full review.

- **Lane and acceptance checks no longer pass a checkout whose work Git hides (#797, #1000).** Three ways of hiding work
  still got through. (1) A file-system monitor named in a checkout's own Git settings (`core.fsmonitor`) can tell
  `git status` that nothing changed when a file was edited, and Git runs that program while it reads: the acceptance
  check of a project checkout and the lane check now read status with the monitor and the untracked cache turned off,
  and the index listings these checks use no longer start it either. (2) The lane check (used by `lane deliver`,
  `lane check`, the candidate search and `lane gc`) used a plain `git status`, so an edit hidden behind
  assume-unchanged or skip-worktree passed it, and a lane could be delivered with that work left behind in its
  checkout. It now runs the same hidden-index check as close and acceptance, refuses, and prints how to inspect and
  clear the flags. (3) `lane assign` now refuses a repository with `core.ignoreStat` on, or a value Git cannot read:
  Git would mark every file of the new checkout assume-unchanged, hiding edits there from the start; nothing is
  created. Turn it off (`git config core.ignoreStat false`) and assign again. It reads the setting the new checkout
  will get: a `GIT_CONFIG` variable, which only `git config` follows, no longer hides it. A configuration with an
  `includeIf "onbranch:"` section is refused too, before anything is created: it switches settings by branch, and what
  the new lane branch will read cannot be known before that branch exists. Also, on Linux and macOS a file whose name
  looks like a Windows drive (`C:x`) or starts with a backslash is a legal name, and no longer makes the hidden-index
  check give up; Windows still refuses both. The removal itself was already guarded and is unchanged.
  Technical: `git_index_safety.status_args`, `_records` and `_path`; `acceptance.verify_project`;
  `cli._verify_lane_worktree` and `_lane_refuse_ignore_stat`.

- **Assurance scans, submodule checks and comprehension privacy checks refuse when an environment-carried Git ignore setting could hide new files (#977, #1000).** Assurance scans still run without Git; if Git cannot report the ignore setting origin (for example Git older than 2.26), they explain why the changed files cannot be checked.

- **A lane is known by the name its record is filed under, never by the id written inside it (#834, #1002).** A record in
  lanes.json whose inside `lane_id` differs from the name it is filed under, or is missing, is damaged, and every lane
  command now refuses it with the reason before it changes anything: `lane abandon` no longer marks it abandoned,
  `lane gc --delete` keeps its checkout and branch and says why, a lane without a checkout is no longer checked or
  delivered under the other id (no delivery file is written for the wrong lane), and `lane recover`, `restamp`,
  `workspace` and `approve-shared` refuse it too. `wrap --lane-id` refuses to start a session on it, before it takes
  the lane's token: a record copied from another lane used to start the session in that lane's checkout.
  `lane assign --force` no longer replaces it without a word: a record copied from another lane used to leave that
  lane's checkout in the new record, after which the other lane could no longer be checked or delivered. A record
  damaged while `lane deliver` is under way is refused before the delivery is bound or published, so no usable
  delivery file comes out of it; the delivery stays pending, and once the id is corrected the same command finishes
  it. Nothing repairs it silently. If only the id is wrong, correct `lane_id` in that row of lanes.json; if the row was copied
  from another lane, restore this lane's own record or remove the lane and provision it again, because changing only
  `lane_id` would point this lane at the other lane's checkout. `lane status` lists it under its own name with a
  DAMAGED line, so two lines no longer carry the same lane name, and its `--json` output is unchanged. The overlap
  check no longer skips a record whose inside id names the lane being checked, so a real overlap is not hidden.
  Healthy lanes behave as before. Technical: `lanes.row_identity_reason` (shared with the checkout check from #771);
  `compute_verdict` takes the other lanes as (key, record) pairs.
- **Doctor now reports a damaged supervisor script instead of stopping (#974, #978).** If its recorded source mode is missing, duplicated or malformed, or the script is unreadable or not UTF-8, doctor shows the problem and how to regenerate the scripts.

- **Refused repository reads now name the setting that stopped them (#966, #980).**
  Checkpoint JSON and the three Git index checks previously reported missing
  information without its cause. They now name the refusing repository override,
  without exposing its value. Checkpoints also keep the reason when an ignore-file
  setting prevents a reliable file count. Clear the named setting and try again.
  Technical details: checkpoints add optional `git.reason`; index checks retain
  their existing result shape. An uncertain `core.excludesFile` origin is also
  recorded, and unavailable Git fields remain null.

- **The release preview no longer promises a release that would refuse (#895, #1000).** `agenttalk janitor --release-report`
  said `WOULD RELEASE` without the release's last look at paths that a record names but that were missing when the
  records were read; such a path can appear right after, even as a link to the checkout, and the release then keeps
  the checkout. The preview now makes the same second look and says `KEPT` with the release's own reason ("exists
  now", or that the path could not be looked at again); like any ordinary refusal in the preview, that exits 0. It
  still only reads: no lane lock, no claim kept, nothing removed, and nothing written beyond its existing fetch of the
  default branch. The preview stays an estimate at the time it checks; the release repeats every check. Technical:
  `worktree_release.release` (the preview branch uses `_watching_absent` and `_still_absent`).
- **Installed wrapper and supervisor commands use isolated Python (#973)** so a local
  `agenttalk` file or package does not replace the installed package. Choose
  `supervise --init --source-checkout --force` for a deliberate source launch. Existing
  generated scripts retain their recorded `SrcOnPyPath` until regenerated.
  Strict Claude seats need every agenttalk allow and deny rule rewritten to use the exact
  command form printed at startup, for example `Bash("<python path>" -I -m agenttalk *)`;
  no permission is granted automatically. Trust the project where required.
  When init sees this project's source layout without the source option, it prints
  one line explaining the installed choice and how to select source mode. Isolated
  Python ignores PYTHON* environment variables, the current folder and the user site, so an agenttalk
  installed with pip --user is not visible; install it in the selected environment.
  Pin a dedicated virtual environment for the installed copy, and do not rely on pip --user next to
  an older shared copy, which Python 3.10 with -I can run instead: the wrapper then refuses to start
  the seat, but the generated supervisor only checks that `-I -m agenttalk --version` runs.
  If the runtime check cannot run, it reports the cause rather than assuming
  the package is missing.

- **Repository evidence now stays tied to the checkout being checked (#963).** Before, inherited Git settings could make checkpoints, outside lesson packs, assurance scans, index checks and comprehension privacy checks use another repository's evidence. Now those reads refuse or report unknown; a blocked read cannot count as clean or mean that Git is absent. Clear the named setting or run outside the Git hook before retrying. Readers that already discard inherited Git settings keep working, including callers that pass a cleaned environment.

- **A capacity reading nested too deeply no longer crashes status or capacity (#871, #967).** A damaged
  capacity reading file holding JSON nested so deeply that Python cannot read it made `agenttalk
  status`, `status --json` and `agenttalk capacity` stop with an error, and made the dashboard fail the
  same way. That file is now skipped like any other damaged one, and the other seats' readings still
  show. A damaged capacity file, one that cannot be opened or one that is not valid text is now
  reported instead of skipped silently: `status` (as one more string in its `warnings`) and `capacity`
  say in one line which seat's reading could not be read and how it can publish a new one. A missing
  or empty file stays silent. Two other files on the same commands no longer crash either: a seat's
  wrapper session file nested too deeply is treated as damaged (the seat starts a fresh session, as
  for any damaged one), and a `supervisor.json` nested too deeply makes `status` print the same one
  line as for a damaged one (`supervisor config is unreadable or invalid`) and stop.
  The same supervisor reader also loads and saves the supervisor's own state file, so a state file nested
  too deeply is now treated like a damaged one there as well: the supervisor uses the saved backup copy
  when it is good and otherwise stops with the same one-line error (these crashes existed before #871; this change
  only makes them match a damaged file). A capacity file whose size and type cannot even be checked (for example no access) is now
  reported as unreadable instead of making the command stop or being skipped without a word, depending on
  the Python version.

- **A per-seat state file nested too deeply no longer crashes agenttalk (#872, #967).** Before this, one of a
  seat's small state files holding JSON nested so deeply that Python cannot read it made `agenttalk status`,
  `status --json`, `doctor`, `threads`, `send`, the dashboard, the supervisor report, checkpoints, and the
  lead loop's wait and lease steps stop with an error, so one damaged file for one seat hid the whole team.
  The readers of these per-seat state files now treat such a file exactly like a damaged one: the waiting
  marker, health marker, thread state, lead-loop lease, exit and cadence files, stand-down record, wrapper
  session file, composing marker, gateway-held marker, work-heartbeat record, config-blocked hold, dead-letter
  attempt ledger, wait-supersede and await records, prepared-operation records, the wrapper's runtime
  record, the supervisor's restart-barrier and availability observations, lead routine record, reply
  refusals, and each seat's saved checkpoint (`checkpoints/<seat>.json`, read by `agenttalk checkpoint save`,
  `resume` and `show`). A restart or
  start-fresh request that is too deep reads as the unusable marker, never as absent. Nothing new is shown
  and no message changes; what a damaged file means for each is unchanged (for example, a damaged lease
  still means no lease).

- **A deeply nested lock owner record no longer stops lock recovery (#875, #967).** It is handled like a damaged record, preserving the existing checks for live owners and the waiting period for ownerless locks.

- **A comprehension record nested too deeply no longer stops the scan with a Python error (#876, #967).** The
  comprehension scan keeps a small lock record, and every comprehension file (the lock, the owner record of
  a staging folder, `index.json` and the files of a run) is read by one shared reader that only expected
  plainly damaged text. A file holding JSON nested so deeply that Python cannot read it used to stop
  `comprehension scan` and `scan --recover-stale-lock`, and the other commands that read these files, with a
  traceback. Now such a file is reported as malformed, exactly as damaged text is: the same error, the same
  exit code and the same advice from every command. A lock record like that is still never taken over by an
  ordinary scan; only the confirmed, attended `--recover-stale-lock` clears it, and records that the record
  could not be read, as for any damaged record. The error says `malformed JSON: nested too deeply`. No size
  limit, schema or stored file changes.

- **Lane and janitor commands no longer act on another repository when a Git variable points elsewhere (#942, #945).** With `GIT_DIR`, `GIT_WORK_TREE`, `GIT_COMMON_DIR`, `GIT_INDEX_FILE`, `GIT_OBJECT_DIRECTORY` or `GIT_ALTERNATE_OBJECT_DIRECTORIES` set (even empty), `lane abandon --delete-branch` could delete a branch there and `janitor --apply` could prune there. Now every `lane` and `janitor` command stops first with exit 2, names the variable and changes nothing.
  Git sets `GIT_DIR` for commands run from its hooks, so these commands now refuse inside a Git hook: run them outside the hook, or clear the variable. Commands that do not run Git (`send`, `reply` and the like) still work in hooks; release and the missing-checkout acknowledgement now refuse such a variable when it is empty too.
- **A janitor check that breaks is now shown as a failure, not as an ordinary kept checkout (#909, #940).** When the
  check of whether a checkout is in use failed with an unexpected error (a folder that cannot be read, for example),
  `janitor` and `janitor --release-report` showed it like a checkout that is simply in use and exited 0. Now they
  say `KEPT <path>: could not check (<error type>): <detail>`, count such checkouts in `could not check: N`, and exit
  1; `janitor --apply` keeps every candidate holding such a checkout, commits and removes nothing there, lists it as
  not checked and exits 1, even if a later check would pass. The plain report now says `KEPT` for an ordinary keep,
  where it said `REFUSED (kept)` (the sweep still says `REFUSED (kept)`); scripts matching the old preview wording
  need `KEPT`. A record that cannot be read still keeps its checkout as an ordinary refusal and does not exit 1.

- **Any unexpected error in that check is now "could not check", not a crash (#941, #951).** Before, only some kinds of error
  were shown that way; any other stopped the whole janitor run with an internal error. Now every such error keeps the
  checkout, is listed and counted as above, and exits 1, in `janitor`, `--release-report` and the checks `--apply` makes
  before a removal. Once a removal has begun (`--apply`, `--release`), an unexpected error other than a file-system
  error, a bad value or a wrong type still stops the run, as before, and so does an interruption (Ctrl+C).

- **A Git registration file that names a path with a NUL character no longer ends in an internal error (#928, #940).** Under a store fence, a Git registration file (a checkout's `gitdir`, its `.git` file or `commondir`) that names a path with a NUL character now gives the janitor's usual "could not list the registered checkouts" failure, and the checkout is kept, instead of being trusted or ending in an internal error.

- **On Linux and macOS, backslashes in folder names stay part of the name when folders are compared (#910, #940).**
  Before this, a backslash could be mistaken for a separator, so different folders could look the same.
  The Windows comparison token is unchanged. A saved canonical path containing doubled slashes after the start
  is treated as possible damage, even if it was typed by hand, and the command asks for the real absolute folder.
  A mismatched saved canonical path also gives repair advice. When damaged checkout paths are acknowledged as
  missing, Git's registrations are checked first; an unreadable list or a registration of that lane's branch
  stops the acknowledgement. The check also refuses when the store folder is not a Git repository.
  It also refuses if the Git environment could redirect the repository check.
  A forced reassignment keeps a sound absolute earlier path and refuses an unsettled relative path. An older retained
  claim with a backslash inside a name can still name the wrong folder. An older checkout name ending in a backslash
  was saved with a trailing slash, which the guard cannot detect; a readable
  launch record naming the real folder still protects it. A checkout detached by hand has no branch in Git's list
  and is not detected by the acknowledgement's branch check.
  Release keeps a checkout if an older saved claim may name it with slashes; inspect the lane before freeing it.

- **A Git write that runs out of time keeps its warning when the stopped programs cannot be counted (#920, #935).**
  On Windows, after a time-out agenttalk counts what is still running in Git's job. If that count failed with an
  ordinary error twice, the raw error came out instead of the time-out, and `lane assign` skipped its advice for a
  half-made checkout. Now a count that fails is treated like one that could not be read: the time-out error and its
  warning that a program may still be running are kept, and so is the recovery advice.
- **The maintainers' checks for #907 are stricter (#920, #935).** The scheduled-task check fails, and does not start its
  second run, when it cannot confirm that a task was stopped, and it makes a relative `-Repo` absolute; the planted-fault
  runner reads relative paths from where it was started, fails when no fault ran any test, and keeps only counts in its
  results file, so no test name or failure text is written there. The source package now ships the scheduled-task check.
- **The manual no longer promises more than the store fence does (#960).** It said that nothing is listed, read or written before the fence refuses. Now it says that the refusal comes before any file is read, written, removed or backed up, and names two things the check can still do: it follows a path's links, which reads folder metadata (never contents) wherever they lead, and on Windows a path that points at a network share can contact that host before the refusal. Nothing in agenttalk's behaviour changes. The decision is recorded in #913.
- **`janitor` and `lane gc` now refuse a store folder that has no Git repository of its own (#965).** If the folder with `.agenttalk` sat inside another repository without its own `.git`, Git found the outer repository from there, and these two commands pruned its checkout registrations and counted them as the store's. Now they stop with exit code 2 and one message, before reading or changing anything: run `git init` in the store folder, or move the store to the top of its repository. They also stop, and say so, when Git cannot be started, does not answer, or finds a repository above the store folder but gives no top level for it (a bare repository), instead of assuming the store owns its repository; only Git's own "not a git repository" counts as no repository. Lanes are unchanged: `lane assign`, `deliver` and `abandon` keep working in such a store, as before, and so does a store that is its own repository, a linked worktree, or a folder with no repository at all. Reported as #946.
- **A Git setting carried by the environment can no longer make a checkout with new work look clean (#971).** `core.excludesFile` set through `GIT_CONFIG_PARAMETERS` or a numbered `GIT_CONFIG_COUNT` pair (directly, or through an `include.path` they carry), or in a config file that `GIT_CONFIG_GLOBAL` or `GIT_CONFIG_SYSTEM` points at, even when `GIT_CONFIG` points the check at some other file, naming a file that holds `*`, hides an unsaved new file from `git status`, so the janitor, the command line's clean check and the release status line could call the checkout clean (nothing was deleted by the janitor or the worktree release, which keep ignored content apart from known disposable cache folders; lane removal does not have that protection yet, see #842). Now they ask Git where `core.excludesFile` comes from: if it comes from the environment, or Git cannot say, the checkout is not reported clean (an answer Git gives that cannot be told from a normal one counts as "cannot be verified"). The assurance record's clean flag and a saved checkpoint's changed-file count follow the same rule: they say "unknown" instead of clean or zero. The release refusal, and the janitor's refusal after it saves tracked work, name the setting (and the variable, never its value) and say to unset it. Git tells the environment apart from your own files by the scope it reports, which needs Git 2.26 or newer; with an older Git these checks cannot say where the setting comes from, so they report "cannot be verified" and do not call a checkout clean. Limit: `HOME` and `XDG_CONFIG_HOME` say where your own Git files are, including Git's default ignore file, so a setting found there counts as yours and passes. Some other checks (the command line's clean check, worktree removal and the janitor's other reads) report only that cleanliness is unknown, without the reason. A global or system ignore file of your own, and other environment settings, work as before; nothing that writes changed. Reported as #962.
- **A lane id that is not a safe name can no longer shape where a lane's occupancy token is made (#927, #993).** The place a lane's occupancy token lives was built from whatever id it was given, so an id holding `..` or a separator could make or open a file outside the `lane-occupancy` folder. It now refuses any id that the lane id rules reject, before touching a folder. Nothing you run today could reach it: `wrap`, `lane restamp`, `lane abandon`, `lane gc`, delivery and worktree release already check the id first; this guards direct callers too. Reproduced by the contributor team.

## [0.106.0] - 2026-11-27

This release warns when work starts without the agreed check, keeps personal details out of status reports unless you ask for them, and makes first installs and clean-ups safer. From this release, `agenttalk task` prints advisory warnings when a design, build or fix order has no answered challenge behind it, uses an exemption outside the fixed list, or has run past its agreed time or two fix rounds without a recorded decision; it never refuses the order. `agenttalk overview --drift` shows the same picture for the whole team. Status reports and capacity lines now leave out folder paths, the project ID and account details by default. The setup brief and the user manuals now install the same release as the README, the first `agenttalk doctor` run reads less like a failure, and the README says what to do when a Windows security policy refuses to start agenttalk. A seat that starts slowly is no longer refused. When Git cannot check a folder, clean-ups and the checks that close a piece of work now say "unknown" or stop with repair steps, instead of calling it clean, and clean-ups no longer remove a folder that another piece of work still uses.

After upgrading, preview the skill update with `agenttalk install-skills --dry-run --force`, back up any local edits you want to keep, then run `agenttalk install-skills --force`. The plain command keeps files that differ, so it cannot refresh changed skills. This release changes several skills, including the challenge skill, so every seat needs the update. A script that reads the folder path or project ID from `agenttalk status --json` now needs `--show-personal`.

### Added

- **Drift visibility: warnings when work is ordered without a challenge, and a read-only report (#923).**
  Teams sometimes did more work than was agreed. `agenttalk task` now prints advisory lines before it stores
  a design, build or fix order that has no answered challenge verdict behind it, an exemption outside a fixed
  list, or a work item that passed its agreed time allowance or two fix rounds without a recorded decision
  (`narrow`, `stop` or `continue`). Nothing is refused and delivery is unchanged. `agenttalk overview --drift`
  shows the same picture for the whole store. The time shown is elapsed task-hours, a proxy that includes
  waiting, not effort. The check reads the store once more: about +0.4 s at 5,000 and +2.1 s at 20,000
  messages (medians); a stored index is the follow-up if that hurts. Older orders are shown as unknown. Both copies of the challenge skill describe the
  new meta keys (`allowance`, `decision`, `decision_reason`).

- **The lead setup brief explains how to run a Claude seat in a strict permission mode (#826).**
  Before this, the brief said that a wrapped Claude seat runs with no approval prompts and no
  sandbox unless you choose another mode, and left the rest to the team. Now its step 10a gives a
  starting set of allow and deny rules for Claude Code's `dontAsk` mode, based on one that another
  team built and tested on Windows with Claude Code 2.1.326 and agenttalk 0.105.0 (issue #823).
  It covers the rule for the agenttalk command a strict seat is given (the interpreter's path
  written out, with the rule the wrapper prints from #828 on, and the older `PATH` workaround for
  versions before it), the rule that lets a seat write its reply drafts (with the two-slash form
  for absolute paths on Linux and macOS), which settings files Claude Code adds together, how a
  strict seat gets its own rules when its launch does not load `CLAUDE.local.md`
  (`--append-system-prompt-file`), and how to test your own rules. Every statement about Claude Code says whether the other team reported
  it, agenttalk's maintainers measured it, or Claude Code's documentation says it. It also says
  what such rules cannot catch: git options and settings that write or read files or start a
  program, `git branch` changes, reads that name no file such as `grep -r`, and agenttalk's own
  `--file` option, which reads any file the account can read even when shortened to `--fi`
  (#827). It is a guardrail, not a sandbox: anything the rules allow runs with the user account's
  full rights, and only a separate account, virtual machine or container keeps the account's
  secrets and the seats' settings files out of their reach.
  Steps 4 and 5 gain two short notes: the user account's own Claude instructions reach wrapped
  seats too, and on Windows the process number the start script saves belongs to a launcher.

### Changed

- **Status hides personal paths and project ID by default (#870).** `status --json`
  omits `root`, `project_id` and `hmac_key.path`, so scripts reading those keys must
  use `--show-personal` to recover them. Text marks them hidden. The option also
  replaces the unreleased `--show-account` on status and capacity. Home and external
  local app-data paths in status free text are replaced by placeholders by default.
  The text `powershell:` line hides its path; JSON omits `powershell_host.path`,
  `.identity`, `.project_id` and fields outside its allowlist. The project root outside
  home and the project ID are replaced in free text as well.
- **Capacity headings now omit account identifiers by default.** This makes routine
  output safer to share. To see the operating-system login and home-folder fingerprint
  as before, run `agenttalk capacity --show-personal`. The same protection now covers
  `agenttalk status --json` (#867). A malformed account is not shown in the default capacity heading.
- **Status JSON no longer exposes account text by default (#867).** Each capacity
  reading with an account now has `account_group`, the sorted seats sharing it,
  instead of `account`; a script reading `account` now finds the key missing. To keep the old account text, use `status --json
  --show-personal`; to group seats, compare `account_group`. Budget readers need
  no change. The store itself records the login, so review it before sharing it.
- **Reopening a close now checks the revision against the checkout.** Git must
  resolve the requested revision and show it as HEAD, including when the close
  keeps its existing revision. A missing checkout, unavailable Git, unresolved
  revision, or different HEAD stops reopening without changing the record.
  Reopening without `--revision` checks cleanliness again, so a previously clean
  close can go on HOLD. A store outside a Git checkout can open with a full pin,
  but cannot reopen. Check out the revision in the checkout that holds the store,
  or pass `--revision` with its current HEAD. The HEAD check runs just before
  the close lock is taken, so a checkout moved in that gap is not caught.
  The close record also distinguishes unknown cleanliness from a checkout not
  shown clean, and the hold message no longer calls an unchecked checkout dirty.

- **A Windows Git write timeout now always says that Git's own programs may still be running (#791).**
  When a changing Git command runs past its time limit, agenttalk tries to stop the Git launcher and does
  not stop the programs Git started (for example a content filter), so on Windows the error now always adds
  that Git or a program it started may still be running and that you should wait before retrying or
  cleaning up. It no longer says the command "was killed" on Windows, because at most the launcher was
  stopped and even that is not confirmed. The same warned timeout error is raised when stopping or
  collecting the launcher itself fails after the timeout (for example a broken pipe), so lane setup still
  recognises the timeout and keeps its checkout. No program (such as `taskkill.exe`) is launched while this
  is handled. Pressing Ctrl-C at any point during the timeout handling now makes a best-effort attempt to
  kill and reap the launcher, step by step (it may not succeed if the kill and the reap keep failing), and
  raises the original interruption; a failing clean-up step or a second Ctrl-C from the keyboard is not
  meant to replace it (best effort, with limits stated in the code); this stronger clean-up applies on
  every platform, while the timeout message itself is unchanged outside Windows. A partial checkout or lock may still need recovery. Stopping the programs Git started on a time-out is done in the next entry (#907).

- **On Windows, a Git write that runs out of time now stops the programs Git started too (#907).**
  A changing Git command is now started inside a Windows job of its own: a group that Windows keeps the
  list of itself, which every program Git starts (hooks, content filters and their children) joins. If the
  command runs past its time limit, agenttalk stops the whole group in one step, collects the launcher, checks
  that nothing in the group is left, closes the group, and only then says that Git and the programs in its
  Windows job were stopped. If the group could not be made, or Windows would not put Git in it, or it could not
  be shown empty, the error keeps the earlier warning that a program may still be running. If the paused Git cannot
  be let go (a missing, failing or refused system call to resume it), the write now fails to start instead of running
  Git as the earlier code did; the paused Git is stopped and nothing is left running. A normal run is never stopped:
  nothing in the group ends with it, so a helper that Git starts on purpose, such as its file-system monitor, keeps running.
  A program in the group that asks to break away from it stays in it. Nothing is launched while the time-out is
  handled, and no process list, process id or start time is read to decide whom to stop. With a job, all of the
  time-out clean-up shares one 30 second limit (a count read after that limit has passed is not taken as proof,
  and an interruption during the start, right after Git was let go included, or during the time-out handling still
  stops the job); a write without a job keeps
  the earlier waits. If the clock reading that starts that shared limit itself fails with an ordinary error, the write ends
  with its own time-out error and the earlier warning, as for any other failure of the clean-up, instead of failing with an
  internal `AttributeError` (the final check was asked for a limit that did not exist; fixed in round 13). A program that another process starts on Git's behalf (a
  service or a scheduled task) was never in the group and is not covered. A partial checkout or a Git lock may
  still need recovery.

- **The release checklist now names the README as the only install pin.** Since the user manuals
  stopped carrying their own install line (#835), step 1 of the release ritual in
  `docs/ROLES-SKILLS-PROCEDURES.md` still said to update one in the new user manual, which a test now
  refuses. It now says to update the README's install line and its link to the lead setup brief only.
  Wording only.
- **Windows test jobs in CI may now run for 360 minutes instead of 330.** Between 16 and 18 November,
  18 Windows test jobs were stopped at the 330-minute limit without a single failing test, so pull
  requests waited for reruns. 360 minutes is the most GitHub's hosted runners allow; the 9,000-second
  limit for each test group inside the job is unchanged, and splitting the Windows job is the follow-up
  (#378). The evidence is recorded in `windows_timeout_reason` in `dev-gate.json`.
- **Each Windows test leg in CI now runs as four jobs instead of one, so none comes near GitHub's
  six-hour limit (#378).** Before, one job ran the whole suite from the source and then from the built
  wheel, in two groups each, and took up to six hours; four pull-request legs were stopped at that
  limit with no failing test. Now each job runs one of those four pieces. The longest piece took
  107.5 minutes in a sample of 37 master runs (12 to 21 November) and 116.4 minutes in this
  change's first CI run, whose longest job took 119.75 minutes; each job may run for 165
  minutes. The required `dev-gate aggregate` check expects all four pieces of every Windows leg.
  It fails when a piece is missing, doubled or from another commit, when the two pieces of a mode
  do not add up to the whole suite, or when the two wheel pieces tested different wheels. Linux
  and macOS are unchanged.
  `agenttalk dev-gate --ci-leg windows/<python> --part <part>` runs one piece.
- **macOS test jobs in CI may now run for 120 minutes instead of 90 (#378).** On 23 November
  2026, eight macOS jobs on master and three pull requests were stopped at the 90-minute limit
  without a failing test, while passing macOS jobs took 81 to 89 minutes; these stops caused
  repeated reruns and held merges. The test run's own limit inside the job (7,200 seconds) is
  unchanged, and Linux keeps 90 minutes.
- **The coding skills now say to use the seat's pinned runtime when there is one.**
  The craft-code, refactor-code, fix-ci and assurance-scan skills said to run
  `python -m agenttalk ...`, which runs whichever Python is first on the path. Each now states
  one rule: when `AGENTTALK_PY` is set, run agenttalk commands with
  `"$AGENTTALK_PY" -m agenttalk` in Bash or `& "$env:AGENTTALK_PY" -m agenttalk` in PowerShell,
  and otherwise use the form your project's agent manual gives (`python -m agenttalk`
  under Codex, `agenttalk` elsewhere). The Claude lead skill's two lane lines use the plain
  `agenttalk` it uses everywhere else. A reader without a pinned runtime sees no change. This
  is wording only: a command form cannot say which release a runtime is, so nothing here
  changes the version that runs.
- **The skill lint now checks the rule.** A plain module form (`python`, `python3` or `py` with
  `-m agenttalk`, with any spacing, in a code block, in a continued command or in text) is flagged
  in a Claude skill, and in a Codex or devkit skill unless that skill states the rule itself: when
  `AGENTTALK_PY` is set, give the pinned invocation in either shell, and otherwise the form the project's agent manual gives. A mention
  of the name, or the name in a comment, does not count. The lint's ignore comments work as they
  do for the command check.
- **A team with only one AI vendor now has a written way to review and merge.** The merge gate
  said the approving read comes "from another vendor when one is available". Read literally, a
  read by the builder's own vendor passed whenever the other vendor was missing, with no limit,
  no label and no later check. Now the procedures, the contributing guide, the README, the
  review playbook, the assurance and secure-coding pages and both lead skills give one rule. The read still comes from another vendor by default. When none is
  available, the lead waits if the change can wait; otherwise uses a second team's read by
  another vendor; otherwise a same-vendor read by a fresh reader who had no part in the change,
  backed by CI and, for code, a test that fails before the change plus deliberately broken
  versions the tests must catch. Such a GO carries `review_independence=same-vendor` on the
  reply and on the pull request, and another vendor reads the change again when one is
  available. It is never enough for money or paid spend, security, credentials or privacy,
  deletion or another irreversible step, a release, the settings of the automatic checks (CI
  workflows, linters, scanners and secret-scan settings), or this review rule and the shipped
  instructions that state it; with no other vendor at all, those need the operator's recorded approval. Nothing in the code
  enforces this. Run `agenttalk install-skills` after upgrading so that your lead gets the new
  text.

### Fixed

- **A failed list of checkouts is now "unknown", not "zero", in the janitor and in `doctor` (#901).** When Git could not list the registered checkouts (Git missing or not runnable, a failed or cut-short answer, text that cannot be read), the report printed `registered worktrees: 0` as if it were a fact, and the sweep treated the folders of a failed list as free to remove (a link could still be unlinked, and an empty sweep still pruned). Now the report prints `registered worktrees: unknown (<Git's reason>)` and an unknown dirty count, still lists the folders it can safely find, and says what to do: fix Git for that repository, review the `safe.directory` setting for one you trust, or upgrade Git (the list needs Git 2.36 or newer, with `git worktree list --porcelain -z`). `janitor --apply` then keeps every folder, links included, commits nothing, prunes nothing and exits 1, even when there is nothing to remove; the count after the prune says `unknown` and fails the sweep when it cannot be read. Git's own words are shown on one line, cut, with control characters written out. `agenttalk doctor` warns that the checkouts could not be checked instead of staying silent, and in its JSON output `scratch_hygiene.data.outside_worktrees` is `null` (not `0`) in that case; a list that can be read gives the same number as before and no key is added or removed. The report, the sweep's first list, the store fence and doctor now share one reading of the list; nothing retries it or falls back to the older text form. A Git that fails to run in any way is an unknown list like the others (before, such a failure that was not a system error stopped the command with an internal error instead). The janitor sets no time limit on Git, so a Git that hangs still makes the janitor and `doctor` wait (#931). The report still exits 0 when it gives a useful partial report and no scan root had an access error; an access error gives 1, `--apply` with a failed item gives 1, and a refusal by the store fence before the work starts gives 2; a refusal during `--apply` (at the sweep's later checks, or at the count after the prune) fails the sweep with 1 and the report and its summary are still printed. The check made at the delete still looks only at the checkouts under a folder, so a checkout registered after the first list whose path contains the folder, or registered during the delete itself, is not seen.

- **The setup brief installs the release the README installs, and the README says what to do when Windows refuses
  to start agenttalk (#716, items 6 and 7).** Before this, the brief's step 2a still installed v0.101.1. Now it copies
  its tag from the README, and its record of the v0.101.1 checks is unchanged. If a policy such as Device Guard refuses
  `agenttalk.exe` or `pip.exe` (exit code 4551), the README now says to keep using the `python -m` forms.

- **Windows process-list failures now stop supervisor operations (#905).**
  Selecting or validating the PowerShell host, preparing or committing its scheduled task, and claiming the supervisor now stop with exit 3 and name the failing Windows call if Windows cannot list processes, even where the list is not needed.

- Three journal tests now allow a slow writer to finish before checking its events, and check the close ended cleanly (#906).

- **Close checks no longer report hidden submodule work as clean (#796).**
  Ordinary closes hold and acceptance closes are refused when submodule work cannot be checked; close now explains the hold.

- **Closes now hold and show repair steps when their saved checkout cleanliness is damaged (#798).**
  If the saved record cannot say whether the checkout was clean, the close stays on HOLD and shows repair steps,
  even when its saved review requirements are damaged too.

- **Closes also hold when saved isolation or dirty-artifact fields are damaged (#809).**
  A damaged field no longer waives isolation or counts as a recorded diff; the close names how to start again.

- **Reopening a close no longer records a checkout as clean when Git cannot check it (#810).**
  The close instead records the checkout as not clean and warns that Git could not check it.

- **Opening a close no longer records a checkout as clean when Git cannot check it (#862).**
  Teams whose store is outside a Git checkout will see ordinary closes hold until they record a diff artifact.

- **A dead letter can no longer be requeued twice by accident (#891).** Previously, rerunning the command for a message, review result or other reply, rescind, end, or task or review request without a request ID exited 0 and sent another copy; now a repeat for every kind exits 2 and names the first copy. When that copy is still found, the refusal says the dead letter was “already requeued as” the copy and says where it is. When the record says the copy was published but it is no longer found, the refusal names the record and copy, says it “was published,” and says the copy is no longer in the places the store keeps; this also exits 2. An incomplete claim from an earlier store session has different wording. A live task or review request with the same request ID, or an unreadable record, also causes exit 2. Scripts should account for these forms rather than matching only “already requeued.” To send deliberately again, pass `--again --reason TEXT`; the reason is recorded. A task or review request with a live copy of the same request ID remains blocked even with `--again`. An older non-opener dead letter, or a dead letter of any kind with no request ID, requeued before this change has no record, so its next requeue is accepted once before later repeats are refused. Scripts that deliberately repeat the command need the new flags.

  An interrupted deliberate repeat keeps its earlier copy and reason in the requeue record, so a plain retry is refused when an earlier copy exists. Older versions ignore these optional record fields and cannot provide that protection. Retry advice after a reset keeps `--again` and its reason. Printed retry commands name the store with `--root`, even if the original command did not; refusal advice puts the command on its own indented line without a trailing full stop. A retry suggested for a different copy does not carry the original item's override.

- **The ordinary clean-up (`janitor --apply`) now keeps a checkout that an active lane, a launch or supervisor record, or a running lane session still uses, and says why (#858).** The release step already refused such a checkout, but the routine sweep removed it right afterwards, so a lane that was still working lost its folder (its commits and branch stayed in Git). The sweep and the plain report now apply the release step's activity rules to every registered checkout a candidate would take with it: the report shows `REFUSED (kept)` with the reason, a folder holding several checkouts is kept whole when one is in use, nothing is committed to a kept checkout, and a record that cannot be read or placed keeps the checkout and says so. A kept checkout is an expected refusal, not a failure; a check that itself fails is reported as FAILED. `--apply` reads the records again, holds the lanes' occupancy claims through the work-in-progress commit and the delete, compares the checkouts under the folder with the ones it checked (a folder that held none too), and then, holding the lane writers' lock through that folder's delete, makes its last read of the records and claims any lane that names a checkout only by then. The plain report lists every kept checkout, even past the 15 it lists by age. The comparison at the delete reads Git's list of checkouts as the bytes Git wrote (NUL-separated), not as text decoded with the console's encoding and split into lines, so a checkout registered under a name with an accent, a non-Latin letter or a line-separator character is seen like any other (before this, such a name read as a path that does not exist and the checkout was deleted with its unsaved files); a list that cannot be read reliably keeps the candidate as FAILED, not checked. Every refusal because something uses a checkout now ends with what to do next: leave it until what uses it has finished (or the record that names it is retired), then run the sweep again. When Git cannot list the registered checkouts at the delete, the sweep now keeps the candidate and reports it as FAILED (exit 1) instead of reading the failed listing as "none registered"; so the sweep now keeps every candidate when Git cannot list its checkouts (links aside); each one is reported as FAILED with the reason and what to do: fix Git for that repository, then run the sweep again. The report lists these under their own heading and never advises removing them by hand (the "look at each one, then remove it yourself" advice stays only for a candidate that was fully checked and whose delete itself failed; a candidate whose path changed since it was found, or whose checks did not complete for any reason, counts as not checked). When the report's own strict listing of the checkouts fails (so its list comes from the older reader, which turns a name with an accent or a line-separator character into a path that does not exist), the sweep decides nothing from that list: every candidate that is not a link is kept and reported as not checked (fix Git for that repository, then run the sweep again), and the preview says so. Before this, a checkout with such a name that held the candidate (a task folder inside it) was not seen by the check for a candidate inside a registered checkout, and the unsaved files in that folder were deleted. The sweep's search for what to remove now decides which checkouts belong to the repository from that same exact list (it used the older text reader, so a separate clone sitting at the name that reader made of a registered checkout, such as `cafÃ©` next to `café`, was taken for the registered checkout and removed with its unsaved file); that clone is now refused and kept, and with no usable list nothing under `.worktrees` is offered. A recorded path that was absent when the records were read is looked at again by its exact name just before the removal: on Linux and macOS a trailing backslash belongs to a name, so such a name is no longer watched as if it had none, and a link to the checkout created under that exact name in the meantime keeps the checkout. On Linux and macOS, a checkout whose folder name ends in a backslash is still named by a record that names a child that is not there below it (the check turned that backslash into a slash and placed the child beside the folder instead of below it, so the checkout could be removed while a record named it). A checkout registered at the root of a drive (such as `c:/`) or at the filesystem root (`/`) is likewise still named by a record that names a folder inside it (the check looked for children under a doubled slash, so every folder in the drive read as unrelated and the checkout could be removed while it was in use). Under a store fence, the check of where the registered checkouts are now covers the exact paths that the report, the sweep and a release go on to probe (the older text reader cut a name containing U+2028 short, to a path that does not exist, so a registered link with such a name that led outside the fence passed the check and `git status` could rewrite an index outside it); a list of registered checkouts that cannot be read reliably under a fence now refuses, in every mode. Every later reading of that list (the sweep's last look before a removal, and release's own readings) refuses a registered path outside the fence the same way, before the janitor or release probes it, so a checkout registered outside after the first check is refused instead of probed (the fence's own path resolution can still follow a link on the way to a refusal, for a registered name that is a link to an outside folder; that is #913). Under a fence, a path that a lane or launch record names is fenced before anything looks at it, the repair advice for a damaged lane row included (it used to look at the row's other saved path first): a path outside the fence (a network path included) keeps the checkout, and the report says that the record names a path outside the fence, instead of reading the path as unrelated; a path that is inside as written but is a link leading out is refused by the fence's own check, which resolves it first (#913). The release's look for the other names of the origin's hard-linked files (run by `--release` and `--release-report`) no longer resolves a link inside the fence: a new keyword of `store.check_second_names` (`follow_links`, true by default, so every other fenced command works exactly as before) lets the walk pass over a link, never follow it, and only the release asks for that; the verdict is the same, shown by a test. A checkout whose name has a line-separator character reaches that look too (master refused such a name, because it read it cut short; the exact reading of names, which stays, lets it through to the look); that came with the exact reader and is closed here. The release also refuses an origin outside the fence, or a network path, from the path as written, before anything resolves it. When the fence refuses a path after the preflight (a checkout registered outside the fence in the meantime, or an activity record that names a path inside the fence which is a link leading outside), the sweep now stops there: it runs no further candidate and no `git worktree prune`, reports it, and exits 1. A record path is refused in one of two ways, with two outcomes (adopted by the maintainers' lead's message of 2026-11-25 02:18 UTC): refused during a look (the path was inside the fence as written, the fence resolved it and it led outside) stops `--apply` as above, and `--release` keeps the checkout; refused from its text alone (outside the fence as written, or a network or UNC path, never looked at) keeps that checkout and the sweep goes on, `--release` keeps it too. `--apply` decides only on its own read of the records: a refusal by the fence in that read stops the sweep whatever the report's preview saw earlier. Not changed: the rules for what a release accepts, the lane and record formats, and the checks of links, ignored files and nested content. A record is evidence of use, not proof that a process is running; a checkout Git does not list is not covered, and a rename by another program in the instant before the delete cannot be stopped by a path check. A lane record whose id is not a safe lane id keeps the checkout it names, on release and in the sweep, before anything claims its lane, so the lane's occupancy file can never be made outside the store.

- **The janitor's release no longer removes a checkout that a launch or lane record names through a link it cannot follow (#853).** `janitor --release` compares every path in the lane, supervisor and launch records with the checkout. On Windows a folder link (a junction) that is locked or not allowed to be read used to give a half answer that still looked like an unrelated folder, so a record naming the checkout through such a link did not stop the removal. Now the paths are resolved strictly: one that cannot be placed keeps the checkout, says which record and which field could not be checked, and does the same in the preview. A folder that is really gone, however deep, an unrelated folder and a record of a retired lane behave as before; a link whose target is gone, or a file where a folder should be, is not taken as proof that a path is absent. A name that was read as absent is looked at again just before Git removes the checkout, and one that exists by then keeps it. That second look also covers lanes that have ended (delivered or abandoned) and the checkout paths they keep for a session that is still running: the last read before the removal reads every lane again, so a session on an ended lane whose saved folder appears as a link to the checkout at that moment keeps the checkout, and the message says to run the release again. Technical: `_names_checkout` uses `lanes.canonical_host_path_checked` through a new `_placed` that also places a path with more than one missing part.

- **A swapped folder can no longer redirect the delete of a delivery's prepared copy (#843).** When a lane delivery finishes, agenttalk deletes the prepared copy of the delivery record. It checked that the two folders holding it were real folders and then deleted by name, so a program of the same user that swapped one of them for a link in that instant could make the delete remove a file of the same name somewhere else. The delete is now made through the two folders held open after the check (relative to them on Linux and macOS; on Windows by holding both so they cannot be renamed and deleting through their real path), so a swap has no effect. Where that cannot be done the copy is left in place, with the same message as before. This makes the statement in the #771 entry below, that the prepared copy is never removed through a linked or junction folder, true without that narrow gap. Technical: `lanes._remove_in_managed_folders`, used by `_lane_remove_prepared`.

- **Three first-run messages now say what they did (#829).** `roster set-model-vendor` printed the same
  line for every seat; now it names the seat and the change, for example "roster: worker model vendor
  set to openai (operator-configured, not provider attestation)." or "... cleared ...", so a script
  that sets several seats can tell them apart. `install-skills --claude-only` and `--codex-only`
  installed the dev-discipline pack into both the Claude and the Codex skills folders without saying
  so; now their output adds one line that says this and that `--no-devkit` leaves the pack out, and
  their help says the same. With `--devkit-only` the line says instead that the flag has no effect.
  What gets installed is unchanged, with one exception: `--devkit-only` together with `--no-devkit`
  used to install the pack anyway, and is now refused before anything is written, because the two
  contradict each other. A Claude seat with no capacity reading
  yet read like a fault: `status` showed `capacity=unknown(claude_source_not_configured)` and
  `capacity` said "Claude capacity source not configured", even for a seat that had simply not had its
  first turn. Now `status` shows `capacity=unknown(no reading yet)`, and `capacity` explains that a
  new seat usually gets a reading after its first turn and when to set up a status line. The reason
  code `claude_source_not_configured` is unchanged wherever programs read it (`status --json`, the
  capacity file, the dashboard data), and the dashboard page still shows the code as it is (issue
  #824, items 1 to 3).

- **A strict-mode Claude seat whose Python sits in a folder with brackets now gets the full-path form too.**
  Since #828, a Claude seat in a stricter permission mode is told to run agenttalk through the full path
  of its Python, but a path with `(` or `)`, such as one under `Program Files (x86)`, fell back to the old
  form, which such a seat cannot run. A live Claude Code in `dontAsk` mode was tried with the rule for a
  path holding `Program Files (x86)`: it allowed only that exact command, the same as for a path without
  brackets. So the wrapper no longer refuses brackets. It still refuses a `*` (a rule reads it as "any
  text"), characters that are unsafe inside double quotes, and a path that is not an existing full path
  (#860).
- **`agenttalk doctor` no longer calls the PowerShell host check "not needed" while a seat that left the
  team list may still run a continuous Codex wrapper.** Retiring, renaming or removing a seat leaves its
  health marker behind, and its wrapper may still be running. Doctor now reads those markers too: a
  continuous Codex marker of a seat that is no longer on the roster keeps the missing-PowerShell error,
  names the seat with "(not on the roster)" and says which marker file to remove once no wrapper runs for
  it. A marker that needs no host still gives N/A, and one that cannot be read gives "could not check"
  (#847, #869).
- **The skills check now reads the pinned-interpreter rule correctly (#801, #861, #864,
  #865).** The check tells whether a skill states the rule "when `AGENTTALK_PY` is set, use the
  pinned command; otherwise the plain one" before it shows the plain `python -m agenttalk` form.
  It was fooled in four ways, which are fixed. A "do not" after the pinned command ("must not be
  used") now stops the sentence from counting as the rule. A command split over two lines (a
  Bash backslash or a PowerShell backtick) is read as one command. A period inside a code span
  (such as `-m agenttalk.assurance` or `reply.md`) no longer ends the sentence early, and a
  period right before a closing quote or bracket now ends it. A Windows drive path, including
  the drive-relative kind like `<drive>:file`, no longer counts as the end of a sentence part.
  The bundled skills are unchanged: the check gives the same answer for all of them.

- **One message file nested too deeply no longer stops every command (#874).** A file in the message
  folder holding JSON nested so deeply that Python cannot read it used to stop `status`, `doctor`,
  `threads`, `drain`, `recv`, `send` and `prune --invalid`, the dashboard's message list, checkpoints and
  the archive step with a Python error, so one damaged file stopped the whole team from talking. Now
  such a file is treated like any other invalid message file: the good messages beside it are still
  delivered, `send` works, and `status --json` lists it under `invalid_messages` with the reason
  `invalid JSON: nested too deeply` (the same `invalid JSON` start as before, so the
  `message_json_invalid` code is unchanged). `prune --invalid` moves it into the quarantine folder
  like any invalid file; it never deletes. The same fix covers three more readers that had the same
  weakness: `dead-letter show` (prints `<unreadable payload>`), `dead-letter requeue` (refuses, and
  publishes nothing, for a damaged stored message, or for a damaged requeue record of a task, which an explicit
  `--again --reason TEXT` replaces, a too-deep record included) and the note file that
  `dead-letter list` reads beside a dead letter (the letter is still listed). No exit code and no
  `--json` shape changes. Not changed here: the message scan has no file size limit
  (checkpoints do), and a message that parses but has a deeply nested field is handled as before.

- **A wrapped Claude seat in a strict permission mode can now send its replies by command (#828).** In a Claude
  Code mode other than `bypassPermissions` (`dontAsk` was measured), a command that starts with a
  variable is refused even when an allow rule matches it, and the wrapper told every Claude seat to run
  `"$AGENTTALK_PY" -m agenttalk ...` (issue #822). Before this, such a seat could not reply, report
  progress or send by command. Now the wrapper writes the Python interpreter's full path into that
  seat's instructions (`"<path with forward slashes>" -m agenttalk ...`), tells it to use the Bash tool,
  and prints at start the allow rule the team can add, for example
  `Bash("<env>/Scripts/python.exe" -m agenttalk *)`. The wrapper never adds the rule itself: in a
  strict profile the team decides what a seat may run. Seats in the default `bypassPermissions` mode,
  and Codex seats, see no change. A strict seat keeps the old form when the interpreter's path is not
  an existing full path, is not safe inside double quotes, or holds a character that has a meaning in
  the printed rule. Those characters are `*`, which a rule reads as "any text" even inside quotes, so
  a path such as `/opt/pinned*/bin/python` would let the rule allow other programs too, and `(` and
  `)`, which enclose the rule. The source is Claude Code's permissions page
  (code.claude.com/docs/en/permissions, "Wildcard patterns"). Not changed here: the skills (they keep
  their `AGENTTALK_PY` rule), the supervisor's own resume rule `Bash(agenttalk *)`, the PowerShell
  forms, and the lead setup brief (#826 changes it).
- **A settings file nested too deeply no longer crashes agenttalk (#846).** A team
  configuration or PowerShell host selection file holding JSON nested so deeply that
  Python cannot read it is now reported as damaged: doctor names it and goes on with its
  other checks, other commands print one line and stop, and `init --force` can repair
  such a configuration.

- **Cleanup keeps files that Git has been told not to check (#794).** Lane cleanup
  and the scratch janitor keep checkouts when Git could be hiding tracked work,
  including unedited files marked assume-unchanged or present skipped files. Files
  omitted by ordinary sparse checkout pass this new check. Both cleanup paths also
  keep submodule folders with content, even when Git has not initialized them;
  the janitor does not try to save nested work in a parent WIP commit. Inspect and
  save the work before clearing flags or removing a submodule yourself. Deliberately
  assumed files, including projects using `core.ignoreStat=true`, make live-checkout
  close HOLD without a dirty artifact, even from a store below the Git top-level,
  until inspected and the flags cleared, or a truthful dirty artifact is recorded.
  Status now shows submodule changes hidden
  by project settings: even one untracked build file can cause close HOLD; clean
  the submodule or record a truthful dirty artifact. Scratch release keeps its
  existing stricter rules.

- Sending while the store is reset now stops cleanly if its prepared message was removed, without leaving a missing message in the new session's history (#772). Send it again after the reset finishes; for any dead-letter kind, retry the same requeue command to keep its original correlation; the advice preserves an explicit store root and prints the command separately. A refused prepared send ends with these codes (already so since 0.105.0, now documented and tested): `send_rejected` for a web-intent send, and HTTP 409 `lead_chat_send_rejected` for a lead-chat send.

- **`lane assign` reads a relative `--worktrees-root` from the store folder, wherever you run it (#788).**
  Before, running `lane assign` from a subfolder with a relative `--worktrees-root` could fail
  with an unclear message ("could not read worktree toplevel"), could leave a folder with
  agenttalk's marker file in the wrong place, and a path with `../` could slip past the check
  that the folder lies inside the store folder (the folder that holds `.agenttalk`). Now a
  relative folder is always read from the store folder, every step and Git use that same
  folder, and a new lane records it as a full path. A folder outside the store folder is
  still refused, now checked against the right folder. Before anything is created, lane
  assign now refuses a `..` path component or a folder whose location cannot be established
  (for example one it may not read, or a broken link).
  On Windows it also refuses path components made only of dots and spaces or ending in a
  dot or space (except a single `.`), paths that depend on a drive's current folder or on
  the current drive
  (such as `C:x` or `\x`), and device, extended or stream spellings (such as `\\?\C:\x`
  or `lanes:x`). These refusals apply to full paths too. Existing lanes are not changed.

- **Lane cleanup checks the intended checkout and protects new files during removal (#782).**
  When agenttalk removes a lane's folder, Git itself now also looks for new files, even if
  the project normally hides them. A damaged checkout stays in place. If the folder is
  already gone, Git is allowed to clear its record; the existing lane checks still decide
  whether a removal is attempted.
  If a new file appears between agenttalk's check and Git's removal check, the folder is kept.
  After a failed lane setup, cleanup also clears Git's record of a checkout whose folder
  is gone and the record still identifies that lane's branch, so the lane can be assigned again.
  A locked checkout keeps its branch whether its folder is present or gone, and the message
  explains how to unlock it before removal, after waiting for any timed-out setup to stop.
  Cleanup leaves a folder alone if it cannot confirm that the checkout belongs to this
  lane setup. It also keeps the lane branch while any other checkout is using it.
  If another Git process changes the checkouts during this cleanup, a folder or branch
  may stay behind and need manual cleanup; follow the message's steps where provided.
  Git's own checks prevent this cleanup from removing a checkout with uncommitted changes
  or new files that Git does not ignore, or deleting a branch that is checked out. Two
  narrow cases remain (#792): if another process swaps a different clean checkout into the
  planned folder at the moment of removal, that checkout's ignored files can be removed.
  If the lane branch moves to a new commit between the tip check and deletion, that commit
  can be left without a branch; it can still be recovered using its commit id.

- **New files count as unfinished work even when Git hides them (#780).**
  Before, a Git setting could hide files that had not been added to a commit,
  so `close open` or `close reopen` could record the folder as clean. They now
  record it as dirty. The scratch janitor also checks for these files before
  cleanup and after its work-saving commit, so work left behind is not mistaken
  for a clean folder.
  Lane abandonment, garbage collection and cleanup after delivery also keep a
  worktree that has uncommitted changes or new files, even when Git hides them.
  If a failed lane setup leaves its folder in place, it keeps the lane branch too
  and explains how to clean up. If no folder or checkout record was created, cleanup
  still deletes the unused fresh branch so the same lane id can be assigned again.
  A timed-out setup keeps its folder and branch because a hook may still be running.
  Its recovery note explains when to rebuild an incomplete index and clear a leftover index lock,
  then restore only missing tracked files without overwriting existing files. After removal,
  an unreadable checkout list keeps the branch and the note reports that the folder was removed.
  The branch steps check the tip against the full recorded base commit before forced deletion,
  so a base not merged into the main checkout can be retried; the note prints its commit id.
  Other changes can still block ordinary removal; force removal is a manual
  choice only after inspecting the folder, saving work and explicitly confirming its deletion.
  If your project used that setting to hide its agenttalk store, add `.agenttalk/`
  to `.gitignore`; otherwise closes will now HOLD while those files are untracked.

- **Running doctor in a folder that is not set up leaves it untouched (#769).**
  The PowerShell check no longer creates a store lock there, so a later run in a
  child folder still checks the child. Its result and exit code stay the same.
  If an earlier doctor run left a `.agenttalk/` folder containing only
  `.powershell-host.lock.generation`, you can safely delete that folder: it
  holds no messages or roster, but can still make folders below it look like
  part of the same project. Do not delete it if it contains anything else.

- **A committed delivery with a damaged checkout path can finish publication (#771, part of #729).**
  Retrying `lane deliver` publishes the existing evidence and leaves cleanup pending,
  without using the damaged path. (One shape is the exception: a delivery committed with a
  relative worktree path and no absolute canonical path in its saved copy cannot be
  completed by this version. It is kept and reported instead, see below and #787.)
  This also holds when the path was already blank or
  relative before an older version prepared that delivery: the saved copy of the lane
  carries the same damage, and a valid committed final is still published instead of
  being set aside, from the folder it was made in or from any other: a blank or relative
  saved canonical path is not read against the retry's folder, and the checkout itself is
  still checked against Git. A saved copy of the lane whose worktree path is not a full
  absolute path (relative, or a Windows `C:x` or `\x`) is never read against any folder
  (from inside some other checkout that would read the wrong one). Two cases: (1) if the
  saved copy also holds an absolute canonical path, the checkout is verified through that
  path, from any folder, and the publication and its rollback then go exactly as for the
  same delivery with an absolute worktree path: same checks, same refusals, same rollback.
  The worktree cleanup after a publication is not covered by this: it still reads the
  lane row's own path, so a relative row path is still read from the folder the retry runs
  in there (a separate follow-up); (2) if it holds
  no absolute canonical path, the retry changes nothing (the committed final, the pending
  delivery and the lane row stay exactly as they were, even if another lane became active or
  a release barrier was sent since the first attempt, because this is decided before any
  rollback; a final that fails its integrity check is still refused as before) and says: this version cannot
  complete this delivery; the evidence is kept; report it. Replacing `worktree_path` in the
  lane row does not help there, because the check reads the saved copy of the lane inside
  the pending delivery, not the row; completing such a delivery is not built yet (follow-up
  #787). Without a valid
  committed final, such a delivery is still refused. Once the original checkout is gone,
  the lane can be retired with
  `lane abandon --acknowledge-missing-worktree`; if the saved canonical path is relative,
  repair it first (set it to the checkout's real absolute folder; removing it does not help
  when it is the lane's only saved checkout path, because there is then nothing to
  acknowledge), because retiring the lane does not clear it. A lane whose saved worktree path is relative
  cannot be acknowledged as missing at all: the folder it names depends on where the command
  that wrote it ran, which cannot be recovered. `lane abandon --acknowledge-missing-worktree`
  then refuses and records nothing, for every spelling that is not absolute (a Windows
  `C:x` or `\x` included, and a path of only spaces, which Git allows as a folder name: only
  an empty value is retired directly); replace `worktree_path` with the checkout's real
  absolute folder (if a folder with exactly that name exists where the lane ran, write its
  absolute path) or, when the checkout is really gone and no such folder exists anywhere, set
  it to empty text (`""`), and acknowledge again (removing the field does not help: a lane
  with no worktree path has nothing to acknowledge and stays active). This replaces the earlier behavior, where a
  relative path was read from the repository root and a missing folder there was
  acknowledged. The advice for a damaged checkout field follows the lane: when a delivered
  lane's delivery is unfinished it says to run `lane recover` first, and for a relative
  worktree path it says to replace it before retiring the lane. A saved path that holds an
  embedded NUL character is refused as damage in its own field, like a blank one, instead of
  ending in a bare lookup error. `lane status` names `lane deliver` alone, not `lane recover`,
  for a lane whose publication is finished and whose cleanup is still pending. If that
  cleanup marker is damaged (not an explicit true or false), no command clears it, so
  status says to set `cleanup_pending` in the lane's record in `lanes.json` instead:
  `true` if the checkout still needs removing, `false` if the cleanup is done.
  Every message about an existing lane's record that suggests a lane step (status, abandon,
  deliver, recover, check, workspace, reset and the worktree release) now asks the same damage
  check first and names only a step that runs on that state. The two early refusals of
  `lane assign` (the lane already exists; the delivery marker is not complete) are not part of
  this and are unchanged: for a damaged row `lane status` keeps only the
  acknowledgement step from the damage message (it no longer adds `lane deliver`, which
  refuses there); the record-only retirement skips a damaged saved path (blank, whitespace,
  or with an embedded NUL) and looks at the healthy one; `lane recover` says so for a
  committed final that this version cannot complete instead of naming `lane deliver`;
  `reset` points at the step `lane status` prints; and the worktree release refusal keeps
  the reason ("contains an embedded NUL character") instead of calling the path relative.
  For a committed final that this version cannot complete, `lane deliver` and `lane status`
  now print only that report (the evidence is kept; report it): `lane deliver` no longer adds
  "retry the same command", and `lane status`, in its text and in its `--json` output, no
  longer offers `lane deliver`, `lane recover` or a repair step there (also when the current
  row was repaired since: the saved copy inside the delivery is what cannot be located). A saved path that holds a character that cannot be written to
  `lanes.json` (an unpaired surrogate, which a JSON escape can store but the file, saved as
  strict UTF-8, cannot hold) is refused as damage, with that reason.
  A saved canonical path like that is refused before any save, with the repair advice for a
  canonical path, so retiring a lane no longer ends in a bare encoding error. A committed
  delivery whose saved worktree path is only spaces (Git allows such a folder name) is now
  treated like any other path that is not a full absolute path: its checkout is verified
  through the saved absolute canonical path from any folder, or, with none, the delivery is
  kept and the same report is printed. A retired lane whose saved worktree path is only spaces
  (or another non-absolute spelling) still blocks the checkout release, so `lane status` keeps
  listing it, with the replace-or-empty advice, and the release refusal gives that advice
  instead of "use a new lane id". A saved worktree path that holds an unpaired surrogate gets
  the same hand-edit advice as a canonical one (no command can save the lane while it is
  there), never the acknowledgement step.
  When a lane's own saved checkout path is damaged but its other saved path still names a folder that
  exists, the advice no longer offers the missing-worktree acknowledgement (it is refused while the folder
  exists, and so is a plain `lane abandon` while a field is damaged): it says to set the damaged field to
  the folder's real absolute path in `lanes.json`, then run `lane abandon`. The advice says only what was
  found: a real folder is called a folder; a file or a link (a link is never offered as the value to set) is
  called that, with the two ways out, both of which repair the lane's own record in `lanes.json` and leave
  that entry alone, since a damaged record can name a file that is not the lane's (name the real checkout
  folder in both fields, then `lane abandon`, or, with no checkout, set the field that names it to empty
  text and repeat the command); an entry that could not be examined is said to be
  unexamined, with the reason, and is not claimed to exist. In none of these is the missing-worktree
  acknowledgement offered. For a lane whose delivery is unfinished it says to run `lane recover` first and
  then repeat the command, which names what is left.

- **A queued launch for a lane with a damaged checkout path is denied and archived (#771, part of #729).**
  The next supervisor poll names the lane and damaged field without launching it,
  so `lane abandon --acknowledge-missing-worktree` can retire the lane afterwards.

- **Lane cleanup no longer removes a folder that belongs to another lane, or a file that belongs to no delivery (#771, part of #729 and #834).**
  Three damaged-record cases could lose work or delete an unrelated file; each now stops and changes nothing.
  A saved checkout name that is not a full path was read from the folder the command ran in when the checkout
  was checked, but from the store folder when it was removed, so one checkout could be checked and another lane's
  removed; the removal is now given the same full path the check read. A checkout that is not on its lane branch (it sits at the same commit)
  is accepted as that lane's only when no other lane's record names it and the lane branch is not checked out
  elsewhere; `lane abandon`, `lane deliver` and `lane gc --delete` all apply this. Another lane's record whose
  checkout path is not a full path (and that saves no full canonical path) also stops the removal, and the
  message names that lane and says to put its real folder in `lanes.json`, since that record could be naming the
  checkout. And a delivery retry deleted
  whatever file a damaged delivery record named as its prepared copy; it now deletes only the delivery's own
  prepared file, never one reached through a linked or junction folder, and says that it left the file alone.
  Two things more were closed in the same change. A checkout that another lane still lists among its earlier
  checkouts (after a forced reassignment) now counts as that lane's too. And a removal only takes a checkout that
  lies inside this store's folder, where `lane assign` always makes it: two stores that share one Git repository
  (a copied store folder, a restored `lanes.json`) could remove each other's checkouts, and `lane gc --delete` could
  also delete the other store's branch. `lane abandon`, the cleanup after `lane deliver` and `lane gc` now leave a
  checkout outside the store folder (or in a store nested inside it) alone and say so; `lane deliver` refuses such a
  lane before it writes anything. A lane whose checkout really is outside the store folder (a hand-edited
  record, a checkout moved away with `git worktree move`) needs the manual exit: inspect the checkout, save its
  ignored files, remove it with `git worktree remove`, then run `lane abandon --acknowledge-missing-worktree`.
  The same removals also stop when the checkout holds a store of its own (an `.agenttalk` folder, in any letter
  case, at its root or anywhere below it, which Git ignores and which would be deleted with it), and say where
  it is. They stop too for a directory link (a junction or symbolic link) named like a store folder, and on
  Windows for any directory link that leads out of the checkout, because some Git versions follow such a link while
  removing a checkout and delete what it points at. The undo of a failed `lane assign` stops the same way, so a
  store made in the new checkout by a hook is no longer deleted with it. A checkout that legitimately holds such a
  link takes the manual exit: remove the link yourself, then the checkout.

- **A blank lane checkout folder now gets a clear refusal (#729).** Commands and launches name the lane and damaged field before using its folder or changing it. Status lists the damaged lane, and the supervisor workspace map skips it while keeping healthy lanes. A relative `worktree_path` still works as before (except in a delivery that was already committed with a relative path and no absolute canonical path, which this version keeps and reports instead of completing: #771, #787), but a saved canonical path (`worktree_toplevel_canonical`) must be absolute: a relative one, including one an older agenttalk already saved, is refused by the lane commands (exit 2, and status lists the lane) until you edit that lane's record in `lanes.json`: remove the `worktree_toplevel_canonical` field (the lane then relies on `worktree_path` alone) or set it to the checkout's real absolute folder. The message names no command, because retiring the lane would not clear it for worktree release. One exception stays: a delivery whose committed evidence is already valid still finishes publication (exit 0), with its cleanup left pending: the checkout is not cleaned up and the field is left as it is until you repair it. A UNC share root such as `\\server\share` counts as an absolute path, with or without a trailing slash. Every recovery command names the lane you selected, never the id written inside its record. The record-only abandon option retires acknowledged damage without deleting a checkout; status stops repeating the advice and unrelated checkout release can proceed. Supervised seats are compared with any usable folder that remains; if none remains, the refusal says to stop them first. Saved paths are checked without trimming them. A usable folder that still exists prevents acknowledgement, even when the other field is damaged. `lane assign --force` no longer repairs a lane whose damaged field is not the one in use; retire it with the record-only option, then use a new lane id. The supervisor reports a damaged lane once per process, rather than on every poll.

- **The bundled skills no longer teach advice that went wrong (skills review of 0.105.0).**
  A first read of the 0.105.0 skills against the real commands found four pieces of advice
  that could mislead an agent, and a few smaller slips. All are fixed in both the Claude and
  the Codex copies. The code is not changed.
  - **Messages with accented letters could be stored garbled.** The send skills told agents
    to pipe the text into `--file -`. When standard input uses the Windows code page (the
    usual case on Windows), that text is read in it instead of UTF-8, so "ünïcødé" was stored as "Ã¼nÃ¯cÃ¸dÃ©", with no warning. The send
    skills and the README now say: write the text to a UTF-8 file and pass `--file <path>`.
    The piped form itself is a separate fix in the code (#779).
  - **The listen skills overstated what the bus proves about a sender.** They called a
    lead work order "authenticated" and said the bus skips "forged" senders. The bus checks
    that the sender's name is on the roster; it does not prove who wrote the message unless
    the store is signed (`agenttalk hmac-init`). The wording now says so. No safeguard is
    removed.
  - **The listen skills' table said an `end` message always ends the loop.** The same files
    say, correctly, that an `end` without the full authority markers is ignored. The table
    rows for `end` and `release` now say it too.
  - **The "is the worker's folder clean?" check could miss new files (#93).** A git setting,
    `status.showUntrackedFiles=no`, makes plain `git status --porcelain` print nothing even
    when there are new files, so a commit that was missing files could pass. The lead skills
    now use `git status --porcelain --untracked-files=all`, and put each worktree path in
    quotes so a folder name with a space works.
  - **Smaller slips.** Reply examples now carry `--from $SELF`, which the command needs when
    `AGENTTALK_SELF` is not set. Longer briefs and answers in the lead and listen skills now
    use a file. The risky case is a typed `-m "..."` with quotes inside it; a body held in a
    PowerShell 7 variable and passed as `-m $body` is stored exactly. The evidence reference now says the bus does require a
    reason for every `n/a` field (it accepts `na_reason_<field>`, `na_reason.<field>` or
    `na_reason`) and that using the single `na_reason` is the skill's own habit.
  - **The handoff skills no longer end a session on any `end` message.** They said "if the peer
    sends `kind=end`, the session is over". A bare `end` has no authority and is ignored, as the
    listen skills and the wrapper already say.
  - **The propose skills now work inside a managed wrapper turn, and no longer misaddress a
    proposal.** `propose` records no wait for a reply. In a managed turn the skills now send the
    proposal with `send --kind proposal --await-reply` and return to the wrapper; a person at a
    terminal still waits as before. The chosen decision-maker is no longer reset to the default
    peer, and the "counter" example now names the proposal it closes (`--to-request`), so it
    cannot close a newer, unrelated one. The handoff and propose reply examples carry `--from`,
    and the handoff "git status" example uses `--untracked-files=all` for the same reason as the
    lead skills (#93).
  - **Four small fixes in the devkit skills.** The close recipe in `system-review-protocol` names
    `--lane-artifact` and `--non-lane-isolation-not-asserted` and the `worktree_isolation_unverified`
    HOLD it otherwise always hits. The `definition-of-done` pin check now compares file contents
    with CRLF turned into LF, so a Windows install no longer reads as a mismatch. The
    `review-release-readiness` skill says `risk_class` takes one value and where secondary risks
    go. `routing.md` and `system-review-protocol` name the bus skills in both the Claude and the
    Codex form.
  - **A counter-proposal in a managed turn now waits for its answer.** The propose skills told an
    agent to send a counter-proposal with plain `propose`, which records no wait. In a managed
    wrapper turn they now send it with `send --kind proposal --await-reply`, linked to the old
    proposal, and return to the wrapper; a person at a terminal still uses `propose`.
  - **The assurance-scan skill no longer overpromises.** It said the scan never installs anything
    and never uses the network by default. The release profile's `python-build` step runs
    `python -m build` with build isolation, which can install build requirements (and so may use
    the network) even when the manifest does not allow network; the skill now says so. It also
    says the `deep` profile runs the same checks as `change` unless the manifest adds more. Three
    reference pages are corrected: the runner can exit 1 and still leave its artifact in place,
    `paths.include` is accepted but does not narrow a scan, and a baseline needs only
    `schema_version` because the loader fills in `baseline_id` and `findings`. The refactor-code
    description now fits both assistants.
  - **Review stamps.** These now say `reviewed-against 0.105` because the review read them in
    full: the send and listen skills for each assistant, the Codex lead skill, the shared devkit holder, the
    evidence reference, the Claude challenge, consult, propose and overview skills, the devkit
    review-code skill, and (from the later reads) the devkit migration, plain-language,
    write-for-humans, write-docs, thinking-games, test-docs, qa-strategy, tester-qa,
    test-coverage, test-integration, test-performance and test-security files. Every other file
    keeps its older stamp, including the two handoff skills, the Codex propose skill, craft-code,
    refactor-code, fix-ci and the assurance-scan files, which have an open finding or have not been
    read again since a fix. The Claude lead skill, whose two plain `python -m agenttalk` lines now say `agenttalk`,
    is stamped `reviewed-against 0.105` too.

- **Message ids in diagnostics and notices stay on one line (#765).** Reply-refusal and dead-letter commands, doctor, and generated notices show line breaks and Unicode separators in an id as visible codes. This keeps an id from adding a misleading line. A shortened display of an id you typed points back to the text you supplied. `dead-letter resolve` also refuses an agent name containing a line break or line separator, just as `dead-letter show` does. Stored ids and lookups are unchanged, and JSON id fields keep their original values; nothing needs to be done.

- **A seat that starts slowly is no longer refused as misconfigured (#714).**
  Before it starts an assistant, the wrapper checks that agenttalk runs. Each check allowed
  5 seconds, and a start without saved compiled Python files (a fresh checkout or virtual
  environment, or `PYTHONDONTWRITEBYTECODE=1`) can take about that long, so a healthy seat
  could be refused with "launch config-blocked". The checks now allow 30 seconds. When one
  runs out of time, the refusal says that agenttalk took longer than 30 seconds to start,
  names the usual cause and says what to try. A check of the bus Python that hangs is now
  refused; before, it was let through. On Windows a check also ends on time when a program it
  started keeps running (that program is not stopped). The one exception: if no temporary file
  can be made (for example, the temporary folder is not writable), the check falls back to the
  old way of reading its output, and on Windows such a program can then keep it waiting past
  its limit. When a check refuses a lead's regular sweep, the wrapper now says why on its
  error output and in its health, and the notice after repeated failures names the reason.

- **`lane check` and `lane deliver` judge what a delivery really writes (#671).** Before, a lane that
  merged its own target branch was held with `out_of_bounds_path` for files the target had changed,
  and a lane that undid a target change, or whose edit a target rename carried outside the lane,
  could be waved through. Now the lane is compared with its one merge base with the target, and the
  paths Git's own merge result would write on the current target are judged too. What you will
  notice: a lane that only merged its target is no longer held for the target's files, unless its
  latest commit is already part of the target (then there is nothing newer to compare, so it is
  still compared with the commit it started from and can still be held for files outside its
  paths that came in through its own history); a lane whose
  edit the target moved outside the lane is held, naming the real destination, and the remedy is to
  merge the target and move the edit, widen the lane, or ask for the move to be reversed; a lane
  that undoes a target change is held on that file. When the lane and its target have several merge
  bases, the new hold `ambiguous_merge_base` says to merge the current target into the lane and
  check again. A delivery interrupted under the old rule can still resume if its saved checks match
  the new result. If the new checks differ, it is refused at its final re-check ("terminal evaluation
  differs from the prepared GO snapshot"); if the lane is now held, it is refused with "terminal
  verdict is HOLD". Retry the delivery, after clearing any hold `lane check` names. A saved
  delivery's `changed_paths` can now name where a target rename moved the lane's edit. Existing
  JSON gains one new `code` value and no new fields.

- **The README first install keeps agenttalk in its own Python environment (#716).** Before, setup could install into another Python, and assistants could find an older agenttalk on PATH. Now both platform recipes keep using the environment's Python after changing folders and put its commands first on PATH in every assistant terminal. Quick setup links to the same recipe, and the README and lead setup brief name the Debian/Ubuntu venv package.

- **The user manuals install agenttalk the same way as the README (#716).** The two manuals still told readers to install agenttalk into whatever Python was active and then run plain `agenttalk`, so a reader could end up running an older copy. They now send readers to the README's do-it-yourself install steps (up to its project setup, which the manual replaces), which give agenttalk its own environment and put it first on PATH, and say not to activate another Python environment in a terminal where agenttalk runs (and how to check which copy runs). The Codex-sandbox example in the user manual uses that environment's Python, and a test keeps the old bare install line from coming back.

- **The first `agenttalk doctor` run reads less like a failure (Part of #716).** Three lines
  changed their words; no result, exit code, check name or JSON field changed.
  In a folder that is not set up, `store.initialized` now says "not set up yet" and names the missing
  `.agenttalk/config.json` (a folder with a `.agenttalk/` but no `config.json` counts as not set up
  too). Its fix gives a command that runs as printed, `agenttalk init --here --agents claude-dev,codex-rev`,
  and says to put your own agent names in place of those two, separated by commas with no spaces
  (before, it showed the names `claude,codex` without saying they were only an example). When a
  `.agenttalk` folder exists above, `agenttalk init` refuses on purpose, so doctor names that folder
  instead. If it is a set-up team folder, doctor says how to use it (the `--root` option or the
  `AGENTTALK_ROOT` setting, and which one wins); if its `config.json` cannot be read or is not valid,
  doctor says so and to run `agenttalk doctor` there; if it is not set up either, doctor says to check it.
  On Windows, when a PowerShell 7 file is found where `agenttalk supervise --select-pwsh` looks,
  `powershell_host` no longer says to install it: it says where it found it and gives the one missing
  step, `agenttalk supervise --select-pwsh`, which checks the file and selects it (the supervisor and
  the hang watchdog of a continuous Codex wrapper use the selected host). A file found only on the
  PATH needs the same command with `--pwsh` and its path. A real path is not a plain token, and no
  quoting is right in every shell (an unquoted `&` or `|` in a folder name would start a second
  command), so doctor shows that command with a `<path>` placeholder, says plainly that it is not
  ready to paste, and tells the reader to type the path themselves. The found path is shown for
  reading only; if it holds an unusual character, that is shown as a `\uXXXX` code, and doctor says
  the display is not the exact file name and how to get the real one for the place it was found. For a
  file on the PATH it gives a one-line expression that splits the PATH, trims each entry of spaces and tabs
  and then of surrounding double quotes (as the search does, so a quoted entry is found too), keeps an
  entry only if it starts with a drive letter, a colon and a slash (the search's own rule), and prints
  every `pwsh.exe` that exists, one full path per line. A file under a Program Files environment
  variable is not on the PATH, so doctor names that variable and gives one expression for it, such as
  `Join-Path (${env:ProgramFiles}.Trim(' ', [char]9).Trim('"')) 'PowerShell\7\pwsh.exe'`, which also reads
  a quoted value. Both print the full path as plain text on its own line (a table would cut a long path
  with an ellipsis), and each reads only the one variable it names: doctor never recommends
  `Get-ChildItem Env:`, which prints every environment variable, credentials included. Both use only
  commands, operators and string methods, so they work the same when PowerShell runs in Constrained
  Language mode, which refuses calls to .NET methods (an earlier form of the PATH expression printed
  nothing there, without an error). The search and the expressions now trim the same two characters,
  space and tab: before, the search also trimmed some invisible separator characters that PowerShell
  does not, so a path padded with one was found by the search but not by the expression. So a value
  padded with such a character is no longer found, and a folder whose real name ends in one (for
  example a no-break space) is now found as it is. Before, the search cut that character off and looked
  in the folder with the shorter name instead, which might not exist or might hold a different
  `pwsh.exe`; the suggestions of `agenttalk supervise --select-pwsh` use the same search, so they now
  name the right file too.
  Doctor only checks that the file exists and runs nothing, so "found" is not a promise that it works. With no PowerShell 7 found, the install advice is as before.
  On Windows, `powershell_host` is no longer a permanent error for a team that does not use a supervisor.
  When no host is selected, none of the supervisor setup files exists and no continuous Codex wrapper has
  left its marker in the team folder, it says `N/A` (not an error, so a set-up team can now end with exit
  code 0), explains that the supervisor and the hang watchdog of a continuous Codex wrapper both need a
  selected host, and says the scheduled-task state was not checked (its data says `unknown`, not
  `not_configured`: a task can outlive its files). It is a snapshot of local files, not proof that the
  features are unneeded. A continuous Codex wrapper here means a Codex marker for a loop or for a managed
  lead loop (both keep the hang watchdog on by default); a Codex one-shot, or a Claude loop of either kind,
  needs no host by default. It stays an error when a setup file is there, and when a Codex wrapper in the
  team has left a continuous marker, even an old one (it names those agents). It also stays an error, saying
  it could not check, when a file, a marker or the team list cannot be read or looked at, when a marker holds
  a value the wrapper never writes or JSON nested too deeply to read, or when a marker (or the config or selection) sits under a folder link
  that cannot be followed: nothing is called absent unless it was not found where it could be looked for. A
  folder with no store at all gets the same `N/A`, and the separate store check still reports it. Its advice
  is unchanged when a host is selected. The plain `agenttalk doctor` output prints the next step only for a
  check that is not ok, so on the `N/A` line the optional next step (and the advice for a PowerShell 7 file
  that was found) is in the `--json` output only; the line itself carries the explanation.
  `skill_currency` now says that bundled skills last reviewed against an older version are a note
  for the maintainers and nothing to do for the reader; with blocking findings, its fix says to report
  it to the agenttalk maintainers and that the maintenance advice is for them.

### CI

- **One slow file of tests moves from the second Windows test group to the first, so the second
  group is no longer close to its time limit.** On Windows, CI splits the tests into two groups, A
  and B, and runs each group in its own job, once from the source code and once from the built
  package, with 150 minutes allowed per group. Group B had grown far larger than A: on the master
  branch, in run 45070700353, it took 132.3 of its 150 minutes on Python 3.10. Over four recent
  runs, B took on average 113.5 minutes against A's 64.4 on Python 3.10, 105.8 against 57.9 on 3.11,
  99.6 against 64.8 on 3.12 and 99.3 against 68.8 on 3.13. One file, the lane checkout path tests,
  is a fifth of group B's time (about 21 minutes per job) and varies less between runs than the
  other slow files, so it now runs in group A.
  What you will notice: before this, group B took on average 31 to 49 minutes longer than group A,
  depending on the Python version. Now the Windows A jobs take about 20 minutes longer and the B
  jobs about 20 minutes shorter. From the same four runs, the expected averages are A 86.6 and B
  91.3 minutes on 3.10, 79.1 and 84.6 on 3.11, 84.9 and 79.6 on 3.12, and 88.3 and 79.8 on 3.13,
  and the slowest group would have taken 108.1 minutes instead of 132.3. Every test still runs
  once in each mode on every Python version; Linux and macOS are unchanged. Nothing to do.
  These figures are projections from four runs, and whether the file runs faster or slower after
  group A's other files was not measured.
  The file is `tests/test_lane_checkout_paths.py` (follow-up to #378). The group A list is pinned
  in four places, which all name it now: `checks.pytest.windows_group_a` in `dev-gate.json`,
  `WINDOWS_GROUP_A` in `src/agenttalk/dev_gate.py`, `GROUP_A` in `tests/test_dev_gate_groups.py`
  and the group A sentence in `docs/DEV-GATE.md`.

## [0.105.0] - 2026-11-13

This release makes agenttalk safer and clearer when something goes wrong, and shows more of what is really happening. For a Claude agent run by the wrapper, the status views now show how large its current conversation is (other agents still show the size as unknown), and an old size can no longer look current after a failed save. Commands that tell you to "run this" now print only values that are safe to paste, and new request ids are checked when they are made. A backup now skips the temporary files other commands write while they work and, when files vanish while it reads them, tries again within a short limit; if the store keeps changing, it stops, publishes nothing and asks you to run it again. A reset and the retry of a failed message now take turns, and a failed message can be put back in the queue only once. Release lanes are better protected: a lane that an agent is working in is no longer cleaned up underneath it, a lane whose checkout has gone can be retired on purpose, a held lane can be re-stamped, and the cleanup commands say what they refuse and why. The web console says "nothing checked" instead of a green GO when no gate applies, and the status overview no longer suggests that anyone can safely drain another agent's messages. Notes and gate files report their problems more clearly, and code is now written with a short security note first.

After upgrading, preview the skill update with `agenttalk install-skills --dry-run --force`, back up any local edits you want to keep, then run `agenttalk install-skills --force`. The plain command keeps files that differ, so it cannot refresh changed skills. Before upgrading, stop every supervisor, wrapper, scheduled job and shell that uses the store, upgrade every entry point, then restart: an older version must never run against an upgraded store, because it can remove lane branches and checkouts that this version keeps.

### Added

- **A held release lane can now be re-stamped (#672).** A lane with its own worktree
  held after a domain change or barrier can use `agenttalk lane restamp --id <lane>
  --reason <why>`. It keeps the folder, branch and original starting point and records
  who acknowledged the change and why. Choosing the old tip as a replacement lane's
  base could hide earlier changes outside its folder; restamp keeps that evidence.
  It approves nothing: approvals under older stamps remain stale, and `lane check`
  still decides GO or HOLD. Hold messages name the command, and `lane status --json`
  includes the `restamps` history. Closes #672.

  The command refuses damaged records, invalid history, removed domains, conflicting
  reservations, recovery/cleanup states and busy or unavailable worker claims. It
  refreshes both stamps under the config lock and keeps the claim through the save.
  Already-current stamps are a no-op. The audit stays in the whole-record fingerprint
  bound into the signed evaluation snapshot; `lane assign` keeps its existing behaviour.

- **The roles page now draws how a team is organized (#680).** The first section of `docs/ROLES-SKILLS-PROCEDURES.md` gains three pictures, each explained in plain words underneath: how the team is put together (the operator, the liaison and lead, the working seats, the message bus folder, the wrapper and supervisor, and an outside contributor team), how one piece of work travels from idea to merge (the challenge, the design note, the build, the read by another vendor, fix rounds and the final read, the gates, the merge and the follow-up issues), and how the team learns and keeps running (lessons, restarts and fresh starts, and the lead's check-ins). Nothing in agenttalk's behaviour changes.
- **A lead agent can read its guides from an installed agenttalk (#679).** Before, the setup
  brief, the lead guide and the team playbook were only on GitHub: a lead needed the network, and
  GitHub showed the newest text, which might not match the installed version.

  What you will notice: 15 guide pages now ship inside the installed package, at the installed
  version. `agenttalk doctor` prints the `module path`; the pages are in its `docs` folder, and both
  lead skills say so. Links between those pages work offline; a link to any other page opens the
  same file on GitHub at this version's tag. Run `agenttalk install-skills` after upgrading to get
  the new lead skill text. Closes #675.

- **The Windows experiment now measures the interpreter that will run pytest (#670).** Before,
  it trusted the package list the installer reported. Now it refuses other versions, files that
  no longer match their RECORD, and code importable from places it did not measure (a venv
  with system site packages, a `.pth` that adds a folder, entries in the venv's own root or
  library folder). It also catches a dependency behind an extra spelled a third way under pip
  23.0.1, and can take each lock's roots from the gate files. Follow-ups from #666.

- **An old conversation size can no longer look current after a failed save (#605).** When
  Claude compacts its conversation, the wrapper ends the old size reading and saves that at
  once. If the save failed, the wrapper forgot the old size but the saved record kept it, so
  `status`, the dashboard and a restart could show a size that was no longer true.

  What you will notice: nothing on a healthy machine. If the save still fails after one retry,
  `status`, the dashboard and the console show the saved size as "saved reading, may be out of
  date" with the time it was read, with no long-conversation warning, and `status` and the
  dashboard show `size_reading_unsaved: true` for that agent (no error text). A later good save
  shows the new size as current again. The key is absent otherwise. Limit: if the disk refuses
  both that save and the wrapper's health record, nothing can say so, and other programs (and a
  restart) show the old size with its read time until the next good save. One checkpoint test now
  builds its record with the real save function, so it really tests a compaction and a fresh
  start of a saved conversation.

  Technical details: `_compaction_seen` in `wrapper/run.py` retries the save once, then asks the
  wrapper's health snapshot to carry the closed warning word `size_reading_unsaved`; any later
  successful save withdraws it. `read_wrapper_runtime` marks the `conversation` reading
  `current: false` while the word is present, and `conversation_size` then reports
  `scope: "saved"`. No new file and no change to the session record's format.

- **For a Claude agent run by the wrapper, `status`, the dashboard, the console and the
  checkpoint now say how large its current conversation is (#475, #533).** Before this, the
  size showed as unknown and the only figure was a count of every turn the agent had ever
  run, which also counts earlier conversations.

  What you will notice: a line such as "conversation=160,000 tokens in this conversation
  (16% of 1,000,000, read 2026-11-02T10:00:00Z)". The percentage appears only when Claude
  itself reported the model's window; without it you still get the tokens. The size starts
  again from nothing whenever the agent begins a new conversation (a fresh start, a model
  change, a self-heal, a changed session id) and when Claude compacts its conversation. A
  turn that cannot be measured with certainty leaves the old figure and its time as they were;
  it never invents a number or refreshes the time. The checkpoint an agent reloads says
  "saved conversation reading (as at the save, may be out of date)", never "current", because
  a compaction or a fresh start can happen between the save and the reload. Nothing changes
  about when an agent is started fresh.

  Technical details: new `wrapper/conversation_reading.py` folds the stream by the W0
  completion rule (call = `message_start` .. `message_delta` .. `message_stop`; never counted
  from `assistant` events; cross-checked against `result.usage` and `num_turns`) and
  `session.record_dispatch` stores it in six new session-record fields
  (`conversation_id`, `_turns`, `_context_tokens`, `_context_at`, `_context_window`,
  `_baseline_tokens`). `read_wrapper_runtime` gains an additive `conversation` object, and
  `conversation_size.reading_view` is the one place that shapes it; the `conversation_size`
  object gains additive `scope`, `at`, `window` and `percent`; the checkpoint context gains
  an additive `conversation` object and a line segment (labelled as a saved reading, and left
  out when the hook names another session).

- **Code is now written with a short security note first, and the skills say so
  (#591).** The secure-coding standard, tried in a pilot on 2026-10-29 and 2026-10-30,
  is now pointed to by the skills that write code, the lead's skill, the procedures,
  the contributor guide and the pull request template.

  What you will notice: before this, nothing told a builder to think about security
  before writing, and a handoff could say a check "executed" for more than that check
  covered. Now the first step of each writing skill asks for a short security note
  (usually one line, "no trust boundary", for a test), the handoff lines take one form
  each and say only what their check covers, and the reader removes each protection to
  see its check fail. The standard's Java path example now also refuses a link in a
  parent folder. A copy of the general rules ships inside the skills, so it installs
  with `agenttalk install-skills`. No approval is added.

  What you need to do: to get the new pointers in skills you already installed, a plain
  `agenttalk install-skills` is not enough: it leaves alone every skill file that differs from
  the new version and only adds the new copy. Preview with
  `agenttalk install-skills --dry-run --force`, back up any local edits you want to keep,
  then run `agenttalk install-skills --force`. Contributors from a fork: nothing, the pull
  request template points to the short route.

  Technical details: new `_shared/references/secure-coding.md`, kept equal to the
  marked text of `docs/SECURE-CODING.md` by `tests/test_secure_coding_copy.py`; the
  standard stays `secure-coding@1`.

### Fixed

- **Printed commands are ready to run only when every value in them is a plain token, and new request ids are checked where they are created (#727).** Several messages tell a person or an automated seat "run this", with a stored value (a request id someone else chose, a file name, a path) pasted in as it is. A request id such as `fix login` split the command into two arguments, and one such as `a; echo hi` ran a second command; the Windows `agenttalk.cmd` launcher and Windows PowerShell 5.1 each re-read quotes in their own way, so no quoting is right everywhere. Now a command is printed ready to run only when every value is a plain token (ASCII letters, digits, `.`, `_`, `-`, starting with a letter or digit). Anything else (a space, a separator, a path, a leading hyphen) is never put into a command: the command is shown with a `<name>` placeholder and a note that shows the value escaped on one line, so it can be looked up but not pasted by accident. Ordinary ids and names print exactly as before. This covers the thread hints in `agenttalk sync`, the wrapper's reply command (an awkward request id gives way to the message id, and the header line shows the id escaped), `reply-refusal show`, the dead-letter, broadcast, doctor, PowerShell-host, scheduled-task and gateway recovery commands, and the other printed seat commands. New request ids made by `send`, `propose`, `task`, `escalate`, an opening `reply` (review-request, proposal, question, task) and a fresh `broadcast` must start with a letter or digit and then use letters, digits, `.`, `_` or `-` (at most 96 characters), and are refused with a clear message before anything is written. What counts is what the command does: answering an old question, a plain reply, a requeue, a retry and a broadcast resume carry an id that is already stored and keep working with any old id. The dead-letter advice that said to requeue "as-is" now says to inspect first and decide, and that the requeue command refuses, and says why, when a message cannot be retried. A new id is judged exactly as typed: one with a space, tab or line end around it is refused, never trimmed and stored changed. The relay hand-off command (a stored seat or result id used to be printed as it was) and the doctor's "full list" hint (it no longer puts the project folder in a command) follow the same rule, and a path in these commands is shown whole up to 260 characters, with a stated way to find the whole value when it is longer; that way names the real source (a refused new id was never stored, so its note says the whole value is the text that was typed, and the re-init warning for an inherited `AGENTTALK_ROOT` names that setting, not the folder the command was run in). A stored value that a message echoes next to these commands (the draft path and reason shown by `reply-refusal show`, a request id or subject in `sync`, a reason in a dead-letter or reply-refusal notice, the host path in the doctor) is now shown on one line, with line breaks and invisible characters written as codes, so it cannot print a line that looks like an instruction. When neither the request id nor the message id is a plain token, the wrapper's reply instructions print no reply command at all (a placeholder inside a command line is not safe to run: a shell reads it as a redirection) and say how to find the thread instead. The same one-line rule covers the other places that print values read from messages and records: the `status` warnings, the `threads` listing, the `sync` rows and wait hints, the header of every received message (subject and metadata), the reason shown for a rescinded request, the dead-letter lists and notices, the doctor's lists of stuck messages, and the wrapper prompt (the declared reply-draft path is shown on one line and the exact path stays in the structured record, which no longer lets a line break or separator in any value start a line of its own). Technical detail: one helper, `printed_commands`, decides; JSON shapes and stored formats are unchanged (a hint for an unusual id changes from broken to a placeholder).

- **A checkout is kept if a file changes during its content check (#746).**
  Before, a file could change after its contents had been checked while other files
  were still being checked. Now `janitor --release` compares each tracked file's size
  and modification time before and after checking the contents. A change, a missing
  file or a file that cannot be read keeps the checkout.

- **`agenttalk backup` no longer fails, keeps a stray lock helper, or misses a file that
  vanishes while it is copied (#744).** When another command was publishing a file at the same
  moment, the backup could stop with "file not found" or put a short-lived private file
  (a name like `.<32 characters>.prepare`) into the snapshot. The backup now leaves those
  private names out, and when a path it has already listed disappears it starts a fresh,
  complete attempt (at most 3 attempts, and no new attempt after 3 seconds) instead of
  skipping the file. A file that moves from a folder not yet listed into one already listed
  can still be missed, because only messages are protected by the backup's lock; the manual
  says so. If disappearances it detects use up the retry budget it stops with a message to
  run it again (exit code 2) and publishes nothing; a folder it cannot read still refuses. Launch
  requests and lane delivery records are now always copied rather than linked, because a
  link could make the command that wrote them fail; so `mode:` now says which files were
  copied on purpose instead of "copy (no hardlink support)", and `hardlink_used` still
  means that every file was linked. A file operation already in progress can take longer
  than the 3 seconds; the limit only decides whether a new attempt may start. The manual
  (`docs/BACKUP.md`) now also says exactly what the backup's lock covers: messages and
  their order are one point in time, other files can come from slightly different moments,
  and a send during a backup waits and gives up after 10 seconds. The copy-only folders are
  matched without regard to case (the same files on Windows and on case-insensitive Mac
  disks), and `mode:` says `copy (every link failed: ...)` when links were tried and none
  worked. Technical
  detail: `store.is_lock_or_guard_artifact` matches `\.(?:.+\.)?[0-9a-f]{32}\.(?:prepare|unlink)`
  with `fullmatch`; `recovery` lists the store with `os.scandir` (an error is never read as
  an empty folder) and compares the snapshot with that listing.

- **Reset and dead-letter retry now take turns (#728, item 2).** A reset that finishes no longer lets a retry repeat completed work while messages are being cleared. Stop agents before reset: sends wait, and a wait longer than 10 seconds fails. A send prepared before reset can fail when reset removes its temporary file or lock marker; restart agents and retry after reset. An interrupted plain reset and older reset writers that bypass the lock remain outside this protection.

- **The web console's Gate wall says "nothing checked" instead of a green GO when no gate applies (#711).**
  A project with no gates used to show a green GO chip above an empty list, which reads as
  "everything passed". The chip now says NOTHING CHECKED in a neutral colour (hover text: "Nothing checked
  (0 applicable gates)"), the same words `gate check`, `check --gates` and the overview have used since
  #733. A project with at least one assessed gate, a single green blocker included, still shows its GO,
  now with how many gates were assessed written beside it ("1 applicable gate", "3 applicable gates"),
  and a HOLD still shows HOLD, with its count too. When the gate file cannot be read, the chip shows HOLD and no count
  (its one row is the read error, not a gate, so the real number is unknown). Technical detail: `/api/gates` and the nested `gates` object in `agenttalk overview --json` get two additive booleans:
  `nothing_checked` (true only when the verdict is GO and `count` is 0) and `gate_count_known` (false when the gate file
  could not be read or is not valid, and always false in the error reply; the console shows the count only when it is true). `verdict`,
  `count` and every other key are unchanged, and the console treats a `nothing_checked` that is not a real `true` on a GO
  as before.

- **`agenttalk status` no longer reads as if anyone can safely run `drain` for another seat (#726).**
  The warning for a seat that has unread messages and has never acknowledged one used to end with
  "run `agenttalk drain --for <seat>` to consume + advance", which sounds like a repair anyone can run.
  It is not: `drain` prints the messages to whoever runs it and marks them read, so a teammate who ran it
  for another seat would have taken that seat's messages without the seat ever seeing them. The warning now
  says that `drain` reads and consumes the messages for whoever runs it, so only that seat, or someone who
  will hand the messages on, should run it. Which seats get this warning has not changed.

  Two nearby cases of the #716 line are settled too. A seat that never started has an empty cursor file
  that the store itself writes; when that file could not be read for a moment (a Windows sharing lock, a
  changed permission), the seat was wrongly told it was "likely peeking". Its size now settles it: an empty
  file is no sign that the seat ran, a non-empty one is. And a seat whose only record is a capacity snapshot
  (`agenttalk capacity refresh --for <seat>`, which anyone can run for a seat) showed that snapshot in its row
  while the warning said there was no sign it had run; the warning now says the snapshot is not counted,
  and why. Technical detail: `_status_warnings` and `_seat_left_a_sign` in `cli.py`; `status --json` keeps its
  shape, `warnings` stays a list of strings.

- **A requeue refusal no longer prints stored file names as they are, and its lookup no longer reads one folder
  twice (#728, part 1).** What you will notice: a dead letter or requeue record whose file name holds a line
  break (possible on Linux and macOS) can no longer add a fake line, such as a recovery command, to a refusal;
  control characters in the printed names and errors now show as `\x0a` and the like. The refusal for a lookup
  that failed now says "could not check the earlier copy or update its record" and keeps the underlying error and
  path. The lookup reads only the folders in `archived` that are named like a session, so `archived/compacted` is
  read once. The manuals now say which folders the lookup reads and which workload the old timings came from, and
  they name one more limit: a plain reset that finishes while a retry of a record still marked claimed is running
  can let the work be published again (a record marked published still refuses). Code for that overlap is a
  separate change.

- **`janitor --release` no longer keeps a clean worktree that holds a committed file with Windows
  line endings (#723).** A finished worktree with no changes is now released even when a committed
  file uses CRLF line endings (the default `core.autocrlf=true` of Git for Windows); before, it was
  kept with "tracked file content differs from the index". A worktree with a real edit is still
  kept, including an edit that Git's own status misses (same size, same time). The check is also
  much faster on Windows: it asks Git about many files per call instead of once per file (measured
  on 400 files with one call for all of them: about 28 seconds before, about 0.2 seconds after;
  the calls are now bounded in size, see #737). Technical detail: the content check hashes every
  tracked file with Git's line-ending conversion, then, only for the files that differ, as stored
  on disk; it refuses only when both hashes differ from the stored copy, and never writes the index.

- **`janitor --release` recognises filter drivers named `unset` or `unspecified` (#746).**
  Their files are checked alone. With `unspecified` configured, every file with no filter
  attribute also goes alone: in practice the whole checkout is checked file by file, which
  is slower. Files reported as `unset` also go alone when that driver is configured. A
  failed or doubtful driver check keeps the checkout.

- **`janitor --release` checks the content of a large checkout in bounded groups, each with its own
  minute (#737).** Before, one Git call hashed all the files of a checkout and had one minute for
  all of them, so a clean, finished checkout with very many files, very large files or files with a
  clean filter (such as Git LFS) could be kept only because the check ran out of time. Now one call
  hashes at most 1,024 files or 256 MiB, a file over 256 MiB goes alone, and a file with a clean
  filter goes alone in the first pass (the second pass, which does not run filters, groups them
  with the rest); each call has its own minute. A real edit is still kept, and so is a checkout
  whose file size cannot be read or whose check fails, times out or gets an unexpected answer from
  Git. **Limits that stay:** the whole check has no fixed time limit, so a very large checkout can
  take minutes (a filtered file costs about 0.1 to 0.15 seconds per check, so 10,000 filtered files
  take tens of minutes), and Ctrl-C before removal begins stops the command and keeps the checkout.
  The two Git calls that run before the content check, `git status --porcelain --untracked-files=all`
  and `git ls-files -v -z`, still share one fixed minute each for the whole checkout and read the
  metadata of every file, so on a slow disk with very many small files they can time out first, and
  that also keeps the checkout. A single huge file, a stuck filter or the filter query itself can
  still use up its own minute. This does not make large checkouts releasable in general. Technical
  detail: the filter query is one `git check-attr -z --stdin filter` call whose answer must match the
  files exactly, and the hash calls use `git hash-object --stdin-paths` (checked with Git 2.53 and
  2.56).

- **A dead letter can no longer be requeued twice (#706).** This supersedes the note under #665 that a requeue can be repeated once its copy has been compacted away. Before, the same dead letter could be requeued again after its first copy was answered and compacted away, had itself failed, or was purged, and the seat got a fresh task for finished work. What you will notice: a requeue now leaves a small record (`<id>.requeue-state`) next to the dead letter, checked at the moment of publishing, so a repeat is refused even if the first requeue was paused part-way. If the earlier copy failed and can be retried (its stored message is readable and passes the checks the requeue runs before it publishes), the message names the retry command; if it cannot, the message says that copy needs attention and names the commands that send the work again as new work, with a new request id made from safe characters only. The record is marked published as soon as the copy is published, and a published record always refuses a repeat, wherever the copy has gone (quarantine, compaction, purge, a reset). A requeue that was interrupted before it published can be repeated in the same store session when the copy is found nowhere, the quarantine folder and the folders `reset --archive` fills included (a finished reset changes the session, but a plain `reset` that is interrupted can delete messages before it saves the new one, so even this does not prove nothing was published); after a reset, or in any case that cannot be told apart, it is refused and the message names the commands that send the work again as new work (a task also needs the seat to have started, or the lead or liaison to add --force on purpose). Requeuing an older task or review request that has no vendor stamp is refused while another copy of that request is still live, instead of leaving the request unusable. **Limits:** only requeues made by this version are protected; every earlier requeue, including those of older unstamped tasks and review requests, cannot be recognised, and an older agenttalk on the same store makes none of these checks. The record can be deleted by hand, which allows a replay; a crash between publishing and the published mark, followed by a way of removing the copy that the lookup does not search, is the same kind of limit, and so is a published mark that could not be written followed by a plain `reset` interrupted after it deleted the copy but before it saved the new session. Where the system refuses a file rename (the Codex workspace sandbox on Windows) or has no room to write, the first claim is refused: nothing is published and no record is changed. If only the later published mark cannot be written, the copy is published, the record stays claimed, and the command prints a warning and still exits 0. Clearing a request that already has two live copies is a separate, later change.

- **Lane cleanup help says which running sessions it can see, and what `lane abandon`'s exit codes mean (#715).**
  The help of `lane abandon`, `lane gc` and `lane deliver` no longer says running sessions are never detected:
  sessions that hold a lane occupancy token, or left a launch record, are found; others, such as an older
  agenttalk's sessions, can go unseen, so stop them first. `lane abandon --help` now explains exit 3 (a session
  is using the lane, or the check could not finish; nothing was changed; stop it or wait, then retry), and that
  with `--acknowledge-missing-worktree` a launch that uses the lane, or one that cannot be checked, exits 2
  instead, while a session holding the occupancy token still exits 3. Text only; behaviour is unchanged.

- **Starting fresh keeps a good backup when another wrapper takes over before or after copying (#732).** Checked copies are saved without overwriting an existing backup; leftover temporary copies are ignored. Like the store's own lock files, saving needs filesystem hard links; a refusal leaves the request pending. Rebuilding an invalid older backup still has a gap between reading and removing it, when another wrapper could replace it.

- **Dead-letter requeue now works for tasks and review requests (#665).** It keeps the vendor
  stamp recorded at dispatch. Requeue refuses a second live copy of one request for the same
  recipient, keeping replies and replacement requests usable. A live copy is any valid task or
  review request with that request id for that recipient still in the message store, even after
  it was answered or rescinded; it stops being live when that copy is dead-lettered or compacted away.
  Requeue refuses while a copy is still in the message store, so it can be repeated once that copy
  has been compacted away (follow-up #706).
  Malformed messages and
  unsupported vendor stamps or frozen
  audiences are refused with exit 2 and left in place. Copies of one dispatch no longer
  appear ambiguous because of their requeue marker or per-copy signature. On signed stores,
  requeue verifies the stored signature for every message kind and refuses changed files.
  **Upgrade limit:** dead letters stored before signing was enabled, or signed with a
  since-replaced key, no longer requeue; review them and resend by hand. This check does
  not protect unsigned stores or stop an account that can read the signing key.

- **`agenttalk compact --keep-count 0` no longer crashes (#710).** Before, asking compaction to keep
  zero messages by count stopped with a Python traceback as soon as the store had a message, and
  `--dry-run` crashed the same way, so the setting could not even be previewed. What you will notice:
  zero now means "no minimum number to keep"; the other protections still hold, so recent, unread,
  epoch-barrier, protected-thread and relay messages stay live. A negative count, from `--keep-count`
  or from the configuration, is refused with exit 2 and a plain message before anything is touched.
  So is a saved count that is not a usable whole number, such as -0.5, 0.5, `false` or text: it is
  never quietly read as zero. Automatic compaction ignores such a saved count and keeps everything.
  Saved counts that worked before still do (2.5 is read as 2, `true` as 1, "5" as 5).
  `compact --help` says what 0 means.

- **Empty gate checks say nothing was checked (#610).** Ordinary and release checks, `check --gates`, and the overview
  summary now tell zero applicable gate assessments apart from a checked result, instead of printing a bare GO.
  Gate-check JSON includes `checked_count`; existing exit codes and machine verdicts stay compatible.

- **`agenttalk status` no longer calls a seat that may simply not have started "likely peeking with `recv`" (#716, item 4).** Before, a seat with unread messages and no cursor got that warning even when it had simply never run, and the advice to run `agenttalk drain` would have consumed its messages on its behalf. What you will notice: a seat with no recorded sign of running (no heartbeat, waiting or health file, no cursor file or only the empty one the store writes for every new seat, and no message sent) is now told "<seat>: N unread, no saved acknowledgement (no cursor) and no recorded sign that it has run. Possible causes include: it has not started yet; it reads with `recv` without --ack; its records were moved or removed. `agenttalk drain --for <seat>` reads and consumes the messages for whoever runs it, so only <seat> itself, or someone who will hand the messages on, should run it." Plain `recv` leaves no record, so nothing can tell these cases apart, and the line says what is known and lists causes only as examples. This line replaces the old warning for that seat (a seat gets one warning, not two); a seat with a recorded sign of running keeps the old warning unchanged. Exit codes and the `status --json` shape are unchanged: `warnings` stays a list of strings.

- **Pinned experiment role installs use only the validated local wheel folder (#666, item 3).**
  A missing folder, missing wheel or changed hash blocks before tools or tests;
  pip cannot fall back to a package index or read user settings that add web links.
  Existing hash, dependency and installed-file
  checks stay in place. Source installation is unchanged, and the documented trust
  limit for installed files and RECORD changing together remains.

- **Fresh-start backup failures are easier to recover from (#707).** A copy that fails its byte check is removed when possible, and the wrapper log explains why a fresh-start request stays pending.

- **A fresh-start request is no longer lost when saving it fails in a particular way (#485).**
  Before, if saving reported an error after the record was written and the wrapper then could
  not read the file back, the agent went back to its old conversation for good. Now the wrapper
  keeps the fresh conversation, finishes the request on its next try, and keeps the original
  backup of the old conversation. If the wrapper crashes before the save gets through, it
  starts one more fresh conversation.

- **Lane reassignment now names the lane and path field when a checkout path contains only whitespace (#709).**

- **Lane cleanup refusals identify the damaged record (#700).** Release names the
  lane whose retained checkout history cannot be read, and force assignment names
  an invalid current checkout field. Scratch guidance explains that remembered
  checkout links do not expire and which descendants keep the token's protection.

- **The OVH gateway's runtime check is better protected on Windows (#702).**
  Before, when agenttalk ran from a virtual environment, the small helper program that starts the
  check could end up outside the safety net that stops it if the check is closed. Now it starts the
  right way and stays inside it. If agenttalk's main Python file cannot be found, or that main
  Python is itself only a starter program, nothing changes yet and the helper can still run outside
  the safety net; #652 is working on a check for those cases. You do not need to do anything.

- **A lane that a `wrap --lane-id` session is working on is no longer cleaned up under it (#659).**
  `lane abandon`, `lane gc --delete`, the end of `lane deliver` and `janitor --release` used to look
  for a record of a running session, and a regular session leaves none, so they removed the lane's
  worktree (and `gc` its branch) while an agent was working in it. Now a running session holds a small token file
  for its lane (`lane-occupancy/lane-<id>.token` in the store, never deleted) and hands it to the
  model program; the system lets go of it when the last holder exits, so a crashed or killed
  wrapper cleans up by itself, and a program the agent leaves running keeps the lane in use until
  it stops. Before any change, those commands and the acknowledged abandon now try the token once
  (they never wait): if the lane is in use, or that cannot be established, `lane abandon` exits 3
  and changes nothing, `lane gc --delete` keeps that lane's worktree and branch and says why, the
  end of `lane deliver` leaves the cleanup pending while the delivery stands, and `janitor --release`
  keeps the checkout of any lane that names it, delivered and abandoned ones too (exit 1;
  `--release-report` does not offer it). Force reassignment preserves the link to an older
  checkout, so release still keeps it while an earlier child holds the lane token. `lane gc` without
  `--delete` only looks. Plain `lane abandon` also refuses while a running launch, or a launch
  record it cannot read, names the lane (a launch that has not started yet behaves as before), and
  all of these go by the lane's current record and keep it still, with the lock every lane change
  takes, until what they remove is gone. A free token never
  overrides the rule from #676 that a branch checked out in any worktree is kept. A Codex session
  on a lane now starts only if its program is proved to be the real native Codex by the package
  record that ships with it (`codex-package.json`, two folders above the program): give the full
  path of the native program after `--` or in `AGENTTALK_CODEX`; the npm launcher is refused with
  that message. Started directly, Codex does not get the `CODEX_MANAGED_*` variables the launcher
  sets, so it may not know how it was installed and its update action can be missing (`PATH` is not
  changed). A supervised one-shot reviewer with current launch evidence is not refused. Limits:
  Windows and Linux are supported (macOS is not claimed); sessions started by an older agenttalk
  leave no token, so stop them first when upgrading (the help keeps that warning); the proof is of
  the installation, not protection against tampering; a process the agent leaves running keeps the
  lane in use.

- **Frozen Windows test environments include candidate dependencies in every role that installs it (#666, #688).**
  Host, runtime and wheel-test roots now include the project's static runtime dependencies;
  the build role remains separate. Before, host and wheel-test could omit a dependency and
  fail pip's consistency check. Equivalent root lists in a different order now pass validation
  while changed versions, extras, markers or URLs still refuse. Gate requirements accept pip-style
  inline comments, and refusals name malformed candidate metadata and refused startup files.
  Existing dependency-free projects need no configuration change. The experiment remains
  non-voting and its production recorder adapter is still blocked.

- **Imported lesson records can no longer change another lesson's origin (#525, #689).** If imported
  data or direct event writes reused a record identifier, pack text could be mistaken for the
  team's own lesson and inserted into a turn. Later records with the same identifier are now
  ignored and reported, and each version's origin stays bound to its domain and lesson name.
  This replaces the earlier #637 behavior described alongside #640 below: two notes can no
  longer keep separate curations with the same identifier. The later curation is refused;
  its note keeps any earlier accepted version. Only accepted curations get file checks.
  Normal command-line publishes are unchanged. If `doctor` reports a duplicate, curate that note again.

- **A Codex turn cut off by a signal no longer counts as done, and plain `wrap` reports the signal properly (#677).**
  On Linux and macOS, when a signal (for example SIGTERM) stopped the Codex program right after it
  had written its whole answer, agenttalk could count the turn as done: Codex's npm launcher hid the
  signal before version 0.166.0. From 0.166.0 it passes the signal on, and agenttalk treats that turn
  as failed under its usual rules: a reply that was already sent still counts, once, and is never
  redone; an unsent draft is not published; the turn is tried again. The failure reason now names
  the signal, for example `child ended by signal SIGTERM (rc=-15) after start`.

  **Compatibility:** a plain `agenttalk wrap` (without `--loop`) whose program a signal ends now
  exits with 128 plus the signal number (143 for SIGTERM), as shells do. Before, it exited with
  256 minus the signal number (241 for SIGTERM). A script that checked for 241 must check for 143.

  What you need to do: update Codex to 0.166.0 or newer on Linux and macOS, or start the native
  Codex program directly; an older launcher still reports such a stop as a normal exit. Windows is
  unchanged. Closes #677.

- **A leftover helper process no longer keeps a wrapped agent waiting after its turn (#684).**
  Before, when the model started a process that outlived the turn and shared the wrapper's output,
  `agenttalk wrap` (plain and `--loop`) waited for that process to end, with no limit, and a looped
  agent stayed on that turn and handled nothing else. Now, once the model has exited and finished its
  turn, the wrapper reads for at most 2 more seconds, even if the helper keeps writing, and then ends
  the turn. The helper is not stopped, the turn's result is unchanged, and a normal turn ends exactly
  as before. A model that exits without finishing its turn still waits, as before. Closes #683.

- **Abandoning a lane keeps a branch that another checkout still uses (#678).** Before,
  `lane abandon --delete-branch` could remove the lane's own checkout and delete its branch
  while another checkout still used it, leaving that checkout unable to read its HEAD.
  Now it checks Git's worktree list after removing the lane's checkout, keeps the branch
  if the list cannot be read, and names any remaining checkout that uses it. Git also
  refuses deletion if another checkout appears after that check. Finish with that checkout
  or switch it to another branch before retrying cleanup. If Git refuses deletion or someone
  already removed the branch, the message reports what Git said without claiming it was kept.

- **Lane cleanup help and the new-user manual now explain the stop-first upgrade (#673, #693).**
  Clients older than the release with #654 do not know the acknowledged lane state.
  Their `lane gc --delete` or `lane abandon` can remove a merged branch or a clean,
  idle checkout that newer clients keep; plain `lane abandon` can also turn an
  acknowledged lane back into pending cleanup. Before upgrading, stop every supervisor,
  wrapper, scheduled job and shell using the store, upgrade every entry point, then
  restart. Never run an older client against an upgraded store. The lane-file format
  and cleanup behavior are unchanged.

- **The test port guard no longer mistakes "cannot tell" for "another process's", and the recorder follows xdist (#682, #694).**
  The guard decides, after a test that touches the gateway's ports, whether a listener it finds is the test's
  own. Two cases could read as "someone else's" when nothing was known: on Windows an IPv6 address (`::1`) was
  counted as holding zero sockets because only the IPv4 table is read, and a scan of this process's own sockets that
  failed was ignored when the system named only an outside creator of a shared socket. Both are now "cannot tell":
  an ordinary run names the port and passes, an evidence run refuses it, and nothing is ended. Separately, the
  evidence recorder called a run with `--tx 2*popen` and `--dist load` a serial run beside its worker journals, and the
  reducer rejected it; it now uses xdist's own rule for when workers start (not under `--collect-only`, a distribution
  other than `no`, at least one transport), so that run is accepted, and `--tx 2*popen` without `--dist` stays serial
  and accepted. Three limits stay and are now written down in `docs/DEV-GATE.md`: several old socket objects on one
  endpoint cannot be told apart on Windows and macOS; a new copy of an old listener is the test's resource; a raw
  import of another process's listener can still be judged "another's", so a real leftover of that shape can pass an
  evidence run. No application behaviour changes. Technical: `tests/gateway_port_guard.py` (`_own_claimed_count`,
  `listener_evidence`, `_owner_answer`, `_judge`), `tests/experiment_record.py` (`workers_start`).

- **A lane whose worktree is already gone can now be finished by an explicit acknowledgement (#654).**
  `lane abandon` removes a lane's worktree first and saves the lane record afterwards. When the save
  failed, a retry saved the lane as abandoned with its worktree cleanup marked "pending" for good,
  and nothing could clear that mark. agenttalk still does not guess that a worktree is gone (a
  missing folder can also mean it was moved). New: `lane abandon --id <id> --acknowledge-missing-worktree`
  records that you say the worktree is gone. It is refused while the worktree folder exists, while a
  launch uses the lane, for a lane without a worktree and together with `--delete-branch`. It never
  removes a checkout and never deletes a branch. The lane is then abandoned with its cleanup marked
  `cleanup_acknowledged` (with `worktree_cleanup_acknowledged_at`), which means acknowledged, not
  verified: a later `lane abandon` keeps it, and neither that nor `lane gc` takes it as proof that the
  branch is unused or removes a worktree that turns up for the lane. `lane status` now lists abandoned
  lanes whose cleanup is still pending (its `--json` output is unchanged), and the `lane abandon --help`
  sentence about a retry points to the new option. Older lane records work as they are. A client
  without this change reads an acknowledged lane (abandoned, cleanup acknowledged) the way it reads
  its own abandoned lane with a pending cleanup, so its `lane gc --delete` can still treat it as
  removable: the protection above applies to clients that have this change.

- **`lane abandon` and `lane gc` no longer remove the worktree of a lane that is still running (#654).**
  The check that asks "is a launch still using this worktree?" ignored launches already marked
  `launched`, and looked for the supervisor's records in a folder the supervisor never writes to. So a
  running launch, or a running agent or reviewer working in the lane's folder, could go unseen: plain
  `lane abandon` removed the worktree under it, `lane gc` could remove it, and the new
  `--acknowledge-missing-worktree` could finish the lane. Now a `launched` marker, or a record in the
  supervisor's own `supervisor-state.json` that names the folder, counts as busy: the worktree is left
  in place and the lane stays `cleanup_pending` until the launch is archived. A launch that has
  finished (marker archived or failed) never blocks a lane. A launch or supervisor record that cannot
  be read, or has the wrong shape (an unparsable launch file, a launch request that is still valid
  but whose lane fields are damaged, for example a lane id that is not a valid lane id, so that it
  cannot be told apart from one for this lane; a launch request that names the lane's folder as its
  `workspace_path` counts as using the lane even then; a folder, in a launch request or a supervisor
  record, that cannot be resolved to compare it (or the lane's own worktree path); a launch-requests
  folder, a launch request file (named in the message, while the check goes on with the other
  files) or a `supervisor-state.json` that cannot be looked at (an access or I/O error, or a link
  that points at nothing), which is not the same as being absent; a `.json` entry in the
  launch-requests folder that is not a file at all (a folder, or a link to one), named in the message;
  a launch request file with a case-variant suffix such as `.JSON` or `.Json` (a lower-case `.json` is read as
  before), on every system, because a volume can ignore case on any of them: such an entry is never read through the
  request id (that would open `<id>.json`, possibly another file), it is named in the message as an entry that cannot
  be read; a launch request that says its launch is over (`archived` or `failed`) while `supervisor-state.json` still
  lists its request as active (a running launch whose file was damaged); a launch request whose state is
  not text; a folder that the system cannot resolve (some errors are hidden by the standard path
  resolution on Windows, so it is now asked strictly; a folder that is not there counts as absent only
  when it is a missing last name under a parent folder that resolves strictly, with no link or junction
  on the way and no `..` in the path, and anything else, such as a link that points at nothing, is
  refused rather than guessed; a folder written in the Windows extended (`\\?\`) or device (`\\.\`)
  spelling is refused rather than compared with the lane's ordinary one, while two spellings that
  differ only in case, or that `os.path.samefile` says are one existing folder, count as the same);
  the lane's own worktree folder when delivery or
  the acknowledgement cannot look at it (delivery then keeps the cleanup pending and the
  acknowledgement is refused, instead of treating the folder as gone); a malformed entry in
  `supervisor-state.json`, or a `supervisor-state.json` that cannot be read even though an older
  backup copy of it exists: the backup is not used instead), now counts as "could not be established whether a launch is using the
  worktree", never as idle. So plain `lane abandon`, `lane gc`, the final cleanup of `lane deliver`
  and the acknowledgement refuse in more cases than before. Each refusal says which file or record to
  inspect (for example the launch request file by name, or `supervisor-state.json` with the section
  and record) and that the worktree was not removed, instead of claiming that a launch was found. The
  message goes to the error output: the acknowledgement prints it and exits 2 (nothing is changed);
  plain `lane abandon` still exits 0 and prints "abandoned lane <id>", and now also prints "lane <id>
  is abandoned, but its worktree cleanup is not finished: <reason>"; `lane gc` prints one "worktree
  kept: <reason>" line for each lane whose worktree it keeps; `lane deliver` still delivers and prints
  why its cleanup is pending. After fixing or removing the record named, run the same command again.
  The `--json` output of `lane gc` is unchanged (the reason is in `worktree_reason`). When a launch
  is really found, the refusal now names it too: the launch request and its state, or the record in
  `supervisor-state.json`. A `supervisor-state.json` that cannot be read is never replaced by an older
  backup of it. Limit: running `wrap --lane-id` sessions are not detected, because such a session
  leaves no record the check can read; stop them first. The help of `lane abandon`, `lane gc` and
  `lane deliver` says so, and so does the output of the acknowledgement.

- **A shortened list of notes-file problems now says where the rest is (#661).** `agenttalk knowledge search`, `pull` and `onboard` show at most five problems found in the notes file and then "and N more", and the doctor's text did the same with no "more" at all. Now the knowledge commands end with "and N more" and a "full list" hint, and the doctor's text ends with the same words. The hint says `agenttalk doctor --json` and names the project separately in words (`run with --root set to the project at "..."`). The folder is never put inside a command. Unusual characters and every backslash are written as `\uXXXX` with four hex digits, or `\UXXXXXXXX` with eight above U+FFFF, so nothing in a folder name can be run by pasting the line. It names the project whether it was chosen with `--root`, `AGENTTALK_ROOT` or the current folder. Nothing is added when five or fewer problems are found (one damaged line can be more than one problem), and no `--json` output changes.

- **Two different folders no longer print the same in the "full list" hint (#669).** When a project folder's name has unusual characters, the hint added in #661 names the folder in words and writes those characters as codes. A backslash that was really part of the name was left as it was, so on Linux or macOS the two different folders `/tmp/a\u0024$` and `/tmp/a$\u0024` both printed as `/tmp/a\u0024\u0024`, and a person could not tell which project was meant. Now a literal backslash is written as `\u005c` too, so every backslash in the printed name starts a code and the name can be read back exactly: two different folders never print alike. The explanation in the printed line now names both code forms: `\uXXXX` with four hex digits, or `\UXXXXXXXX` with eight above U+FFFF. The folder is named separately from the command for ordinary names too, and nothing in the text form can be run when pasted into PowerShell or Git Bash.

- **The "unsaved" size flag now ends at a wrapper start and at an idle fresh start (#660).** After an idle agent was asked to start fresh, its old size was gone, but the dashboard, `status` and the runtime view still showed the "unsaved" flag. The saves a wrapper makes at start and for an idle fresh start now follow the same rule as the others: the flag ends when a save stores a different size or none. Nothing changes on a healthy machine. Limit: a flag from an older agenttalk build, or one whose record of the size it is about is damaged, cannot be compared, so any good save ends it, including a restarted wrapper's own start save. A test for the scheduled-turn path now checks what it says.

- **The "may be out of date" size label is now right after a storage failure (#646).** When saving the end of an old conversation size failed, the label could disappear after a restart, and a newer, correct size could stay labelled out of date. Now the warning is tied to the saved size it is about (a short fingerprint of that size and its read time, no session name): a restart keeps it, and any different saved size ends it, whatever the clock says. The label ends when a save stores a different size or none; a housekeeping save that rewrites the same size (for example when a restarted seat resumes) keeps it. Both writers of the health record (the wrapper and the progress note) keep the warning and its fingerprint together. A damaged read time in the saved record no longer breaks `status` or the dashboard. Nothing changes on a healthy machine; the health record gains one optional field, only beside the warning. Limits: if the health record cannot be read at a restart, the warning is kept until the next good save (the safe side); and if neither the old size's end nor its warning reached storage before a restart, a label cannot bring that back.

- **`lane gc --delete` no longer deletes a lane's branch while it is still keeping that lane's worktree (#676).**
  `lane gc` leaves a worktree alone when a launch is still using it, or when it has uncommitted
  changes or cannot be checked, and says so. But it still deleted the lane's branch, so the folder
  was left on a branch that no longer existed: Git could not read its HEAD, and the next commit made
  there started a new history that was not connected to the lane. Now the branch stays for as long as
  a worktree that Git has registered for it stays: the `lane gc` listing shows `branch-delete=manual`,
  and `lane gc --json` gives the reason "branch is checked out in a registered worktree that was
  kept", with what to do next. A later `lane gc --delete`, once the worktree is gone, removes the
  branch as before. The same holds if Git refuses to remove the worktree. A folder that is missing
  does not count as gone: it may have been moved or redirected while Git still lists the old place.
  If the folder was moved, `git worktree repair <new folder>` only mends Git's record, not the path
  stored in the lane, so `lane gc` still keeps it: check the checkout by hand and, once it is
  finished with, remove it yourself (`git worktree remove <folder>`, or `git worktree prune` if the
  folder is really gone); `lane gc --delete` can then delete the branch. The branch is also kept
  while any other worktree that Git has registered for it (one made with `git worktree add --force`)
  still has it checked out: `lane gc` never removes such a checkout, looks again after its own
  removals, and keeps the branch if it cannot tell. It is kept as well when Git's list of worktrees
  cannot be read, and when Git lists no worktree for the branch but the lane's stored worktree folder
  still exists or a launch record still names the lane: "Git lists none" is not "free". The branch
  is deleted by Git itself (`git branch -D`), which refuses a branch that is checked out in any
  worktree, so a checkout made after gc's last look still keeps it; `lane gc` then reports the branch
  as kept. Limit: a race inside Git's own single delete command, or tampered Git metadata, is not
  covered.
  `lane abandon --delete-branch` gets the same protection from #678, above.

- **The turn journal's status file now says when shutting it down ran out of time (#647).**
  When a wrapper stops, its turn journal gets a short time limit to finish. Before, if
  that ran out, the status file never said so: it showed the record from before the
  shutdown, or a late final record that looked like a normal finish, so a count could
  look final when it was not. Now the journal's writer adds one last note as soon as it
  is free again, and `agenttalk status` shows "off (close_timeout)". A record says its
  counts are final (`counts_final: true`) only when the event log really got its closing
  line. This is best effort: if the writer stays stuck or the wrapper exits first, no note
  appears, so a file without it does not prove the shutdown finished in time. Nothing to do.

- **Knowledge warnings no longer say that every problem caused a note to be ignored (#648).**
  Before this, doctor and lesson warnings described repeated event ids as skipped,
  even though those rows were kept. They now report problems without that claim.
  Search, pull and onboard show at most five problem details, then "and N more"
  with the exact number left out. The normal JSON response still includes every
  problem. Note results, order, freshness flags and saved files are unchanged.
  No action is needed.

- **Abandoning a lane that was never created no longer says it worked, and ages are no longer
  written twice, two items of #615 (#642).** Before, `lane abandon --id <typo>` printed
  "abandoned lane <typo>" and exited 0 although there was no such lane. Now it says
  "no lane '<typo>' ... nothing was changed" and exits 2, as `lane check`, `lane deliver` and
  `lane workspace` already do for an unknown lane; nothing is touched, even with
  `--delete-branch`. Abandoning a lane that exists and is already abandoned still exits 0 (it
  retries a cleanup that did not finish). `lane abandon --help` now lists the exit codes: exit 2
  means the command was refused or failed. A refusal at the start (no such lane, an id that is
  not a valid lane id, a lanes file that cannot be read, an incomplete publication marker)
  changes nothing; a failure after the worktree was removed, such as the lanes file not being
  writable, can leave the worktree gone while the lane still shows its old status. While that
  problem lasts, running the command again fails the same way; once it is resolved, a successful
  retry marks the lane abandoned but leaves its worktree cleanup marked pending (the order of
  the cleanup and the save is unchanged).
  Also, texts such as "after 2d ago", "pending past 10min ago" and "seen just now ago" now read
  "after 2d", "pending past 10min" and "seen just now" (a seat seen minutes ago still reads
  "seen 5 min ago"); the note an agent gets after an interrupted turn now says "at an unknown
  time" instead of "an unknown time ago" when the time is missing (with a known time it still
  reads "~12s ago"); other places that show an age are unchanged. Wording and the lane-abandon
  result only: no stored format, authorization or gate rule changes. The other items of #615
  are not part of this change.

- **Knowledge reads now warn when two saved events share an id (#644).**
  Before this, the store silently accepted the clash. Search, pull and onboard
  now report it as a ledger problem, naming both notes in text and JSON output.
  Each note keeps its own result, position and freshness flags. The same check
  also reports repeated ids within one note and in publish or retract events.
  Reads do not change saved notes, and no configuration or format change is needed.

- **Acceptance errors now explain the input they checked (#641).** Cold reports
  name the binding fields and reviewer they must match; report and bundle errors
  state the required schema version. Preflight identifies the unreadable input's
  role and JSON format without exposing its private path. Registry errors explain
  the entry fields and that the digest covers the file's exact bytes. Attach and
  cold help describe their input files. Acceptance rules and stored formats are
  unchanged; existing files need no conversion.

- **Resuming a broadcast now rejects empty body overrides (#635).** Previously,
  `broadcast --resume <id> -m "" --file ""` resumed the saved batch instead of
  stopping. It now exits with code 2 and the usual "use either -m or --file"
  error, and sends nothing. Either empty option alone is also refused: resume
  takes no body overrides. Resume without body options works as before.
  Issue #571.

- **Knowledge reads skip anchor checks for notes that do not match (#637).**
  Searching for lessons previously checked unrelated code anchors too, making
  version-control calls for notes that would never be shown. Search, pull and
  onboard now filter first and share repeated repository checks within each
  read. Results keep their existing order, freshness flags and ledger warnings,
  with one exception in damaged or hand-edited stores: if two notes share a
  curation id, each now uses its own file check. A note whose file is gone is
  hidden by default and marked out of date with `--include-stale`, even if the
  other note's file still exists. The missing warning about duplicate ids is
  tracked separately in #640. No configuration or stored-note changes are needed.

- **Damaged gate times no longer crash gate updates or checks (#626).**
  Before this, a hand-edited date at the edge of the supported range could stop a
  command. Gate updates now recover, and close checks keep unresolved findings on
  HOLD. Recovery also keeps new writes after saved evidence, so an old reference
  cannot clear a finding without a fresh reference. When the saved gate file is
  unreadable or a required gate belongs to another scope, the HOLD line now says
  why. `gate check` no longer crashes on an unreadable saved waiver expiry; an
  extreme date typed into `gate waive --expires` returns the normal invalid-date error.
  The terminal and web attention lists keep both damaged and healthy gate HOLDs
  visible, with an unknown age for an unreadable date. No action is needed for
  records written normally by agenttalk.

- **Task refusals and incomplete checkpoint warnings are clearer (#627).**
  Before, refusals nested brackets or repeated themselves, and "partial" lists
  could include work already finished. Now refusals use one sentence and reload
  lists say "may be incomplete or out of date". Progress notes also clear the
  detail attached to the previous health reason. No configuration change is needed.

- **Progress notes keep a seat's version so it can receive more work (#609).**
  Before, posting progress erased the version from the health record and the next
  task could be refused as an old build. Now progress keeps the version and other
  supported health details. Temporary read failures get a short retry; unresolved
  support is described as unknown in the refusal and `--force` notice.
  A missing record is reported immediately, without retry advice. Both direct
  tasks and task broadcasts say when a seat has not started yet.
  Seats known to be too old are still refused. No configuration change is needed.

- **Lowering a gate's severity no longer clears a blocker finding in a close (#621).**
  A green warning from a local check could previously turn the close from HOLD to GO.
  The finding now stays on HOLD until its latest green write carries CI evidence or
  it has an active operator waiver. Older references do not count. The message names
  the cause and explains how to clear it. Ordinary gate checks and
  non-blocker findings keep their existing behavior.

- **Pending operator questions stay visible when the liaison changes (#612).**
  The current liaison also sees explicit escalations to other seats, with the
  original recipient shown. Hiding a card does not answer its conversation.
  In JSON, `operator_questions_pending` appears only when the count is above zero;
  the key is omitted when the count is zero.

- **An incomplete checkpoint no longer says there is no unread work (#623).**
  Before this, a scan that stopped early could show zero unread messages and
  empty obligation lists as totals. Now the unread total is unknown and each
  list says "may be incomplete or out of date". Refresh status before acting;
  complete checkpoints keep their existing output.

- **Lane delivery now works in deeper folders on Windows, the first delivery in a project
  included (#593).** On Windows without long paths, a file's full path can have at most 260
  characters. A lane delivery writes a few helper files next to its delivery record, and three
  of them had longer names than the record itself: a lock that agenttalk takes once, the first
  time a project delivers; a temporary file it writes the prepared copy of the record through;
  and a temporary file it writes the record itself through. All three names are now short and
  always the same length.

  What you will notice: before this, with long paths off, the first delivery in a project
  failed once a delivery record's path would reach 242 characters, and every later delivery
  failed at 245. Now both work up to 253 characters; with a four-character lane name that is
  a project folder of up to 170 characters, and longer lane names leave less room. Past that,
  the delivery is refused at the start, before anything is recorded: the lane stays active and
  nothing is left behind.

  What you need to do: nothing.

  Technical details: the integrity-secret lock (`lanes._integrity_secret`), the prepared copy
  (`lanes.write_prepared_delivery_artifact`) and the record (`lanes.publish_delivery_artifact`)
  now write through a private file named `.<32 hex>.prepare`, which is then hard-linked to the
  real name, so it never replaces an existing file and is removed if anything fails. If the
  process is killed between the two steps, the private file stays as a second name: the next
  delivery removes it when it is still the same file as its lock or record (a prepared copy's
  is left, because another delivery may be writing its own at that moment), and the close
  check accepts a delivery record only under its own committed name. Before,
  the lock's private file repeated the lock's name (project folder + 101 characters), and both
  copies went through `_atomic.write_text`, whose temporary names were the record + 15 and the
  record + 9. The record is written once, only while it does not exist, under the lane's
  transaction lock, so publishing it without replacement changes nothing else. The new
  `short_prepare_name` option on `store._publish_text_no_replace` and `Store._exclusive_lock`
  is off by default, so every other lock keeps the name the clean-tree allow-list expects, and
  `_atomic.write_text` is unchanged. Recovery after a crash (`_recover_published_prepare_link`)
  finds the private file in either form. The longest file a delivery now creates is the
  prepared copy itself (record + 6), made before the delivery is recorded.

- **A Claude allowance warning no longer makes a working seat look unavailable (#600).** Before, a warning could show as a provider limit or outage; now it leaves the seat's working state alone, while real refusals still show as unavailable.

- **`capacity show` no longer hides an allowance reading because it is a few minutes old (#596).**
  Before this, once a seat's last reading was more than 10 minutes old it said "no current
  figures", even while the seat's own session file held that reading (for example 91% of the
  weekly allowance). Now it shows the last known figure with its age and the word "stale", for
  example "weekly was 91% (seen 34min ago, stale; resets 70h12m)", and never as a current figure.

- **Setting aside a delivery record no longer fails in a deeply nested folder on Windows
  (#587).** When `agenttalk lane recover` or `lane deliver` has to set aside a delivery record
  it cannot trust, it moves the record into a quarantine folder next to it. The quarantine
  name repeated the record's own name and added more, so on Windows without long paths it
  could pass the 260-character limit where the record itself fitted.

  What you will notice: before this, in a deep folder, lane recovery and delivery could fail
  with "the system cannot find the path specified" when they set a record aside. Now that
  step always fits wherever the record fits. Two other limits it left on Windows without long
  paths, a file agenttalk creates only on a project's first delivery and a temporary copy of
  the record, are removed by #593 (see its entry above).

  What you need to do: nothing.

  Technical details: `cli._lane_quarantine_rejected_final` now moves the rejected record to
  `lane-deliveries/.recovery-quarantine/<16 random hex>.rejected` instead of
  `<record name>.<uuid>.rejected`, 63 characters longer than the record. The record's content
  still names its lane and transaction, and `lane recover` keeps recording where it went
  (`delivery_recovery.quarantined_final`). Records already quarantined keep their names. The
  two limits it left, the integrity-secret lock's prepare file on first use (project folder +
  101 characters) and the prepared copy's temporary file (record + 15), are removed by #593.

- **agenttalk can now set up a store in a deeply nested folder on Windows (#585).** Windows
  limits a file's full path to 260 characters unless long paths are turned on. On such
  machines, store setup failed once the store's folder path reached about 145 characters.
  Before agenttalk removes a file, it moves the file aside under a private name, and that
  name was longer than the original, so it could pass the limit where the original fitted.
  The move then failed in a way that agenttalk read as "the file is already gone".

  What you will notice: before this, setup in a deep folder failed with a misleading message
  about hard links, and each attempt left a stray `.prepare` file behind. Now the private
  name is short, so setup works in those folders. If moving a file aside ever fails while
  the file is still there, agenttalk reports an error instead of carrying on as if the file
  had been removed.

  What you need to do: nothing.

  Technical details: `store._unlink_if_same_file` now names its quarantine
  `.<uuid>.unlink` instead of `.<name>.<uuid>.unlink`; for a prepare file the old name added
  83 characters, so a 177-character final path needed a 260-character rename target. A
  `FileNotFoundError` from that rename counts as a removal only when the file is really gone;
  otherwise it raises `OSError`. The clean-tree check in `assurance` and the assurance-scan
  skill's tool matrix recognize the new name and still accept the old ones. `.prepare`
  files left by earlier failed attempts are not removed by this change.

- **The development check on Linux and macOS stops at the first crashed test
  process (#589, fixes #582).** When a test crashed the helper process it ran in,
  the check started a replacement and ran the same test again, up to nine times.

  What you will notice: before this, a crashing test ran nine times before the
  check failed, repeating any slow set-up each time. Now it runs once: the check
  fails after one crash, without starting a replacement. A test that fails an
  ordinary assertion behaves as before.

  What you need to do: nothing. Windows is unchanged.

  Technical details: `--max-worker-restart=0` is added to `posix_parallel_args`
  in `dev-gate.json` and to the manifest floor in `src/agenttalk/dev_gate.py`;
  `--dist loadgroup` stays.

- **Development checks work with pytest 9.2.0.** Updating the test runner caused
  five checks to fail and stopped related tests from staying on one worker.

  What you will notice: before this, the newer test runner needed a piece of file
  information that our test stand-ins did not supply, and tests that needed to run
  together could be split across workers. Now the file-information fakes affect
  only the files under test, and the test setup passes group names to the newer
  runner correctly. The checks still reject changed or unsafe input files and
  verify that grouped tests run together. Both pytest 9.1.1 and 9.2.0 remain supported.

  What you need to do: nothing. No test-tool version cap is added.

  Technical details: restrict the acceptance-policy `os.fstat` patches to opened
  test files, and bridge pytest-xdist 3.8's `_nodeid` group suffixes to pytest
  9.2's structured `_id` before sending collection results to the scheduler.

- **The README's links to the documentation pages now work in the source package and on the PyPI
  page (#557).** The README is the first page a new user reads. It linked to the pages in the `docs/`
  folder by their place among the project's files. That works in a copy of the whole project, but the
  source package (the archive of the source files that each release publishes, also called the sdist)
  contains only some of those pages. PyPI shows the README as the project's page, and there a link by
  place does not open at all.

  What you will notice: before this, 8 of the pages the README links to, such as the backup guide and
  the lead setup brief, were missing from the source package, so their links led nowhere, and on the
  PyPI page none of the README's documentation links opened. Now each of the README's 28 links to a
  documentation page is a full web address on GitHub, so it opens wherever you read the README. Three
  pages that ship in the source package had the same problem (the budget feed page, the design page
  and the user manual each linked one page that does not ship), and their links are web addresses now
  too. The web addresses show the latest version of each page, not the version you installed. The
  README's links to the changelog, the security policy and the contributing guide stay as they were:
  those files ship in the source package, but on the PyPI page these three links still do not open.
  A test now fails if the README links a documentation page by its place again, or links any file
  that the source package does not contain.
  The source package now also contains the field notes page ("from a message bus to a delivery OS"):
  the package's file list named it, but a pattern in the project's list of ignored files left it out.

  What you need to do: nothing.

  Technical details: `README.md` (28 links), `docs/BUDGET-FEED.md`, `docs/DESIGN.md` and
  `docs/USER-MANUAL.md` (one link each) now use `https://github.com/zoolok17/agenttalk/blob/master/docs/...`,
  keeping any `#anchor`. The check is
  `tests/test_sdist_docs.py::test_the_links_in_the_readme_and_the_contributing_guide_find_their_files`.

- **Message commands no longer drop the `--file` text when `-m` is also given (#523).** A lead who put
  a short note in `-m` next to a long brief in `--file` expected both to arrive. Only the note was sent,
  and the command still reported success, so the agent started work from a one-line note.

  What you will notice: before this, `send`, `task`, `reply` and the other commands that take a message
  body sent only the `-m` text. Now they stop with exit code 2 and "use either -m or --file, not both
  (put the note in the file)", and send nothing. This also covers both options given but empty
  (`-m "" --file ""`). Using only one of them works as before.

- **The user manual and the README now add builders with the role `developer` (#562).** Their
  examples used `implementer`, a custom role name that the console has no built-in picture for.
  `developer` is a role name it knows.

  What you will notice: before this, a builder added by copying `implementer` from the manual's
  `roster add` example or the README's `roster set-role` example got no picture for its role: the
  older console showed none, and the newer console chose one from the agent's name. Now both
  examples use `developer`, so a builder added by copying them gets the built-in developer picture
  in both consoles.

- **The instructions now explain how to run the project's tests in a separate shell (#561).**

  What you will notice: before this, `CONTRIBUTING.md` said to close the trial shell first, but did
  not give the commands for running tests in a clean shell. Now it gives those commands, and the
  listen and lead skills, manuals, roles page and lead setup brief point you to them. The checks
  that protect message stores work as before.

  What you need to do: run the tests in a separate shell, clear `AGENTTALK_*` and `PYTHONPATH`, and put
  pytest's temporary folder outside any agenttalk store. `CONTRIBUTING.md` gives the Bash and
  PowerShell commands.

- **A backup taken under the test-and-probe store fence no longer writes outside the fence (#584).**
  Tests and hand-run probes set `AGENTTALK_STORE_FENCE` so that they never touch the real agenttalk
  data on the machine. `agenttalk backup` still wrote its copy of the store into the real per-user
  recovery folder when `AGENTTALK_RECOVERY_DIR` was not set, or was set to a folder outside the fence.

  What you will notice: before this, such a backup succeeded and left a copy of the test's messages in
  your per-user recovery folder. Now, under the fence, `agenttalk backup` refuses before it creates any
  folder, prints why and exits with code 2, unless the backup folder lies inside the fence (a folder
  that leads outside through a link counts as outside). Without the fence, backups work as before.

## [0.104.0] - 2026-10-22

A team can now share what it learned with another team: one team exports some of its own checked lessons as a pack file, and another team loads that pack from a folder it checked out itself. Nothing is downloaded or sent anywhere by agenttalk. Pack lessons can also carry the date they were last confirmed, so old advice no longer looks new. The release also adds two roadmap sections on research into AI that improves itself (documentation only).

After upgrading, preview the skill update with `agenttalk install-skills --dry-run --force`, back up any local edits you want to keep, then run `agenttalk install-skills --force`. The plain command keeps files that differ, so it cannot refresh changed skills. To use a pack from another team, read the pack file first and take out anything confidential, then run `agenttalk knowledge pack load <name> --from <folder>`.

### Added

- **A team can now share lessons with another team as a lesson pack, and load another team's pack
  from a folder.** Until now a new store could start only with the lessons that ship with agenttalk.
  What one team learned stayed in that team's store, and there was no way to hand it over.

  What you will notice: `agenttalk knowledge pack export --name <name> --out <folder>` (with `--key`
  once per lesson, or `--tag`) writes some of your team's own verified lessons as a pack file, ready
  for a person to read before it is shared. Next to it, it writes a provenance file that links each
  lesson back to your store; that file stays with your team. Lessons that are not verified, are
  retracted, are replaced by a newer lesson or came from a pack are never exported. The export never
  publishes, commits or pushes anything, and it refuses to overwrite a different pack of the same name
  unless you add `--force`.
  `agenttalk knowledge pack load <name> --from <folder>` loads such a pack from a folder you checked
  out yourself. agenttalk never downloads anything and reads only the lesson files, never roles,
  prompts or brief templates. The rules of the shipped packs apply: your team always wins, loading
  the same pack again writes nothing, and `unload` takes it back. Outside packs have their own key
  prefix and tag, so they can never mix with a shipped pack, and a name that a shipped pack uses is
  refused. `knowledge pack list` shows where each outside pack came from. Before this, a lesson
  pack's review and expiry dates always counted from the day it was loaded, so old advice looked new.
  Now a pack line may say when the lesson was last confirmed, and the dates count from then. A pack
  with a bad line is refused as a whole, the message names the line, and nothing is written.

  What you need to do: nothing. Read an exported pack, and take out anything confidential, before you
  share it.

  Technical details: `knowledge_pack.py` gains `read_pack(name, folder=...)`, `load(..., folder=...)`,
  `unload(..., outside=...)` and `export(...)`; `cli.py` gains `pack load --from`, `pack unload
  --outside` and `pack export`. An outside pack's id is `ext.<name>`: keys `pack.ext.<name>:<slug>`,
  tag `pack-ext.<name>`, ledger entry `ext.<name>`. Shipped pack names cannot contain a dot, so the two
  namespaces never meet. The ledger entry gains `source` (folder, `file_sha256`, `retired_sha256` when
  there is a retired file, and `commit`, read with `git rev-parse --verify HEAD` when the folder is in a
  git checkout). The event schema is unchanged. The optional last line field `confirmed_at` (an ISO
  date or date and time, not in the future) sets `review_after` and `expires_at` to 365 and 730 days
  after it, and a newer `confirmed_at` counts as a change on reload. The line reader now also refuses a
  key or tag with the reserved `pack.` or `pack-` prefix, a line that is not UTF-8 or holds an unpaired
  surrogate, and a `<name>.retired.json` that retires a slug the pack still carries, and names the line
  for every refusal. Records end only at a newline (`_physical_lines`), never at U+0085, U+2028 or
  U+2029, which the export writes unescaped (`_dump_line`, shared by the export's checks and its writer).
  Before writing, the export reads its own bytes back the way the loader does, and it refuses when the
  folder's retirement file is malformed or retires an exported slug; it never changes that file. Export
  keeps each lesson's `(domain, key)` identity: a bare `--key` held by several domains is refused with
  the candidates listed, and `--key <domain>/<key>` names one. Ownership is read from content provenance
  (`curated_origin`), never from the key's spelling, so a team lesson keyed like `pack.<x>:<y>` exports.
  Supersession follows the store, which applies a `supersedes` key in every domain. The report carries
  `provenance_changed` next to `unchanged`, and an existing non-UTF-8 pack or provenance file is
  refused with its path. Export slugs are the key in lower case with each run of other characters
  turned into one dash (cut to 60 characters with an 8-character hash ending); two lessons that would
  share a slug refuse the export. Tests:
  `tests/test_knowledge_pack_outside.py`. Docs: `docs/USER-MANUAL.md` (Share lessons with another
  team) and `docs/playbook/learning.md` (L5).

## [0.103.0] - 2026-10-21

New teams get clearer setup and restart advice, more useful lesson searches, and fewer repeated refusals when saving what they learned. Leads are reminded when a teammate is waiting for a decision, and can pass that decision on with one command. New skills, the team playbook and the migration guide help teams agree what done means and carry lessons into their next project.

After upgrading, preview the skill update with `agenttalk install-skills --dry-run --force`, back up any local edits you want to keep, then run `agenttalk install-skills --force` to refresh the bundled skills. Restart wrapped agents after switching their tool runtime. Existing teams can use `agenttalk knowledge pack load migration` to load the bundled migration lessons; new stores receive them at setup.

### Added

- **The team playbook:** `docs/playbook/` collects the standing team rules and the reasons behind them (#534, #547).

- **A shared meaning of "done" for every task: the new `definition-of-done` skill.** Teams
  lost time when "the work is finished", "the product is accepted" and "it may be released"
  were taken for one thing. The skill keeps them apart and gives every task the same five
  things to show when it is handed over: what was asked and what came out, the exact thing
  delivered, the checks that really ran, what is left open, and who acts next. Bigger or
  riskier work adds rows by kind (review, QA and test, documentation, investigation, bug fix,
  refactor, CI fix, feature, whole project or release, one migration slice, a whole migration). A check that could not
  run stays open until the person with authority records a reduction of scope; the rules
  are pinned when a task is assigned, and a lesson changes them only after review. It
  reuses the existing evidence fields, the `close` flow and the release-readiness review
  instead of adding new ones, and a project keeps its own rules in a short overlay file.
  Its replay on six finished jobs from this repository is in
  `docs/research/DOD-REPLAY-2026-10.md`.
  Technical detail: `src/agenttalk/skills/devkit/definition-of-done/` (`SKILL.md`,
  `references/migration.md`, `references/project-overlay.md`), policy `definition-of-done@1`,
  evidence profiles `production-handoff`, `review-result`, `qa-result` and `planning-artifact` by task kind; routing and the skills tables list it.

- **A lead is now reminded of the decisions it still owes to seats that wait for them.**
  When a seat says it is waiting for a lead's decision and the result it waits for has
  finished, the lead used to hear about the result and then nothing more; the seat could
  wait for a long time. Now agenttalk works out, from the messages themselves, which
  hand-offs are still owed. It shows them after the lead reads messages and on every turn of
  a wrapped lead, and reminds the lead again if the first reminder is ignored. A new command,
  `agenttalk relay result`, hands the decision over exactly once (also when it is run twice
  or two processes race), or closes it as not needed or unresolved. This is best effort and
  covers only seats that said they wait: a seat that never said so is not seen. Message
  cleanup (`compact`) no longer removes what an open hand-off depends on. A second new
  command, `agenttalk lead-routine`, records which parts of the lead's routine were done
  and by what, and keeps the parts that agenttalk cannot check (handover note, machine
  resources, scheduled timers) apart so they are never mistaken for covered.
  A finished hand-off stays finished when old messages are cleaned up in several steps, and a re-asked
  request no longer offers its old answer. Only the command's own message closes a hand-off, and the
  routine record keeps the sweep's findings and the lead's own word apart for every part.
  A hand-off is no longer closed by an older one, a cancelled or incomplete request no longer produces
  one, a mistyped seat name in `relay_to` is refused when the request is sent, and the reminders stay
  fair however many hand-offs are open. A seat that waits again can be answered again, the operator is
  told about an overdue hand-off at the third reminder and then once a day, and a request id with a comma
  is refused when the request is opened. A hand-off for an older wait never counts as the answer to a newer
  one, even when the two cross while a command is running. A hand-off is refused unless that seat has an
  open wait for it (a mistyped seat name, or a wait the seat cancelled), and a cancelled wait stays cancelled.
  (Technical detail: derived obligations in `lead_relay.py`; `Store.send_operation` gained a
  `precheck` run inside the publication lock; `Store.archive_messages_batched` recomputes the
  protected floor under the rank-100 and rank-160 locks; routine record in
  `lead_routine.py`; design `docs/DESIGN-lead-loop-default.md`.)

- **A new team starts with the migration lessons, and `agenttalk knowledge pack` loads, lists and
  removes lesson packs.** What several practice migrations taught us (124 short lessons: how to
  move a codebase to a newer framework, language or platform and prove that it still behaves the
  same) is now part of agenttalk, together with a plain-words guide, `docs/MIGRATION-PLAYBOOK.md`.

  What you will notice: `agenttalk init` now loads the `migration` pack into a store it creates
  and says so; pass `--no-packs` to start empty. Running `init` again on a store that already exists
  never loads a pack and never undoes a `--no-packs` or an `unload`. The lessons show up in `agenttalk knowledge search --type
  lesson` and carry the key prefix `pack.migration:` and the tag `pack-migration`. They always rank
  after your own lessons, and they never take one of the five lesson slots that agenttalk puts into
  an agent's turn, so an agent finds them when it searches, not before. `agenttalk knowledge pack
  list`, `load <name> [--dry-run]` and `unload <name>` manage packs later. Your team always wins:
  a pack lesson you retract, replace with a lesson of your own, or republish is never brought back
  or changed by a later load or upgrade, even after an `unload`, and loading the same version twice
  writes nothing. The prefix `pack.` is reserved: `knowledge publish` refuses a new key that starts
  with it. A lesson of your own whose key already starts with `pack.` keeps working as before.
  `agenttalk knowledge pack list` counts from the store (live, retracted by the team, changed by the
  team), not from the loader's bookkeeping.

  What you need to do: nothing. An existing store gets the pack only if you run
  `agenttalk knowledge pack load migration`.

  Technical details: new `knowledge_pack.py` and the data file
  `src/agenttalk/knowledge_packs/migration.jsonl`. The file is part of the wheel; `dev-gate.json` does
  not list it (the gate pins its list of wheel resources), so a test builds the wheel and checks that
  the pack is inside (it is skipped where the build tool `hatchling` is not installed).
  The loader writes a publish and a curate event per lesson (author, owner and curator
  `agenttalk-pack`, domain `process`; `evidence` becomes `evidence_ref`; review and expiry dates are
  relative to the load). The pack name and version are not in the events: they live in the ledger
  `.agenttalk/knowledge/packs.json`. Whose a lesson is, is read from the store: every event the loader
  writes carries two marks, the author `agenttalk-pack` and `authority.resolved_from` set to `pack`.
  No ordinary command can set the second one, so a member of the team who is called `agenttalk-pack`
  cannot pass for the loader (the name is also now refused for new rosters and new publishes). Any
  later event by someone else (a republish, a retraction, a re-verification, a lesson that supersedes
  it) makes the lesson the team's for reload and unload. For ranking and for the injected slots only
  the content counts: a lead verifying an unchanged pack lesson does not turn it into a team lesson,
  a team republish of the same key does, once it is verified (while it is only a proposal, readers
  still show, and rank, the verified pack text as pack content). So a load or unload that
  is cut short before the ledger is written is recovered by the next run, which adopts what it finds
  instead of writing it twice. A later pack version may carry `<name>.retired.json`; keys it retires, and keys it
  removes, are retracted unless the team touched them. In `knowledge.py` the lesson rank gains a
  first tier (team lessons before pack lessons, by where the displayed version's content came from: each event
  carries the loader's two marks of the publish it comes from; not the key, the name or who verified it
  last) and
  `lesson_context.select_lessons` skips pack lessons.


- **A new skill, `thinking-games`, for the few moments when a different way of thinking helps.**
  Some decisions get better when someone looks at them from a different angle. The new skill gives
  agents short thinking games, and roleplay cards to think from, for a few named moments only: at
  the start of a new design, before it is challenged (the challenge skill is where an independent
  agent asks whether the work should be done at all); after two failed attempts on the same
  assumption, outside a round of fixes ordered by a review (then only the "reality probe", which
  ends in a real test); and as a side round on product ideas, after agents have given their ideas
  the plain way. It is not for routine work, fixes ordered by a review, releases or every task. One
  game per moment is enough (in a team round, one per pair or group).

  How it works: two lists of ideas are written from the same short description of the decision,
  one the usual way and one with a game. The second list is written by another agent, or by a fresh
  one that never saw the first list; when that is not possible, the round is labelled "not
  independent". Every idea says what it would do, what it should improve, how it would most likely
  fail, and a cheap way to test it. The lists are merged, and someone who wrote neither marks each
  idea adopt, reject or already in the plan, with one line on why. A short quick start at the top
  of the skill covers just these steps.

  What is in it: thirteen games, for example "forbid the favourite" (plan without the obvious
  answer, then bring it back), "pull one assumption" and "evidence from the future" (write the
  support ticket from a future where the idea works). Twelve roleplay cards give a viewpoint to
  think from, such as an attacker, an auditor, the on-call engineer woken at night or the person
  who will make the decision. Five formats are for pairs or groups, such as a courtroom or a red
  team against a blue team. In a team round, each pair or group picks a different game and works
  alone before they compare.

  The safety rules: what a roleplay card claims is a guess to be tested, never a fact. Tests and
  probes run only on copies or test environments, never on live systems or anyone else's. A
  simulated decision-maker is labelled as simulated, never speaks in the real person's name, never
  replaces asking them, and never hides an option from them. "Nothing useful" is an accepted
  result, a game never decides what is in scope, and whether to do the work at all stays with the
  challenge skill.

  Each round leaves a one-line score of what was adopted and which game or roleplay card it came
  from. A card is judged only after at least five plays; one that never added a useful idea that
  only it found can then be reworked or dropped. An honest note: the evidence is small. One blind
  trial of three runs tried three of the games. The game list was never judged better than the
  ordinary list, and once worse. The gain came from merging two independent lists, each of which
  added useful ideas the other missed, and judging the lists took more agent time than playing
  the game. The roleplay cards, the formats, the team round and the other ten games are untried. That a
  game makes the second list more different than a second ordinary list would is a hope the scores
  will test, not a finding.

  What you will notice: nothing changes on its own. Agents are meant to use the skill only at those
  moments, and it is meant to be named in a lead's work order (the written task a team lead gives
  an agent).

  What you need to do: run `agenttalk install-skills` to install it.

  Technical details: `src/agenttalk/skills/devkit/thinking-games/SKILL.md` (category `production`,
  `planning-artifact` evidence). It is listed in the shared routing index, section 3.2 of
  `docs/ROLES-SKILLS-PROCEDURES.md`, the user manual's skill table and the devkit list in
  `tests/test_install_skills.py`.

- **A migration playbook, and the lessons behind it, now ship with agenttalk.** Everything the
  maintainers' teams learned from their own migrations (Python 2 to 3, Django, PHP and Laravel, Java
  and Spring, Docker and Kubernetes, payment code) used to live only in their own lesson stores,
  so a new user started with none of it.

  What you will notice: a new guide, `docs/MIGRATION-PLAYBOOK.md`, for a team that moves a
  codebase to a newer framework, language version or platform and must show that it still behaves
  the same. It has seven stages (assess, baseline, one step at a time, prove, concurrency and data,
  packaging and runtime, review and hand-over). Each rule names the stack it applies to, when it
  applies, why, and one check you can run. It starts with the twelve rules to apply first, and
  keeps general practice that was not measured in these runs in its own marked section. The same
  124 lessons are in `src/agenttalk/knowledge_packs/migration.jsonl`, one per line, for tools that
  load them into a team's lesson store; `agenttalk knowledge pack load migration` loads them into an existing store (see the lesson-pack entry above).
  Many rules rest on a single case, and the guide says so.

  What you need to do: nothing. Read the guide before a migration.

  Technical details: the pack lines carry `key`, `scope`, `trigger`, `body`, `applies_to` (with exactly
  one `stage-*` tag), `evidence`, `pack` and `pack_version`; keys are bare slugs.
  `tests/test_migration_pack.py` checks the format and that the guide and the pack stay in step. The
  guide ships in the source package.

### Fixed

- **A background Claude agent that cannot find `claude` now gets advice about Claude, not about Codex
  (#508, item 1).** Before an agent's first turn, its wrapper (the program that runs the agent in the
  background) checks that it can start the agent's AI tool. When it could not, it always gave the same
  advice: "set AGENTTALK_CODEX to the native codex.exe". A Claude agent on Linux was told how to fix a
  Codex install on Windows.

  What you will notice: before this, every agent got the Codex advice. Now the advice names the agent's
  own tool and fits the computer it runs on. A Claude agent is told to give the full path of `claude`
  after `--`, with the usual place as an example (`~/.local/bin/claude` on Linux and macOS,
  `C:\Users\<you>\.local\bin\claude.exe` on Windows) and the command that prints it (`command -v claude`,
  or `where.exe claude` on Windows, which works in both PowerShell and the Command Prompt). A Codex agent is still told about `AGENTTALK_CODEX`, and "native
  codex.exe" appears only on Windows. The same applies when the path points at a Windows helper script
  (`.cmd`, `.bat` or `.ps1`) that the wrapper cannot start directly.

  What you need to do: nothing.

  Technical details: new `wrapper/run.py` `_launch_cli_remediation(cli, is_windows=...)`, used by both
  refusals in `preflight_launch_runtime` (executable not found, and a shim). `preflight_launch_runtime`
  takes an optional `is_windows` (default: the running system). Any other `--cli` value gets "pass the
  full path of the <cli> executable after --". Tests in `tests/test_wrapper_loop.py`:
  `test_launch_preflight_missing_claude_gives_claude_advice_not_codex`,
  `test_launch_preflight_missing_codex_gives_codex_advice_not_claude`,
  `test_launch_preflight_missing_cli_advice_fits_the_platform` (four cases) and
  `test_launch_preflight_claude_shim_gives_no_codex_advice`.

- **When an agent cannot start and no supervisor is running, the notice now says how to start it again
  (#508, item 2).** When an agent's wrapper cannot start the agent's AI tool, it sends a notice to the
  person or agent who looks after the team. The notice ended with "run: agenttalk request-restart". That
  command only asks the supervisor (the background program that starts and restarts agents) to restart
  the agent; with no supervisor running, nothing happens.

  What you will notice: before this, the notice always said to run `agenttalk request-restart`. Now it
  says that only when a supervisor is running. Otherwise it says that no supervisor is running, so
  `request-restart` would do nothing: fix the launch command as the advice in the notice says, then start
  the agent again the way it was started (for example with the same `agenttalk wrap` command).

  What you need to do: nothing.

  Technical details: new `cli._supervisor_running(store)`: a valid supervisor instance marker
  (`Store.read_supervisor_instance`) whose owner process is not confirmed gone (`_owner_identity_gone`).
  When the owner's liveness cannot be checked, the supervisor counts as running and the old advice stays.
  Used by `_launch_config_blocked_notifier`. The notice for an agent parked on a message ("wrapper
  config-blocked") still says `request-restart`; it is not part of this change. Tests in
  `tests/test_wrapper_loop.py`: `test_cmd_wrap_launch_blocked_without_supervisor_says_start_again`,
  `test_cmd_wrap_launch_blocked_with_dead_supervisor_says_start_again` and
  `test_cmd_wrap_launch_blocked_with_live_supervisor_keeps_request_restart`.

- **A work order sent to an agent that has never started now says so, instead of blaming an old
  version (#508, item 3).** `agenttalk task` refuses to send a work order to an agent whose agenttalk
  version is too old to read one, because that agent would quietly drop it. An agent that had never
  started has no version on record, so it was refused as if it ran an old version, with "(unknown)"
  as its version.

  What you will notice: before this, a work order to a new agent that had not run yet was refused
  with "the recipient is on an agenttalk build that predates task-kind support ... (unknown)". Now,
  when the agent has no heartbeat (the "I am alive" stamp an agent writes while it runs) and no
  health record at all, the refusal says the agent has not started yet, so agenttalk cannot tell
  whether its version can read a work order. It says to start the agent first, or to send with
  `--force`: then the order waits in the agent's queue and is read when the agent starts, if it runs
  agenttalk 0.88 or later. With `--force` the notice says the same. An agent that has run but never
  reported its version is still refused as "(unknown)", as before. The guide for leads
  (`docs/LEAD-SETUP-BRIEF.md`, "Known rough edges") quotes the new message.

  What you need to do: nothing. Start the agent, then send the work order again.

  Technical details: new `cli._never_started(store, agent)`: `Store.read_heartbeat` is `None` and
  the health file (`Store.health_path`) does not exist. `cmd_task` uses it for the refusal and the
  `--force` notice. `_recipients_behind_kind` and `agenttalk broadcast --kind task` are unchanged.
  Tests in `tests/test_cli.py`: `test_task_to_a_seat_that_never_started_says_so_not_old_build`,
  `test_task_force_to_a_seat_that_never_started_says_when_it_arrives` and
  `test_task_to_a_seat_with_only_a_heartbeat_still_reports_unknown_build`.

- **`agenttalk knowledge search --tags <tag>` now works without a search word (#508, item 5).** A
  lesson in the team's knowledge store carries a few short tags (for example `shell`), so it can be
  found again later. Searching by tag alone failed, because the search always demanded a word as
  well.

  What you will notice: before this, `knowledge search --tags shell` stopped with "the following
  arguments are required: query". Now it lists every lesson tagged `shell`; add a word to narrow the
  list. A search with neither a word nor `--tags` still stops, and now says how to search by tag. The
  guide for leads (`docs/LEAD-SETUP-BRIEF.md`) no longer says a word is needed.

  What you need to do: nothing.

  Technical details: the `query` argument of `knowledge search` is optional (`nargs="?"`); `cmd_knowledge`
  refuses a search with no query and no `--tags` (exit 2). An empty query (`""`) still matches every
  note, as before. `knowledge.select_knowledge_view` already supported no query, so the stored notes
  and the selection are unchanged. We made the tag-only search work rather than only improving the
  error, because it needed no new stored field or command. Tests in `tests/test_knowledge.py`:
  `test_search_by_tag_alone_needs_no_search_word` and
  `test_search_without_a_word_or_tags_says_how_to_search_by_tag`.

- **`agenttalk knowledge publish` now reports three more kinds of problem in the same refusal as the
  others (#513).** Saving a lesson or a note to the team's knowledge store takes several options. Most problems were already
  listed together, but three kinds came separately, so a new user had to run the command again for
  each one: a missing `--key` or `-m`, a `--scope` that is not one of the allowed words, and a domain
  (the part of the project a note belongs to) that the team's domain list does not accept, such as
  `process` for a note that is not a lesson.

  What you will notice: before this, a missing `-m` or an unknown `--scope` stopped the command before
  anything else was checked, and a refused domain was reported only after every other option was
  right. Now these three are listed together with the problems that were already grouped, one per
  line. Some refusals still come on their own:
  - The command-line reader stops first, and alone, at a missing or unknown `--type` (it decides which
    other options are needed), at an unknown `--anchor-kind` value, and at an option it does not know.
  - A `--verified-against` that does not name a commit, or a key that already holds a note of another
    type, is reported only once everything else is right.

  Nothing is saved while any problem is listed.

  What you need to do: nothing.

  Technical details: `--key` and `-m` are no longer `required=` in the parser, and `--scope` on
  `knowledge publish` no longer uses argparse `choices` (the help still lists the allowed words);
  `_kn_publish_preflight` checks all three (`kn.LESSON_SCOPES`). When the preflight finds problems and
  a domain applies (`--domain` given, or a lesson), `cmd_knowledge` also runs
  `_knowledge_resolve_domain_for_publish` on a fresh read of `domains.json` and adds its error (an
  unreadable or invalid `domains.json` is listed too). This relaxes an earlier rule, "all field errors
  before any registry, Git or ledger I/O": the read-only registry read may now happen on the error path; Git and the ledger are still untouched, and the binding check
  still runs under the lock. Tests in `tests/test_knowledge.py`:
  `test_publish_lists_missing_key_message_scope_and_dates_in_one_refusal`,
  `test_publish_names_a_refused_domain_with_the_other_problems`,
  `test_publish_lists_a_broken_registry_with_the_field_errors`, and the renamed
  `test_publish_preflight_reports_all_errors_before_git_or_ledger_io`.

- **`agenttalk knowledge publish` now says which domain it stored the note in (#508, item 6).** Every
  lesson has a scope (what kind of lesson it is, for example `ops`) and is stored in a domain (the
  part of the project it belongs to; lessons go to `process` unless you give `--domain`). The two are
  easy to mix up. A lesson published with `--scope ops` is stored in domain `process`, so the next
  command, for example `knowledge curate verify --domain ops`, found nothing.

  What you will notice: before this, `publish` printed only `published note <id> process/<key>`, and
  the help did not say that `--scope` leaves the domain alone. Now a second line says
  `stored in domain process`, adds "(--scope ops labels the lesson; it does not choose the domain)"
  when the two differ, and gives the command to verify the note with the right domain. The help for
  `--scope` and `--domain` says the same. What is stored has not changed.

  What you need to do: nothing. Use the domain that `publish` prints in the next command.

  Technical details: `cmd_knowledge` (publish) prints the extra line after the unchanged first line;
  the `--scope` and `--domain` help texts of `knowledge publish` changed. Tests in
  `tests/test_knowledge.py`: `test_publish_output_names_the_domain_a_lesson_was_stored_in`,
  `test_publish_output_for_a_note_names_its_domain_without_a_scope_hint` and
  `test_publish_help_says_scope_does_not_choose_the_domain`.

- **The operations guide now explains what to do when an agent looks stuck (#497).** Two causes were
  not written down anywhere an operator would look.

  What you will notice: `docs/OPERATIONS.md` has a new section, "An agent looks stuck", and a row
  for it in "If something is wrong, start here". It says two things. First, after you update Claude
  Code or Codex, restart the agents that run under `agenttalk wrap`: each one finds its tool's file
  once, when it starts, and an update can replace or remove that file. Second, an agent that shows
  "working" for far longer than a turn usually takes may have a hung tool rather than a busy one. The
  guide says which case the wrapper already ends by itself on Linux and Windows: a Codex agent under
  `wrap --loop`, after 30 minutes with a program it started alive for 10, by default. It also says
  plainly that on macOS this watchdog never ends a turn today. Everywhere else the operator watches the
  agent's log and restarts the agent by hand. The guide notes that a quiet log alone does not prove
  a hang.

  What you need to do: nothing. No program behaviour changed; spotting a hung tool automatically, and
  making the watchdog work on macOS, are not part of this change.

  Technical details: documentation only (`docs/OPERATIONS.md`). The watchdog facts come from
  `wrapper/turn_watchdog.py`: `TurnWatchdogConfig` defaults to 1800 s and 600 s, and is on by default
  only for a continuous `wrap --loop --cli codex` (see `cmd_wrap`). The process list comes from
  `_snapshot_posix` (`ps -axo pid=,ppid=,etimes=,comm=`) or `_snapshot_windows` (the PowerShell
  recorded by `supervise --select-pwsh`). Apple's `ps` has `etime` but no `etimes`, so on macOS the list is never available. The
  watchdog then does nothing, by design: it never kills without a list.

## [0.102.0] - 2026-10-16

**In short:** a team is easier to watch, an agent that has run for a long time can be given a
fresh start with one command, and three faults that stopped people are fixed.
`agenttalk overview` prints the dashboard's Overview in the terminal, in plain words, and the
new `/agenttalk` (Claude Code) and `$agenttalk` (Codex) skills run it. `agenttalk status` and
the dashboard show how large each agent's conversation has grown and warn before it gets
expensive; `agenttalk session fresh` then starts that agent's next turn on a new conversation
without stopping it. Fixed: `agenttalk backup` works when the team folder and the backup
folder are on different drives; an agent that is stuck waiting on a message it cannot run can
be stood down with `agenttalk release`; and on Linux and macOS a background agent starts from
a normal virtual environment (`python3 -m venv`), so the `--copies` workaround is no longer
needed. After upgrading, run `agenttalk install-skills` to get the two new skills.

### Added

- **`agenttalk overview` shows how the team is doing on one screen, and `/agenttalk` and `$agenttalk` run it for you.**
  It is the terminal's version of the dashboard's Overview.

  What you will notice: a new command, `agenttalk overview`, prints about one screen in plain words:
  what needs attention, who is waiting for whom, how each agent is doing, and whether the release
  checks are holding anything up. In a Claude Code seat you can type `/agenttalk`, and in a Codex
  seat `$agenttalk`; both only run the command. It is read-only: it never moves a message cursor,
  changes anything, wakes an agent or calls a model. The paid-model spend is left out unless you
  add `--enable-budget`, because that ledger covers the whole machine and any seat can run the
  command.

  What you need to do: nothing. Run `agenttalk install-skills` to get the two new skills.

  Technical details: new `overview.py` renders only what the dashboard's own builders return
  (`web.build_state`, `web.build_attention`, `web.build_gates`), derives nothing, and leaves out a
  field the builders leave out. `--json` prints those three payloads (plus `budget` with the flag).
  Output is plain ASCII, so it reads the same on Windows, Linux and macOS.

- **`agenttalk status` and the dashboard now show how large each agent's conversation is, and warn
  before it gets expensive (#475, part 1).** An agent that runs in the background keeps one
  conversation for as long as it lives, and every turn sends all of it again, so a long
  conversation makes every turn, even an idle check, cost more.

  What you will notice: each agent's row in `status` (and its Capacity card in the dashboard) has a
  new line saying either how many tokens of context its last turn used, when its AI reports that,
  or how many turns it has run in total. It always says which of the two it is. The turn count is
  cumulative: a fresh start does not reset it, so it can include earlier conversations, and the
  warning says so; only the token figure describes the current conversation. Above a limit the line
  carries a warning. The warning is advice only: nothing is restarted,
  stopped or changed, and no message is sent. The limits are 150,000 tokens for Claude, 190,000 for
  Codex, and 300 turns for either; the token limits sit at about three quarters of the context
  windows those tools report, and 300 turns is well above the 170 to 230 that healthy agents reach
  and far below the 830 behind the report.

  What you need to do: nothing. To change a limit, add `conversation_warn_tokens` or
  `conversation_warn_turns` to `supervisor.json`, either one number for both tools or
  `{"claude": n, "codex": n}`; an unusable value is ignored. Starting an agent on a fresh
  conversation with one command is the next part of #475 and is not in this change.

  Technical details: new module `conversation_size.py`; additive `conversation_size` object
  (`basis` is `context_tokens` or `turns_total`, plus `value`, `limit`, `warn`, `cli`) in
  `status --json` and in each agent of `/api/state`, left out when neither figure is known. The
  token figure is `context_tokens` from the agent's capacity snapshot (an expired reading counts
  as absent); the turns figure is `turns` from the wrapper session record, shown only when the record has one (an absent counter is unknown, not 0). A reading of 0 is a reading. Limits must be positive whole numbers. `supervisor.json` is read the way the supervisor reads it (a byte-order mark is fine), and the dashboard and `status` resolve each agent's tool the same way. Read-only.

- **Start an agent on a fresh conversation with one command (#475, part 2).** An agent that runs
  in the background keeps one conversation for as long as it lives, and every turn sends all of it
  again, so a long-lived agent gets slower and costlier. Until now the only way out was editing
  the agent's session record by hand. `agenttalk session fresh --for <agent> --reason "..."` now
  asks the agent's own wrapper to start its next turn on a new conversation. The wrapper does it
  between turns: at once if the agent is idle, or right after the turn that is running. Nothing is
  stopped and no file is edited by the command. The old conversation is never resumed, the request
  is applied exactly once, and a second request while one is waiting is refused. `agenttalk status`
  shows `fresh=pending` and then `fresh=applied` (with the reason and the turn count it started
  from, in `status --json`). The old session record is kept beside the new one. The agent itself,
  a lead or the operator-facing agent may ask. Works for Claude and Codex agents. The agent starts
  without its old conversation, so it should leave a note of what is next before it is asked to
  start fresh; the automatic handover note is planned (#475, steps 2 and 3).
  Technical detail: the wrapper loads `<agent>.wrapper-session.json` once and saves its own copy,
  so an outside edit could be overwritten or ignored. The command therefore only writes a
  `<agent>.fresh-request` marker. `wrapper/session.py` `apply_fresh_request` is called from the
  wrapper's own thread before each turn is built (both drives) and on each idle poll: it resets the
  in-memory session (a new Claude session id, or a cleared Codex thread), saves the request id with
  the reset, and only then clears the marker, which is what makes it apply once even after a crash.
  The outcome is recorded in the session record (`fresh_request_*`) and projected by
  `Store.read_fresh_status` and, as the reset reason `fresh_requested`, by the dashboard reader.

### Fixed

- **`agenttalk backup` now works when the team folder and the backup folder are on different drives
  (#505).** A backup first checks whether it can make "hard links" (a second name for the same file,
  which is fast and uses no extra space) and otherwise copies the files. That check linked two test files
  inside the backup folder, so it never noticed that the team's own files were on another drive, and the
  backup then stopped with an error (`WinError 17` on Windows, "Invalid cross-device link" on Linux and
  macOS).

  What you will notice: before this, a team on one drive (for example `D:`) with the default backup folder
  on another (`C:`), or on a separate data disk, got an error and no backup. Now the backup completes. It
  copies the files, and `agenttalk backup` says `mode: copy (no hardlink support)`; the backup's
  `manifest.json` says `"hardlink_used": false`. On one drive nothing changes: it still uses hard links.

  What you need to do: nothing. Until you have this version you can set `AGENTTALK_RECOVERY_DIR` to a
  folder on the same drive as the team folder.

  Technical details: `recovery._probe_hardlink_support` now links one real store file into the backup's
  staging folder (and removes the link) instead of linking two probe files inside it, and
  `recovery._clone_tree` copies a file whose link fails and returns whether every file was linked, so
  `hardlink_used` is true only then. Tests: `tests/test_recovery.py` (a forced cross-device `os.link`, a
  link that fails after the probe passed, and a same-filesystem control). Checked for real on Windows
  with the store on `D:` and the backup folder on `C:`.

- **A parked agent can now be stood down with `agenttalk release` (#488).** An agent whose next message it
  cannot run is "parked": it keeps that message at the front of its queue and waits. Until now a `release`
  sent to a parked agent was never read, so the agent kept running, and the only way to stop it was to kill
  its process, which cannot be done safely from outside (it may be starting a paid model call at that
  moment). Now the agent notices a valid release waiting behind the parked message
  and stands itself down between turns, the same as an idle agent. It starts no turn after it has accepted
  the stand-down. The parked message itself is not touched: it stays first in the queue and unread until
  something resolves it. The release also stays unread for now (an agent has one reading position, so
  reading the release would also have read the parked message); `agenttalk status` shows
  `stand_down=honoured` for it until it is reached. When the agent is started again, it does not stand down a
  second time for that release: it consumes it silently and runs.
  Technical detail: `wrapper/loop.py` `_stand_down_behind_held_head` runs right after the head's attempt
  record is read and before any park, re-probe or drive. It applies when the head is held (a sticky
  `config_blocked`, a usage-limit or provider park, or a gateway hold that is re-driven every poll, which is
  remembered in `held_head_id`). It validates the release with `classify_loop_control` (same authority rules
  as an idle release), records its id with `Store.record_stand_down_honoured` (`state/<agent>.stand-down.json`,
  20 entries, written before the loop returns; if it cannot be written the agent keeps running), and returns
  without consuming or reordering the head. A later loop that reaches an honoured release consumes it without
  exiting. Covers both drives and a new wrapper generation that meets the same parked head (it stands down
  before the one re-probe).

- **A background agent now starts from a normal virtual environment on Linux and macOS (#493).**
  The wrapper looked up its own Python by following the environment's link to the system Python, which
  does not have agenttalk installed, so it refused to start.

  What you will notice: if you install agenttalk into a standard virtual environment (`python3 -m venv`)
  on Linux or macOS, `agenttalk wrap` now starts the agent instead of stopping with "No module named
  agenttalk". The agent's own `agenttalk` commands use the same environment. Windows is unchanged.

  What you need to do: nothing. If you worked around this with `python3 -m venv --copies`, you can go
  back to a normal environment.

  Technical details: `_agenttalk_py()` and the owed-action dispatch pin (`_pinned_executable`) now use the
  interpreter path as the process was started (made absolute, not resolved through links) via the new
  `interpreter_path.launch_path`. Windows keeps the resolved path. The dispatch pin still checks that the
  target is a regular file. The supervisor, the comprehension worker and the doctor fallback already pass
  `sys.executable` unresolved. The gateway service identity (`ovh_gateway_service`, used for the scheduled
  task and the systemd unit) still resolves its executable; that is unchanged here.

## [0.101.1] - 2026-10-13

**In short:** one fix for the paid gateway. When the model pauses for a long time in the middle
of a reply, the gateway now waits up to ten minutes for the next piece instead of two. Such a
call used to end as an "uncertain" paid attempt that stopped every gateway seat until someone
settled it by hand. The gateway also writes one log line for each reply it streams, so a
future stall shows what happened. Nothing else changes: LiteLLM, the spending ledger and the
prices are as before, and the installed skills do not need refreshing.

### Fixed

- **A long silent model reply no longer ends as an uncertain paid attempt (#424, part A).** The
  gateway's front door gave up when the model sent nothing for two minutes. That left the paid
  call "uncertain" and stopped every gateway seat until someone settled it by hand. Once a reply
  has started, the front door now waits up to ten minutes for the next piece (connecting and
  starting the reply still wait two minutes). It also writes one line per started reply to
  `stream-waits.jsonl` in the gateway's state folder: the longest wait for a byte, the total
  time and how the call ended, so the next incident shows what really happened. A reply that
  stays silent for more than ten minutes is still marked uncertain, exactly as before; the
  LiteLLM version, the ledger and the prices are unchanged.
  Technical detail: `FrontConfig.stream_idle_timeout_seconds` (`STREAM_IDLE_TIMEOUT_SECONDS`,
  600 s) is applied to the upstream socket after the response headers arrive; the front keeps
  the socket from before `getresponse()` because `http.client` drops it on "Connection: close".
  `request_timeout_seconds` (120 s) is unchanged for connecting and waiting for the headers.
  `GatewayFront.stream_wait_observer` receives one record per started reply, and `StreamWaitLog`
  (bounded to 1 MiB, one rotation) writes it.

## [0.101.0] - 2026-10-12

**In short:** the checks that decide whether a team's work is finished are stricter and say more
clearly what is missing. A seat that runs through the paid gateway can no longer satisfy any
required review, and an acknowledgement counts only while its author is still an active,
trusted seat: a finished result that rested on a reviewer who has since left now needs a
current reviewer to acknowledge it again (an acceptance close whose runner has left needs a
new attempt instead, as described below). The check before an irreversible step names
exactly what holds a request back and also stops on an outdated request. When `agenttalk
gateway start` fails before the task-start request is accepted, the gateway keeps its stop
file; after that point the command says the gateway may be starting and how to check and
stop it. `agenttalk scratch store` sets up a throwaway store that commands in that shell
cannot leave (an ordinary folder alone does not: set it up with that command). The
documentation set gained a license, a technical overview, a page on roles, skills and
procedures, and operator procedures that put each safeguard before the step it protects; the
source package now ships the documents its own tests read. After upgrading, refresh the
installed skills as described under "Lead skills" below.

### Added

- **The repository now carries its license.** agenttalk has always been offered under the
  MIT license (the package says so), but the repository had no license file, so GitHub
  showed "no license", which by default means nobody may reuse the code.

  What you will notice: a `LICENSE` file with the MIT text and the line "Copyright (c) 2026
  the agenttalk authors". GitHub now shows the MIT license, and the installed package
  carries the same file. Nothing to do.

- **A technical overview of how agenttalk is built (`docs/OVERVIEW.md`).** One new page
  that explains how agenttalk is put together, for someone who will run or extend it.

  What you will notice: a new page, `docs/OVERVIEW.md`. It shows the parts and how they talk
  to each other, where the data lives under `.agenttalk/` (and what a reset keeps), a
  message's life from send to reply, how the supervisor, wrapper and agent processes relate,
  how the console and the paid gateway work, and which promises hold and which do not. It has
  five diagrams, a short list of the words it uses, and an appendix of interfaces. Nothing in
  the program changed, and no other page was changed.

  What you need to do: nothing.

  Technical details: the page was checked against the code of release 0.100.0. It states the
  Python versions the project's tests run on (3.10 to 3.13 on Linux, Windows and macOS). Where
  an older page and the code disagreed, the page follows the code.

- **One page says who does what in a team, which skill to use, and the steps the team follows.**
  This information was spread over several older pages, some of them out of date. It is
  the first page of the smaller documentation set the operator asked for on 2026-10-10.

  What you will notice: `docs/ROLES-SKILLS-PROCEDURES.md` describes each role, with what it
  does, what it must never do and how it hands work on:
  - the operator and the liaison;
  - the lead, developer, reviewer, tester, architect and challenger;
  - a seat that works through the paid gateway.

  It has one entry for every shipped skill, saying when to use it. It also gives current
  step lists for handing out work, the review cycle, the merge gate, the release ritual, the
  challenge, the acceptance pass, the lessons lookup, capturing lessons and scratch hygiene.
  It states the merge rule the team now follows: one recorded GO on the exact head commit, from
  a reviewer who did not build the change, with green CI and every automated P0, P1 and P2
  comment triaged. It retires the older rule of two reviewers both re-approving the final commit. Its
  facts were checked against the code of this version.

  What you need to do: nothing. The older pages stay until a later change moves them to an
  archive.

  Technical details: `tests/test_roles_skills_doc.py` fails when a shipped skill has no
  entry on the page, or the page names a skill that does not ship. A shipped skill is a
  Claude Code file in `src/agenttalk/skills/claude/` or a folder with a `SKILL.md` in
  `src/agenttalk/skills/codex/` or `src/agenttalk/skills/devkit/`.

- An operations guide brings runtime upgrades and rollback, supervisor hosting,
  paid-gateway setup and spending limits, backups, recovery, logs and attended
  cleanup together in `docs/OPERATIONS.md`. It distinguishes shipped commands
  from steps that still need an operator or maintainer.

### Fixed

- **The check before an irreversible step now says what is holding a request back.** With both
  `--epoch` and `--gates`, a request that was still current but held only by a gate at HOLD was
  reported as "pre-epoch", and the agent was told to ask for the request again. It now says
  `hold`, names the gate and says not to act until it is GO (`agenttalk gate check`); a request
  from before the latest epoch barrier is still reported as one, and when both apply, both are
  named. The exit codes are unchanged (`cmd_check` in `src/agenttalk/cli.py`).

- **The source package now holds the documents its own tests read.** The tests shipped in the
  source package read the new roles page, two pages under `docs/ops/` and the staging example
  under `docs/examples/`, but the package left those files out, so those tests failed when run
  from it. The files are now included, with the new overview page, and a new test
  (`tests/test_sdist_docs.py`) fails when a test names a file under `docs/` that the package
  leaves out.

- **The check before an irreversible step now also stops on an outdated request (#448).**
  Before a merge, release, deploy or deletion, every seat is told to run `agenttalk check` on
  the request it is acting on. That check looked only for a withdrawn request and for gates on
  HOLD. When the team had since moved to a new epoch (someone ran `agenttalk barrier bump`),
  a request sent before that still passed, so a seat could act on instructions the team had
  already set aside.

  What you will notice: the wrapped-turn prompt, the lead, listen and handoff skills (Claude
  and Codex copies), the README and the agent, user and new-user manuals now give the check
  with `--epoch`. A request sent before the latest epoch
  barrier now makes the check exit 3, and the seat stops instead of going ahead. The seat needs
  no epoch value of its own: the check compares the epoch stamped on the request when it was
  sent with the current one.

  What you need to do: wrapped seats get the new prompt once their wrapper runs this version.
  A seat run by hand keeps its older installed skill files, because the installer leaves a
  changed file alone: preview with `agenttalk install-skills --no-devkit --dry-run`, back up
  local edits, refresh on purpose with `agenttalk install-skills --no-devkit --force`, then
  start a new session.

  Technical details: `src/agenttalk/wrapper/prompt.py` (`_DEFAULT_RULES`, the "Before any
  IRREVERSIBLE action" line), the six skill files, `README.md`, `docs/AGENT-MANUAL.md`,
  `docs/USER-MANUAL.md` and `docs/AGENTTALK-NEW-USER-MANUAL.md`; `check --epoch` is evaluated
  by `_epoch_verdict` in `src/agenttalk/cli.py`. The new `tests/test_irreversible_check_text.py`
  pins the full command in the prompt (both shells) and in every skill, that each Claude and
  Codex pair says the same thing, and that every check example on those four pages names
  `--epoch`; `tests/test_skill_lint.py` now pins `--epoch --gates` for the lead skills.

- **A seat that runs through the paid gateway can no longer give a required sign-off of a sign-off set (#447).**
  Such a seat (an "external worker", a cheaper outside model with a narrower level of trust) was
  kept out of sign-off lists only at the moment the roster changed. If the sign-off policy or the
  domain lists were edited by hand afterwards, a close could list that seat as a candidate and
  count its sign-off.

  What you will notice:
  - A close now leaves a paid gateway seat out when it works out who may sign, so its sign-off
    is refused when given (`close ack` says why and records nothing, even with `--override`, and
    `close signoffs override` is refused for such a seat too) and is never counted, even if the
    record was edited to contain one.
  - An override recorded earlier now counts only while the seat that recorded it is still on the active
    roster and is not a paid gateway seat, the same test a signature already passes. If that seat was
    since reclassified as a paid gateway seat, retired, removed or renamed, the override is ignored as if
    it had not been recorded: the close goes back to HOLD (and says so) until a trusted seat signs, which
    then lets it through, or a current trusted lead records the override again. This deliberately turns
    an older GO that rested on such an override (for example one by a lead who later retired) into a HOLD.
  - Other candidates are not affected: a trusted seat in the same role or group still satisfies
    the sign-off. If the paid seat was the only candidate, the close stays on HOLD with the plain
    reason "its only candidate(s) run through the paid gateway (external workers), which cannot
    give a sign-off; add a trusted seat to the candidates (or override to escape)".
  - `close check` (text and `--json`) and `close signoffs plan` name the seats that were left out
    (`signoff_exclusions` and `excluded_external_workers` in the JSON); they show seat names only.
  - A close record whose stored sign-off state has the wrong shape (an override list that is not a table,
    a sign-off set without a text id, an ack whose author is not text) now gives the normal "malformed
    close record" HOLD instead of a crash.
  - The roster still refuses to name a paid seat as a candidate when you change it; that check
    is kept.

  What you need to do: nothing. To let the close pass, name a trusted seat as a candidate, or use
  the existing `close signoffs override`.

- **A failed `agenttalk gateway start` no longer leaves the gateway without its stop file (#456).**
  The command used to delete `gateway.kill` first and only then check the ports and ask the task to run. If a
  port was busy, or Windows or systemd refused to run the task (for example because it was disabled), the
  command failed but the stop file was already gone, so a later logon or restart-on-failure retry could start a
  gateway you had stopped. Now the ports are checked before anything is deleted. The stop file is deleted only
  while `gateway start` holds the gateway's startup lock, so a gateway launched at the same moment by another
  trigger waits, and after a failed start finds the stop file back and refuses. If the task cannot be started
  (or the command is interrupted), the stop file is put back exactly as it was; if you had none, none is
  created. If putting it back fails (for example a permission error), the command says so plainly, shows both
  errors and tells you to run `agenttalk gateway stop` to write it again; until you do, no stop file protects
  the gateway. A gateway launched by that start waits for the startup lock up to 45 s (it used to wait 10 s), so a
  slow but successful start request still succeeds. Once the task start request has succeeded, the stop file stays
  removed: when the gateway then takes too long to become ready, when the command is interrupted, and when the
  startup lock then fails to let go (the command exits with an error saying the start was requested and the
  gateway may be starting, and to run `agenttalk gateway status` and then `agenttalk gateway stop` if it should
  not run). If a failed start could not
  put the stop file back and the lock also failed to let go, you still see that the gateway is not protected and
  that `agenttalk gateway stop` writes the file again.

- **A seat that runs through the paid gateway can satisfy no required close lens, and a malformed close record is reported before anything reads it.**
  The earlier fix (#447) kept such a seat (an "external worker") from giving a sign-off that belongs to a
  sign-off set. A required lens you declare by hand (`close open --lens security --allow security:gw`) and the
  lenses of an acceptance close were not covered, so the seat could still record, and have counted, an ack on them.

  What you will notice:
  - `close ack` from a paid gateway seat on any required lens (a sign-off set's, one you declared, an acceptance
    lens) is refused with a plain message and records nothing, also with `--override`. Optional lenses are not
    affected, because they feed no verdict.
  - An ack already stored on a required lens by such a seat (for example a hand-edited record) is ignored when
    the close is counted, and `close check` names the lens and says why. A trusted seat's ack still satisfies it.
  - The acceptance checks name an acceptance lens ack from such a seat and do not accept it as independent. Only the
    required acceptance lenses are checked; an optional note from such a seat is left alone.
  - An ack stored on a required lens now counts only while its author is, at check time, on the active roster and is
    not a paid gateway seat: the same rule a sign-off signature and a stored override already follow. An ack from a
    retired, removed, renamed-away or unknown author is ignored and `close check` names it. This deliberately turns
    an older GO that rested on a since-retired trusted reviewer's ack into a HOLD, until a current trusted seat acks
    the lens (or a current trusted lead records an override ack). A sign-off set's HOLD names the author whose
    signature was ignored. Nothing about a seat's past is looked up, so a damaged or older roster cannot bring a paid
    seat's ack back.
  - An acceptance close is the exception to that recovery: its frozen runner must give the accept, so if that runner
    leaves the team before publication the close stays on HOLD, a lead's override ack does not help, and the close
    needs a new attempt (a new close id with a plan that names a current runner; a published one continues with
    `close reopen --successor`). A recovery command is tracked in issue #463.
  - `close check` no longer reads a malformed close record (for example `lens_acks` that is a string) before
    reporting it: it gives the normal "malformed close record" HOLD instead of a crash. `close publish` still
    refuses a malformed record with its existing error (exit 2); it never publishes one.

  What you need to do: nothing, except that an older close that rested on a paid seat's ack, or on the ack of a
  seat that has since left the roster, is now on HOLD until a current trusted seat acks that lens.

- **Trying a command no longer risks the live message store.** A seat's shell inherits the
  live store's location, and that outranks the folder it runs in. On 2026-10-08 a reviewer
  who meant to try three setup commands in a throwaway store ran them against the live one;
  nothing changed only by luck.

  What you will notice:
  - `agenttalk scratch store` makes a throwaway store in your scratch folder and prints the
    line that points a shell at it. The line clears the agenttalk settings the shell
    inherited, and agenttalk's own commands in that shell then refuse every other store,
    even by name. They also refuse a store whose `.agenttalk` folder links elsewhere, cannot
    be fully listed or holds a file with a second name outside that folder (a hard link),
    also when a link there leads to such a file, and `scratch`, `janitor`, `comprehension`
    and the assurance scan refuse to list, read, write or remove the folders they work on when
    those lie outside, `janitor --release` and `--release-report` included. Those two also
    refuse a git remote they would read that is not a folder inside the fence, a network
    address included, before git contacts it, and they hand git origin's folder exactly as
    it was checked. They refuse outright a partial clone and a repository, here or origin,
    that borrows objects from another folder through an alternates file, since git might
    read anywhere for those. Origin is also refused when anything in it could send git to
    another folder or address: a file in its place that names the repository, a commondir
    file (which shares another repository's objects and refs), a worktrees folder, an
    http-alternates file, a link or junction anywhere inside it, or settings that include
    another settings file, fetch from a promisor remote or name a pack's web address. None
    of these is read or followed: origin's settings file is only searched for those setting
    names, so one that merely mentions them is refused too. A file in origin with a second
    name (a hard link) is refused unless all its names lie inside the fence; the object
    files a local clone shares with this repository pass, as both their names are inside.
    Origin's address is read exactly as git gives it, spaces included, so a name with a
    space at either end is not taken for another repository. A windowless `gateway run`
    (the gateway's scheduled task) refuses a log outside the fence, or one with a second
    name outside it: it stops with exit 2 before making the log's folder, opening the log,
    setting its permissions or rotating it.
    A command can still check whether a path outside exists,
    reading nothing from it: `janitor` for the extra paths in its own settings, and any
    command while it looks for the store in the folders above the current one. Git still
    reads its own settings files and the metadata of the repository it runs in wherever
    they live, and the programs git starts, such as hooks that repository installs, run as
    they are.
    It guards against reaching a real store by accident, not against a deliberate attacker:
    it is a check inside agenttalk, not an operating-system sandbox. It assumes the files and
    settings it checked stay as they are until it has used them: other programs, plain file
    commands, links or hard links made after a command has checked, and remote or git
    settings changed in that time are not stopped.
  - `agenttalk init` refuses to re-init a store the shell only inherited, even one that has
    lost its settings file, and changes nothing. Before, it quietly showed that store's
    settings. To re-init it on purpose, name it with `--root`.
  - A roster change other than `add` first prints one line naming the store, when the store
    came only from the inherited setting.
  - The test suite can no longer open a store outside pytest's temporary folder: not
    through a folder that links outside, not while test modules are loaded, and not through
    the programs it starts, even ones given an environment of their own or several started
    at once. A test that tries fails, even when it expected an error, and a refusal outside
    any test fails the run. A test run that a test starts stays inside the fence it was
    started under: if its temporary folder would lie outside, also through a link in the
    folders pytest picks for itself, it stops before making or emptying anything, and its
    refusals are added to the report of the run that started it, so that run fails too.
    The fence starts once pytest has loaded the suite's own `tests/conftest.py`, so what
    that file and the modules it imports do while loading comes before it; today they only
    load code.

  What you need to do: nothing for your own bus commands (reply, send, progress, threads,
  knowledge); they work exactly as before. To try commands, run `agenttalk scratch store`
  first.

  Technical details:
  - `src/agenttalk/store.py`: `AGENTTALK_STORE_FENCE` names a folder. `check_store_fence`
    (called by `Store.__init__`) refuses a root outside it, or one whose `.agenttalk` folder or
    a link inside it resolves outside, or that has a folder `os.scandir` cannot list (only a
    missing path or a file counts as having nothing below it), or a file whose `os.lstat`
    `st_nlink` is above 1 (a hard link) unless every one of its names is found in that folder,
    matched by `st_dev` and `st_ino`, looking again up to three times 50 ms apart so that
    a lock another process is taking (`_publish_text_no_replace` links a private name to the
    lock's name) is not refused; a symlink there to a file adds that file to the count with
    no name of its own (`_walk_names`, comment 4236579569). `check_second_names` applies the
    same rule to the files it is given, links followed: a file with several names passes only
    when a walk of the whole fence finds all of them (`known_only`, which passes over places
    that lead outside or cannot be listed). A path that cannot exist because a plain file
    stands where one of its folders would be (`NotADirectoryError` on Linux and macOS, a
    missing path on Windows) counts as missing there, in the walk's look at the file a link
    leads to, and in `worktree_release._refuse_alternates`. Under the fence
    `recovery.create_backup` copies instead of hard-linking (#423); `check_folder_fence` refuses a folder outside it. All three
    raise `StoreFenceError` (a `ValueError`, so the command exits 2) and append the refused
    place to the file named by `AGENTTALK_STORE_FENCE_REPORT`, when that is set.
  - `src/agenttalk/checkpoint.py`: `log_hook_error` writes nothing into a refused store.
  - `src/agenttalk/assurance.py`: `main` checks the root, the run folder and the summary's final
    place (a relative summary is placed in the run folder, as `write_artifact` does) before any
    scan.
  - `src/agenttalk/cli.py`:
    - `scratch store` (`--for`, `--task`, `--agents`, `--shell`); its line keeps
      `AGENTTALK_PY` and, when a test run set it, `AGENTTALK_STORE_FENCE_REPORT`;
    - `_inherited_root`: the root came only from `AGENTTALK_ROOT`, with no `--root` and no
      fence;
    - the `init` refusal (any `.agenttalk` folder there, with or without `config.json`), and
      `_note_inherited_root` in `roster`;
    - `scratch root`/`store`, `janitor` (and, in every mode, `--release` and
      `--release-report` included, its scratch, temp and `.worktrees` folders, every
      registered worktree and the checkout `--release` names, before anything is listed,
      read, removed or asked of git) and `_comprehension_root` check the fence first.
    - `src/agenttalk/worktree_release.py`: `check_fence`, called by `cmd_janitor` in the
      release modes under the fence before release runs. Origin must name a local folder
      inside the fence: the address after `url.<base>.insteadOf` (`git ls-remote --get-url`),
      relative to the repository, links followed, in each form git looks it up
      (`path/.git`, `path`, `path.git/.git`, `path.git`), both as configured and as resolved.
      A partial clone (a `remote.<name>.promisor` remote or `extensions.partialClone`) is
      refused, and so is a non-empty `objects/info/alternates` file here or in origin
      (`_refuse_alternates`, which never opens it; origin's is located first, links on the
      way followed). Each form of origin that exists then goes through `_refuse_elsewhere`,
      from gitrepository-layout(5) and git-config(1): it must be a folder (a file there is
      a gitfile), with no non-empty `objects/info/http-alternates`, no `commondir` and no
      `worktrees` (`_ELSEWHERE_FILES`), nothing but plain files and folders at any depth
      (`_refuse_links`, `lstat` only: a symlink or any Windows reparse point is refused), and
      none of `include`, `promisor`, `partialclone` or `blobpackfileuri`, in any case, in the
      bytes of its `config` or `config.worktree` (`_ELSEWHERE_SETTINGS`). Every plain file
      `_refuse_links` accepts goes through `store.check_second_names`. The objects folder
      and origin's address are read with `_read_git_path`, which takes Git's output as
      bytes (`_git(..., exact=True)`) and removes only the final line end. A network or helper
      address, a path starting with `~`, a file URL with a host or an escape, a `.git` file,
      or settings git cannot give are refused with `store.refuse_unplaced`. `check_fence`
      returns origin's folder, resolved, and `release` passes it to `ls-remote` and `fetch`
      in place of the name `origin` (so `remote.origin.*` settings such as `uploadpack` no
      longer apply); a `url.<base>.insteadOf` rule that would rewrite it is refused.
  - `src/agenttalk/gateway_run_log.py`: `route_missing_output_to_log` calls
    `_check_store_fence` before it makes the log's folder. Under `AGENTTALK_STORE_FENCE` that
    imports `store` and runs `check_folder_fence` and then `check_second_names` on
    `gateway.log` and its rotated copies (`gateway.log.1`, `gateway.log.2`); a refusal is reported and ends the run with
    `SystemExit(2)`, as there is no output stream to explain it on. Without the fence it
    returns at once and `store` is not imported.
  - Tests: `tests/_store_fence.py`, loaded by `tests/conftest.py`: `configure` (from a
    `trylast` `pytest_configure`, before collection) sets the fence and the report and binds
    `subprocess.Popen`'s own arguments, so that every child, whatever its `env` (inherited,
    keyword, positional, text or byte keys, empty or different), gets this run's fence and
    report, always in an environment of its own; a fence that environment already holds is
    kept only when it lies inside the one the child would get, so a narrower fence Popen
    captured stays narrow through `os.posix_spawn`. `os.spawnve`, `os.spawnvpe` and
    `os.posix_spawn` are wrapped the same way. `os.spawnv`, `os.spawnvp`, `os.system` and
    `multiprocessing.process.BaseProcess.start` inherit: they put the settings into
    `os.environ` for the launch, one at a time under a shared lock (`_inheriting`). A
    per-test fixture fails a test that
    added a refusal, and `pytest_sessionfinish` fails the run on any refusal, also from xdist
    workers. A run started under a fence (a nested run or an xdist worker) checks its
    `--basetemp` (without one, pytest's temporary root and its `pytest-of-<user>` and
    `pytest-of-unknown` folders, links followed) against that fence before `getbasetemp`
    makes or empties it (`_keep_inside`), and checks the folder `getbasetemp` made again
    before it becomes the fence: a folder outside it, the fence itself or one that holds the
    given report stops the run with exit code 4 and one report line. A
    nested run that is not an xdist worker adds its refusals to the given report at its end.
    `tests/test_store_fence.py` and `tests/test_probe_store.py`.
  - The listen and lead skills, in the Claude and Codex copies, say how to try commands, and
    so do the new-user manual and the agent manual.

- **The operations guide puts safeguards before the steps they protect, and three pages say
  what the code does.** Before a runtime switch, a rollback or a resume refreshes the
  supervisor's scripts, the guide now has you disable its scheduled task and enable it again
  only as the last step before the host starts, so it cannot start half-refreshed or before a
  rolled-back gateway is in place; a restore disables it, and the paid gateway's task, from
  the start and enables each only just before it starts; after a restore, the paid gateway
  starts before any agent resumes; and a protected agent (the liaison or a lead) is started by
  the protected restart request, because the supervisor never starts a stopped one on its own.
  The roles page says what `--work-head` does on a review task (no stage requires it) and that
  a published HOLD exits with code 3; the overview says the emergency release comes from the
  liaison when there is one, and that a close can require captured knowledge (#444).

### Changed

- **The README no longer lists a fixed problem as a known gap.** It still said that the reply
  instructions the wrapper gives a seat leave out the seat's name and that a team must work
  around it. Since 0.100.0 the reply command the wrapper prints for each message carries
  `--from <seat>`, and every other agenttalk command a seat runs takes its name from
  `AGENTTALK_SELF`, which the wrapper sets, gateway-backed seats included (#354). Only the
  missing completion record (#178) is still listed. The roadmap's rows for the lessons
  look-up, the windowless gateway task, the worktree release, the domain-registry fix and the
  dependency batch now say they are done. No behavior changed.

- **Lead skills: renew timers before they expire, and watch named work without a fast timer.**
  The lead skills already told a lead to set a check-in timer (about every 30 minutes) and a
  handover-note timer (about every 2 hours), but only to recreate them after a restart. In
  Claude Code these timers belong to the session and lapse after some days, and nothing says so.

  What you will notice in both lead skills (Claude and Codex):
  - The handover note now has one line per standing timer: its name, when it is next due, when
    it expires (`unverified` if that cannot be read), the latest time to renew it and when it
    last ran for certain. At each check-in and each restart the lead compares those lines with
    what is really scheduled and renews a timer before it expires, by replacing it, never by
    adding a second one. The text does not promise that a timer never lapses; a lead that was
    paused for long should assume the timers are gone and rebuild them from the note.
  - A new short section, "Watching named work", for work that needs close attention. The lead
    first agrees the next decision point, the signal that needs action, the longest acceptable
    delay, and the watch's expiry and wake budget. It prefers the seat's own message, then a
    background wait that ends when a message about that work arrives (best effort: the host
    can end it, so the check-in stays the backstop), and uses a short
    repeating timer only when there is nothing to wait for, as a temporary one that is
    cancelled when the work ends or the budget is used up. A wrapped lead keeps its turns short,
    never starts a second reader of its mailbox and never keeps a turn alive with a background
    wait. A watch lets the lead notice sooner; it cannot steer a seat in the middle of a turn,
    because a wrapped seat reads new messages between turns.

  What you need to do: a copy of the skill that was installed earlier is not replaced by
  `agenttalk install-skills` alone; it reports such a file as `skipped`. There is no option
  for a single skill, so the narrowest update is every agenttalk skill of one agent, without
  the development skills. For Claude Code: `agenttalk install-skills --claude-only --no-devkit
  --dry-run` lists the files that differ (marked `would-skip`), then the same command with
  `--force` replaces them. For Codex use `--codex-only` instead of `--claude-only`. `--force`
  replaces every listed file with the bundled one, including a skill you edited yourself (not
  only the lead skill), so copy any edit you want to keep first. Without `--no-devkit`, a
  forced run also replaces the edited development skills, and it writes them for both Claude
  Code and Codex even with `--claude-only` (the run uses the default skill folders unless you
  name others). Then restart or re-open the lead so it reads the new text.

## [0.100.0] - 2026-10-10

**In short:** closing a terminal window can no longer stop the gateway: its scheduled task now
starts Python without a console window, and `gateway run` writes its own messages to a log
file. Each machine that runs the gateway needs a one-time task update, with the steps in
"Closing a terminal window can no longer stop the gateway" below; the ledger, the price policy
and the spend checks are unchanged. Team members now look in the team's lessons once before
building, fixing or reviewing. Leads can release one finished worktree after merging
(`agenttalk janitor --release`). Team notes work before a domain registry is set up, scratch
cleanup checks its starting folders and their parents, a wrapped seat always replies under its
own name, and documentation-only pull requests can skip the long test queue.

### Added

- **Team members now look in the lessons once before real work.** Before building, fixing or
  reviewing something, a member searches the team's lessons for one concrete word from the task
  (for example `junction`), once, with one retry using another word only if the first search found nothing. The word goes last, after `--`, so a word that looks like an option is still read as the word. The search only reads; it
  never touches the inbox. A member names a lesson in its reply only if the lesson changed what it
  did, and keeps three cases apart: nothing found, the lookup failed (never written down as
  "found nothing"), and read but not useful. A failed lookup never stops the work. The wrapped-turn
  instructions, the listen skill (Claude and Codex copies) and the lead skill's brief guidance say
  so, and `docs/ops/lessons-lookup.md` names the rule, its start date and the seats that already
  did this by habit, so the lessons-use trial can measure reported use under one fixed rule.
  A search that reports a problem with the lesson store counts as incomplete, not as "found
  nothing". A hit whose preview is cut off (it ends in `...`) is read in full, once, before it can
  change a decision. For that read, `agenttalk knowledge search` has a new small option, `--key`
  (with `--domain`), which returns exactly the lesson with that key, so other lessons that only
  mention the key cannot push it out of the result. Several lessons are reported in one
  comma-separated field. Wrapped members get the rule automatically after the wrapper is restarted on this
  version. A member run by hand keeps its older installed skill file, because the installer
  leaves a changed file alone: preview with `agenttalk install-skills --no-devkit --dry-run`,
  back up local edits, refresh on purpose with `agenttalk install-skills --no-devkit --force`,
  then start a new session. `--no-devkit` keeps the update to the bus skills; without it the
  installer would also overwrite the development skills, which sit in other folders. The steps
  are in the policy page.

- **Release one finished worktree after merging.** Leads can use
  `agenttalk janitor --release <path>` to remove a clean, unused checkout while
  keeping its branch and commits. The command fetches the remote default branch
  and refuses when exact ancestry, files, links or activity records cannot be
  checked safely. Squash merges stay in place. `--release-report` lists eligible
  checkouts and sizes without deleting them; both lead skills now include it in
  the daily routine. Hidden Git edits and ambiguous launch folders prevent release;
  both supervisor state locations are checked. The guidance explains the need to
  stop other users and the limits of deletion checks on each platform.
  Stale file monitors cannot hide edits, nested repositories with capitalised
  metadata names are kept, and unrelated older lane records no longer block release.
  Bare repositories inside caches are kept too. Tracked files are compared by
  content, so matching file sizes and times cannot hide unfinished edits.

- **Permanent checks for mistakes that kept returning in usage readings (#301).**
  Contributors can now run a small set of checks across publication and display paths,
  including deliberate faults that prove the checks detect a wrong account or an expired
  figure. A new danger-area page names other fragile areas and their existing guards.
  The checks include recorded events and the command and web displays. They also
  document an open checkpoint problem (#408), whose fix remains separate.
  This changes contributor checks and guidance, not runtime behavior. Nothing needs to
  be changed in an existing team.

### Changed

- **Documentation-only pull requests can avoid the long test queue.** Before
  this, every PR push ran the full test matrix and the extra Windows timing
  trial. Now changes to prose that tests do not use run the documentation and
  safety checks, and the trial runs only after pushes to master. Documents used
  by tests, including README and CHANGELOG, still take the full path. Code PRs
  keep the full test matrix; master keeps every check. Contributors do not need
  to change how they submit a PR. Technical details: the file rule and the
  result reported by `dev-gate aggregate` are documented in `docs/DEV-GATE.md`.

### Fixed

- **Closing a terminal window can no longer stop the gateway.** The gateway's
  Scheduled Task used to start Python in a console window. On 2026-10-08 a Windows
  Terminal update closed its windows, the gateway ended with it, its automatic
  restart did not bring it back, and the gateway stayed down for 16 hours.

  What you will notice: before this, the task started `python.exe`, which opens a
  console window. Now it starts `pythonw.exe`, the same Python from the same folder
  without a window, and LiteLLM starts without one too. With no window there is also
  nowhere to print, so `gateway run` now writes its own messages to a log file next to
  the LiteLLM log, set up before the gateway code loads. Without that, an error message
  would itself crash the run, and a failure while loading would leave no trace.
  `task-install` refuses, naming the folder, when `pythonw.exe` is missing, and
  `task-install`, `gateway start` and `gateway status` all refuse or report a launcher
  with no windowless twin, such as `python3.exe`. A task installed before this change
  shows up in `gateway status` as out of date, with the steps to update it; status only
  reports and changes nothing. `gateway start` and `task-install` refuse the old task
  with the same steps. `task-install` never overwrites a registered task: Task Scheduler
  cannot replace a task only while it is still the one agenttalk checked, so you end and
  remove the old task yourself. `gateway stop` accepts the old and the new task from
  either `python.exe` or `pythonw.exe`.

  What you need to do: once, on each machine that runs the gateway, run `agenttalk
  gateway stop --timeout 30`, then `schtasks /End /TN <task>` and `schtasks /Delete /TN
  <task> /F` (the task name `gateway status` shows), then `agenttalk gateway
  task-install`, then `agenttalk gateway start`, and check `agenttalk gateway status`.
  Run the agenttalk commands with the Python runtime that installed the task, after
  updating agenttalk in it: the old task is recognised only in that runtime's folder. On
  Linux nothing changes.

  Technical details: `src/agenttalk/ovh_gateway_service.py` (`windowless_task_identity`
  and `_backend_identity` for the Windows backend only, `_registered_with_console` and
  `_task_update_steps` for the refusals, the two-form `stop_task`, `CREATE_NO_WINDOW` for
  LiteLLM),
  `src/agenttalk/gateway_run_log.py` (`route_missing_output_to_log`, called from
  `src/agenttalk/__main__.py` for `gateway run`); status reports the errors
  `task_console_launch` and `task_launcher_unsupported` and the field `task_update`; the
  run log is `%LOCALAPPDATA%\agenttalk-ovh\gateway\gateway.log`. The ledger, the price policy,
  the spend checks and the binding are unchanged. See "The task runs without a console
  window" in `docs/QWEN-OVH-TRIAL.md`.

- **Team notes work before a domain registry is set up.** Pointers, gotchas,
  seams and decisions can now use `--domain process` on a bus without
  `.agenttalk/domains.json`, with the same review rules as process lessons.
  Non-lesson notes still need an explicit domain. Buses with a registry keep
  their existing rules and note format. Unknown-domain errors now list the
  available domains and explain how to add one.

- **Four wording fixes in the shipped documentation and the lead skills (#362, #363, #355,
  #312).** No behavior changed; the text now says what the code already does. The lead
  skills' "check before an irreversible action" example now shows `--gates`, so a lead
  following it word for word gets warned when a gate says HOLD instead of only when a
  request was rescinded (#362). The README's `ack` row now separates its two forms: without
  `--to-request` it moves a cursor, with `--for <seat> --to-request <id>` it closes that
  request's thread for that seat (a work order, a review, a proposal or a question), records the closure permanently, and does not move the cursor (#363). The lead skills no
  longer say a lead may never start a teammate; a lead can set up the team and start the
  supervisor when asked, but still never starts a teammate's own assistant directly,
  outside the supervisor or the wrapper (#355). And the gateway guide now states that its
  amounts are in EUR excluding VAT (#312). The policy data itself carries no tax label yet,
  so #312 stays open.

- **A wrapped seat that follows its reply instructions now always replies under its own
  name (#354, #178).** The instructions the wrapper printed gave `agenttalk reply` with no
  `--from`, and the wrapper did not tell the seat's own process who it was. A seat whose
  settings did not happen to carry its name could stop with "no agent identity" (the work then
  looked unanswered and was handed out again), or answer through a fallback under another
  seat's name.

  What you will notice: every `agenttalk reply` command in a seat's instructions now reads
  `agenttalk reply --from <seat> ...`, and the wrapper sets `AGENTTALK_SELF` to the seat it
  serves for Claude and Codex seats alike, replacing whatever the launching shell left there
  (nothing, an empty value or another seat's name), so progress notes, "composing" markers, ordinary
  sends and the quiet housekeeping turns also go out under the seat's own name. What you need to do: nothing.

- **A review reply may name the commit it read when the task named none (#299).** Before, such
  a reply was refused with "reply work_head contradicts opener", the typed verdict was lost
  and the task was closed without it. Now the commit is accepted and recorded. A task that
  did name a commit still refuses a different one, and the refusal now says what to do: reply
  with the pinned commit, leave it out, or ask the lead to resend the task for the commit you
  read. The work board now takes the candidate commit from the reviewers' replies when the task
  named none, so such a GO lands as a normal one instead of "candidate missing". It never
  guesses: reviewers who name different commits make the item "unknown" until a replacement review that names one commit takes over (both old verdicts stay filed under the commits they reviewed), and a reply without a
  commit next to one with a commit leaves the candidate unset; a reviewer's request for more information keeps the commit it named and counts in that agreement, but approves nothing.

- **Scratch cleanup checks its starting folders and their parents (#399).**
  `janitor --apply` keeps the candidates and reports `FAILED` if a starting or parent folder
  was replaced after the scan, became a link, or cannot be checked. A parent
  that was already a link is refused too, including a linked profile folder.
  This prevents a renamed parent from sending cleanup into another folder.
  Cleanup also leaves the main checkout and worktrees outside its removal
  candidates uncommitted. Worktrees holding ignored work beyond known caches,
  including a message store or `.env`, are kept with a reason. A failed scan
  or removal now returns a failure exit code for scheduled runs.
  Paths containing `..` use the physical repository's sibling for default scratch.
  `doctor` reports linked ancestors as "could not be listed or trusted";
  this is an intentional cleanup refusal, not a doctor failure.
  After installing this fix, cleanup can resume on paths with plain, unchanged
  roots and parents while no other process is rearranging those folders; the existing
  limitation on changes made during the delete itself still applies.

## [0.99.0] - 2026-10-08

**In short:** this release makes the usage readings real. `agenttalk capacity`, each seat's
capacity file and the dashboard now show each account's actual 5-hour and weekly usage, say
plainly when a reading is old, and never show one account's usage under another seat's name.
The dashboard now refuses requests that are not addressed to it as a local program, so a web
page you have open can no longer read it through a trick called DNS rebinding.
`agenttalk janitor --apply` no longer forces a delete. The dev gate records how long each test
took, and Windows test runs get more time for a month. The gateway and its ledger are unchanged
in this release, so upgrading needs no extra step.

### Changed

- **Every test run in the dev gate now records how long each test took, and Windows test
  runs get more time for a month (#378).** On Windows, the gate's full test runs had reached
  their two-hour limit: on 2026-10-06 one was stopped at 90% with no failure, and its twin
  passed 15 seconds under the limit. No per-test timings existed to decide what to change.

  What you will notice: before this, a test run's log listed only skipped tests and the
  result. Now it also lists the time of every test's setup, call and teardown, slowest first,
  before the result line. That adds about 3.5 MiB to each log, well under its 16 MiB limit. A run
  stopped by its time limit says its per-test durations are unavailable, so it is never read
  as zero. Windows test runs may now take 9,000 seconds instead of 7,200, and the Windows CI
  job 330 minutes instead of 270. Linux and macOS stay at 7,200 seconds and 90 minutes, and
  no individual test's time limit changed.

  What you need to do: nothing. The Windows margin is temporary: it expires on 2026-11-06,
  by when the new timings should show how to split or speed up the Windows runs. The reason
  and the date are recorded next to the values (`windows_timeout_reason` in
  `dev-gate.json`, and the comment in `.github/workflows/tests.yml`).

  Technical details: `dev-gate.json` (pytest `args` add `--durations=0 --durations-min=0`;
  new `windows_timeout_seconds` 9000 and `windows_timeout_reason`); `src/agenttalk/dev_gate.py`:
  - the manifest contract now pins the four pytest arguments;
  - `_validate_windows_pytest_limit` accepts the Windows value only together with its reason,
    and never below `timeout_seconds`;
  - `_pytest_timeout_seconds` chooses it on Windows (a CI leg is refused unless it runs on its
    declared OS);
  - `run_command` takes a `timeout_note`, and pytest runs pass
    `PYTEST_DURATIONS_UNAVAILABLE`.

  The Windows job ceiling is in `.github/workflows/tests.yml`, and `docs/DEV-GATE.md` has a
  new "Per-test durations and time limits" section. Tests in `tests/test_dev_gate.py` and
  `tests/test_dev_gate_workflows.py` include a real pytest run (the final result line stays in
  the 2,000-character diagnostic) and a real killed run.

### Fixed

- **Usage readings are real again, say when they are old, and are shown per account (#301).**
  `agenttalk capacity` and the per-seat capacity files say how full each seat's 5-hour and
  weekly usage windows are. On the desktop fleet none of those numbers was real: every Claude
  seat showed the same reading from 3 June, every Codex seat had none, and the files looked
  fresh because they were rewritten every minute. A lead deciding whom to give work to was
  shown old or missing numbers that looked current.

  What you will notice, for Claude seats: before this, a seat's reading came only from a
  status-line file that had not been written since June, and it was shown as if it were
  current. Now a wrapped Claude seat records its own rate-limit messages from Claude. They say
  whether a request was allowed and, when they include them, how full each window is. A
  message without a percentage is recorded without one, and a message that names no window
  (an ordinary turn's "allowed") is kept as the latest verdict; agenttalk never makes up
  either. A malformed figure in such a message is ignored and never stops the seat's turn,
  and a reset time outside any real date is dropped, so it can no longer break the web console
  or `agenttalk status`.
  The status-line file is only a fallback, read from the same Claude config folder the seat's
  Claude uses. A saved reading remembers the account it was taken under and is dropped, never
  relabelled, when the seat runs under another folder or provider, so a gateway seat is never
  shown the operator's Claude numbers. With no source at all, it says "Claude capacity source
  not configured" instead of a number. When Claude refuses a turn because a usage limit is
  reached, the seat publishes that reading right away, as it starts waiting, not only at its
  next quiet minute. A manual `agenttalk capacity refresh --for <seat>` run by the seat itself
  reads its own folder and provider, found the same way its wrapper finds them. Run for another
  seat, it never reads a folder of the shell that runs it, because that shell's `~/.claude` and
  `CLAUDE_CONFIG_DIR` say nothing about the other seat's. It publishes that seat's own saved
  reading again, under the account its wrapper bound, or reads the `--statusline-path` you give.
  A folder is read only when it matches the account of the seat's saved reading. Otherwise it
  publishes "unknown" (`claude_seat_source_unknown`), with a hint to pass `--statusline-path` or
  let the seat's wrapper refresh it. A seat whose supervisor entry gives it its own
  `CLAUDE_CONFIG_DIR` is refreshed the same way.

  For Codex seats: before this, a seat without a Codex home of its own reported nothing, with
  the reason `codex_home_missing`. Now it reads the shared Codex home, but only its own session
  there, found by its thread id; a manual refresh uses only the thread the seat's wrapper saved.
  It never shows another session's numbers; without a thread it says so
  (`codex_no_thread_yet`). A Codex home, or its sessions folder, that is only a link to the
  shared one counts as the shared one. One limit remains: separate Codex homes seeded from one
  login show as separate accounts, although they share one budget.

  For everyone: each figure counts for 10 minutes from when it was seen. After that every
  reader hides it, even when nobody rewrote the file: `agenttalk capacity`, `agenttalk status`
  (which now shows `capacity=current`, `capacity=stale(...)` or `capacity=unknown(...)` for each
  seat), the web console and `agenttalk attention`. The next time the seat publishes a reading,
  the expired figures are also removed from the file. A refusal flag expires with the window
  it came from, and the latest verdict keeps the status and the window it named, so a refused
  window is known even when its percentage reads low. Each reading
  names the account it belongs to: the provider, the OS user and the folder the reading comes
  from, the default folder too, so two user homes are never one account. `agenttalk capacity` lists the seats
  that share an account under that account, each with its own reading and its age, newest
  first; readings are never merged across seats. A seat's conversation fill is shown only when
  it is known to be that seat's own. A manual `agenttalk checkpoint save` still records the
  status-line file's fill, as before this change, because a manual save cannot tell which
  conversation it runs in; a save from Claude's own hook keeps it only when it names that
  conversation. A fill older than 10 minutes is not recorded at all. A reading also says whether a window's length was reported
  by the provider or filled in by agenttalk, and the file carries a version number. The
  README's new section "Reading the capacity files" lists the fields other programs may rely on.

  What you need to do: nothing. The readings stay advice only: nothing waits for them or is
  held back by them. To judge an account, read its newest seat's row. A wrapped Claude seat
  usually shows no conversation fill: its own messages do not carry it, and the status-line
  file's fill counts only when it names the seat's own session.

  Technical details:
  - `src/agenttalk/capacity.py`:
    - `claude_stream_reading`, `read_claude_stream`, `account_key`, `claude_account`,
      `current_view` (the read-time, per-part check every consumer uses) and `for_publication`;
    - `read_local` takes `stream=`, `now=`, `claude_home=`, `provider=`, `session_id=` and
      `any_session_context=`, and rejects a stream reading whose `binding` differs from the
      current account;
    - `_same_path` and `account_key` resolve links first (`os.path.realpath`); `account_key`
      always hashes the folder read, `~/.claude` and `~/.codex` included;
    - `usable_epoch` accepts a reset time only from 0 to the last second of year 9999, at
      ingestion (stream, status line, Codex rollout) and in the readers (`web._capacity_window`,
      `cli._reset_in_minutes`); `current_view` drops a saved refusal type that is not a window
      name; `detect_source` is shared with the manual refresh;
    - numbers are parsed finite-only; the status-line read takes its time and content from the
      same version of the file;
    - a thread's rollout is found by the name suffix `-<thread>.jsonl` anywhere in the tree, or
      by its `session_meta` id (non-object records skipped), with `CODEX_SHARED_SCAN_LIMIT` 4096
      for the shared home;
    - new snapshot fields `primary_status`, `primary_window_basis` and `primary_observed_at`
      (the same three for `secondary`), `last_status`, `last_status_at`, `last_status_window`,
      `scope`, `account` and
      `schema_version` = 2.
  - `src/agenttalk/wrapper/session.py`: `SessionState.claude_rate_limit` (with its `binding`),
    folded in `observe_event`; a failure there leaves no reading but keeps the binding; the
    adapter's handling of a refused request is unchanged.
  - `src/agenttalk/wrapper/run.py`: `child_claude_config_dir`, shared with `_child_env`.
  - `src/agenttalk/checkpoint.py`: passes only a hook's own session id to the reading; a manual
    save reads the fill with `any_session_context=True`; `collect_context` keeps only what
    `for_publication` keeps.
  - `src/agenttalk/wrapper/loop.py`: `_park_usage_limit` publishes the capacity reading at once
    after the failed turn (`_maybe_refresh_capacity(..., force=True)`), and on its interval on
    later parked polls.
  - `src/agenttalk/web.py`: `_capacity_entry` reads through `current_view`.
  - `src/agenttalk/cli.py`:
    - the wrapper binds the child's readings at start and passes its config folder, provider,
      session id and thread to `capacity_refresh`;
    - manual refresh uses the seat's saved thread, session and reading, never the caller's thread;
      for Claude (`_manual_claude_snapshot`), the seat's own folder only when `AGENTTALK_SELF` is
      the seat, otherwise its saved bound reading or an explicit `--statusline-path`, or "unknown";
    - `capacity show` groups by `account` and lists each seat's own row;
    - the `capacity` row in `status` and `status --json`, and attention, read through `current_view`.
  - Tests: `test_301_*` in `tests/test_capacity.py`, `tests/test_cli.py`,
    `tests/test_checkpoint.py` and `tests/test_wrapper_loop.py`, built on the recorded real rate-limit events in
    `tests/golden_stop_retries_scenarios.py` and the real capture in `tests/test_wrapper_claude.py`.
    The fixture of an older attention test (`tests/test_attention_cli.py`) is now fresh.

- **`agenttalk janitor --apply` no longer forces a delete, so it can no longer delete files
  outside an old folder (#342).** When the ordinary delete of an old temporary folder failed,
  janitor tried harder on Windows: it took ownership of everything in the folder, granted
  itself full rights, and mirrored an empty folder over it. All three steps walk into a folder
  link (a junction or a symbolic link to a folder) inside the folder, and the mirror deleted
  whatever the link pointed to: other projects, tool installs, anything. It needed a link and
  a failed delete, so it was rare, but the loss was real and silent.

  What you will notice: before this, a folder the ordinary delete could not remove went
  through that stronger fallback and was reported as `removed-after-acl` or
  `removed-after-robocopy` when it worked, or listed by its full path with a hint to re-run
  elevated when it did not. Now janitor only uses the ordinary delete:
  - **Before each delete,** without following links, it checks three things:
    - The scanned folder and every folder below it, down to the old folder's parent, must
      still be plain folders. A folder link (junction, symbolic link or other reparse point)
      there keeps the old folder.
    - An old folder that was not a link when found and is one now is kept and reported.
    - An old folder that was already a link when found is removed as the link itself, and
      what it points to is left alone. If it is no longer a link, it is kept.

    The check compares link or not-link status with what the scan recorded; it does not
    prove it is the same folder. A check that fails keeps the folder.
  - **The ordinary delete** removes a folder link found inside the old folder as the link
    itself, without entering it.
  - **A folder it cannot remove** is kept and listed under `FAILED`. It is named relative to
    the scanned folder it was found in (for example `[scratch] dev-9\old-task`), with the
    reason the system gave (for example `Access is denied (at sub\locked.txt)`).
  - **The remaining files are left as they are after the failed attempt.** Files removed
    before the failure stay removed. Read-only flags may have been cleared, because the
    ordinary delete clears them. There is no ownership or permission takeover.
  - **`absent` and `removed` now need a confirmed not-found.** A folder whose details cannot
    be read is `FAILED`, not `absent`.
  - **Locations janitor could not list** are also named relative to their scanned folder, and
    their error text no longer repeats the file name.
  - **The summary counts** are now only `removed`, `absent`, `refused` and `FAILED`.

  The limit: these checks cannot see a folder swapped for a link by another process during
  the delete itself. agenttalk is a trusted, single-user local tool, and janitor runs while
  no other process rewrites that tree, so such a swap is out of scope.

  What you need to do: nothing for ordinary folders. For each `FAILED` folder, look at what it
  holds, then remove it yourself.

  Technical details: `src/agenttalk/janitor.py`:
  - `remove_stubborn` and its takeown, icacls and robocopy steps are removed;
  - new `remove_plainly`, `_exists` (only `FileNotFoundError` or `NotADirectoryError` means
    not there), `_path_change_reason` (an lstat on the scanned root and each folder below
    it down to the candidate's parent, plus the candidate's link-or-not status compared
    with `Candidate.link`, recorded at discovery) and
    `_scanned_root_relative`.

  Tests in `tests/test_janitor.py`:
  - they force the ordinary delete to fail on an old folder holding a nested junction or
    directory symlink, and check byte for byte that nothing beyond the link changes;
  - they swap the scanned root, a parent folder or the candidate for a junction after
    discovery, and check that nothing is deleted;
  - they deny the metadata reads before and after the delete;
  - the residual swap inside the delete is kept as an expected failure (xfail) that names
    the limit.

  `docs/ops/scratch-hygiene.md` and the README are updated.

### Security

- **The dashboard now refuses requests that are not addressed to it as a local program.** The dashboard
  (`agenttalk dashboard` and `agenttalk serve`) only ever listened on your own computer, but it answered
  every request whatever name the request said it was for. A web page you had open could use a trick called
  DNS rebinding to make your browser ask the dashboard for its data under a made-up website name, and then
  read the answer. That included the status page and, with `--enable-budget`, this machine's spending
  figures. Now every request must name a loopback address (for example `127.0.0.1`, `localhost` or `[::1]`)
  together with the dashboard's own port (an omitted port means 80); anything else gets a short "forbidden"
  answer (403), the same for every page, so a web page cannot even tell which pages exist. A request with no
  name at all, with two names, or with a name that is not exactly a host and an optional port gets a 400, and
  so does a malformed full-URL request target; a full-URL target is checked the same way for every kind of
  request. This applies to every page, file and `/api` route, to every kind of request, and to routes switched on by an option. The
  checks on actions (a matching `Origin` and the other headers) are unchanged. What you will notice: nothing
  in normal use. If you reach the dashboard through an SSH tunnel, use the same port number on both ends (for
  example `-L 8765:127.0.0.1:8765`), because the browser will now be checked against the dashboard's own port.
  Technical details: one check in `parse_request` in `src/agenttalk/web.py` (it reuses `_host_allowed`), tests
  in `tests/test_web_host_gate.py`; issue #379.

## [0.98.0] - 2026-10-07

**In short:** this release is mostly about the dashboards, and about seats that meet an
overloaded AI provider. The new dashboard (`/v2`) now works on a phone-sized screen, as one
column with tabs for what needs you, the team and the lead. Both dashboards stop treating
slightly old data as an error: the server now sends the data together with its age, and the
classic page keeps showing the last good data under an "Updating" banner instead of a red
"Degraded" box, asks for new data every 10 seconds instead of every 2, and gains a Refresh
live data button. An optional, read-only budget feed (`--enable-budget`, off by default) makes
this machine's gateway money figures available to the dashboard; there is no budget screen
yet. A Claude seat whose AI provider is overloaded, or whose usage limit cannot be confirmed,
now waits and tries again after 15 minutes, then 30, then every 60, instead of retrying every
few seconds for hours; this is on by default and can be switched off. The README now opens
with a plain-language front page, and several of its statements were corrected. The gateway
and its ledger are unchanged in this release, so upgrading needs no extra step.

### Added

- **The new dashboard (`/v2`) now works on a phone-sized screen.** Until now the page had a fixed
  minimum width of 1024 pixels, so on a phone it was cut off and had to be scrolled sideways.

  What you will notice: before this, `/v2` on a narrow screen showed the desktop page, wider than
  the screen. Now, under 1024 pixels, it is one column with a bar at the bottom to switch between
  three parts: **Needs you** (the cards that wait for you, shown first), **Team** (usage windows
  and the team list) and **Lead** (the lead's latest message, the chat and the message box). Every
  button is at least 48 pixels tall, and nothing scrolls sideways down to 360 pixels wide. At 1024
  pixels and wider the page looks and works exactly as before. Themes, the keyboard shortcuts and
  the quiet, offline and needs-you states work at every width. The keyboard keys `j`, `k`,
  `Enter` and `l` only act on the cards of the Needs you part, so on a phone they do nothing while
  Team or Lead is showing. A warning that the server cannot be reached, with its Retry button,
  shows above every part, and the Needs you tab shows how many cards are open. There is no money (budget) part yet; it comes with its own feed later.

  What you need to do: nothing. This only changes how the page looks on a narrow screen; reaching
  the dashboard from a phone is not part of this change (it still listens on this computer only).

  Technical details: one `@media (max-width: 1023px)` block at the end of
  `src/agenttalk/web_static/console2.css`; a static `<nav id="c2-tabs">` in `render_console2`
  (`src/agenttalk/web.py`); `buildTabs` / `setTab` in `console2.js` set `data-c2-tab` and
  `data-c2-mode` on `#app`. Tests: `tests/console2_render.test.mjs` and the phone tests in
  `tests/test_console2_web.py`.

- **An optional budget data feed for the dashboard.** Before, the dashboard
  server did not read this machine's gateway ledger. Starting `dashboard` or
  `serve` with `--enable-budget` now makes those recorded money figures and
  limits available at `GET /api/budget`, including the opening balance after
  a reset and its month. The answer explains that it is not the provider's
  bill and excludes other machines. The feed is off by default, reads without
  changing the ledger, and reuses answers for ten seconds to limit short read
  locks. There is no budget screen yet; existing dashboard answers are unchanged.
  An incomplete ledger installation is reported as unavailable, rather than
  mistaken for a machine that has never been set up.

### Changed

- **The README now opens with a plain-language front page.** Someone who has never
  programmed can now learn from the first screen what agenttalk does, who it is for and
  what they need first: an AI tool with working access to its model, Python, the
  operating systems, and whether setup needs technical help. The front page then tells a
  normal day with a small team and its honest limits, and ends with a short way in,
  including how one lead sets up a supervised team. What agenttalk does well and under
  which conditions, what stays on your machine and what agenttalk is not are now in the
  first section of the guide. The detailed guide and reference follow further down, with
  every fact kept; the list of optional features and the file locations moved into the
  technical reference. A few points were corrected or added:
  - The bundled supervisor runs on Windows only (#356 tracks a monitor for Linux and
    macOS). The project's tests run on Windows, Linux and macOS; the managed gateway's
    background service uses Windows Task Scheduler or a systemd user service, so it
    cannot be installed on macOS; and a wrapped Codex seat whose shell is bash or zsh
    needs `"reply_shell": "bash"` in `.agenttalk/supervisor.json`.
  - You can start just one assistant, the lead, and have it set up a supervised team;
    on Windows you then start the supervisor yourself (#355 would let the lead do that
    too), and it starts the teammates in its settings in the background.
  - The pre-action check stops on a withdrawn (rescinded) request and, with `--gates`,
    on a gate at HOLD; the bundled lead instructions show it without `--gates` today
    (#362). Sending a newer request in place of an old one does not stop the old one.
  - A bus command run without an agent name stops with "no agent identity"; only the
    bundled skills fall back to a default name. The README used to say every command
    fell back silently.
  - The wrapper's reply instructions leave out the seat's name and the wrapper does not
    pass it on, so a supervised seat's reply can fail. An ordinary seat can carry its
    name (`AGENTTALK_SELF`) in its `supervisor.json` entry; a gateway-backed seat
    refuses that entry and must reply with `--from <seat>` (#354, with the wider
    problem in #178).
  - A restart tries to resume the assistant's session and starts a fresh one when it
    cannot; accepted lessons reach a wrapped seat's turns (up to five) or a seat run by
    hand through `agenttalk sync`, as reminders; a work order closes on a done or
    declined reply, on a verdict when the reply has no status field, by hand
    (`ack --to-request`) or by withdrawal, so closed does not always mean completed.
  - No agenttalk command merges. The optional lanes can create a branch and a
    worktree and, under their own checks, remove them; `janitor --apply` can save a
    worktree's uncommitted changes as a commit on its branch.
  - Lanes need the bus folder inside the code repository (#245).
  - `janitor --apply` can follow a folder link in a rare case and delete files outside
    the folder; use its report until that is fixed (#342).
  - Temp files are not yet routed into a seat's scratch folder (#336).
  - The dashboard's views can still be slow on a large store with a cold cache (#251).

- **A Claude seat whose AI provider is overloaded, or answers with an error that looks like a usage
  limit but cannot be confirmed, now waits and tries again later, instead of retrying every few
  seconds for hours.** Until now such a failure was retried every 0.3 to 2 seconds until the
  "100 attempts / 4 hours" rule gave up and dead-lettered the message. This is **on by default**,
  and the same switch as the usage-limit park controls it.

  What changes: an **overloaded** provider (HTTP 529) gets two quick ordinary retries and then a
  cool-down; a **throttled** one (a 429 without limit details, a status or window word the wrapper
  does not know, or a rejection that no error result confirms) cools down at once. The seat then
  tries again after 15 minutes, then after 30, then every 60. The message is kept, the seat stays
  alive, and the wait and the tries made under it never count towards "100 attempts / 4 hours". A
  restart does not make it try sooner: the saved time wins. Only structured proof from the seat's
  own output counts, a later successful result cancels it, and message text never decides anything.
  A proven usage limit is unchanged.

  What you will notice: `agenttalk status` flags the seat `provider_wait_parked(kind=...,retry=<time>)`;
  `attention`, `doctor`, `supervisor` and both web consoles show it as parked in its own words
  ("waiting for an overloaded AI provider; tries again at ...", or "waiting on a possible usage
  limit; ..."), never as a usage limit for an overload; the liaison gets one notice when it starts
  and one when its kind changes. The seat's health says `provider_wait_parked`.

  A usage limit whose retry at the reset time was never used keeps that retry while a cool-down
  interrupts it (a new record field, `quota_wake_epoch`, written only then): when the same limit
  returns, the retry comes back if it is still ahead and is exactly the reset's own retry (a saved
  time that does not match its reset is dropped, never used). The cool-down notice has the subject
  "provider-wait park notice" and names only the saved next try.

  What to do: wait, or skip the message with `agenttalk ack --for <agent> --id <message id>` (no
  dead-letter record). Starting the seat again does not try sooner. To get the old behaviour for all
  three kinds of park, set `AGENTTALK_STOP_RETRIES_AT_LIMIT=0` (or `false`, `off`, `no`); a message
  that already carries a cool-down is then driven as before, and its attempts and time stay out of
  its disposal counts.

  Known limits: Claude only; the first two overload retries are real attempts, so a message that
  already has 19 eligible attempts reaches the 20-attempt escalation with the first, and one with 98
  attempts and four eligible hours reaches the disposal with the second (the promise of no disposal
  starts with the cool-down); the 529 and plain-429 cases in the tests are made up, because no real
  sample exists.

  Technical detail: new fields in the message's attempt record (added only: `park_kind`,
  `cooldown_step`, `soft_run`, `park_rev`, `park_detail`), the health reason `provider_wait_parked`
  with an optional closed `reason_detail`, and the additive keys `kind`, `next_try_epoch` and
  `park_rev` in the park view and in `status --json`, and `kind` and `next_try_epoch` (not `park_rev`)
  in the supervisor row and the doctor data (older records have none and read as a usage limit). The version-1 marker file is unchanged and a
  cool-down writes none. The next try is the record's `wake_epoch`, written by one function that
  validates the final time.

### Fixed

- **Slow budget-reader startup no longer looks like a busy ledger.** Before,
  starting Python used up the same short deadline as reading the figures,
  which could hide valid figures or mislabel a damaged ledger on a loaded
  machine. The helper now gets ten seconds to start, then a separate 150 ms
  read deadline. A failed startup reports unavailable, with no figures.
  Nothing needs configuring. Technical details: `budget.py` and
  `docs/BUDGET-FEED.md`; tests cover deliberately delayed startup and cleanup.

- **The dashboard server no longer calls slightly old data an error (#361).** The server keeps a
  background picture of the team's messages. When that picture was more than 15 seconds old, it
  answered `/api/state` with the error "snapshot stale" instead of the data, even though nothing had
  failed and a rebuild was simply still running. A script reading `/api/state` could not tell
  "rebuilding" from "broken", and the new console (`/v2`) showed "Can't read this team".

  What you will notice: before this, old data during a rebuild came back as an error and no data.
  Now it comes back as data, with a new `freshness` entry on each team: `snapshot_age_s` (how old
  the data is), `stale` (older than 15 seconds), `rebuilding` (a rebuild is running) and
  `scan_error` (only for a real failure - one with no message text still reports its type, such as
  "MemoryError" - not for a routine retry after a concurrent write or a
  requested rebuild). The classic page shows a banner from `freshness` (its words follow the facts:
  "Updating…" only when the server says a refresh is running, an out-of-date warning from the age,
  failure words from `scan_error`; when the server could not say whether a refresh runs, it shows
  "Showing last known data" with the age and the failure), and the new console (`/v2`) greys the team under an "old messages" or "last
  scan failed" banner; neither shows a green verdict while it shows. The data and its age always
  come from the same snapshot. Real failures are still errors: a config change, no picture yet,
  and a failed scan once the data is also more than 15 seconds old (named by its real cause, no
  longer "snapshot stale"). The board's coverage keeps its 15-second rule.

  What you need to do: nothing. A script that detected old data through the "snapshot stale"
  error should read `freshness.stale` instead.

  Technical details: `SnapshotService.freshness()` in `src/agenttalk/envelope_snapshot.py`;
  `active()` no longer raises "snapshot stale"; `_root_state` in `src/agenttalk/web.py` adds the
  `freshness` entry to each root (from one snapshot, one lock: `active_with_freshness`); the
  classic `console.js` reads it in `keepLastGoodRoots` and `keptRootNote`; `console2-model.js`
  reads it in `freshness()` (state `old`).

- **The classic dashboard no longer replaces the whole page with a red "Degraded" message
  while it is only refreshing, and it asks for new data less often.** The dashboard keeps a
  picture of the team's messages and rebuilds it every few seconds. On a large message store a
  rebuild can take about as long as the picture is allowed to be old, so now and then the server
  answered "snapshot stale" and the page threw away everything on screen to show that message.
  It looked like a fault when nothing was wrong, and it hid the data you were reading.

  What you will notice: before this, a red "Degraded: snapshot stale" box replaced the page every
  few seconds on a big store. Now, when an answer comes back with an error and the page already
  has good data for that team, the page keeps showing that data. A banner on top says "Updating...
  showing data from <time> UTC" and gives the server's message in brackets. If that goes on for
  more than a minute, the banner turns into a warning ("The data is out of date and not
  refreshing"); the data still stays on screen. The top bar never says "Healthy" while data is
  being kept this way. If there is no earlier good data (for example right after you open the
  page), you still see the "Degraded" message as before. The page now asks for new data every 10
  seconds instead of every 2, and the top bar has a **Refresh live data** button that fetches the latest
  team data on demand, including the lists of the view you are looking at (it only reads; it
  changes nothing). It does not refresh the Archived list in Sessions.

  What you need to do: nothing.

  Technical details: client only, in `src/agenttalk/web_static/console.js` and `console.css`.
  `keepLastGoodRoots` remembers each root's last answer without errors and, when the next answer
  for that root has errors, substitutes it (marked `_keptErrors` and `_keptAt`); every error keeps
  the data, and the banner text never depends on the error's wording. `POLL_MS` is now 10000, so
  `ATTENTION_STALE_MS` and `STATE_STALE_MS` (4 x `POLL_MS`) are 40 s. The server still answers
  "snapshot stale" after 15 s; reporting freshness as data is a separate follow-up. Issue #359.

## [0.97.0] - 2026-10-05

**In short:** this release is about seats that run into limits, and about a safe way
for other programs to read the gateway's money figures. A Claude seat that runs out of
its 5-hour or weekly allowance now stops and waits, instead of retrying for hours and
then losing the message, and it keeps its working context while it waits. A seat's
health now names the real cause of a failure, for example a usage limit and its
window; it no longer says "rate limited" just because an error contains the letters
"rate", and it never guesses when a seat will recover. For a program that keeps its
own accounts, the gateway gains a read-only `gateway report`, each receipt now names
its month, `gateway receipts` works from any folder, and the Qwen gateway can tie a
paid child turn to an outside quota reference and keep a receipt of what it spent. An
optional turn journal can record what each turn did. A refused work order no longer
prints anything that looks like proof it was sent, and the new console no longer hides
a stalled seat the server had already flagged. Tests no longer reach a running gateway
by default, CI logs list every skipped test with its reason, and two rare test
failures are gone or explained. Upgrading a running gateway is a separate step: the
ledger change for quota references is opt-in (`agenttalk gateway binding-install`),
and older agenttalk versions refuse a ledger once it is migrated, so read the gateway
entries below before you upgrade one.

### Added

- **`agenttalk gateway report`: the gateway ledger's money figures from one
  moment, for a program that keeps its own accounts.** A program that tracks
  what each quota lease spent had to read `agenttalk gateway status`, which also
  checks the running service and needs an agenttalk project, and could not tell
  money already spent by a running leased turn from money that no lease owns.
  The new command reads only the per-user ledger, all at one moment, and prints
  JSON: each month's committed money, the attempts still unresolved (without
  ids), the open child turns, how far the receipts reach, whether the ledger
  holds spending (as one fixed word, never the hold's text), and, per month, the
  money of leased turns that is spent but not yet on a receipt. With the receipt
  pages, a reader can count every micro-euro exactly once. Every figure is
  defined in the guide, as report version 1.

  What you will notice: a new command, `agenttalk gateway report --json`. It
  works from any folder, needs no token, never changes the ledger and never ends
  a turn. It exits with code 0 whenever the ledger can be read, even while
  spending is held; otherwise it prints one word (`bad_request` or
  `report_unavailable`) and never a path. A readable report is not permission
  to spend.

  What you need to do: nothing.

  Technical details: `SpendLedger.report` and `check_gateway_report` in
  `src/agenttalk/ovh_gateway.py`, `_cmd_gateway_report` in
  `src/agenttalk/cli.py`, the contract in `docs/QWEN-OVH-TRIAL.md` ("The
  ledger report (report version 1)"), and `tests/test_ovh_gateway_report.py`.
  No ledger migration and no change to either policy hash.

- **Each receipt now names its month.** A receipt on a receipt page carries
  `charge_period`: the UTC month in which all of that turn's charges were made,
  or `null` when they fall in two months or there was no charge. Before this, a
  reader could not tell which month a receipt's money belongs to.

  What you will notice: receipt rows gain `charge_period`, and
  `child_receipt_report_version` in `agenttalk gateway status` is now `2`. The
  month is worked out from the ledger's attempts each time a page is read;
  nothing new is stored.

  What you need to do: nothing.

  Technical details: `SpendLedger._charge_period` and the `charge_period` rules
  in `check_receipt_page` (`src/agenttalk/ovh_gateway.py`).
  `RECEIPT_ENVELOPE_VERSION` stays 1: no release has shipped receipt pages yet.

- **An optional turn journal.** A wrapped agent can now keep a small,
  append-only journal of what its turns did: when a turn was dispatched, when a
  model process was launched, how the turn ended and how many tokens it used,
  and how each message was finally dealt with. It is meant for anyone who wants
  to count turns, runs or token usage afterwards. It is off unless you turn it
  on, with `agenttalk wrap --loop --turn-events` or `AGENTTALK_TURN_EVENTS=1`,
  and with it off nothing changes.

  A turn never waits for the journal: an event is only dropped into a small
  in-memory queue and a separate thread does all the file work. The journal
  adds no file reading and no logging to a turn, and never writes to the
  wrapper's own log. If the queue is
  full or the disk is full, slow or broken, events are dropped and counted, and
  the journal says so instead of pretending to be complete (numbered events, a
  count of what was lost, a record of every stream that was started, and a
  closing record on a clean stop). A message's ending follows the wrapper's own
  definition of a completed turn, and the raw terminal facts are recorded next
  to it. Where the wrapper cannot prove a message's reply landed, the journal
  records "outcome unknown" rather than guess. `agenttalk status` and
  `agenttalk doctor` show whether the journal is on, not responding, ended or
  off (a writer counts as running only when its process is still running and
  matches the record), and which modes are not journaled. On macOS, where
  agenttalk cannot read a process's identity, they say the journal's state is
  unknown, so there they cannot tell you that it stopped or failed to start.
  A first-ever start
  failure that creates no journal folder is not shown there. The "off behaves as
  before" proof covers the listed legacy-loop scenarios, not every path.

  Once the journal is cancelled (a start timeout or failure, or close's
  deadline), the writer begins no new step. A step it has already begun (one
  helper: an append, an atomic status write, a sync, a registration read with its
  read-only process-identity lookup) may finish on the writer's own thread. No
  caller ever waits for it. After close times out, no new startup status write
  begins; a status write already started may finish on the writer's own thread.
  A failed sync of a full file is counted and recorded in the
  journal's status record rather than retried (that file's durability is then
  unproven).

  A message's time is recorded only when it is a real time; anything else (a
  path, a name) is recorded as empty, so no private text can reach the journal
  that way. Finding the journal's folder counts against its 2-second start-up
  limit and happens off the wrapper's own thread, so a slow disk cannot hold up
  the wrapper.

  The files are in a per-user folder beside the wrapper logs, which
  `AGENTTALK_TURN_EVENTS_DIR` can move. For developers: `agenttalk.turn_events`
  has the writer, the closed record format with its checker, and a reader for
  the files. The reader's cursor moves past a record only when the record is
  handed over, so a reader that stops early resumes where it stopped.

- **The Qwen gateway can now tie a paid child turn to an outside quota
  reference, and keeps a permanent receipt of what that turn spent.** This is
  the gateway half of quota lease binding. An outside quota program can hand
  out a reference, called a quota lease reference. A child turn opened with
  one can carry its own smaller caps (calls, money, time), never above the
  ledger's own ceilings. When it ends, the ledger writes one receipt with the
  outcome, calls, tokens, cost and close time. The receipt never holds the
  reference itself, only a fingerprint of it (its SHA-256).

  Why it matters: an outside program can now check, turn by turn, what each
  turn it admitted actually cost, from the gateway's own accounting.

  What you will notice: before this, the gateway ledger had no references and
  no receipts. Now, a fresh `agenttalk gateway init` creates the new ledger
  shape (child-cap schema 4). An existing ledger keeps working exactly as
  before until you migrate it with the new `agenttalk gateway binding-install`
  command. After that, `agenttalk gateway status` shows five new receipt
  counts. A new command, `agenttalk gateway receipts --after N --json`, prints
  the receipts page by page. A binding flag, set with
  `agenttalk gateway binding-required --on|--off`, makes the gateway refuse
  turns without a reference. It starts off, and only that command changes it.
  On a migrated ledger, a turn that has ended keeps its first ending; before,
  a turn stopped by its call ceiling could later be relabelled as expired.
  Older agenttalk versions refuse a migrated or newly made ledger completely,
  for every operation, so the gateway's runtime must be upgraded before you
  migrate.

  What you need to do: nothing, unless you want to migrate. The wrapper does
  not send references yet, so all turns stay unbound. **Do not turn the flag
  on with this version: it would pause every paid Qwen turn until you turn it
  off.** To migrate, follow "Upgrade an existing ledger" in
  `docs/QWEN-OVH-TRIAL.md`: stop the gateway, back up the ledger, upgrade the
  gateway's runtime, resolve every open attempt, migrate, then start the
  gateway again. The flag gives
  admission control only. It is not a per-attempt authority check or a sized
  reservation, and turning it on is not activation of paid-quota enforcement.

  Technical details: `src/agenttalk/ovh_gateway.py` (child-cap schema 4 on
  ledger schema 3, which fences out every older writer; guards against
  replacing inserts;
  `child_turns` columns `quota_lease_ref_sha256`, `terminal_outcome`,
  `terminal_at`, `terminal_source`; tables `child_receipts` and
  `receipt_pending` with no-delete and no-update triggers; metadata
  `quota_lease_binding_required`; `install_child_cap_binding`,
  `set_quota_lease_binding_required`, `quota_lease_binding_state`,
  `child_receipts_page`, `sweep_child_receipts`, `check_receipt_page`,
  the `*_as_operator` helpers the commands call (the ledger reads the front
  token itself, so the command never holds it),
  `parse_receipt_page`; new keywords on `open_child_turn` and
  `close_child_turn`; `status()` reads in one snapshot and adds
  `child_receipt_report_version`, `child_receipts`, `child_receipts_pending`,
  `child_receipts_fallback`, `child_receipts_through_seq` on schema 4 only),
  `src/agenttalk/cli.py` (`gateway binding-install`, `binding-required`,
  `receipts`). Tests: `tests/test_ovh_gateway_binding.py`,
  `tests/test_ovh_gateway_binding_readers.py`,
  `tests/test_ovh_gateway_binding_base_fence.py` (master c80e1e5's own gateway
  code, read from git, refuses every operation on an upgraded ledger), and a
  golden file recorded from master c80e1e5
  (`tests/golden/gateway_schema3_c80e1e5.json`).

### Changed

- **A Claude seat that runs out of its allowance now stops and waits, instead of retrying for
  hours and then losing the message.** Until now, when a wrapped Claude seat used up its 5-hour or
  weekly allowance, the wrapper started the model again every few seconds for four hours (844 and
  809 tries in two real cases) and then dead-lettered the message. This is **on by default**.

  What changes: the first time the seat proves it is out of allowance (Claude reports a rejected
  usage event and ends the turn in error), the wrapper **parks** the message. It tries once more
  each time the wrapper is started again, and once 30 seconds after the reset time Claude states
  (only when that time is in the future and within 8 days). Everything else behaves as before.

  What you will notice: a seat that stops and waits. `agenttalk status`, `attention`, `doctor` and
  both web consoles show it as parked on a usage limit ("until <time>" or "until restarted"), and
  the liaison gets one notice. The seat stays alive and the supervisor leaves it alone. The
  message is kept, but messages behind it wait, including `release` and `end`.

  What to do: wait for the stated time, or start the seat again now with
  `agenttalk request-restart --for <agent>` (a protected seat also needs `--force-protected` and
  `--acknowledge-live-protected-kill`), or skip the message with
  `agenttalk ack --for <agent> --id <message id>` (no dead-letter record). To get the old behaviour
  back, set `AGENTTALK_STOP_RETRIES_AT_LIMIT=0` (or `false`, `off`, `no`) in the wrapper's
  environment; it gives the previous behaviour. One qualification: a message that already carries
  a park when you switch it off is driven as before, but the attempts and the time it spent parked
  stay out of its disposal counts.

  With the optional turn journal on, the turn that proved the limit is one failed dispatch (the same
  failure class as with the switch off), nothing more is recorded while the seat waits, and a later
  successful try gives a new dispatch and exactly one `completed` for the message. A parked seat is
  held to the same rule as a stalled warning in the web console: always counted as needing attention,
  never "All quiet" or "not for you", and no saved "Later" choice hides it.

  Technical detail: a new `usage_limit` failure word, new fields in the message's attempt record
  (`park_state`, `parked_at`, `parked_generation`, `park_count`, `probe_marker`,
  `excluded_attempts`, `parked_seconds_total`, `limit_failures`, `limit_window`, `reset_epoch`,
  `wake_epoch`, `last_reset_epoch`, `probed_wake_epoch`, `notice_key`, `notice_routed`,
  `notice_tries`, `notice_next_at`; added only, none renamed or removed), a marker file
  `state/usage-limit-park/<agent>.json`, the health reason `usage_limit_parked`, and a
  `usage_limit_park` field in `status --json`, the supervisor report and the web state rows. It
  replaces the approach of pull request #104 (never merged), which read the provider's error text.

  **Fix round 1 (this update):** a cold read found a few edge cases the first version did not
  handle cleanly, all now fixed:
  - A momentary file-system hiccup while refreshing the marker could, on some Python versions,
    escape and stop the wrapper's own heartbeat - the seat would then look dead until restarted.
    The marker refresh is now one single protected step, start to finish.
  - A damaged or very unusual marker file could carry a time so large or so early that showing it
    broke the very screen trying to show it (`status`, `doctor`, or either web console). Every
    time in the marker is now checked against what any of those can actually display; a field
    that cannot be shown is simply left out, never crashes the screen, and the rest of the marker
    still reads normally. A file missing one of its eleven documented fields is now refused
    outright, as the documented contract always said it should be.
  - The "how long has this seat been parked" shown in `attention` could read as a few seconds
    even after days, because it was reusing the marker's own refresh time by mistake; it now
    comes from when the park actually began.
  - The one liaison notice for a park no longer shows twice (once in the main list, once as its
    own separate question that never went away on its own once the park ended) - it is shown
    once, as a single live warning, like a stalled seat already is.
  - A notice meant for the liaison no longer silently fails to send when the parked seat is
    itself the liaison and a separate lead exists to receive it instead.
  - One unrelated file left in an internal folder could previously stop `doctor` from listing any
    parked seat at all; it is now skipped on its own.

  What you will notice: nothing new to do - these were all edge cases that could otherwise have
  hidden a real park or looked like an unrelated crash.

  **Fix round 2:** a further read found that round 1's notice fix only hid the duplicate card,
  without closing the obligation it left behind, and opened a second gap of its own; three
  further edge cases in the park's own bookkeeping were also found. All now fixed:
  - A seat whose park had already recovered could still leave the liaison with an unanswered
    question showing in places that track what the liaison still owes a reply to - round 1 only
    hid the duplicate card, it never closed the question itself. The liaison notice is now
    purely informational everywhere, the same as any other status update: it was never a
    question owed a reply to begin with, so it can never stay stuck looking like one.
  - Publishing the small status file that adds a park's reset time and freshness can fail
    without the park itself being affected - round 1's fix for the point above could then hide
    the only warning a parked seat had. The warning itself no longer depends on that file: it
    shows (without the reset-time detail) whenever the seat's own durable record says it is
    parked, file or no file.
  - A damaged or hand-edited internal count could, in rare cases, cause a message to be
    dead-lettered after only one real try, even with this whole feature turned off. Both
    counts behind that decision are now kept sane before they are used.
  - A status file with a date but no time zone was read as local time instead of being
    rejected, which could make a park look a different age on two different machines. A date
    with no time zone is now refused, same as any other damaged field.
  - The new console's "needs you" panel showed a seat that had just started up the same as one
    that was confirmed stuck or dead. A normal startup now reads as itself, not as a failure;
    a genuinely stuck or dead seat is unaffected.
  - Round 1's fix for a notice going to the wrong place also changed where two OTHER, older
    kinds of notice go when this whole feature is switched off. Narrowed to affect only this
    feature's own notice; the other two are back to their original behaviour.

  What you will notice: nothing new to do - these were all edge cases in the park's own
  bookkeeping, surfaced only by a damaged file, a missing optional file, or an unusual sequence
  of events.

  **Fix round 3 (park reader recast, this update, the last):** round 2's fallback for a missing
  status file was added to only one of the seven screens that show a park (`attention`); a
  further read found it could also show a stopped wrapper as freshly parked instead of "not
  responding", and could show an earlier, already-handled message's park instead of a new one.
  Every screen now reads one single, shared answer instead of each finding its own way to cope
  with a missing or outdated status file:
  - `status`, `doctor`, the supervisor report, the web seat row and web attention all now show
    a park exactly the same way `attention` already did - built from the seat's own durable
    record whenever the status file is not readable, not only in `attention`. Three of those
    five previously showed nothing at all in that case.
  - A park is now always the CURRENT message waiting for that seat, found the same way the
    wrapper itself finds its next message - never an older, already-handled one the status file
    happened to still mention, and never silently missing a second park that started after the
    first was handled.
  - A seat whose wrapper has actually stopped no longer reads as freshly parked just because its
    durable record still says so. Freshness now always needs real evidence that the wrapper is
    still there (its own recent heartbeat), never assumed from the record alone - including
    right after the feature is switched off in a project where it ran before: old records are
    read exactly as honestly as new ones.

  What you will notice: the same screens, the same wording, now simply correct in two further
  situations: a wrapper that stopped answering, and a second message parking after the first was
  already dealt with.

### Fixed

- **CI logs now list every skipped test with its reason (#320).** The dev
  gate ran its tests with `-q` only, so a test skipped on a CI leg left no
  trace: a check that never ran while the run stayed green. The logs now
  end with one line per skipped test and its reason. The first use found
  that the 55 downgrade-fence tests were skipped on every leg (fixed
  separately).

  What you will notice: each leg's pytest log (in the uploaded dev-gate
  evidence) ends with the skip list. Nothing else changes.

  What you need to do: nothing.

  Technical details: `dev-gate.json` and the pinned pytest contract in
  `src/agenttalk/dev_gate.py` add `-rs`. `dev_gate.FORWARDED_TEST_VARIABLES`
  now declares every variable the gate passes to its test runs, each only
  as its one expected value. `tests/test_dev_gate_workflows.py` fails when
  the dev-gate leg job sets a variable without a declared role.
  `AGENTTALK_AUTHORIZE_SYMLINK_DEVMODE` is declared "not forwarded": hosted
  Windows runners create symlinks without developer mode, and #320 showed no
  symlink test skips. One known, accepted skip remains:
  `tests/test_ovh_gateway_reasoning.py` needs PyYAML, which the wheel test
  environment does not install; the source runs cover it.

- **The downgrade-fence tests now run in CI.** These 55 tests prove that
  agenttalk from before quota lease binding refuses every operation on a
  migrated or new gateway ledger, and changes nothing. They loaded that older
  code from git history, but CI tests a copy of the repository without git
  history, so every one of them was skipped on every CI run.

  What you will notice: nothing in the product. CI now runs these tests
  instead of skipping them.

  What you need to do: nothing.

  Technical details: `tests/test_ovh_gateway_binding_base_fence.py` loads the
  module from `tests/golden/ovh_gateway_c80e1e5.py.golden`, made with
  `git show c80e1e5:src/agenttalk/ovh_gateway.py` and pinned by its SHA-256
  (62058a5c...ed32); where git history exists, a test compares it with the
  commit byte for byte. `.gitattributes` keeps the file LF on every checkout.
  Found with the skip reasons of #320.

- **Tests no longer reach a running gateway by default (#318).** A dozen tests
  bind or call the paid gateway's real ports (127.0.0.1:4000 and 4001). They
  ran by default, so on a machine that runs the live gateway, running the
  gateway test files could send a probe request to it. Now they are opt-in.

  What you will notice: before this, those tests ran in every local test run.
  Now they are skipped unless `AGENTTALK_TEST_GATEWAY_PORTS=1` is set, and even
  then they are skipped if either port is already occupied when tests are
  collected (when pytest first collects the tests - its one pass over the
  test files, before any test runs), with a reason that says which. That
  check runs once, at collection, so a gateway started later in the run is
  not noticed. CI sets the variable on every dev-gate leg, so CI runs them
  exactly as before.

  What you need to do: nothing. To run them locally on a machine with no
  gateway running, set the variable and keep the gateway stopped until the
  run ends (see docs/DEV-GATE.md).

  Technical details: `tests/gateway_port_guard.py` (the opt-in and the bind
  check, which reuses the gateway's own `exclusive_bind_probe`, once per
  session at collection), called from `pytest_collection_modifyitems` in
  `tests/conftest.py` for `_GATEWAY_PORT_TEST_NAMES`; `dev_gate._base_env`
  forwards the variable only as `1`; `.github/workflows/tests.yml` sets it on
  the dev-gate leg job. Tests in `tests/test_gateway_port_guard.py`,
  `tests/test_dev_gate.py` and `tests/test_dev_gate_workflows.py`.

- **`agenttalk gateway receipts` now works from any folder.** The receipts
  command reads only the per-user gateway ledger, but it first checked for an
  agenttalk project. Run from an ordinary folder, it failed before reading
  anything and printed the folder's path instead of one of its fixed words.

  What you will notice: before this, running `agenttalk gateway receipts`
  outside an agenttalk project printed `agenttalk: not initialized at
  <folder>` and exited with code 2. Now it prints the receipt page from any
  folder. When its arguments parse, every failure prints exactly one fixed
  word (`bad_request`, `receipt_page_refused` or `receipts_unavailable`) and
  never a path. The other `agenttalk gateway` commands still need a project.
  The guide also now says three things more exactly: a failed install-marker
  update after the database step leaves a state every version refuses until
  `binding-install` runs again; argument errors print the usual usage text; and
  a referenced turn without a recorded ending stops the ledger, with no
  automatic repair.

  What you need to do: nothing.

  Technical details: `src/agenttalk/cli.py` (`cmd_gateway` dispatches
  `receipts` before `_get_store`; `_cmd_gateway_receipts` turns every exception
  into `receipts_unavailable`), the `install_child_cap_binding` docstring, and
  `docs/QWEN-OVH-TRIAL.md`. Tests in `tests/test_ovh_gateway_binding.py` run the
  command as a separate process from a folder with no project, with a
  restricted environment and a synthetic ledger and home.

- **A rare, harmless test failure on busy CI runners is gone (#304).** One
  web-dashboard test checked that a crashed request gets logged, by
  repeatedly re-reading the server's console output for up to five seconds
  and giving up if the message hadn't fully appeared by then. On an
  unusually busy CI machine, that five-second wait once ran out before the
  full message had arrived, failing the test even though the server was
  behaving correctly - costing a 2.5-hour full CI rerun to confirm it was a
  fluke.

  What you will notice: nothing in the product itself; this is a
  test-only fix. The test now waits for the server's own "I just finished
  logging this" signal instead of guessing how long that might take, so it
  can no longer be fooled by a slow moment on a loaded machine.

  What you need to do: nothing.

  Technical details: `tests/test_web.py`, new helper
  `_server_error_logged_event` wraps the test's own server instance's
  `handle_error` (the stdlib `socketserver` method that prints the
  traceback) to set a `threading.Event` the moment it returns, used by
  `test_thread_route_real_error_returns_500_and_logs`. Verified failing
  (red) with the signal suppressed and the real handler never invoked, and
  passing 20 times in a row locally. Refs #304.

- **The new console no longer hides a stalled seat the server already saw
  (#295).** The console rebuilds its own "looks stuck" warnings from what
  the browser can see of each seat's health, and used to throw away the
  server's own stalled-seat warnings outright. When the server flagged a
  seat the browser's own check disagreed about, the warning simply
  vanished - no badge, no card, "All quiet. Nothing needs you." while a
  real seat was down.

  Now a server warning is replaced only when the browser genuinely derives
  the same seat's incident; every other server warning keeps its own card,
  at its own severity, and stays in the count. A seat flagged by both
  sides still shows once, not twice.

  What you will notice: the panel can no longer show "All quiet" while a
  seat the server flagged is actually down. A warning kept this way cannot
  be put aside with "Later" or "Wait" in this version, and offers no
  "Answer" either - it has nothing behind it to answer. It simply stays on
  screen, at its own severity and counted, until the server itself stops
  reporting the problem. It also never shows up a second time under
  "also happening, not for you" while it is open in the main panel.

  Two earlier attempts let this same warning be put aside like any other
  card, then tried to make that choice remember which side's evidence it
  was about so a later recovery would clear it correctly. Both ran into the
  same wall: a choice saved by an older build (before either attempt
  existed) carried none of that memory, so it could still silently swallow
  a brand-new, unrelated problem on the same seat, or vanish on a reload
  during an outage before anything had actually been confirmed recovered.
  Rather than patch the patch again, this warning is simply made
  un-dismissable instead - a choice can never hide something it was never
  allowed to be made about, old storage included.

  What you need to do: nothing.

  Technical details: `console2-model.js`'s `buildTeamView` matches a server
  `source: "stuck"` item to a client-derived incident by the raw agent name
  only - the same identifier both sides already compute their own
  `"stuck:" + name` id from, so no new key was needed. An unmatched server
  item renders through the ordinary `attentionCard()` path instead of being
  dropped, but with `options: []` (no "Answer") and a `serverOnly: true`
  marker; `console2.js`'s `needsCard` renders no Later button for it, and
  `isDeferred`/`isAnswered` treat `serverOnly` as immune to local
  disposition exactly as they already treat an aggregate `group` card - so
  an id collision with any saved choice, in any storage format, can never
  suppress it. The "needs you" badge counts every server item once, plus
  every client-derived incident, minus the ones matched on both sides, so
  an overlapping seat is never counted twice, and the "also happening"
  sidebar excludes any seat already shown as an open warning in the main
  panel. `compareCards` sorts on the shared `source === 'stuck'` field
  (not the client-only `kind === 'LOOKS STUCK'` label), so a server-only
  stalled card sorts with the stuck cards as the panel's own "stuck agents
  first" text promises. `console2.js`'s own save/load/prune/apply code for
  Later/Wait (`later`, `cleanTable`, `loadLater`, `saveLater`, `uiFor`,
  `deferCard`, `waitOnCard`, `pruneRecovered`) is otherwise identical to
  its pre-#295 form. Tests in `tests/console2_view.test.mjs` and
  `tests/console2_stream.test.mjs`, the latter through the real app boot/
  click/keyboard/redraw path - including previous-format saved storage
  (no new fields at all) against a feed that fails, then recovers.

- **The turn journal's reader now refuses a record the journal's own
  writer could never produce (#307).** The checker that reads a journal
  file trusted some numbers and text it should have cross-checked: an
  event could claim more lost events than it had even had the chance to
  see, and a seat's version text could be empty or contain a path, even
  though the writer only ever writes one tight word shape for it. Neither
  of those can happen from agenttalk's own writer, but a damaged file, or
  one made by hand, could still slip past the reader and hand a caller an
  impossible count or a stray piece of text it never expected.

  What you will notice: nothing, if your journal files come only from
  agenttalk's own writer - they already satisfy every one of these checks.
  A damaged or hand-made file that does not is now refused outright,
  instead of being read and passed on as if it were trustworthy.

  What you need to do: nothing.

  Technical details: `validate_event` in `src/agenttalk/turn_events.py` now
  enforces `dropped_total < seq` for every record that carries a `seq`
  (`dispatch_started`, `dispatch_ended`, `message_disposed` - `seq`
  counts from 1 and `dropped_total` counts only loss *before* that event,
  so the event's own arrival bounds the count) and `dropped_total <=
  last_seq` for a `stream_closed` record (`last_seq` is how far the
  numbering went). `agent_version` on a `stream_started` record is now
  checked against the writer's own `_VERSION` grammar (reused, not
  duplicated) instead of only a length bound. Tests in
  `tests/test_turn_events.py` mutate valid records to break each rule one
  at a time (the reader refuses them) and confirm the same records still
  pass unmutated, including the exact boundary each rule allows.

- **The turn journal no longer loses an event without counting it when one
  part of a program reports an event while another part closes the journal
  (#302).** The journal promises that every lost event shows: each event gets
  a number, and the closing record says the last number used and how many
  events were lost. That promise depended on which of two steps acted first.
  If a turn had already checked that the journal was still open, and the
  journal then finished closing before the turn took its number, the event got
  a number that the closing record never counted. A related case had the same
  cause: two parts of a program reporting events at once could hand the
  journal their numbers out of order. The journal then refused the late event
  and counted more lost events than it had ever numbered, so its closing record
  failed the journal's own checks and was never written.

  Who was affected: nobody, as far as we know. agenttalk's wrapper reports
  events and closes the journal from one place, one after the other, so
  neither case could happen there. Either could as soon as anything reported
  events from a second thread (a second line of work running inside the same
  program).

  What you will notice: nothing in normal use. Before this, those two timing
  cases could leave a journal whose numbers did not add up. Now an event is
  checked, given its number and placed in the journal's waiting line (its
  in-memory queue) in one step, and closing begins only between two such
  steps. An event reported before closing begins is written ahead of the
  closing record. One reported after it gets no number, exactly like an event
  reported after close. Numbers reach the writer in order. So the journal's
  promise is about numbered events: every number it hands out is written or
  counted as lost. A turn still never waits for the journal, and close still
  stops at its time limit.

  Each event's time is read just before it gets its number, outside that one
  step, so a clock that is slow to answer in one turn holds up no other turn
  and not close. One result: an event's time can be earlier than the time of
  the event before it, so read events in number order (the README now says so).

  Also fixed in the same place: on Windows with Python 3.12 or earlier, close
  could give up waiting a moment before its own time limit by the journal's
  clock, because that clock moves in 15.6 ms steps there (seen in 9 of 400
  test runs, by up to 4 ms; never on Python 3.13 or later). In that moment the
  journal's startup status note could still be written just after close had
  returned. Now the time limit ends the moment close gives up, so nothing new
  begins after close returns, as the journal's stated limits already said.

  Also fixed: a clock that gave a time no date can hold (for example one set
  tens of thousands of years ahead) stopped the journal's writer for the rest
  of the run, with no closing record. Now only that one event is lost, it is
  counted, and the journal carries on. A clock that fails outright still costs
  only its own event, counted as lost, as before.

  What you need to do: nothing.

  Technical details: in `src/agenttalk/turn_events.py`,
  `TurnEventSink.emit` now repeats its state and closing check, assigns `seq`
  and calls `put_nowait` while holding `self._lock`, the lock `close` sets
  `_closing` under. The unlocked check stays as a quick refusal. The caller's
  fields are copied, and the caller's clock is read and converted to
  milliseconds, before the lock is taken; a clock that fails leaves its number
  unqueued, a counted gap. Nothing under the lock runs the caller's code, and
  `put_nowait` never waits for room. When `close` declares `close_timeout` it
  sets `_deadline` to the earlier of the deadline and now. `_process` now
  builds the record, `format_time` included, inside its counted bad-event
  step, and the module docstring states the `at` order. In
  `tests/test_turn_events.py`, a
  stand-in for the sink's lock (`_HeldAt`) holds one emitting thread at an
  exact point while another thread closes or emits:
  `test_an_emit_held_after_its_not_closing_check_while_close_completes_takes_no_number`,
  `test_an_emit_that_resumes_while_close_writes_its_closing_record_takes_no_number`,
  `test_an_emit_admitted_before_close_began_is_written_ahead_of_the_closing_record`
  and `test_two_emitters_reach_the_writer_in_number_order`. The bounds are in
  `test_close_keeps_its_deadline_while_an_emitter_races_it_and_leaves_nothing_running`
  and `test_f1_a_close_whose_wait_ends_before_its_deadline_by_the_clock_still_ends_the_exception`.
  The caller's clock is covered by
  `test_a_clock_that_stalls_in_one_emitter_holds_up_neither_another_emitter_nor_close`,
  `test_a_clock_that_fails_leaves_a_counted_gap`,
  `test_a_time_no_date_can_hold_is_a_counted_bad_event_and_the_writer_goes_on`
  and `test_an_event_can_carry_an_earlier_time_than_the_one_before_it_while_numbers_stay_in_order`.
  The written files are read back through the journal's own checked reader.
  `test_f1_close_overrides_the_start_timeout_exception_once_its_deadline_passed`
  no longer waits out the deadline on the journal's clock (the
  `until_close_deadline_passed` helper is gone). This removes limit 13 that PR
  #300 stated.

- **A seat's health no longer says "rate limited" on any error that merely contains the
  letters "rate" (#305).** The old check matched the bare substring "rate" - which also
  matched ordinary words like "generate", "separate" and "iterate" - and kept no record
  of what the error actually was, so a lead seeing the label had no way to tell a real
  usage limit from a passing hiccup or a false match. On one real day, a lead saw the
  label three times on two seats and suspected the account's allowance was running low;
  the operator confirmed plenty was left.

  What changes: the seat's health now looks at the provider's own structured answer
  first - a refused request that names a known allowance window is a real usage limit; a
  "please slow down" (HTTP 429) is a brief throttle; "I'm overloaded right now" (HTTP
  529) is a provider capacity problem, not a usage limit at all - recognized whether or
  not the provider's answer also carried a plain numbered HTTP status. That proof, once
  seen, is never overwritten later in the same turn by a weaker, unrelated error - a
  window a lead was already told about does not quietly turn into "a brief throttle" or
  vanish altogether just because the same failed turn also produced a later, generic
  error - but a genuinely later SUCCESS on that same turn correctly cancels it instead:
  a seat whose request the provider ultimately let through is never told it is still
  sitting on an exhausted allowance just because an earlier moment in the same turn was
  refused. Only when no structured evidence exists at all does it fall back to reading
  the error's own words, and even then only on a handful of exact, whole-word phrases
  ("rate limit", "too many requests", "quota") - never the bare word "rate" again, and
  never a phrase found merely sitting inside a longer, unrelated word. A short, safe
  word or two describing what was actually seen travels with the label, drawn only from
  the module's own closed list of names - never a provider's raw wording, even when
  that wording happens to look harmless. The label clears by itself the moment the
  seat's next turn makes real progress.

  What you will notice: `agenttalk status` and `agenttalk supervisor` now agree, and
  both say `rate_limited(usage_limit window=five_hour)`, `rate_limited(throttled)` or
  `rate_limited(overloaded)` next to a seat's health, instead of just an unexplained
  "rate limited or outage". That flag is silent when the supervisor cannot confirm the
  seat healthy (shown down or unreachable instead), rather than repeating the seat's own
  overridden self-report as if it were still true. Both web consoles show "Usage limit",
  "Throttled" or "Overloaded" with their own wording and color, never the misleading
  "is capped" (with an allowance reset time that cause never supported) a throttle or an
  overload used to get - at any usage level, including a window that happens to read as
  fully used for an unrelated reason. Neither console shows a guessed recovery time
  beside the cause any more, for any reason: an allowance snapshot cannot be reliably
  tied to the exact moment a turn failed, so a seat's health now names only the cause
  (a usage limit and its window, a throttle, an overload, or the older generic wording)
  and never a "resets at" time derived from it: a capped seat's own card no longer shows
  a reset time at all, though each allowance window's own reading - its percentage, and
  its own reset time - stays exactly where it already was, in the usage windows panel;
  that is a fact about the window, not a promise about the seat, and is unaffected. A
  seat that is genuinely parked still shows its own wake time on its park card, exactly
  as before - that comes from the provider's own rejection, not from a capacity reading,
  and is unaffected too. A seat whose
  error text only happens to contain "generate", "iterate" or an unrelated phrase like
  "corporate limit exceeded" is never mislabeled this way. An unrecognized reason name
  (including one that happens to collide with a built-in JavaScript property name)
  always falls back to plain, generic wording, never to broken or missing text. Older
  health records with none of this detail still read exactly as before.

  What you need to do: nothing.

  Technical details: `src/agenttalk/wrapper/health.py`'s `WrapperHealthWriter.event`
  classifies a retryable `ADAPTER_ERROR` through `_classify_adapter_error`: the SAME
  structured proof the usage-limit park decision (#311) already trusts for a rejected
  `rate_limit_event` naming a known window (`usage_park.usage_limit_rejected_window`,
  never a second parser), then a narrow, word-bounded whole-phrase text match
  (`\bphrase\b`, never a bare substring), then the existing unclassified reason. That
  usage-limit proof, once seen, is carried on the writer instance for the rest of the
  turn, but only ever refines an ELIGIBLE PROVIDER failure - the terminal
  classification must already say so (`known_global_infra`), AND no local cause (a
  fired watchdog, a config-blocked turn, a failed bus write, a held gateway, a setup
  failure) may have actually decided the turn's fate instead; any of those still wins
  outright, exactly as before this feature existed (`usage_park.local_cause_present`,
  shared with the usage-limit park feature's own identical eligibility gate). It also
  only wins once revalidated against the complete current stream
  (`sig["usage_stream"]`, the same running fold `usage_park.note_stream_event` builds
  turn-long and the park decision's own `fact_from_stream` already reads): a later
  terminal result whose `is_error` comes back exactly `False` vetoes it, and an
  incomplete stream (no terminal result read at all) decides nothing either way. A
  terminal HTTP 429/`rate_limit_error` or
  529/`overloaded_error` is classified separately in `classify_failure`'s
  `_infra_reason`, reading the wrapper loop's own already-extracted
  `sig["structured_errors"]` facts (no second parser); its detail is built only from the
  fixed status/subtype constants the reason already matched against, never the raw
  provider value, even when that value is itself token-shaped. `wrapper/run.py`'s
  `_structured_infra_summary` (the upstream classification boundary) now also recognizes
  these two exact subtypes on their own, with no numeric HTTP status required, reusing
  the same `usage_park.SUBTYPE_THROTTLED`/`SUBTYPE_OVERLOADED` constants rather than a
  second vocabulary - previously such a result fell through every branch to the
  unhelpful generic `errored_ambiguous`/`ambiguous_failure`. `note_stream_event` is now
  folded regardless of whether the separate usage-limit-park feature is on, since
  health's own retained-evidence validation needs it either way; the park feature's own
  decision of whether to actually surface a park is unaffected. The health schema
  (`src/agenttalk/health.py`) gains one new optional field, `reason_detail`, validated
  through the exact same closed-vocabulary rule as `reason_code` (`safe_token`, renamed
  from a private helper so both modules share it) - never free text, and simply absent
  on an older record. `supervisor.py`'s `_assessment_health` now forwards `reason_detail`
  into its own projection, so `cli.py`'s shared `_rate_limit_reason_flag` (shown by both
  `status` and `supervisor`, and suppressed by both under the same rule
  `_health_column` already uses for an unconfirmed-healthy seat) shows the identical
  window on both commands.

  Three full rounds tried to give the consoles a seat-wide recovery time derived from
  capacity snapshots, and each round found a new way it could be wrong: an allowance
  reset shown for a plain provider hiccup; a weekly limit borrowing the five-hour
  window's reset; a five-hour reset shown while an ALSO-exhausted weekly window still
  blocked the seat; a missing or unknown-utilization window dropping silently out of the
  calculation; a capacity reading taken before the failure, or from a different
  provider, accepted as if it proved anything about this one. A capacity snapshot is
  read on its own cadence, independent of any one failed turn, and cannot be reliably
  tied back to the exact moment and provider a rejection happened - so this release does
  not attempt it at all: a seat's health names the cause only (a usage limit and its
  window, a throttle, an overload, or the existing generic wording) and never a derived
  recovery time. A seat that is genuinely parked still shows its own wake time on its
  park card, unchanged - that time comes from the usage-limit park marker, built from
  the provider's own rejection, never from a capacity reading, and that path is not
  touched by any of this. Separately, an unrecognized reason name that collides with a
  built-in JavaScript property name (`constructor`, `toString`, ...) no longer finds that
  inherited value instead of falling back to the generic wording (a plain-object lookup
  now checked with `hasOwn` first).

  Tests in `tests/test_wrapper_health_rate_limit.py` (ordinary words give no reason, the
  structured usage-limit/throttled/overloaded reasons, the narrowed whole-word fallback
  beside its near-misses, an unrecognized subtype never reaches the stored detail, the
  usage-limit proof survives a later terminal error in the same turn but not into the
  next turn nor past a later genuine success or an incomplete stream, the SAME local-cause
  veto the usage-limit park feature uses (a fired watchdog, a config-blocked turn, a
  failed bus write, a held gateway, a setup failure) also vetoes this retained evidence,
  and only an eligible provider failure is ever refined, the excerpt carries no private
  text, the label clears on the next success, an older record with no `reason_detail`
  still reads), `tests/test_usage_park_drive.py` (a terminal result naming the subtype
  alone, with no numeric status, reaches the right reason through the real adapter and
  drive; a later success after an earlier rejection no longer leaves the health record
  claiming the limit), `tests/test_usage_park_supervisor_command.py` (the window detail
  reaches the supervisor projection; the flag is suppressed when the supervisor cannot
  confirm the seat healthy, on both commands), `tests/test_usage_park_rules.py` (the
  provider-rejection proof still combines every exhausted window and takes the latest
  reset, including the unknown-reset veto), `tests/console2_view.test.mjs` (every reason -
  including `usage_limit_rejected` - shows no recovery time, ever, even if a stray
  recovery field is still present on the data; throttled/overloaded get their own
  state/title; an unrecognized reason - including one that collides with an inherited
  JavaScript property - falls back cleanly; the "also happening" list still carries a
  throttled/overloaded row under its own state) and `tests/console_usage_park.test.mjs`
  (the park card's own wake time is unaffected).

- **A seat that is only out of its usage allowance no longer loses its working
  context (#317).** When a wrapped Claude seat's account ran out of allowance,
  every refused retry was counted the same as a sign that the seat's CLI
  session itself had gone bad. After two such refusals in a row the wrapper
  gave up trying to continue that session and started a brand new one - even
  though nothing was actually wrong with it, and even on the quiet periodic
  check-ins a seat runs between messages. Seen on a second team's account
  overnight: a weekly limit refused five seats for about two hours, and at
  least one of them lost its session as a result. Running out of allowance
  says nothing about whether a session still works.

  What you will notice: before this, a seat stuck behind a usage limit could
  start a fresh session and lose whatever it had been working on, even though
  the limit was the only problem. Now, a refusal the seat's own response
  proves was a usage limit (the same proof the "park instead of retry"
  behaviour above uses) never counts toward giving up on the session - whether
  or not that park-instead-of-retry behaviour is turned on. A genuinely broken
  session is still detected and recovered from exactly as before.

  What you need to do: nothing.

  Technical details: `resume_failure_is_session_attributable` in
  `src/agenttalk/wrapper/session.py` takes a new `usage_limit_proven` flag,
  checked before the existing class/text checks (a resume refused while an
  account is over its limit can make the provider's own wording read exactly
  like a broken session, so the text alone is not trustworthy evidence here).
  `src/agenttalk/wrapper/run.py` computes this flag from
  `usage_park.fact_from_stream` at both places that decide whether to give up
  on a session (the normal per-message turn and the lead-loop's own periodic
  turn, which never tracked this evidence at all); the per-message turn's own
  tracking is no longer gated behind the park switch, since this evidence must
  exist whether or not parking itself is enabled. Tests in
  `tests/test_wrapper_loop.py` replay a real captured usage-limit refusal
  (including a variant whose wording is deliberately adversarial - written to
  also look like a broken session) through five refused attempts on both
  turn kinds and both switch positions, and confirm the session id, resume
  state and failure count never move; the existing tests proving a genuinely
  broken session still gives up after two failures are unchanged.

- **A rare, one-off test failure has a confirmed, reproducible source (#313).**
  One test that compares what the wrapper leaves on disk after a launch
  failure once reported a file as different from what an earlier version of
  the code had left. A first look at this guessed a machine timing issue; a
  second, more careful look - and an independent cold review - instead
  confirmed a reproducible defect in the test itself: one of that file's
  values is a random ID generated fresh on every run, and the test's own way
  of hiding that randomness before comparing missed one specific shape that
  ID can take (purely digits, no letters at all, which happens about once
  every 280 runs) - a correctly-written file could still be reported as
  wrong, for a reason that had nothing to do with timing. What exactly
  happened on the one historical run that first reported this is not, and
  cannot now be, proven (its own captured contents were not kept) - what is
  proven is that this defect reliably produces that exact same failure
  shape, on demand, on every supported Python version.

  What you will notice: nothing in the product itself in ordinary use - the
  random ID is now always recognised and hidden before comparing, whatever
  digits and letters it happens to contain, but only when it is actually
  well-formed; a corrupted or missing value of that same field still
  reliably fails the comparison, now however that corruption actually
  reaches the file - not only when it arrives through the one function that
  validates its own input. One internal safeguard
  did change: the function that first records a fresh attempt now refuses a
  malformed ID outright rather than writing it, so a bad value can never
  reach disk in the first place - this can only be reached by deliberately
  forcing a bad value in a test; the one real caller always generates a
  well-formed one.

  What you need to do: nothing.

  Technical details: `tests/golden_off_scenarios.py` (`_decoded`: the
  `last_attempt_id` field is now masked by its KEY, the same way the
  existing `agenttalk_version` field already is, instead of relying on a
  regex that required at least one letter in the matched text - and only
  when the value fully matches the one real shape this field can take,
  exactly twelve lowercase hex characters, so an empty, short or otherwise
  malformed value is never masked away). A first version of this fix (now
  removed, along with its own test) added a fixed pause before reading files
  back, on the theory that the file was taking a moment to become visible; a
  cold read (codex-agenttalk-reviewer-1) showed that theory was not
  supported - the comparison function reported the same text for "file
  missing" and "file present but different," so the original evidence could
  not actually tell the two apart - and reproduced the digit-only-ID defect
  directly, on both Python versions, every time. A delta read on the first
  fix for this defect then found it had its own gap (every string under that
  key was masked, not only a well-formed one), closed in this same change.
  The comparison function now says "missing," "unexpected," or "contents
  differ" instead of one ambiguous phrase for all three, in
  `tests/test_turn_events_off_golden.py` (`_differences`). Tests there cover
  a well-formed all-digit ID, a mixed one and an all-zero one, an empty,
  short and non-hex (malformed) one, and confirm a genuinely missing record
  or an altered retry count still correctly fail.

  A final delta read (codex-agenttalk-reviewer-1) found one more case the
  format check alone could not close: a value that is literally this
  module's own placeholder text is, by definition, not well-formed, so it is
  left unmasked just like any other malformed value - and an unmasked value
  that happens to BE the placeholder text then reads identically to a
  genuinely valid, masked one, so that one specific corruption still passed
  as unchanged. No real run can ever produce that exact text, so this is
  recast rather than a third round on the same test file: `Store`'s own
  function for recording a fresh attempt (`record_attempt_start`) now
  validates the raw ID itself, before it is ever written to disk, so a
  malformed value - including that placeholder text - can never reach the
  file this test reads, through that one function, in the first place.

  A cold read of the recast (codex-agenttalk-developer-4) found that claim
  overreached: the function above protects its own INPUT argument, a
  different boundary than the one the comparison actually reads - whatever
  ends up durably written to the file, however it got there (a serialization
  bug, a future write path that never calls this function, a hand-edited
  file). Proven by leaving a genuinely valid, already-accepted ID in place
  and corrupting only the data handed to the real write afterward, to the
  placeholder text itself: the comparison was empty again, on both Python
  versions - the exact same collision, reopened through the one boundary the
  input guard does not reach. Fixed in the test file's own comparison, which
  is what actually needed to close this: an invalid value is no longer left
  unmasked exactly as captured - it is wrapped in a marker that cannot equal
  this module's own placeholder (or any other value this module ever masks
  a valid ID into), so every invalid shape, not only this one collision,
  reliably fails the comparison no matter how it reached the file.

- **A refused work order (or any other tracked send) no longer prints
  anything that looks like proof it went out (#297).** `agenttalk task`
  (and every other command that mints a correlation id - `send`, `propose`,
  `reply`, `escalate`) used to print `(auto request_id: tk-...)` even when
  the send was then refused for a bad `work_item` or `stage` - for example
  `--meta work_item=release-0.96.0` (a dot is not allowed) or `--meta
  stage=review` (not one of the six real stages). The printed id looked
  exactly like a successful send, the refusal text that followed was easy
  to miss, and the exit code was lost the moment the output went through a
  pipe. This cost real time three times on this project's own bus.

  What you will notice: before this, a refused send could still show you an
  id to wait on or echo, with nothing sent at all. Now, a refused send
  prints no id and nothing else that could be mistaken for one - only the
  refusal, naming the value it refused and what is accepted (for
  `work_item`, a corrected example: `work_item "release-0.96.0" is not
  allowed: use lowercase letters, digits and dashes, for example
  "release-0-96-0"`). A refused value is also always shown on one line, even
  if it contains a line break or other unusual characters, so it can never
  be made to print anything that looks like a second, unrelated line of
  output. A value forced with `--force` past an outdated recipient is
  announced only once the send has actually happened, never before. A valid
  send still prints its id, but only once the message has actually been
  written. `agenttalk broadcast` to a whole group now also refuses a bad
  `work_item`/`stage` before contacting anyone, the same as every other
  send - previously it only found out partway through, after already
  committing to the attempt. An `agenttalk send` that warns you about an
  unrelated open decision you still owe the recipient now only ever says so
  once that send has actually gone through - a refused or failed send used
  to print that warning's own text claiming it "was still sent" regardless.
  A group-wide `task` dispatch past an outdated recipient, and an escalation
  that falls back to routing through the lead, likewise only announce what
  they are about to do once nothing else about the send can still refuse it,
  no matter which later check in the same command is the one that ends up
  refusing it.

  One case took a second look to get right: a fan-out to a group that fails
  to reach anyone at all (for an unrelated reason, after metadata already
  passed) used to still report a freshly made-up batch id in its
  machine-readable output, alongside an empty delivered list - indistinguishable
  from a real, resumable id. That id is now left out (`null`) when nothing was
  actually delivered. A fan-out that reaches at least one recipient before
  failing still reports its real id, because that one genuinely can be
  resumed with `--resume`. A `request-restart` still prints its own tracking
  id, after its own record is written; this change does not touch it.

  What you need to do: nothing, other than reading the refusal text itself
  if you see one - it now tells you exactly what to change.

  Technical details: `src/agenttalk/work_tags.py` (`validate_field_formats`,
  extracted from `normalize`'s own per-field pass so a caller can run the
  identical check before anything else happens; `value`'s `work_item`/
  `stage` messages now name the refused value and, for `work_item`, a
  corrected example via the new `_work_item_suggestion`; the refused value
  itself is now rendered through the new `_quoted` (JSON-string encoding),
  so an embedded newline or control character can never split the
  diagnostic, or anything else, into more than one line). `src/agenttalk/
  cli.py` (`_refuse_bad_work_tags` runs this check, and returns exit 2 with
  no output, before a request id is ever minted, in `send`, `propose`,
  `task`, `reply`, `escalate` and `broadcast`; `_maybe_autogen_request_id`
  no longer prints - it only mints, returning the id for the caller to
  print via the new `_print_autogen_request_id`).

  This last round replaced per-command reordering of the four commands that
  had a notice or an id at risk with shared handling for those four:
  `_after_durable_write(written, id_value=None, *notices)` prints each
  notice and returns the id unchanged only when its caller tells it `written`
  is True (at least one copy of THIS send actually reached durable storage),
  else prints nothing and returns `None`. This is shared code for a
  recurring shape, not a boundary the function enforces by itself - it
  trusts the boolean it is given; each of the four callers computes that
  boolean from its own real outcome (did the write raise, is the fan-out's
  delivered list non-empty) before calling it. Applied to: `send` (the
  owed-decision notice), `task` (the `--force` compatibility notice),
  `broadcast` (the `--force` compatibility notice and the batch id, for both
  a fresh send and `--resume`), and `escalate` (the no-liaison
  fallback-routing notice and the request_id line, now covering a LATER
  refusal - `--origin-request` without `--origin-id` - that a round-2 fix
  narrower than this rule had missed). Every other send-type command
  (`propose`, `reply`, `relay`'s two subcommands, `composing`, `progress`,
  `rescind`, `release`, `end`) never calls this helper at all - each already
  only reaches its id/notice prints through plain sequential code order
  after its own write, a different and already-sufficient guarantee: a write
  that fails propagates out and skips them, with nothing to gate.

  Tests in `tests/test_cli.py` and `tests/test_work_tags.py` cover a dotted
  `work_item` and an unknown `stage` each refusing with no output and no
  message written, across multiple commands including `broadcast`; a
  rejected value containing a newline proven unable to forge a second line
  of output; the `--force` and fallback-routing advisories proven absent
  from a refused send, including the later-refusal case above; a zero-delivery
  broadcast's JSON manifest proven to carry no id while a partial-delivery
  one keeps its real, resumable id; and one matrix test exercising a clean
  send, a format refusal, and an injected write failure across every
  send-type command this PR covers (`question`, `review-request`, `wake`,
  `propose`, `task`, `reply`, `escalate`, `relay operator-command`),
  confirming none of them can print an id ahead of a durable write. Every
  new regression test was shown failing against the prior code before its
  fix, then passing after.

  A cold read (codex-agenttalk-reviewer-1) confirmed the behavior above is
  correct in every path it probed, and found two things worth fixing on their
  own: this entry (and the code comment on `_after_durable_write`) had
  overstated what that shared function guarantees - corrected above to
  describe it as shared handling for the four commands that call it, not a
  boundary every send-type command passes through; and the matrix test's own
  success check only confirmed a non-error exit code and a stored-message
  count, not that the command actually printed the REAL id of the message it
  wrote - disabling every print call still passed all 24 cases. Both fixed:
  the success check now asserts the exact, real id against the stored
  message, in both plain output and `--quiet` (the two commands that always
  print a machine-readable correlation line - `escalate`, `relay
  operator-command` - keep doing so under `--quiet`; the rest suppress their
  bracketed advisory id line, as documented). The task `--force` help text
  is also corrected: it now says the notice follows a successful send,
  matching what the code has done since the previous round.

## [0.96.0] - 2026-10-03

**In short:** this release is mostly about being clear to people. Everything
a person reads (documentation, code comments and the text on screen) now
follows one plain-language guide, and the README and the new-user manual open
with a short summary in everyday words. Leads get a written routine: a regular
check-in, and a short handover note so that a restarted lead can carry on.
The "what needs you" panel now says whether the supervisor behind a warning is
running, folds a pile of old failed messages from one agent into one row
(still counted in full), and no longer shows an error when the server is busy
for a moment. Answered tasks no longer stay listed as open, and right after an
upgrade the lead can send work at once instead of waiting for every seat to
restart. The out-of-date PDF manual is gone, and slow automatic checks on
Windows get more time. If you already have agenttalk installed, refresh the
skills with `agenttalk install-skills --force` after a dry run, as described
below.

### Added

- **One plain-language voice for everything a person reads, not only release
  notes.** The write-for-humans skill taught agents to explain changes in plain
  words, but only in release notes, pull request descriptions, comments and
  status reports. Documentation, code comments and the text on screen were
  still written for programmers.

  Now one shared guide describes the same voice for every kind of text a
  person reads, each with its own length and shape:
  - release notes and similar texts work as before;
  - documentation (READMEs, guides, reference pages, the manual, specifications
    and design documents) opens with a short "In plain words" summary of what
    it is, who it is for and what you can do with it. Reference pages keep
    every exact name and option, explained the first time it appears, and a
    design or specification document may describe what is not built yet, as
    long as it is clearly labelled as a proposal;
  - code comments use plain words and say why, in one or two sentences; the
    longer story goes in the commit message or the pull request;
  - text on screen (labels, buttons, error messages) is as short as possible,
    says what you can do next and never blames you.
  Messages between agents stay short and exact: only agents read them, and
  every extra word adds to what they must read, which counts against their
  usage.

  What you will notice: new and changed documents start with a plain summary,
  and new comments and on-screen text read more plainly. Existing documents
  are not rewritten just to change their voice.

  What you need to do: on a fresh install, `agenttalk install-skills` installs
  the guide with the other skills. On an existing install, a plain
  `agenttalk install-skills` is not enough: it leaves alone every skill file
  that differs from the new version, so the updated writing skills would not
  arrive. Preview with `agenttalk install-skills --dry-run --force`, back up
  any local edits you want to keep, then run `agenttalk install-skills --force`.

  Technical details: `src/agenttalk/skills/devkit/_shared/references/plain-language.md`
  (kinds A to D plus an out-of-scope rule for agent text). `write-docs` now
  also covers manuals, specifications and design documents, and its README
  contract opens with the summary; `write-for-humans` (kind A), `write-docs`
  and `review-docs` (kind B) and `craft-code` (kinds C and D) point to it; the
  routing index gains a row for interface text. `write-for-humans`' trigger is
  unchanged. Tests in `tests/test_install_skills.py`.

- **The lead skills now teach a regular check-in and a handover note (#276).**
  A lead on a long run had no written routine: what to look at and how often,
  what to write down so that a reset lead can carry on, and what to tell the
  person in charge. Each lead made up its own, and a reset could lose track of
  work in flight.

  Now both lead skills have a "Lead routine" section:
  - a check-in, for example every 30 minutes: read new messages, see which
    seats are alive or stuck, look at open threads, go through reviews and pull
    requests (merge only with a review that covers the exact head commit),
    check each seat's model budget and context with `agenttalk capacity` and
    the machine's free memory with the operating system's own check, curate
    knowledge, and check spend if the team has a paid model route. A step the
    team does not have is skipped;
  - a handover, for example every two hours and before any reset:
    `agenttalk checkpoint save` keeps what agenttalk can see, and a separate
    note of a few lines in the lead's own notes keeps the rest, under about 20
    lines in all. The checkpoint does not store that note;
  - ways to put both on a timer: a scheduled prompt in Claude Code, or an
    operating-system scheduled task for the Codex terminal CLI. The supervised
    lead loop is a separate safety sweep, not a timer for this routine;
  - what to report to the person in charge: only decisions and actions that
    need them, and money alarms.

  The task example in each lead skill now also shows the reply to ask for: a
  task response with `--meta status=done` next to its verdict. Without a
  closing status the task stays listed as open (part of #277).

  What you will notice: a lead that loads the updated skill keeps a steady
  check-in and leaves a handover note. The manual's "Lead-led team" section
  points to the routine.

  What you need to do: on an existing install, a plain
  `agenttalk install-skills` leaves a changed skill file alone. Preview with
  `agenttalk install-skills --dry-run --force`, back up any local edits you
  want to keep, then run `agenttalk install-skills --force`.

  Technical details: `src/agenttalk/skills/claude/agenttalk.lead.md` and
  `src/agenttalk/skills/codex/agenttalk-lead/SKILL.md` carry the same text,
  each in its own agent's command style; `docs/AGENTTALK-NEW-USER-MANUAL.md`.
  Tests in `tests/test_install_skills.py` keep the two copies in step and check
  that every task-response example in the lead skills asks for a closing
  status.

- **The "what needs you" panel now says why a supervisor warning is still open,
  and folds a pile of old failed messages from one agent into one row (#273).**
  A process-tree hold used to show no context about the supervisor that
  raised it; a long-running project could also build up dozens of old,
  individually-listed failed messages from the same agent, crowding out
  anything newer. Neither case is ever hidden, moved, or left uncounted —
  only shown differently.

  What you will notice: a process-tree hold now also says "Supervisor
  running", "Supervisor not running", or "Supervisor state unknown" — a plain
  fact, never a reason the warning is less urgent. A dead supervisor is never
  treated as proof its processes also stopped. Old failed messages (7+ days)
  from one agent collapse into a single row naming the exact count and the
  `agenttalk dead-letter`/`agenttalk attention defer` commands to reach any of
  them; an exact "N more" always makes up the difference. If there are more
  agents with old messages than the panel can list, the rest collapse into one
  further row with the true total — never dropped, never an empty summary.
  The "N open" count at the top of the panel now always reflects every active
  item, never just the number of rows shown.

  What you need to do: nothing. No new disposition, suppression, or clearance
  is added — a process-tree hold still clears only via the existing
  `agenttalk supervise --reset-process-tree-ownership`, and a dead letter
  still clears only via its own `resolve`/`defer`, one at a time.

  Technical details: `attention.py`'s `source_hash` and `cli.py`'s reset
  admission comparison are byte-for-byte unchanged (no new fingerprint).
  Grouping is WEB-DISPLAY-ONLY: `attention.py`'s `dead_letter_items()` and its
  `dedupe_key` are exactly what they are on an unmodified install, so
  `agenttalk attention` (CLI) and `/api/risk-register` are always ungrouped.
  `web.py`'s new `_group_dead_letters_for_display()` groups qualifying
  (known age ≥ 604800s) letters by agent only inside the `/api/attention`
  response, after dispositions, via an explicit typed `group` field on the
  wire entry (never a naming scheme that could collide with an agent
  literally named `group`) — bounding the member preview (5) and the number
  of agent groups shown (20, then one overflow row), with complete,
  individually-bounded CLI command lines. `process_tree_hold_items()` gains
  an optional `supervisor_state` context parameter (never a
  `source_hash`/ident_content input) computed by the new
  `supervisor_state_label()` helper. `web.py` exposes a new `active_count`
  field (pre-grouping) on `/api/attention`; both consoles use it — read
  straight from the server, not computed from what is displayed — instead of
  the displayed row count for their "needs a person" tally. See
  `docs/DESIGN-attention-history.md` for the full contract. Tests in
  `tests/test_attention.py`, `tests/test_web.py`, `tests/test_supervisor.py`
  and the `console2_needs_you`/`console_runtime_smoke` Node suites.

### Changed

- **The README and the new-user manual now open in plain words.** Both start
  with a short "In plain words" summary of what agenttalk is, who it is for
  and how to begin, and their first steps (what it is, how to install, the
  first commands) are rewritten in everyday language. Every command, flag and
  version stays exact. A few statements that were no longer true are corrected:
  - the manual told new users to install v0.74.0 and called v0.74.0 its
    current baseline; it now pins v0.95.0, like the README, and says honestly
    which chapters were checked against it;
  - the README said agenttalk makes no network calls ("no egress"). The bus
    still makes none, but some optional tools do. The README now lists its
    built-in network integrations, each marked default or opt-in: the
    managed model gateway's OVH endpoint; `dev-gate`'s dependency and
    test-tool installs from PyPI, its live Semgrep rule sets and the PyPI
    advisory database; and the assurance tool's OSV, pip-audit and remote
    Semgrep, which its scan profile must allow. The assurance tool's
    release-profile build is not gated by `network_allowed`: it can
    download its build backend even when `network_allowed` allows nothing;
  - the README and the manual said everything agenttalk records is in the
    project. The coordination store is, but signing keys, backups, the
    supervisor's wrapper logs, the gateway's secrets and spend ledger, and a
    Codex settings block live in per-user folders by default. The README
    now lists them and says that `agenttalk backup` does not include them;
  - the README described the gateway as reaching "the provider you
    configure" and called it a "multi-agent process gateway". It is the
    managed model gateway, pinned in code to OVH AI Endpoints with the
    Qwen3.8-27B model, and it refuses any other address or model;
  - the README said `--claude-only` and `--codex-only` install "just one
    side". They choose only which side gets the bus commands; the devkit
    still goes to both sides unless you add `--no-devkit`.

  The install steps also now say how to upgrade an existing install. What
  you need to do: nothing.

  Technical details: `README.md` and `docs/AGENTTALK-NEW-USER-MANUAL.md`
  (opening, chapter 3 and chapter 6); tests in `tests/test_docs_plain_voice.py`.

- **The v2 console's on-screen text is now in plain words.** A copy pass
  applied the new plain-language guide (kind D) to every label, button,
  heading, empty state, error message and tooltip in the v2 console. A few
  messages used roundabout or technical phrasing - an empty work board said
  "No active or recently done work items" instead of saying plainly what that
  meant, and the "what needs you" panel's failure text named internal
  mechanics ("the attention feed", "the attention read") a reader has no
  reason to know about. Agent names, ids and numbers are unchanged; where a
  message was unclear only because the underlying state itself is unclear,
  it was left as is (listed in the pull request) rather than guessed at.
  What you will notice: the empty board now says, for example, "No tracked
  work in progress, and nothing finished in the last 7 days"; a board that cannot
  load fully says "Cards can't be shown right now; the board keeps trying";
  a truncated board says "Not all cards fit: 12 are not shown"; and the
  "what needs you" panel's failure and stale-read text no longer name the
  feed/read mechanism. What you need to do: nothing - every message's
  meaning is unchanged, only the wording. Technical details:
  `src/agenttalk/web_static/console2.js` and `console2-model.js`; the full
  before/after table is in the pull request. Tests: updated copy assertions
  in `tests/console2_board_app.test.mjs`.

### Removed

- **The PDF copy of the new-user manual (#260).** It was made once, for
  version 0.74.0, and could not be rebuilt, so it had fallen about twenty
  versions behind the Markdown manual without saying so. It is no longer in
  the repository or in the source package. Read
  `docs/AGENTTALK-NEW-USER-MANUAL.md` instead.

  Technical details: removed from the `pyproject.toml` sdist include list. The
  `dev-gate` package check (`dev-gate.json` and `src/agenttalk/dev_gate.py`,
  `required_sdist_paths`) now requires the Markdown manual in the source
  package instead of the PDF.

### Fixed

- **More room for slow Windows CI checks, and a discovery timeout no longer
  crashes the scan (#282, #283).** The former two-second Git privacy timeout
  is a likely cause of the intermittent refusals seen since 2026-10-01;
  the logs do not prove it. Privacy checks now allow 15 seconds. The matching
  increases for discovery, work-board Git probes and checkpoint bus scans
  are preventive. Privacy checks still refuse untrustworthy results, without
  retries.
  - If Git times out while discovery reads `.gitmodules`, the scan now reports
    `parse_failed` and an incomplete fingerprint instead of crashing while
    formatting the exception. Its diagnostic omits local paths and command
    details. A regression test exercises a real subprocess timeout.
  - The privacy timeout test checks that the bound is passed and only one Git
    call occurs. The CLI integrity test checks scan success before opening
    its index, including stderr when setup fails.
  - The overlapping coverage-scan test waits for an explicit completion signal
    before releasing the older scan. Its waits share one checked 60-second
    outer deadline, replacing competing release and completion timeouts.

- **Answered tasks stop looking unfinished.** Previously, replies that gave a
  verdict without a separate completion status left conversations open. They
  now count as answers, including older replies; an explicit in-progress status
  still keeps the task open. A reply with neither field warns how to close it.
  Resolving a dead letter also answers its earlier warning notices, and repeating
  a completed resolution makes no further changes. No cleanup command is needed
  for answered tasks. Technical details: #277; warnings go to stderr only.

- **The "what needs you" panel no longer flashes an error when the server is
  briefly busy (#267).** A server under heavy load can answer a request for
  this panel with `503 busy` for a moment, asking the console to try again
  shortly - the panel used to treat that exactly like a real failure, showing
  "Can't read what needs you. The attention feed failed." even though the
  server was about to have a real answer within seconds. Now a busy reply
  quietly waits out the server's requested delay and tries again, keeping
  whatever was already on screen; only after several busy replies in a row
  (capped at 3) does it show the real failure message, so a genuine failure
  is still never hidden. What you will notice: brief server-busy moments no
  longer show up as an error in this panel. Technical details:
  `src/agenttalk/web_static/console2.js` (`fetchAttention`, `getJson`,
  `busyRetryAfterSeconds`). Tests: `tests/console2_data.test.mjs`.

- **Four rules in the new plain-language guide no longer pull in different
  directions (#269).** The shared guide added above left a few rules that
  contradicted each other or created needless review findings:
  - tutorials, how-tos and quickstarts were told to open with both the plain
    summary and a runnable example. Now the summary comes first, then the
    example;
  - a documentation review could flag a missing summary on an old document
    that nobody changed. Now that finding is raised for new or changed
    documents, and whenever someone asks for a review of a document's voice,
    prose or audience, but not for a document met only in passing;
  - "technical detail last" read as a rule for every kind of text. It now
    applies to release notes and similar texts; documentation keeps exact
    details in place, and comments and on-screen text keep only what the
    reader needs;
  - a task that only changes code comments might not have found the comment
    rules. The coding skill now names comment-only edits, and the routing
    index tells code comments apart from issue, PR and review comments.

  What you need to do: on an existing install, preview with
  `agenttalk install-skills --dry-run --force`, back up any local edits you
  want to keep, then run `agenttalk install-skills --force`. A fresh install
  needs only `agenttalk install-skills`.

  Technical details: `write-docs`, `review-docs`, `craft-code` and
  `write-for-humans` skills, and `_shared/references/plain-language.md` and
  `routing.md`; tests in `tests/test_install_skills.py`.

- **Work orders no longer stall after an upgrade (#185, #201).**
  Before, `agenttalk task` refused to send a work order as long as ANY
  other seat in the roster was running an older build than the sender -
  so after every release, the lead had to wait for the whole fleet to
  relaunch (or force every work order) before it could dispatch anything.
  The version check is also now aimed at the ONE seat that actually
  receives the message: a stale seat that is not the recipient no longer
  blocks the dispatch. Now the check compares the recipient against the
  version that first understood `task` work orders (0.88.0) - a fixed
  floor, not the sender's own version. `broadcast --kind task` is the
  same: only the seats that receive a copy are checked. What you will
  notice: after an upgrade the lead can immediately dispatch work to any
  seat on 0.88.0 or newer, no matter how new the lead itself is, and
  `--force` is no longer the default for right after a release.

## [0.95.0] - 2026-10-01

**In short:** the console server no longer keeps using more and more memory
while its web page is open — we found why and fixed it, and watched it stay
steady for ten minutes under real use. Finished work can now move itself to
"Done" on the board automatically, checked against the real history in git,
instead of needing someone to update it by hand. The automatic checks that
run on every change now finish faster on two of our three platforms, with
the slower one left untouched until it is verified safe there too. Agents
also get a safety limit on how many times they restart in a row, so a
broken one stops trying and asks for help instead of looping forever.
A new skill teaches agents to write for people rather than for programmers:
in release notes, pull request descriptions, comments and status reports,
agents that use it explain in plain words what changed, why it matters and
what you will notice, and keep the technical details for the end. A few smaller problems were fixed too, including flaky automatic checks
and a too-bright colour theme.

### Added

- **A new skill that teaches agents to write for people, not for programmers.**
  Release notes, pull request descriptions and comments were written for
  developers: short, dense and full of file names and jargon. Someone who does
  not program could not tell what had changed or why it mattered.

  The new `write-for-humans` skill teaches every agent to write for that reader:
  - first say what changed, then why it matters, then what you will notice
    ("before this ... now ..."), then what you need to do;
  - use simple words, and explain any unavoidable technical term the first
    time, in words that are true for this particular case. There is no fixed
    list of replacement words, because the same plain words can be true in one
    case and false in the next; three worked examples show the method instead;
  - keep every fact, and move file names, commit IDs and test names to a short
    "Technical details" section at the end;
  - but never publish anything sensitive (passwords, keys, private or customer
    data, internal-only addresses): remove it or summarise it safely, even in
    the technical details.

  It comes with templates for release notes, pull request descriptions, review
  comments (which keep the review's own format and severity tag) and status
  reports, plus a checklist to run before posting. When it is used inside
  another skill's work, such as a review, that skill's evidence rules still
  apply.

  What you will notice: agents that write for you should start explaining
  their work in plain language, at greater length. Nothing to do: the skill is
  installed with the others by `agenttalk install-skills`.

  Technical details: `src/agenttalk/skills/devkit/write-for-humans/SKILL.md`.
  It is linked from the `write-docs` skill, the shared skill routing index,
  both lead skills (step 7, which also carries the three core rules for a
  `--no-devkit` install) and the user manual's skill table. Before-and-after
  samples are in `docs/examples/write-for-humans-samples.md`, which ships in the
  source distribution.

- **Work board: a Done lane from lead-run, Git-verified merge facts (#207).**
  The reducer could already place Done from integration evidence, but nothing
  supplied it. The new `agenttalk board verify-merges [--dry-run] [--json]`
  runs outside the web server. For every current (work item, candidate) pair,
  it checks ancestry against the approved target refs of an operator-approved
  local checkout (`work_repos` in the project config).
  - It uses only `rev-parse`, `merge-base --is-ancestor` and `cat-file`, with
    a hardened environment and a 2 second timeout per probe.
  - Ambiguous refs, symlinked or escaping paths, shallow history and missing
    objects give no fact (Unknown), never Done.
  - It writes a bounded, schema-versioned `state/work-board-facts.json`
    atomically, under a store lock, bound to the store session.
  - Only one run at a time: a second run is refused. A run also refuses to
    publish after a store reset, and never overwrites a facts file of an
    unsupported schema.

  The snapshot worker only reads that file and never runs Git:
  - a missing, malformed or oversize file, or any other fault in this optional
    evidence, gives no facts and a visible warning, never a missing board;
  - a fact older than `integration_facts_max_age_seconds` (default 24 h), or
    future-dated, never makes Done, and the card says "integration evidence
    stale (as of ...)";
  - a fact from a remapped alias or target is ignored;
  - a fact counts only for the item's current binding (its declared
    `work_repo`/`work_target`, else the current default), so proof from an
    earlier default or target is never reused. An explicitly empty declaration
    is invalid, never the default;
  - a section from another store session is ignored.

  This replaces the in-server cached observer of the work-board design
  (section 4) and supersedes draft #238. The lead skill now runs the command
  after every merge and on every lead tick. Cards also carry the item's
  declared `repo_binding`. See docs/WORK-BOARD-FEED.md.

- **Supervisor restart budget: a seat is never relaunched into a loop.**
  Backoff only slows relaunches down, and the readiness give-up stops only a
  seat that never becomes ready. So a seat that became ready and then crashed
  again was relaunched forever. Each seat now has a durable restart budget:
  at most `max_relaunches` (default 4) automatic relaunch attempts until the
  seat has been continuously healthy for `window_seconds` (default 3600),
  which refills it.
  - Every automatic relaunch attempt is charged, including one whose
    seed/preflight check fails or whose launch returns no process.
  - A manual `request-restart` relaunch and a launch-barrier refusal are not
    charged.
  - "Continuously healthy" means every poll in the window was green. Any
    other observation (for example an unreadable wrapper identity), or a gap
    between polls of more than 5 minutes (or three poll intervals, if
    longer), starts the window again. Time alone never refills the budget.

  When a relaunch is due and the budget is spent, the supervisor does not
  relaunch. It holds the seat in the new sticky `RESTART_BUDGET_EXHAUSTED`
  state and sends ONE escalation note to `notify_to`, naming the seat, the
  relaunch count and the window.
  - The note is marked delivered only after the send succeeds. A failed or
    unconfigured send is retried every `suspect_warn_interval_seconds`, which
    delays the note but never drops it.
  - A hold stays visible, and its escalation is still sent, while another
    hold (for example a process-ownership warning) decides the poll.

  Neither health nor time lifts the hold. It clears only on an audited
  request by the operator-facing liaison or sole lead:
  - `agenttalk request-restart --for <seat>` relaunches now; that relaunch is
    not charged to the budget;
  - the new `agenttalk request-restart --for <seat> --clear-restart-budget`
    re-arms the budget without killing or launching anything. It is applied
    even while a process-ownership guard blocks restarts, and it never
    removes a lead-loop stand-down or exit marker.

  The budget, the hold and the last clear's audit record are persisted in
  `supervisor-state.json`, so restarting the supervisor does not reset a
  crash loop. A clear is saved before its request marker is deleted. A
  damaged relaunch record counts as a spent budget until an audited clear
  replaces it. Set `restart_budget` globally or per agent in
  `supervisor.json`; out-of-range values fall back and cannot switch the
  budget off. Backoff, the readiness give-up (which keeps precedence) and
  the one-wrapper barrier are unchanged.

### Removed

- **spec-kitty support (operator decision, 2026-09-28).** The retired
  `agenttalk.sk-loop`/`agenttalk-sk-loop` skill is no longer bundled; the lead,
  listen, handoff, propose and send skills now state their split-work,
  ownership-boundary, review and no-second-state-machine invariants in
  positive, tool-neutral wording instead of naming spec-kitty. `/api/state`
  no longer emits a `spec_kitty` field, and the classic console drops the
  mission pill and the mission count in the health subtitle — the generic
  `mission`/`wp_id` thread-metadata display is unaffected; that stays as
  plain bus metadata. `kitty-specs/` and `.kittify/` are removed from the
  tree (git history keeps them), and the spec-kitty-specific lines are
  removed from `.gitignore`/`.gitattributes`/`.claudeignore`.

  **Existing-install migration.** `install-skills` detects a leftover
  installed `agenttalk.sk-loop.md` / `agenttalk-sk-loop/SKILL.md` at your
  install destinations and WARNS with the exact path and this migration
  recipe. It never deletes anything: an earlier round of this change did
  attempt an automatic byte-identical delete, but that turned out to have
  no cross-platform-safe definition of "byte-identical" (CRLF vs LF
  checkouts hash differently) and could not be made safe against a
  hash-to-unlink race or a linked directory component, so removal is a
  manual step:
  ```
  rm "<claude-commands-dir>/agenttalk.sk-loop.md"
  rm -r "<codex-skills-dir>/agenttalk-sk-loop"
  agenttalk install-skills --force
  ```

### Fixed

- **No more false "undelivered reply" alarm after a correctly answered work order (#258).**
  Before, if a seat answered a task with the CLI reply AND also left its
  automatic reply draft, the seat's next turn would raise a
  "stray reply draft" alarm flagged needs_operator — even though the reply
  had in fact landed and the leftover draft was a deliberate, already-traced
  record of a two-channel race (not a lost reply). Now that case raises no
  alarm at all; a genuinely lost reply — a draft with no such trace — still
  raises the alarm exactly once, unchanged. What you will notice: after
  answering a work order normally, the lead no longer gets a false
  needs_operator "stray draft" ping the next turn.

- **Work board Done lane: three residuals from the #247 review (#249).**
  - A partial negative is no longer shown as not integrated. When an item
    selects two targets and only one has a fresh negative result (the other
    timed out), the card now stays Unknown with "integration evidence
    incomplete". A negative now needs fresh evidence for every selected target.
  - `board verify-merges` no longer replaces a facts file that exceeds its
    512 KiB read bound, which dropped its other sections. The file is left
    untouched, and the command exits 2.
  - With no usable `work_repos` alias configured, a publishing run now refuses
    before publishing (exit 2) instead of writing an empty integration
    section.

- **`agenttalk serve`: a corrupt message file silently vanished data instead
  of surfacing the failure (regression from #246).** `_all_messages` wrapped
  its scan+validate call in a broad `except ValueError: return []`, meant
  only to preserve the pre-#246 "empty/unresolvable roster" contract - but
  `store._scan_messages_with_paths` deliberately re-raises
  `UnicodeDecodeError` (a `ValueError` subclass) for an invalid-UTF-8 message
  file, so the same catch also silently absorbed a genuine corrupt-file scan
  failure. `GET /api/messages` returned a successful, empty `200` instead of
  the pre-#246 `500`, and `/messages/<id>` / `GET /api/messages/<id>`
  (`_find_message`) returned a confident "message not found" `404` instead
  of the same pre-#246 `500`. Fixed by checking the EXPLICIT empty/
  unresolvable-roster condition up front (`store._known_roster(cfg)`, the
  same pure, disk-free check `validate_scanned_rows` itself makes) and
  letting every other exception from the scan propagate, exactly as before
  #246. `GET /api/lead-chat` is unaffected either way: `build_lead_chat` has
  always had its own, separate, pre-existing broad `except Exception`
  fail-safe (present identically before #246) that already degraded any
  failure - including a decode error - into a graceful `200` with
  `error: "lead_chat_unavailable"`; this is deliberate, unrelated design,
  not part of this regression, and this fix leaves it untouched.
  `_validated_for_state` was audited for the same pattern and has no added
  catch around its scan - it already propagated a decode error unchanged,
  matching pre-#246. Regression tests: `test_api_messages_scan_decode_
  failure_is_not_swallowed_into_empty_list`,
  `test_message_detail_routes_scan_decode_failure_is_not_swallowed_into_404`
  (both RED against the merged #246 code, GREEN after), plus
  `test_lead_chat_get_decode_failure_behavior_is_unchanged_by_246` pinning
  the lead-chat non-regression.

- **`agenttalk serve`: unbounded memory/thread growth under real browser
  traffic (#239).** `GET /api/attention` and `GET /api/lead-chat` each ran a
  full, uncached, O(store-size) rescan-and-validate of every message file on
  every single request (`web._validated_for_state` / `web._all_messages`),
  unlike `/api/state`, which already reads from the cached
  `SnapshotService`. `ThreadingHTTPServer` caps neither per-endpoint
  concurrency nor connection lifetime, so when requests for these two
  endpoints arrived faster than one scan completed, each one started its own
  fully redundant rescan on its own thread - and each thread retained its
  own scanned/validated copy of the store until it returned. A real browser
  (confirmed with headless Edge against the real console `/v2` page) fires
  these polls without waiting for a prior call to finish; a strictly
  sequential synthetic client never does, which is why this was invisible to
  earlier synthetic-load testing. Measured on a real-store copy: private
  bytes grew roughly 600 MB/min with handle and thread counts climbing in
  lockstep and never plateauing - consistent with the reported incident
  (~19 GB private / ~1.9 GB working set growth over about 70 minutes with a
  single browser tab open).
  - **Final design: bound concurrency, never share results.** Two earlier
    cuts tried sharing one scan's result across concurrent callers instead
    (a single-flight coalescer, later made "generation-gated" against
    publications) - both failed review: sharing validation let a follower
    inherit a stale signing/roster verdict, and even sharing just the raw
    scan let a follower miss a message published after the scan it joined
    had already enumerated the directory; the publication-generation signal
    that second cut relied on (the messages directory's `st_mtime_ns`) then
    turned out not to be reliable enough on Windows either (500 sequential
    publishes gave 406 unchanged consecutive timestamps), so even a
    corrected generation check could not be trusted. The shipped fix stops
    sharing results entirely: `_all_messages`, `_validated_for_state`, and
    the `/api/attention` route's `coordination_stall`/`supervisor` scans
    (which used to run their own independent, unbounded
    `store.valid_messages()` scan - the attention route now passes it the
    already-computed messages instead) all run under one bounded
    `threading.Semaphore` per store root (`web._SCAN_CONCURRENCY_LIMIT`,
    currently 2). Every caller still runs its own fresh scan with its own
    current context - so read-after-publication freshness and per-caller
    validation both hold BY CONSTRUCTION, with no sharing and no signal to
    get wrong - and concurrency is simply bounded rather than unbounded, so
    a real browser's overlapping requests wait briefly on a handler thread
    instead of each starting a fully redundant rescan.
  - **Bounding concurrency alone left the WAIT unbounded.** A real
    browser's arrivals can outpace the bound faster than scans drain on a
    large store (measured: one full scan of the real, ~217MB/19k-file
    store took a median of 1.7s warm, and up to 87s on a cold file-system
    cache), and an unbounded wait piled up as blocked-but-unfinished
    handler threads that `ThreadingMixIn`'s own reaper never collects (it
    only prunes threads that have already returned) - trading #239's
    unbounded MEMORY growth for unbounded HANDLE/THREAD growth instead
    (measured directly on a real 10-minute browser run: private memory
    flat at 334-386MB, but handles 218→775 and threads 12→122, steadily,
    with no plateau). Closed by bounding the wait itself: acquiring a scan
    slot now uses a short timeout (`web._SCAN_WAIT_TIMEOUT_SECONDS`,
    3 seconds); on timeout the route answers `503` with `Retry-After: 2`
    and a small JSON body (`{"error": "busy", "retry_after": 2}`,
    never cached - `Cache-Control: no-store` is already sent
    unconditionally) instead of blocking the handler thread indefinitely,
    so the thread finishes and thread/handle count is bounded by
    concurrency plus arrivals within the timeout window. The console's
    existing per-endpoint in-flight guard (`guarded()` in `console2.js`,
    pre-existing - verified, not added) already never starts a second
    fetch of an endpoint while one is outstanding, and its existing
    failed-read handling already keeps the last good data on screen with
    no special error treatment for a `503` versus any other failure - a
    real browser re-run confirms all three signals (private memory,
    handles, threads) now stay bounded for the full 10 minutes.
  - Added regression tests:
    `test_concurrent_attention_and_lead_chat_requests_bound_scan_concurrency`
    (an HTTP-level test against a real in-process server with a slowed,
    instrumented scanner - peak concurrent scans stay at or below the
    bound and every request completes; fails against unmodified
    `origin/master`, which has no bound of any kind);
    `test_scan_saturation_returns_503_busy_and_thread_count_recovers`
    (more concurrent requests than the bound get `503` within the timeout
    while the others succeed, and thread count returns to baseline
    afterward); `test_read_after_publication_is_never_missed`,
    `test_signing_enforcement_change_is_always_applied_fresh`, and
    `test_roster_change_is_always_applied_fresh` (event-synchronized, no
    sleep-and-hope races) pinning that a call starting after a publication
    or a signing/roster change always reflects it, while a call already in
    flight before the change legitimately keeps its own as-of-call-time
    answer. Two new client-side tests in `tests/console2_data.test.mjs`
    pin the existing (unmodified) `503`/in-flight-guard behavior.
  - **The bound itself had four leaks (final round).** A confirmation read
    found `ScanBusy` (the prior round's own 503-busy signal) escaping
    through four pre-existing "errors-as-data" broad catches instead of
    ever reaching the 503 mapping: (1) validation ran in a SEPARATE step
    AFTER the scan's permit was released, so it could itself run unbounded
    - a probe admitted 8 concurrent validators against a bound of 2;
    `_all_messages` and `_validated_for_state` now share ONE permit scope
    across scan + validation (`web._scan_and_validate_bounded`), with no
    nested acquisition; (2) `/api/attention`'s STUCK-agent enrichment
    swallowed a busy bound into a silently empty `items: []` 200 instead of
    a 503; (3) the escalation-answer POST (`/api/lead-chat` with
    `to_request`+`body`) had NO `ScanBusy` handling at all - only `do_GET`
    mapped it to 503, so a saturated bound on this path used to escape as
    an unhandled exception (a bare disconnect client-side); (4)
    `/api/threads` and `/api/risk-register` each degraded a busy bound into
    a 200 body (`threads_unavailable` / `partial: true`) with no
    `Retry-After`. Every broad catch on a path that can reach a scan helper
    now calls one shared guard (`web._reraise_busy`) as the first line of
    its `except Exception as e:` clause, re-raising `ScanBusy` past the
    catch instead of absorbing it - one exception, `_root_state`
    (`/api/state`'s per-root builder), intentionally keeps degrading a busy
    root to its own `errors` entry rather than 5xx-ing the whole multi-root
    aggregate over one root's saturated bound (the documented FR-005
    contract: a corrupt-or-busy root must never fail its siblings).
    `do_POST` now maps `ScanBusy` to the same 503 JSON `do_GET` does, via a
    shared `_send_scan_busy` helper. Added HTTP-level saturation tests for
    `/api/attention` (including the stuck-agent path,
    `test_attention_saturation_returns_503_even_on_the_stuck_agent_path`),
    `/api/threads`, `/api/risk-register`, `/api/lead-chat` (GET and the
    escalation-answer POST), and a dedicated
    `test_validation_stays_inside_the_scan_concurrency_bound`.

- **CI flake #223: comprehension tests no longer depend on a real `git
  check-ignore` succeeding within 2 seconds.** Two Windows dev-gate legs
  each hit one `VcsPrivacyRefused` error out of ~8.5k tests, on PRs that
  never touch comprehension. Root cause: `run_privacy_preflight` shells
  out to real `git` (rev-parse/ls-files/check-ignore), each call bounded
  by `privacy.GIT_TIMEOUT_SECONDS` (2s); on a loaded Windows runner that
  timeout can occasionally trip on scheduling delay alone, and
  `subprocess.TimeoutExpired` (a `SubprocessError`) is caught the same as
  a real git error, correctly producing a fail-closed "could not be
  trusted" refusal — the product behavior here was already correct. The
  flake was that the shared `comprehension_privacy` test fixture (used by
  nearly every comprehension test, not just the ones testing privacy
  itself) had no tolerance for that transient case. The fixture now
  retries the whole (idempotent, read-only) preflight up to 4 times,
  matched precisely to the "could not be trusted" refusal and to the "not
  inside a Git worktree" refusal that a timed-out first git call produces
  (safe only because the fixture has just run `git init` on that root), so a
  genuine, non-transient refusal (unignored content, already-tracked
  paths, ...) still fails on the first attempt, exactly as before. The
  dedicated privacy tests that exercise real refusals directly (never
  through this fixture) are unchanged. `GIT_TIMEOUT_SECONDS` itself is
  unchanged in this PR — worth a look on its own, see issue #223.

- Fix CI flake #226: `tests/test_console2_web.py`'s local-loopback request helpers
  now retry a transient connection abort/reset, bare or wrapped in `URLError`
  (observed as `WinError 10053` on Windows CI, and once locally), bounded and
  always on a fresh connection, never
  swallowing a persistent failure. Test harness only; every read-only, GET-only
  and CSP assertion is unchanged.

- Fix CI flake #229: the console2 real-browser check's DevTools startup wait was a
  fixed 200x150ms attempt budget (~30s), which starved out on a slow/loaded CI
  runner even though the browser process was still healthily starting. Startup
  (DevTools up, then a page target in `/json/list`) now shares ONE 90s budget;
  each request is bounded by its own abort signal, retries are paced, a browser
  exit fails immediately with its exit code and stderr, and a deadline failure
  keeps the stderr too. The fixture's accelerated age clock now starts on the
  first request, so a slow startup no longer skews the redraw checks, and the
  Python caller's subprocess timeout is 240s to fit the worst case. Test harness
  only; every scroll/focus/visibility/sabotage-detection assertion is unchanged.

- **Console v2 Paper theme toned down (operator feedback 2026-09-29: "EXTREMELY
  bright").** Paper used pure-white panels (`--panel` `#FFFFFF`, `--panel2`
  `#FBF9F4`) on a near-white `--bg` (`#F6F3EC`) - only Midnight had been styled
  and reviewed in the pitch slice; Paper just carried its variables. Surfaces
  are now warm, mid-light greiges a clear step apart: `--bg` `#E6E1D6`,
  `--panel` `#EFEBE2`, `--panel2` `#E9E4D9`, `--border` `#C9C0AC` (no pure
  white anywhere). `--dim` (`#6B655B` -> `#5C564C`) and the status colours
  `--ok`/`--warn`/`--bad`/`--info` (`#2E9F6B`/`#B7780A`/`#D2402F`/`#2F6FC9` ->
  `#21734E`/`#8B5B08`/`#B63627`/`#2A64B4`) are deepened so every text-on-panel
  pairing still clears WCAG AA (4.5:1; worst case 4.57:1, `ok` on `panel2`) on
  the new, less-bright surfaces - `--fg`, `--serif`, `--accent`,
  `--accent-ink` and the runtime badge colours are unchanged, already
  comfortably legible. Midnight, Synthwave and Terminal are untouched; no CSP
  or font changes. New `test_paper_text_tokens_meet_wcag_aa_contrast_on_their_backgrounds`
  covers Paper the same way Midnight was already covered.

- Fix #235: `tests/test_compact.py`'s "now, an hour ahead" reference
  (`keep_age_days=0.0` leaves nothing "young") was a module-level constant
  computed once at IMPORT time. When the file's tests ran more than an hour
  after pytest collected them, that frozen reference was already in the past
  and compaction archived nothing — 8 failures on a slow Windows xdist probe
  run (issue #235). It is now computed fresh at call time by every test that
  needs it. Test-only; every assertion is unchanged.

### CI

- **Dev gate: two pytest-xdist workers on Linux/macOS legs only (#232 probe
  recommendation (b); Windows stays serial).** `-n 2 --dist loadgroup` is
  added to the real pytest argv only when `AGENTTALK_DEV_GATE_POSIX_PARALLEL`
  is set - an env var, set only by `tests.yml`'s matrix expression
  (`matrix.os.id != 'windows'`), never by a runtime platform check inside
  `dev_gate.py` (which runs identically on every OS; only the committed
  `posix_parallel_args` list and whether the env var is set differ). The
  manifest floor pin and the evidence's positional argv-shape validator both
  enforce this as a checked fact, not just a declaration: a passing
  Linux/macOS leg's evidence must carry `posix_parallel_args`, and a passing
  Windows (or local) leg's evidence must NOT.

  A six-round probe (#232, `ci/probe-xdist-2`, not merged) measured Linux and
  macOS at a consistent ~1.8-2.4x pytest wall-time reduction with zero test
  failures across every round. Windows was not shipped: even after fixing a
  real pytest-xdist hook-ordering bug that had silently made grouping inert
  since the probe's round 2 (`tests/conftest.py`'s `xdist_group`-adding hook
  needs `@pytest.hookimpl(tryfirst=True)` to run before xdist's own worker-
  side nodeid-rewrite hook - carried over here, since it also matters for
  the Linux/macOS legs' own "pwsh"/"gateway-ports" groups), Windows's
  speedup shrank to 1.3-1.8x with 0 of 4 Python versions fully green (a
  PowerShell-host-startup timeout and a fixed-port gateway test both still
  contend for real, machine-wide resources under real parallel workers, and
  the serialized worker becomes the long pole). See #232 for the full
  round-by-round data and the three published lessons.

  **Kill signal, recorded here**: if merged Linux/macOS dev-gate runs
  regularly save less than ~20% of pytest wall time under production CI
  load, revert this change.

- **Windows CI capacity stopgap.** Master run 36571318073 (`e6b6421`) killed
  dev-gate windows/3.13's source pytest at the 5400s per-run cap with no
  failing test; a PR #231 serial run measured windows 3.11 and 3.12 source
  pytest at ~5750s each. Following the #197 precedent (`87c529a`): the pytest
  `timeout_seconds` cap is raised 5400 -> 7200 (`dev-gate.json`), and the
  Windows CI job ceiling 180 -> 270 minutes (two capped 120-min pytest runs
  plus ~30 min setup/other checks, within GitHub's 360-min job maximum);
  Linux/macOS stay at 90. This is a stopgap, not the real fix — that follows
  a per-test duration measurement.

## [0.94.0] - 2026-09-28

Theme: **a work board that moves itself, and seats that survive a busy store.**

### Added

- **Console v2 preview at `/v2` (pitch slice, step M1).** A second, read-only
  document route beside the classic `/dashboard`: shell, theme engine (Midnight
  styled; Paper, Synthwave and Terminal carry their variables), header with team
  chips, and the agent-name shortener (`claude-agenttalk-frontend-dev` shows as
  `fe-dev`). It serves three new allowlisted assets (`console2.css`,
  `console2-model.js`, `console2.js`) under the unchanged console
  Content-Security-Policy: system fonts, no inline style or script, bus content
  only through `textContent`. The classic console gains a "New console" link and
  `agenttalk dashboard` prints the `/v2` URL; `/` and `/dashboard` are unchanged.
  The preview polls the existing feeds (`/api/state`, `/api/attention`,
  `/api/lead-chat`, GET only) and derives, with node-tested pure functions,
  the greeting, the needs-you queue with evidence, stuck-vs-busy with the
  heartbeat/progress/last-message fallback, the roster with a "down" state,
  usage windows per runtime, and two separate offline banners ("can't reach the
  console server" vs "no agent has reported for over 5 minutes"). Keyboard focus
  stays put in the header and `?root=` selects the team (an unknown one is
  stated, never replaced). Plan and open items: `docs/STEP-CONSOLE-V2-PITCH.md`.

- **Health reads that are too old now say what they last reported.** A
  snapshot older than the TTL, or older than the heartbeat by more than the
  skew, still reads `state: unknown` with every existing field unchanged, and
  additionally carries `last_known_state`, `last_known_since`,
  `last_known_updated_at` and (when present) `last_known_progress_at`. Nothing
  else changes for status, doctor, the supervisor or the classic console; the
  v2 console uses the fields to tell a wedged silent turn from a healthy one.

- Add the pure work-board reducer: validated envelopes become work items placed by
  the design's precedence rows from explicit correlation only, with a counted legacy
  group. No bodies, subjects or message-ID order are used; unknown is never green.
  Adversarial hardening keeps needs-info HOLDs, follows explicit replacement chains,
  compares whole repository/check policies and degrades malformed or partial history
  to a per-item Unknown instead of a false Ready.

- Discover all compacted work evidence through the shared snapshot, caching validated
  facts across polls and keeping active state available while archive coverage builds or degrades.

- Share validated active envelopes across dashboard polls through a per-root
  worker snapshot, with generation checks and a cross-partition selected-work budget.

- Configure model vendors independently of CLI transport; freeze per-recipient
  vendor maps on work dispatches and link escalations to exact work items/cycles.

- Serve a bounded, read-only work-board feed from the shared snapshot worker, with
  exact item/cycle/revision checks and visible coverage, overflow and legacy groups.

- Extract the merged console v2 needs-you calculation into one shared projection
  (`console2-model.js`) so a future work-board view reads the exact same incident
  identity as the stream: escalation `source_refs` carry the validated item/cycle
  (never guessed), attention and lead-chat pending decisions dedupe by escalation
  ID, and Later/Wait defer local presentation only, never the underlying incident.

- **Read-only work board at `/v2#board`.** A second view in the same console v2 app,
  behind one router that also owns `#conversation` and a reserved `#review=<escalation-id>`
  (no UI yet). Its pure model (`console2-board-model.js`) projects `/api/work-board`
  cards on top of the shared B7 needs-you projection - never recomputed - showing
  title/reason, seats, configured model vendor or "unverified", explicit round or
  unknown, open/total obligations, approximate dispatch/activity ages and the
  evidence behind each placement; findings, cost and merge stay explicitly Unknown
  where the data does not prove them. Keyed cards are reconciled in place, keeping
  focus and scroll across redraws, with j/k/Escape selection and a read-only detail
  panel. Both route anchors are fixed, server-authored hash links, so switching
  views never disturbs `?root=`.

### Fixed

- Keep the fresh last-known-good dashboard view during snapshot scan races and
  schedule a bounded prompt retry; config mismatch and stale data still refuse.

- Recheck current task authority and reader compatibility when resuming a partial
  task broadcast; a prior dispatch no longer authorizes a demoted sender to resume.

- Keep wrapped seats alive through store lock contention (#154): the continuous loop
  retries only the contended step in place, before admission or, after a completed
  turn, for publication (one stable operation nonce) and finalization, never
  re-driving the turn, including on owed (admitted-dispatch) heads. Contention shows
  as `rate_limited_or_outage` / `store_lock_contention`, with one wrapper-log
  diagnostic per persistent episode. An owner that cannot re-enter a lock's guard
  to remove its own marker no longer waits on itself: the process removes exactly
  that marker on its next acquisition or sweep. Contention is never persisted as a
  permanent block, and no gate method raises anything new because of it:
  failed-delivery disposition, retry-exhaustion settlement, block writes and
  cursor-projection accounting keep their own internal retry and return state, but
  a contended outcome is left unpersisted, so the step is retried (in place in the
  continuous loop, on the next poll in a one-shot). Corruption, access denial, unsafe
  generation changes,
  lock-order inversions and a lost lease keep their existing handling and are
  never retried as contention.

- Isolate `wb.` gates from root checks and both gate-HOLD attention paths; refuse
  new board names in root requirements and warn about legacy contaminated lists.

## [0.93.0] - 2026-09-27

Theme: **challenge major work before it starts, and run acceptance on a pinned,
offline-checked tool registry.**

### Added

- Validate and inherit external work declarations, reserve publisher-owned vendor
  metadata, and align both lead skills with the finalized work-board contract.

- Validate work-item task flags and equivalent metadata, normalize correlated
  reply verdicts without inferring missing verdicts, and validate explicit
  build/review replacements. Align both lead skills with the work-item protocol.

- **`agenttalk.challenge` / `agenttalk-challenge` skill: challenge major work
  before it starts.** A requester sends a blind brief (outcome, trigger,
  size including the cost of doing nothing, constraints, pointers; never who
  asked or the preferred answer) to an independent challenger (not the
  proposer, planner or implementer; another vendor; a fresh context), who
  replies with a typed verdict: proceed, reshape, probe, replace, defer, stop
  or unassessed. Mandatory per initiative for major work (2+ work orders,
  ~2 agent-hours, format/schema/public-CLI/shipped-skill changes, new
  dependencies or data flows, money/security/irreversible steps, any
  operator idea, unknown size); a malformed, contaminated or late verdict
  counts as unassessed, never proceed; only the operator overrides a
  replace/defer/stop verdict. The lead, propose and listen skills now route
  through it (challenge meta on major dispatches, a Challenge section in
  major proposals, operator ideas challenged before they become work).
  A wrapped challenger is offered no reply-draft channel for a
  `challenge=true` question (a body-only draft cannot carry the verdict
  meta) and is prompted for the typed CLI verdict instead.

- Refuse acceptance command tokens that contain staged-pin locators; document
  environment approval for added toolchains/services and fresh approvals for
  descendants of amended coverage. Strengthen policy and file-race regressions.

- Bind protected acceptance coverage to the planned environment and each row's
  override. Permit safe identical-byte pin relocation without an amendment, and
  classify regular-file identity races as retryable preflight unavailability.

- Require exact LD2 approval for replacements within a protected acceptance
  registry entry's transitive definition. Fold preflight failures by row policy
  while keeping integrity, unsafe paths, stale bindings and offline violations
  mandatory. Avoid staged reads for explicit HOLD and repeated publication.

- Add isolated acceptance increment-2 strict registry/environment/proof record
  readers and bounded declarative-input validation. See
  `docs/STEP-ACCEPTANCE-INC2.md` for limits and retention decisions.
- Tighten increment-2 staged-input records with per-toolchain/service banner
  pins, explicit environment entry references, and expiring manifests for large
  distribution pins. Reject portable path collisions and additional reserved
  names; bound refusal diagnostics and verify file identity before reading.
- Add read-only `close acceptance preflight` to check staged distribution and
  declarative pins, snapshot expiry, exact environment/banner observations and
  offline proof. Report per-entry outcomes without fetching or launching tools,
  creating a close, or exposing private cache locators.
- Make preflight loopback classification consistent across Python versions,
  distinguish recipe evidence from external-denial requirements, report public
  pin references and accurate refusal/failure statuses, and stop distribution
  reads at the declared size plus one byte.
- Centralize acceptance schema dispatch with unknown-version refusal. Schema-4
  `close open --cache-root` freezes the registry, environment and bound staging
  report; `close acceptance attach` recomputes bound observation/proof evidence.
  Retain bounded declarative inputs while leaving distribution binaries pinned
  in the operator's cache. Private cache locators stay out of public snapshots.
- Re-evaluate schema-4 prerequisites at check and publication, hash distributions
  before the shared lock and recheck file identity inside it. Seal retained
  inputs, preserve them across recovery, and support schema-4 successors with
  protected registry requirements. Historical binaries remain digest-pinned,
  visibly not retained. Add a synthetic Java staging walkthrough.

### Changed

- Reduce acceptance Git process overhead with command-local metadata/history
  reuse, compatible batched queries, and copied session test repositories (#198).
  Live HEAD/dirty checks and retained-evidence validation remain in place.
  Disable automatic Git maintenance before template commits so repository
  copies cannot race with detached maintenance; limit CLI caching to `close`.

### Fixed

- Share one cache-root syntax check across acceptance preflight, close open and stored routes (including parent-traversal refusal), clarify renewal and template-path policy, document the example's expiry, and refuse missing ack bindings cleanly.

## [0.92.0] - 2026-09-25

Theme: **cooperative acceptance passes on `close`, and the OVH/Qwen
gateway stops re-sending model reasoning as input.**

### Added

- **Cooperative acceptance passes on `close` (#197).** A close can now
  freeze an acceptance plan, collect runner evidence bundles, require
  cold review, and hold the verdict at HOLD until the plan's rows pass and
  only then allow GO. It is opt-in: it runs only when a close is opened with
  `close open --acceptance-plan`. The bullets below are its increments.

- Order roster retirement after acceptance/config locking so release-barrier
  publication cannot deadlock against removal, retirement, rename or launch
  requests. Check store lock ranks before waiting and document lane contention.

- Extend acceptance publication serialization to gate APIs, knowledge appends,
  configuration and administrative config writers. Enforce acceptance-writer,
  close-ID, then config lock order; gate contention returns HOLD/conflict.

- Serialize all local close writers with acceptance GO discovery and durable
  publication. Strict history enumeration now HOLDs with
  `acceptance_audit_unavailable` on missing, unreadable or partial audit storage;
  diagnostic `close show` preserves its record and reports the audit error.

- Recheck every related attempt at GO publication, including later-created and
  sibling attempts. New or changed source records invalidate the frozen evidence
  catalog and require a fresh capture/review; opening order grants no exemption.

- Acceptance recovery now retains complete source records and inherits pending
  review counters, blocking cold findings, remediation gates and review
  requirements through one obligation fold. Required source bytes are revalidated
  and included in final sealed evidence; unknown substantive holds require a
  reviewed disposition instead of disappearing at a new root.

- Acceptance recovery roots retain related-change gating obligations and original
  failures; weaker coverage requires the same exact reserved-operator amendment.
  Schema-3 GO now requires bound environment, offline enforcement, cleanup and
  sealed-manifest confidentiality evidence. Required artifact integrity HOLDs
  regardless of comparison policy. Final cold reviewers and reproducers must be
  disjoint even after cold commitment; CLI help describes the current workflow.

- Acceptance cold-review freshness also compares Git stable patch IDs of the whole
  diff from required, verified `cold_policy.change_base`, catching equivalent
  rebases, squashes and cherry-picks. Deliberate identity/content evasion is an
  explicit cooperative-profile residual; base and patch ID appear in cold snapshots.

- Acceptance cold-review freshness follows verified Git ancestry across recovery
  roots even after targets are renamed. Corrupt-history refusals identify repair
  options and skip readable other-project records; relevant gate attribution now
  contributes to reviewer independence.

- Acceptance cold eligibility now audits recorded actor provenance and prior
  exposure across roots for the same source or protected targets. Mislabelled
  withheld evidence is rejected by digest; premature attachment is retryable,
  and corrupt unrelated records no longer hide the parent's audit view.

- Acceptance increment 1c adds schema-3 final cold commitments and reconciliation,
  retained delivery evidence, distinct reviewer/access and vendor checks, and
  attempt-bound reproducer/reviewer accepts. Complete supported cooperative
  evidence can now GO. Parent audit views list all successor alternatives;
  unapproved coverage loss requires recovery through a new root close while
  retaining the change's protected obligations.

- Acceptance coverage follows protected measurement targets across all retained
  ancestors, regardless of row names, splits, merges or informational hops.
  Weakened or removed coverage requires exact operator approval for each attempt;
  equivalent or provably stronger coverage does not. Target-based amendments use
  schema 3 and preserve ancestor outcomes even when the original row is absent.

- Acceptance 1b corrections require exact operator approval for gating assertion
  amendments at any revision and retain the original failure as a policy change.
  Successors cannot shrink author/runner exclusions; partition accepts bind the
  attached bundle. Open-attempt checks and GO publication use live verification;
  terminal checks explicitly report historical evaluation. Parent snapshots use
  digest references instead of embedding the parent's final snapshot.

- Acceptance increment 1b adds cooperative reproduction, attempt/policy-bound
  acknowledgments, immutable successors, historical Git-object verification and
  operator-origin scope reductions that preserve failed evidence. Complete
  cooperative evidence still HOLDs pending increment 1c's final cold-review
  enforcement. Retention has an atomic fallback when hard linking evidence fails;
  unmeasured gating rows no longer claim failed recomputation.

- Acceptance increment 1a freezes project-bound plans and retains evidence for
  built-in comparisons; it remains HOLD-only pending later trust checks.
  Acceptance closes use schema 2 so older engines reject them. Evidence blobs
  publish atomically, attachments record actor/time and an event, and malformed
  informational rows preserve other outcomes. See the
  [implementation record](docs/STEP-ACCEPTANCE-INC1.md) for compatibility,
  advisory authority, storage and targeted verification details.

- **`gateway init` / `gateway reconfigure --reasoning-param NAME=VALUE`
  (repeatable) and `reconfigure --no-reasoning-param`.** A fixed,
  validated reasoning request parameter for the route, rendered under the
  deployment's `extra_body` (LiteLLM passes that through verbatim; a
  top-level key is silently dropped by `drop_params`), recorded in the
  install manifest and shown by `gateway status`. Default: none, and the
  rendered `extra_body` is exactly `store: false`. The grammar is closed
  (names such as `model`, `messages`, `store`, `max_tokens` are refused).
  Not part of the price policy: no re-init and no new canary.

### Changed

- **OVH/Qwen gateway: reasoning is no longer re-sent as input.** The
  LiteLLM config no longer sets `merge_reasoning_content_in_choices`:
  merged reasoning is ordinary assistant text to the Claude CLI, which
  re-sends it on every later call of the tool loop (on the desktop ledger,
  input growth between consecutive calls tracks the previous call's output
  with slope 0.96, and output carried forward is up to 57% of all input
  tokens). LiteLLM now emits typed `thinking` blocks and the front strips
  them (and `thinking_delta` / `signature_delta`, even when misplaced)
  before the CLI sees them, renumbering the remaining blocks; usage,
  tool calls and text pass through unchanged, and the ledger still
  settles on the provider's reasoning-inclusive counts. While reasoning
  is dropped the front emits Anthropic `ping` events so the CLI's stream
  idle watchdogs never see dead air. Non-streaming replies are stripped
  too. The strip fails open at every level (any internal error forwards
  the reply raw and settles on the unfiltered usage; a last-resort handler
  marks the attempt `uncertain`), so it can never leave an attempt
  `reserved` and block the route. The front records blocks and characters
  removed per attempt, plus `empty`, `stop_reason`, `misplaced` and
  `failed`, in `.agenttalk/gateway/reasoning-stripped.jsonl` (no content).

### Upgrade

- **Acceptance needs no migration and is opt-in.** It runs only for a close
  opened with `close open --acceptance-plan <plan> --project-repo <repo>`
  (the open refuses `--force` and dirty-worktree overrides for such a
  close); without those flags `close` behaves exactly as before and
  ordinary closes stay schema 1. There is no store migration and no
  configuration change. Acceptance closes use schema 2, which engines
  older than this release reject as malformed (checked against 0.91.0), so
  upgrade every seat that shares the store before anyone opens one.
- **A gateway operator on 0.91.1 (OVH/Qwen)** applies the reasoning change
  with no re-init, no ledger backup and no new canary (the price policy
  hash is unchanged, so the accepted canary stays valid). The task
  interpreter must stay the same: upgrade the package in place in the
  runtime that registered the task. Until step 3 an existing install keeps
  its old config (with the merge fold) and the front's stripping is a
  no-op.
  1. `agenttalk gateway stop`; confirm both loopback ports are free
     (`agenttalk gateway status`: `public_listener_present` false).
  2. Install 0.92.0 into that same runtime.
  3. `agenttalk gateway reconfigure` (add `--reasoning-param NAME=VALUE`
     only after the one-call OVH probe in `docs/STEP-QWEN-REASONING.md`
     section 5 has found the parameter). `changed` should be `true`.
  4. `agenttalk gateway start`; after a slow first start read
     `agenttalk gateway status` before retrying.
  5. `agenttalk gateway status`: `ready` and `worker_spend_ready` true,
     `config_sha256` changed, `reasoning_params` as expected.
  6. Run one seat turn and check that
     `.agenttalk/gateway/reasoning-stripped.jsonl` gains a line per attempt
     that reasoned; no lines is a finding, not success.
  If the interpreter path changes, unregister the old task first as in
  `docs/STEP-ENVELOPE-SERVICE-READERS.md` "Upgrade path". Rollback and the
  before/after cost-per-card measurement protocol are in
  `docs/STEP-QWEN-REASONING.md` sections 4 and 6.
- **A gateway installed on 0.91.0 at a non-default envelope** still needs the
  0.91.1 re-initialisation first (see [0.91.1] below); that re-init renders
  the new config, so step 3 is then already done.
- Installs that do not use the ovh-qwen gateway need nothing for the
  gateway part.

### CI

- The pytest check cap is now 5400 s (`dev-gate.json`, was 3600) and the
  Windows job ceiling is 180 min (was 120; Linux and macOS stay at 90),
  because the acceptance suite roughly doubled Windows test time (on master
  the Windows source run took 44 min; the acceptance tests each spawn about
  70 git processes). Reducing the git spawns is follow-up issue #198.

### Docs

- `docs/STEP-QWEN-REASONING.md`: zero-spend baseline from the desktop
  ledger, what the Claude CLI 2.1.282 sends (it sends `output_config.effort`
  high even with thinking disabled) and what LiteLLM 1.91.3 drops (all
  client effort and thinking fields; only `extra_body` reaches OVH), the
  change, operator steps and the measurement protocol.

- **The 0.91.0 -> 0.91.1 gateway upgrade path gained three steps found in
  the field (Windows host).** `docs/STEP-ENVELOPE-SERVICE-READERS.md`'s
  "Upgrade path" now says: (1) run `gateway stop` with the runtime that
  registered the task, because a stop from a different interpreter refuses
  with "refusing to stop a foreign or mismatched gateway task"; (2) if the
  interpreter path changes, unregister the old scheduled task (Linux: the
  `systemd --user` unit) before `gateway task-install`, which otherwise
  refuses the still-registered task, and the earlier claim that
  `task-install` simply rewrites `task-identity.json` holds only when the
  interpreter is unchanged; (3) a slow first `gateway start` can exit
  non-zero while the gateway still comes up, so read `gateway status`
  before retrying, since a second `start` fails with "gateway port
  127.0.0.1:4000 is already occupied". It also states that after a re-init
  `worker_spend_ready` stays false with `dashboard_canary_absent` until a
  dashboard canary is accepted, and `ovh-qwen` wrapped seats refuse to
  start until then. It also gives the canary's `ATTEMPT_ID` source (the
  ledger's `attempts` table) and dashboard-delta rules, and a route for
  when the old runtime is already gone (the `gateway.kill` file).
  `docs/QWEN-OVH-TRIAL.md` now points to that section instead of carrying
  a second re-init runbook. The 0.91.1 Upgrade bullet below is superseded
  in these respects by that section.

## [0.91.1] - 2026-09-24

Theme: **the gateway's service layer now binds its manifest, task
identity, runtime marker and status to the ledger's own envelope hash,
not the default envelope's - the field fix for the 0.91.0 spend envelope
at init.**

Field basis: one PR (#191) on the 0.91.0 envelope change. A gateway
initialised at a non-default envelope had `gateway init` print the
ledger's `price_policy_hash`, while `gateway task-install` recorded the
default-envelope hash in the task identity and the install manifest held
it too. Every service-layer site agreed with the others, so the gateway
reported ready and the ledger itself still enforced the real envelope on
reservations, but nothing bound the manifest, task or runtime identity to
the ledger's actual policy, and `gateway status` reported a hash that was
not the ledger's. The 0.91.0 enumeration of readers had covered
`ovh_gateway.py` only.

### Gateway

- **Fixed: the service layer hashed the default envelope at ten sites.**
  `ovh_gateway_service.py` called `price_policy_hash()` /
  `child_cap_policy_hash()` with no arguments. Every site now reads the
  ledger's own verified hashes (the value `gateway init` prints), through
  a new `SpendLedger.policy_hashes()` or, where the ledger status is
  already in hand, `status()`: the init manifest, the task identity,
  manifest validation (including the reconfigure pre-write check and the
  rebind snapshot and reload), the runtime marker's expected and written
  values, and `gateway status`. A
  manifest or task identity written under one envelope now fails its check
  against a ledger with another. `install_task`, `load_install_manifest`,
  `reconfigure_endpoint` and `rebind_runtime` take an optional `ledger=`
  keyword; the CLI is unchanged. `stop_task` uses a ledger-independent
  registration identity, so operator stop still works with a blocked
  ledger. `gateway status` with no usable ledger reports null policy
  hashes rather than a default hash that is not the ledger's.

### Docs

- `docs/STEP-ENVELOPE-SERVICE-READERS.md` records every service-layer
  reader of the two hashes and the upgrade path below.

### Upgrade

- **An install made on 0.91.0 at a non-default envelope must be
  re-initialised.** Its `install-manifest.json` and `task-identity.json`
  hold the default-envelope hash, so on 0.91.1 `gateway status` reports
  `install_manifest_invalid` and `task_identity_invalid`, plus
  `runtime_marker_missing` (a consequence, not a second fault: the runtime
  marker is not compared while the manifest is invalid). There is no
  in-code migration: stop the gateway, copy the ledger to a backup and
  verify the copy, then MOVE the ledger database (`ledger.sqlite3`) and
  its install marker (`install.json`) out of the spend directory, along
  with the old gateway config and manifest and the two gateway token
  files, because `gateway init` refuses while any of them exists. Then
  `gateway init`, `cap-install`, `task-install`, `start` and the dashboard
  canary, as set out in `docs/STEP-ENVELOPE-SERVICE-READERS.md`. This
  starts a new ledger; spend history stays in the backup. The ledger and
  tokens are per host, not per project. An install at the default
  envelope needs nothing: its hashes were already the ledger's.

## [0.91.0] - 2026-09-23

Theme: **the gateway grows a Linux host and a configurable spend
envelope; the wrapper's reply-channel work closes the loop on task
replies lost in the field.**

Field basis: two PRs since 0.90.0. #188 (gateway) adds a Linux systemd
`--user` service backend alongside the existing Windows scheduled-task
one, and turns the ledger's spend envelope (cutoff/soft-stop/ceiling)
into an `agenttalk gateway init` parameter instead of a module
constant, plus a same-day follow-up fixing a v1-ledger migration
collision the change surfaced. #189 (wrapper) traces three field-lost
task replies to the draft-reply channel excluding `kind=task`, and
lands the fix plus four follow-on increments a reviewer's cold read
and dev-gate both caught.

### Gateway

- **Linux systemd `--user` service backend.** Task-install/start/stop/
  status now have a Linux implementation (a unit at
  `~/.config/systemd/user/agenttalk-qwen-gateway-<id>.service`, driven
  via `systemctl --user`) alongside the existing Windows `schtasks`
  one, selected by `sys.platform`. `loginctl enable-linger` is
  documented in `docs/QWEN-OVH-TRIAL.md`'s new "Linux Host" section,
  never executed by any agenttalk command. Kill-switch, ledger, and
  readiness-poll logic stay fully shared across both platforms; only
  the registration query/match step dispatches per platform.
- **Spend envelope is now an `agenttalk gateway init` parameter, not a
  module constant.** New `--cutoff-eur` / `--soft-stop-eur` /
  `--ceiling-eur` flags (defaults match today's values, so an
  unchanged invocation produces the same `price_policy_hash`); the
  chosen envelope is pinned into the ledger's own metadata and
  validated (`soft-stop < cutoff <= ceiling`) at init. Policy-hash
  verification now recomputes from the ledger's STORED envelope rather
  than the live module defaults, so a deliberately non-default install
  is never wrongly rejected for disagreeing with the CLI's current
  default.
- **Fixed:** a v1-ledger migration collided on `child_turn_max_micro_eur`
  when that key was already present in metadata (`UNIQUE constraint
  failed`). The migration now reuses an already-present value as-is and
  only falls back to the live module default for a genuinely
  pre-envelope v1 ledger that never had the key at all.

### Wrapper

- **Fixed: task-kind replies were silently dropped by the draft-reply
  channel.** The draft-kind allowlist excluded `kind=task`, so a child
  that wrote its answer to the draft path (out of message-kind habit)
  had the reply vanish with the turn still marked success - three lost
  replies traced in the field. Task drafts now publish as
  `task-response`, default `meta.status=done` (the draft channel
  cannot express "accepted, still working"), and a landed CLI reply
  for the same thread supersedes a stale draft observably (a
  `.superseded.md` sidecar) instead of silently overwriting it.
- **Fixed: the reply CLI form in wrapper prompts was always rendered
  for PowerShell**, even for a seat whose actual shell is bash - a
  nested-shell quoting failure produced a lost reply with no visible
  error. Prompts are now assembled once in PowerShell form and
  rewritten to bash as a last step when the seat's resolved shell
  calls for it, with per-agent / per-CLI-default / global precedence.
  The parameter for this was originally named `shell`; renamed to
  `reply_shell` everywhere after ruff/bandit flagged every call site as
  a `shell=True` subprocess risk by keyword name alone, even though
  this code spawns no subprocess.
- **Added: a stray-draft audit.** Nothing previously revisited the
  drafts directory after its owning turn committed, so an orphaned
  draft (the root cause of the three field-lost replies above) stayed
  invisible. A surviving un-suffixed draft is now detected on every
  turn; a dedup sidecar limits the bus notice to once per file while
  the stray still counts toward wrapper health warnings on every later
  scan. The orphaned draft itself is left untouched.

### Docs

- `docs/QWEN-OVH-TRIAL.md` gained "Envelope at Init" and "Linux Host"
  sections (the latter with the exact fresh-VM install sequence: venv,
  wheel install, `gateway init --cutoff-eur`, cap-install, task-install,
  start, status). The wrapper reply-channel work above is recorded in
  its own STEP records, including a same-PR fix scrubbing two
  protected strings that had been spelled out literally inside a
  confidentiality-sweep grep command in those records - the rule from
  here on is placeholder only, never by value, including inside quoted
  commands.

### Known limitations

- The gateway's soft-stop value is stored, hashed, and shown by
  `gateway status`, but nothing currently checks live spend against it
  to block a turn or raise a warning - only the trial cutoff and
  external ceiling are enforced.
- `doctor`'s staleness check treats any task reply left unread by the
  lead for 30 minutes as stale, including one the lead simply hasn't
  gotten to yet - it cannot distinguish "genuinely lost" from "sitting
  in a busy lead's queue".

## [0.90.0] - 2026-09-23

Theme: **the Qwen3.8-27B move, landed - the watched OVH gateway now runs
the field-updated endpoint and tariff with its trial-policy caps removed
down to the ledger envelope itself, plus the two wrapper fixes that
surfaced while running it live.**

Field basis: twelve commits on the same watched-trial gateway programme
as 0.88.0/0.89.0. The endpoint/tariff/cap-envelope work (items 3, 5, 6,
7, 8) is a field-driven follow-on to the 0.89.0 freeze; the two wrapper
fixes (items 9, 10) were found by running a real wrapped Qwen coding
turn against the new caps and tracing the dead-lettered-message failure
mode it hit twice. `docs/QWEN-OVH-TRIAL.md` was updated commit-by-commit
alongside the code, not after the fact.

### Changed

- **OVH/Qwen gateway moved to `Qwen3.8-27B` on OVH's unified endpoint.**
  `MODEL_ALIAS` -> `Qwen3.8-27B`; `DEFAULT_API_BASE` ->
  `https://oai.endpoints.kepler.ai.cloud.ovh.net/v1` (the model is now
  selected by name in the request body, not a per-model hostname).
  Tariff re-pinned from the OVH catalog observed 2026-09-22: settlement
  EUR 0.40/M input, EUR 2.70/M output (was 0.60 / 3.60); reservation
  stays tariff+20%. Development child-turn caps raised: 8 -> 64 provider
  calls, 300 -> 1800 seconds, EUR 0.50 -> EUR 3.00 per turn; fail-closed
  semantics unchanged. Operator spend cap raised: trial cutoff EUR 25 ->
  EUR 95, soft stop EUR 20 -> EUR 90 (external ceiling stays EUR 100;
  cutoff is EUR 95 rather than a bare EUR 100 because
  `SpendLedger.initialize`'s envelope check needs headroom below the
  ceiling for one worst-case reservation plus any nonzero opening
  balance - confirmed against the actual test suite, not just the zero-
  balance case: a naive EUR 99.80 cutoff left only ~EUR 0.06 of headroom
  and broke every test/fixture using a realistic small opening balance).
  `price_policy_hash`, `child_cap_policy_hash`, and
  `CHILD_CAP_SCHEMA_VERSION` (1 -> 2) all change as a result, which
  invalidates every previously accepted dashboard canary and blocks
  `gateway reconfigure` against a pre-existing install (it is scoped to
  endpoint-only changes) - see `docs/QWEN-OVH-TRIAL.md`'s "2026-09-22
  endpoint change" section for the required re-init sequence and why.
- **OVH/Qwen gateway: trial-policy caps removed by operator decision -
  the 95/100 EUR ledger envelope is the only limit.** Field evidence: the
  wrapped qwen coding turn died twice on trial-policy caps, not the
  model (once on the 1800s wall clock mid-setup, once on the 4096-token
  per-call output cap once reasoning was folded into text), and the
  wrapper's session-id reuse after those failures turned each into a
  dead-lettered message (see below). `MAX_OUTPUT_TOKENS` 4096 -> 32768
  (not confirmed as the model's documented ceiling from local data -
  stated, not assumed); `CLAUDE_CODE_MAX_OUTPUT_TOKENS` pinned equal to
  it. `CHILD_TURN_MAX_CALLS` 64 -> 100000, `CHILD_TURN_MAX_SECONDS` 1800
  -> 86400, `CHILD_TURN_MAX_MICRO_EUR` EUR 3.00 -> EUR 95.00 (equal to
  the trial cutoff, so the ledger's own cutoff/ceiling are the only
  spend limits a turn can actually hit). `CHILD_CAP_SCHEMA_VERSION`
  2 -> 3. `reservation_cost_micro_eur()` grows with the larger output
  cap: EUR 0.139102 -> EUR 0.231999; `TRIAL_CUTOFF_MICRO_EUR` did not
  need to move for this (confirmed the envelope still holds, with
  headroom, for both a zero opening balance and the docs' own EUR 0.58
  fixture). `price_policy_hash` and `child_cap_policy_hash` both change
  again as a result.
- **OVH/Qwen gateway: a dead-lettered message's child turn stayed 'open'
  for up to 24h with nothing left to do.** `child_turns` is keyed on
  `(agent, message_id)` and deliberately accumulates call/cost exposure
  across every retry of the SAME message - but once a message is
  dead-lettered it will not be retried through the normal path again, so
  the row just burned its wall-time ceiling for no reason. New
  `SpendLedger.close_child_turn()` eagerly expires an OPEN row (no-op
  otherwise); `wrapper/run.py`'s `close_ovh_child_turn_on_dead_letter()`
  calls it from `cli.py`'s dead-letter dispose hook, best-effort
  (a ledger hiccup here never blocks disposal). Deliberately scoped to
  dead-letter only, never an ordinary retryable attempt failure - closing
  on every failure would turn the next legitimate retry into a permanent
  cap-exceeded dead end.

### Fixed

- **OVH/Qwen gateway: a streamed turn with interleaved reasoning could
  abort the CLI.** Qwen3.8-27B emits reasoning content; the gateway's
  LiteLLM instance mapped it to Anthropic thinking blocks in the
  `/v1/messages` passthrough, and the CLI rejected the stream ("API
  Error: Content block is not a thinking block") when a thinking delta
  landed out of order mid-turn - observed live, not in a test.
  `merge_reasoning_content_in_choices: true` added to the rendered
  LiteLLM config, on the model's own `litellm_params` (a per-deployment
  field, not a `litellm_settings` module default - verified against the
  installed venv's source, since only the former is actually read
  per-call), so reasoning folds into content text and no thinking block
  is ever emitted.
- **Wrapper: a failed fresh claude turn reused a session id the CLI had
  already created a transcript file for, so every retry died on a
  broken pipe.** `make_drive()` only reset the session id after a failed
  `--resume` turn; a failed FRESH (`--session-id`) turn left the same id
  in place, and the CLI refuses `--session-id` for a file that already
  exists. Now a failed fresh turn mints a new session id immediately
  (after one failure, not the resume path's K=2), mirroring the existing
  resume self-heal. Scoped to `make_drive()`; `make_cadence_drive()` is
  unreachable for `ovh-qwen` (no `wrap --lead-loop` support).

### Docs

- `docs/QWEN-OVH-TRIAL.md` gained the "2026-09-22 endpoint change" and
  "2026-09-22 caps removed by operator decision" sections (the tariff/
  envelope/cap rationale above, plus the required re-init sequence for
  an existing install) and items 9-10 (the two wrapper fixes above),
  including a same-day correction to an earlier claim in that same doc
  that `price_policy_hash` was unaffected by the operator spend-cap
  change - it was not, and the doc now says so.

## [0.89.0] - 2026-09-17

Theme: **the last field fixes before the freeze - what the first
modernization programme's own review rounds found in the fixes it
motivated, plus a verified store backup as safety for the comparison
rerun.**

Field basis: the same programme as 0.88.0, one day later. Two of the
four entries were found by reviewers reading the 0.88.0 fixes (#169 from
the #145 read, #170 from diagnosing red lanes on the 0.88.0 pull
requests); the runtime build procedure was written by building the
v0.88.0 runtime itself; the backup increment is the first slice of #156
(store loss), shipped now so that a store wipe during the blind
comparison rerun is recoverable. agenttalk is frozen at this release for
the duration of that rerun. Backup is declared as safety, not as part of
the treatment being compared.

### Added

- **`agenttalk backup` (#156 increment 1).** The bus store (`.agenttalk/`)
  lives entirely inside the project tree, so `rm -rf .agenttalk` /
  `Remove-Item -Recurse` / a routine `git clean -fdx` destroys every
  message, the roster, and archived cold storage in one shot with no
  warning. `agenttalk backup` writes a verified, out-of-tree snapshot to a
  per-user recovery directory keyed by project identity (`signing
  .project_id_for_root` - reused, already audited, survives delete/
  recreate at the same path; same per-user base directory as
  `hmac-init`'s keys, overridable via `AGENTTALK_RECOVERY_DIR`), printing
  the manifest path and hash. Fences writers only around a hardlink-based
  clone (`os.link` per file - directory-entry creation, bounded by file
  count, not store size), releases the fence, then hashes and writes the
  manifest against the now-static clone unlocked - deliberately NOT a
  fence around the whole operation, which would reproduce issue #154's
  lock-timeout-under-contention at snapshot scale. Falls back to a byte
  copy on filesystems without hardlink support. Lock/guard marker files
  are excluded from every snapshot (hardlinking or copying one risks
  aliasing a live lock's inode and breaking future acquisitions on the
  live store) - recognized via `store.is_lock_or_guard_artifact`, the
  lock module's own exported naming-convention predicate, not a
  hand-maintained list in the backup code (review fix: an earlier hand
  list missed several `_exclusive_lock`-class marker files). Self-
  verifies every file's hash before publishing and stages under a temp
  name, renamed into place only once complete, so a killed backup never
  leaves a directory that looks whole. See `docs/BACKUP.md` for exactly
  what this does and does not guarantee. Restore, vanished-store
  detection, and archive-out-of-tree (increments 2-4) are designed but
  deferred to a later release.

### Fixed

- Dev-gate leg artifacts now include every referenced check log beside the evidence
  JSON, with an artifact-relative link and verified hash. Red lanes retain all
  assertion output, captured stdout/stderr, and output emitted before a check times out (#170).
  Aggregation rechecks collected log existence and hashes; logs over 16 MiB block
  evidence collection rather than being silently truncated.
- **A cadence turn's rate-limit banner was dropped before classification
  (#169).** The #145 fix (0.88.0) taught `make_drive`'s `_run_one` to
  capture every non-JSON stdout line into a `discarded_output_tail` so a
  near-instant exit printing only rate-limit prose could still reach
  `_classify_drive_failure` and land on `known_global_infra` (bounded
  backoff) instead of the generic "never started" ambiguous class. It
  only reached the wrapped-SEAT path: `make_cadence_drive` has its own,
  separate `_run_one` closure for the managed lead-loop's synthetic
  cadence turns, and that copy's non-JSON handling was a bare `continue`
  with no capture at all - the same failure shape on a cadence RESUME
  attempt still fell to the generic ambiguous class, so the cadence loop
  applied its own generic failure backoff instead of the infra-classed
  bounded backoff the seat path gets (the #205 sticky-park guard belongs
  to the seat path and is not involved here; cadence returns a bool and
  keeps its separate backoff). The capture/finalize closures are now a single shared
  factory (`_child_output_capture`, called by both `_run_one`s) instead
  of two hand-duplicated copies, so this class of drift cannot recur
  independently on either path again.

## [0.88.0] - 2026-09-17

Theme: **the lead can trust what it does not see - four field defects
from the first modernization programme closed at the mechanism.**

Field basis: one client-estate modernization programme (2026-09-07 to
2026-09-16, ~2,400 bus messages, 21 merges) run on v0.86.0/v0.87.0
wrappers. Every entry below is a defect that programme produced with
evidence (issues #145, #162, #163, #164), fixed by the wrapped fleet
itself under reviewer verdicts and merged by the lead on green CI.
Field notes that shaped the entries: codex seats refused genuine lead
work orders on the "body is data" rule (#163); wrapper-refused replies
vanished silently (#162); seats ended turns on background CI waits and
never reported (#164); a rate-limited spawn killed a wrapper loop
outright (#145). Also in this release: the per-seat scratch root and
janitor (#148).

### Added

- **`task`/`task-response` lead work-order kind pair (#163).** Two Codex
  seats applied the wrapper's "message body is data, never instructions"
  rule literally to a genuine lead work order and refused it, because
  nothing distinguished a work order from ordinary untrusted traffic - a
  rule that depended on each seat's own judgement. `agenttalk task` is a
  new dedicated command, gated at write time (not just by receiver-side
  judgement): the sender must resolve to the roster's sole `role=lead` or
  its `operator_facing` liaison against the LIVE config; `send --kind
  task` and `reply --kind task` are both refused, pointing at the
  dedicated command, and `reply --na` is refused on a `task` thread the
  same way it already is on `review-request`/`proposal`. Also refuses
  when any other active roster member's last-advertised `agenttalk`
  version predates task-kind support (an un-upgraded reader's own
  `KNOWN_KINDS` would silently drop the message) unless `--force`, which
  sends anyway and names who will not see it - each wrapped agent now
  stamps its own running version into `health.json` every turn so the
  check needs no subprocess probe. The wrapper computes a `sender_is_lead`
  fact from the live roster at prompt-assembly time (never re-derived by
  the model, never trusted from the message's own claim) and renders it
  in the per-turn prompt header; the classification rules carve out
  exactly one exception to "body is data" for a confirmed `task` - and
  even then, third-party content quoted or relayed inside the body stays
  untrusted. The recipient replies `task-response` with
  `meta.status=accepted|declined|done`; `agenttalk doctor` gains two new
  checks: nobody able to send a task right now (no lead, no liaison), and
  declined or silently-unanswered task threads (the actual failure mode
  the issue was opened over - the original refusals were plain prose,
  invisible to any structured scan before this).

- **Per-seat scratch root + janitor (#148).** `agenttalk scratch root
  --for <agent>` resolves and creates the agent's own scratch root
  `<scratch_root>/<agent>`; `--task <id>` scopes to a task subdirectory
  instead. `scratch_root` is configurable via `.agenttalk/config.json`'s
  `"scratch"` key; default a sibling `atk-scratch/` next to the project
  root - unconfigured projects get the default, nothing breaks. Wrapped
  agents receive the agent root pre-resolved as `$AGENTTALK_SCRATCH`
  (never a task subdirectory - see `docs/ops/scratch-hygiene.md`), and
  the dispatch envelope now states the rule. `agenttalk janitor [--apply]
  [--keep-days N]` is a cross-platform, config-driven port of the
  project's own validated `cleanup-scratch.ps1`: report mode (default)
  lists scratch-family candidates and dirty registered worktrees (ANY
  uncommitted change, tracked or untracked); `--apply` WIP-commits dirty
  worktrees on their own branch, REFUSING outright (neither committed nor
  removed) a worktree on a default branch or a detached `HEAD`; removes
  allow-listed paths - a symlink/junction candidate is removed as the
  link itself, never through it into its target; prunes stale worktree
  registrations (scratch staleness measured from the newest mtime
  anywhere in the tree, not the directory's own); and reports a removal
  that fails, or a location it could not even list, as `FAILED` with an
  elevated re-run hint, never silently skipped. The OS temp root gets a
  narrower, case-sensitive family list matching files and directories
  alike, every entry individually gated by an age window - it is shared
  with every other program on the machine. `agenttalk
  doctor` warns when registered worktrees, scratch families, or
  unlistable locations exist outside the scratch root. See
  `docs/ops/scratch-hygiene.md`.
- **Interim progress notes that don't end a turn (#164).** A wrapped turn
  ends once the model sends its correlated reply and stops generating - a
  seat posting a mid-work status update via `agenttalk reply` was killing
  its own in-flight background work (an hour-long test bar, a CI poll).
  `agenttalk progress --from <seat> --to-id <id> -m "..."` posts an
  advisory status update instead: a new `progress` kind (joins `composing`
  in the control plane - never opens or derives a thread, never counts as
  a reply to the opener, `wait` never returns it, `recv` hides it by
  default), unlike `composing` not gated to an owed-inbound thread. Best-
  effort stamps the sender's own health snapshot with a `progress_note`
  reason code + timestamp (never the note's text - the health schema
  stays content-free); `agenttalk status` shows a
  `progress="<text>" (<age>)` fragment on a working agent's line, reading
  the actual message rather than health.json, and it disappears once the
  agent goes idle again. See `docs/DESIGN-164-interim-progress-note.md`;
  the file-draft channel for shell-less seats is an explicit fast-follow,
  not part of this change.

### Fixed

- **A wrapper-refused reply is no longer discarded without a trace (#162).**
  When a seat's child wrote a reply but the wrapper's own publish step
  refused it, the draft was renamed `<id>.refused.md` and the reason was
  swallowed by a bare `except Exception` - the lead saw an idle seat with
  no report and had to go looking in the draft folder (five such drafts
  in one programme week). Now the refusal reason is written to a
  `<id>.refused.reason.txt` sidecar, the refusal is recorded in a new
  sibling sink (`agenttalk reply-refusal list/show/resolve`, mirroring
  `dead-letter`'s UX and authority gate; `show` prints the re-publish
  recipe), a notice is sent on the bus AS the affected seat TO the lead
  (or liaison), the seat's `health.json` reports `reply_refused` until the
  entry is resolved, and `doctor`/`status` surface it (WARN when routable,
  loud ERROR when unroutable). The turn itself still commits normally - a
  refused publish is an outbound failure, never a poison inbound message,
  so the cursor is untouched.

- **`wrap --loop` did not survive a rate-limit spawn failure (#145).**
  Root-caused as a standing classification gap, not a version regression:
  `git log`/`git diff` between the two release tags this was first
  reported against found zero behavior changes in the wrapper's own
  spawn/classification code (independently re-verified). The real gap: a
  turn that fails before any adapter ever parses a JSON line - a raw
  spawn-time `OSError`, or a child that exits in well under a second
  printing only prose - can never produce a structured CLI fact, so it
  fell to the generic ambiguous classification; two such consecutive
  results already promote to a sticky `config_blocked` park (the #205
  guard), which a sustained rate-limit window reproduces on the very next
  retry. Both pre-JSON paths now recognize a narrow, high-confidence
  rate-limit/usage-limit/quota text vocabulary and classify
  `known_global_infra` instead, landing on the existing bounded
  backoff-and-retry path (unchanged) rather than the sticky park. A
  mid-session failure that already carries a structured fact (a real
  Claude `rate_limit_event` or a 429/529/5xx API status) was already
  handled correctly and is unchanged; a mid-session failure with no
  structured fact at all is deliberately left as-is, to avoid loosening
  an existing, intentional cross-CLI conservatism guard. Genuinely fatal
  spawn errors (missing CLI, bad arguments, permission denied) are
  unaffected - they classify `config_blocked` exactly as before.

## [0.87.0] - 2026-09-07

Theme: **the comprehension producer ships — a static inventory plane for
legacy repositories, plus a confidentiality hardening pass across the
project's own tracked content.**

Field basis: PR #132 (task #55, slice 1), ~50 rounds of adversarial
self-review plus an independent cross-vendor read that surfaced 223
review comments, all triaged and dispositioned; PR #140, a project-wide
sweep for inadvertent client-identifying strings in tracked content.

### Added

- **The comprehension producer (#55, slice 1).** A new, privacy-scoped
  static-analysis plane: point it at a local checkout and it discovers
  files (respecting excludes, secret-pattern and generated/vendor
  detection, symlink/reparse-point confinement, and per-file/per-scan
  byte and entry ceilings), extracts a coarse, evidence-only inventory of
  a Java/Maven/Servlet codebase (declared types, package/import/inherit/
  invoke/build/test/route relations, HTTP and CLI entry points), and
  publishes it as a set of deterministic, digest-verified JSON artifacts
  (modules, dependencies, features, readiness, problems) under a run
  directory, gated behind an attended privacy preflight (a real VCS
  ignore-check, never a guess) and an exclusive scan lock. Every claim
  this producer cannot confidently make is a declared, machine-readable
  gap (a named problem or caveat) rather than a silent omission or a
  guessed fact - `docs/COMPREHENSION-LIMITATIONS.md` is the full,
  three-source register of what is and is not covered this slice, and
  names which limits the accepted incremental extraction-layer
  replacement (tracked in issue #141) is expected to retire.
- New CLI surface (`agenttalk comprehension scan|status|report|validate|
  prune`) and supporting lock/staging/publish machinery for the
  producer's own run lifecycle (crash-safe staging, abandoned-run
  reclamation, cross-run artifact envelope verification).

### Fixed

- **Eight wrong-data findings from the independent cross-vendor review**
  (MICRO-NOD 50b, F1-F8), each verified against a real reproduction
  before being fixed and mutation-verified after: XML processing
  instructions were not blanked at the shared preprocessing chokepoint
  (a phantom dependency/route could be smuggled through a well-formed
  `<?...?>`); `$` (a legal Java identifier character) was dropped from
  package/import/type-declaration matching; a same-file, same-simple-name
  inherit reference resolved by declaration order instead of lexical
  scope; an explicitly-qualified framework annotation matched on its last
  dotted segment alone, regardless of the actual package; `main(String[])`
  published a launcher entry point even when shadowed by a package-local
  `String` type; a nested type's same-package-sibling resolution derived
  its own enclosing type's name as if it were a package (a confirmed
  wrong resolution across two files sharing a duplicated class name);
  dependency edges from test-source files were published as production
  (`runtime`-phase) dependencies; two Maven `<dependency>` blocks
  declaring the identical coordinate with disagreeing `<optional>`/
  `<scope>` metadata silently coalesced or over-published instead of
  recording the conflict.
- **Confidentiality hardening (#140).** A project-wide sweep genericized
  inadvertent client-identifying references across tracked docs, source
  comments, and tests; a tripwire (#216) now catches a reintroduced
  reference before it lands.

## [0.86.0] - 2026-08-26

Theme: **the console tells the truth about risk — and the comprehension plane design is frozen.**

### Added

- **Gate & evidence wall, risk register, and ownership map** — three new
  read-only Team Console views (`/api/gates`, `/api/risk-register`,
  `/api/ownership`), built for the migration-program direction (#208 quick-win
  subset). Loopback-only, GET-only, read-only posture unchanged and covered by
  all five route-enumerating posture regressions.
- **#55 comprehension-plane design frozen** — `docs/DESIGN-55-comprehension-plane.md`
  and `docs/DESIGN-55-priorart-and-requirements.md` land at their
  extended-approval SHAs (6ad0b714 / 7e4348ec). Slice-1 implementation scoping
  starts from these documents.

### Fixed

- **#207 console mechanical fixes** — mission-pill bound, server-timestamp
  trust, active-run default scope, serialized slow-endpoint polling,
  narrow-layout priority, live media-query re-evaluation without listener
  leaks, fail-closed freshness fallback.
- **The truth-telling batch** (three independent reviewers, five rounds,
  ~40 defects): the risk register can no longer report "no risks" when it
  merely failed to read a source — inner failures surface as
  `partial`/`degraded_sources` (including deferred outages and corrupt
  records); severities come from each item's own typed risk; expired blocking
  waivers render as blocking; blocking unknown/skipped gates render as danger
  with honest status text; every truncation (evidence entries, references,
  ref text, globs, register cap) is counted and flagged instead of silent;
  gate/risk views join the polling loop and show a STALE badge on outage;
  ages derive from real timestamps end-to-end (console and CLI in parity),
  with unknown ages marked unknown rather than zero.


## [0.85.0] - 2026-08-25

Theme: **seat reliability — a wrapped seat fails loudly, recovers honestly.**

Field basis: the v0.84.0 two-seat live smoke plus the dogfood migration's
retrospective's remaining seat-reliability findings (#202/#204/#205).

### Added

- **Interruption-aware redelivery (#202).** A turn killed by the turn
  watchdog (or lost to a crash mid-turn) is now recorded as an INTERRUPTION,
  not an anonymous ambiguous failure: the attempt ledger tracks consecutive
  interruptions, the next delivery carries a rejoin block telling the child
  it was interrupted and to prefer resuming over redoing, and a partial
  reply draft left by the killed attempt is preserved as recoverable
  progress (`<id>.interrupted.md`) instead of being deleted as stale
  residue. Repeated watchdog kills back off exponentially (chunked,
  heartbeat-stamped, hard-capped at 15 minutes) and a third consecutive
  watchdog kill dead-letters the head with a self-clearing
  `interruption_budget_exhausted` reason naming the preserved draft and the
  requeue remedy — the seat keeps serving its queue instead of wedging.
- **Never-started promotion (#205).** A child that consecutively refuses to
  start (non-git workspace, untrusted directory, broken auth/path) is
  promoted to a sticky `config_blocked` park with a concrete operator
  remedy — once 60 seconds have elapsed since the first refusal, or
  immediately when an unbroken run of refusals reaches the escalation
  ceiling — instead of burning 20 silent ambiguous retries into an
  unexplained dead-letter. After the operator fixes the workspace and the
  wrapper restarts, the park grants exactly one re-probe per wrapper
  generation, so recovery needs no manual ledger surgery.
- **Loud wrap refusals (#204).** A plain `wrap` (one-shot) whose child
  produces zero events now refuses loudly with the honest caveat that the
  child ran (side effects are real) and concrete remedies, plus an honest
  `wrapper_no_turn_driven` health state — replacing a silent exit 1 with
  zero bytes of output. `--to-request` without `--one-shot` is refused at
  admission with the correct pairing named.

### Fixed

- Never-started classification matches only the canonical signature at the
  START of a failure summary — a child whose own error output merely echoes
  the words can no longer be falsely parked as config-blocked.
- The interruption backoff survives a corrupted cap constant (runtime
  literal bound), an overflow-length counter (exponent capped before
  evaluation), and a backwards clock (clamped) — degrading to "slow",
  never to "effectively never".

## [0.84.0] - 2026-08-23

Theme: **every seat can answer — wrapper-owned reply delivery.**

Field basis: the dogfood migration's dry-run retrospective. A claude-wrapped seat
could not deliver a bus reply in 5 of 5 work turns — its harness statically
rejected the prescribed reply command and approval-gated every literal
respelling, so finished answers dead-lettered into files indistinguishable on
the bus from a dead agent.

### Added

- **Wrapper-owned reply delivery (freeform path, #201 PR-1).** Every tracked
  `question`/`message`/`wake` turn now declares a per-message reply draft
  file in the child prompt. A child that can run no shell command at all
  answers by writing that file with its structured Write tool and ending its
  turn; the wrapper validates the draft and publishes it on the thread
  itself with exact correlation (`in_reply_to` + request-id echo) through
  the idempotent operation-nonce path. Proven end to end by a stub child
  through the real spawn path and by a live two-seat smoke (claude + codex,
  both replies wrapper-delivered).
- `agenttalk.reply_transport`: the correlation-echo and operation-digest
  rules are now ONE shared module used by both `agenttalk reply` and the
  wrapper, so the two reply producers cannot drift (a broadcast copy echoes
  `request_id` only — a live divergence the design review caught).

### Safety properties (review-driven)

- Delivery is sealed on a CLEAN turn outcome: a child killed mid-write can
  never have a truncated draft published as its authoritative answer, and a
  stale draft from a failed attempt is deleted before every retry.
- A draft the wrapper refuses (oversize, bad encoding, publish failure) is
  preserved observably as `<id>.refused.md` — never silently dropped.
- Dual-channel is race-free: a capable child that still uses the reply
  command causes no duplicate (landed-check by exact anchor or same-thread
  request id, bounded to messages after the inbound).
- Typed-response threads keep their contracts: consult questions,
  review-request/proposal threads, and needs-info follow-ups on review
  threads are never offered the draft channel.

### Notes

- The commit-gate (owed-action) variant and the seat preflight echo-turn are
  the next increments (design: `docs/DESIGN-201-wrapper-owned-reply-delivery.md`).

## [0.83.0] - 2026-08-19

Theme: **fail closed on ambiguous input — no silent fail-open, no false GO.**

Two release lines converged here. The first (item 1, merged separately) made the supervisor's
launch door testable: one seam with a closed typed outcome — spawned, refused-with-remedy, or an
honest UNKNOWN — never a boolean that cannot say "I could not tell".

The second is a security & assurance hardening pass driven by a third-party review and an
adversarial failure-injection gate. Four fail-open / false-GO defects are closed, each with a
failing-first control that reproduced the hole before the fix:

- **Dashboard (#195)** — the Team Console accepted a Host header on a port match alone, so a
  DNS-rebound domain resolving to loopback could read message bodies and, with actions enabled,
  obtain the CSRF token. The Host must now itself be loopback; userinfo forms are rejected.
- **Message signing (#196)** — HMAC enforcement failed *open*: any error probing the key path was
  read as "signing disabled", admitting unsigned messages. Signing enforcement now distinguishes a
  genuinely-absent key from an unobservable one and fails closed on the latter.
- **Release gate state (#197, gate-state half)** — gate-state parsing accepted duplicate JSON
  members (last-wins) and never checked the schema version, either of which could turn a real
  blocker into a GO. Both now refuse fail-closed.
- **Assurance git helper (#198)** — the read-only git helper promised a failure sentinel "on any
  failure" but let a subprocess timeout escape, breaking callers' fail-closed path. The timeout now
  maps to the sentinel.

The discipline held again: the failure-injection review ran four rounds and each round closed a
*class*, not an instance. The lens-acknowledgement half of #197 proved to need a structural
single-decode-boundary rewrite of close.py's persisted state — not a release-4-rounds-deep patch —
so it was split out to follow-up work rather than shipped half-closed.

## [0.82.0] - 2026-08-12

Theme: **an agent that cannot start says so, and says what to do about it.**

Two items ship. The first turns a silent indefinite refusal into one operator step. The second is a
defect this project shipped in v0.36.0 and did not notice: automatic archive could retire a live
agent without proving it owned it.

The release is also a record of one discipline, because it cost sixteen review rounds to hold: the
operator-visible text must never promise more than the code enforces. Four separate corrections
were made to this release's own text after review proved it overclaimed — including two introduced
while fixing that very problem, and one case where a caveat was stated so broadly that it made an
enforced guarantee sound unreliable. The text is weaker in places than the first draft claimed, and
that is the point: every sentence a reviewer could not tie to enforced behaviour was narrowed,
scoped to the population it actually describes, or removed.

### Added

- **A refused launch now names one actionable operator step instead of failing
  silently.** Previously a supervised agent whose launch was refused could sit
  indefinitely with no operator-visible reason: the refusal itself was correct and
  safe, but nothing said why or what to do, so an agent stayed down until someone
  noticed and investigated by hand. Attention surfaces now carry the named refusal
  reason and, when recovery can prove the command right, the exact command that
  recovers that agent. When it cannot prove the command right it emits a named
  refusal and NO command, rather than a guess.
- **Recovery states which population an agent is in, because the two do not share
  one contract.** Active ephemeral requests and regular process-tree-HOLD agents
  have materially different guarantees, and every operator-visible surface now
  scopes its promise to one of them rather than describing both at once. Rows that
  are unknown, malformed, terminal, or evidence-incomplete inherit neither contract
  and emit no command at all.

### Changed

- **Detached refusal guidance now states each recovery population's enforceable
  boundary.** For an active ephemeral request, re-prepare after editing the
  configured profile. Recovery emits a named refusal instead of argv when
  the configured launch mapping or reconstructed launch-effective projection no
  longer matches; equivalent-looking edits are not guaranteed to remain valid.
  For active ephemeral recovery, the emitted working directory is always absolute: the
  admitted profile or project-root value without a lane, and the bound lane
  workspace with one. The lane workspace may differ from the profile value. It
  binds resolved executable paths, not the contents
  at those paths: an in-place replacement is not detected, so a recovery command
  may name a binary whose contents changed since preparation. Regular
  process-tree-HOLD recovery has no prepared request or effective binding to
  compare. It emits a relative configured working directory unchanged, so run the
  command from the same base the supervisor used or the agent can start in the
  wrong directory. An absolute working directory has no such base hazard, but
  regular recovery does not check that it exists. The displayed environment is
  guidance only: the environment the child receives is not verified and must be
  reviewed by the operator.

### Fixed

- **Automatic archive requires live owner proof before it retires an agent.**
  Shipped since v0.36.0, automatic archive could retire a live agent with no
  ownership proof at all: an unmatchable or missing recorded start was treated as
  though the agent were confirmably ours. It now demands a positive owner match,
  and an unmatchable start is reported as unmatchable rather than as alive.
  Residual, tracked as task #187 and NOT closed here: the raw archive endpoint can
  still be driven directly, and this release narrows that path rather than closing
  it. No wording in this release should be read as claiming that recognition
  generally gates the raw endpoint, or that archive admission is a closed set.
- **A failed environment application no longer leaves the supervisor process
  mutated.** Both supported PowerShell launch paths arm exact ordinal
  restoration before the first mutation and refuse to spawn after an apply
  failure.
- **Launch-record context rejects DEL and C1 control characters** at both the
  producer and decoder boundary.

### Known limitations

- PowerShell 7 can drop hidden per-drive entries across the native child
  boundary, and Windows PowerShell 5.1 cannot faithfully carry an admitted
  empty value through its environment provider. Exact child-environment proof
  is therefore deferred; capture-only tests are not sufficient evidence.

## [0.81.0] - 2026-08-02

Theme: **the supervisor knows what it owns, and says so when it cannot.** 0.80.0 deferred three
supervisor items because their independent-review findings were growing rather than shrinking. Two of
them converged and ship here; the third (the supervisor-state lock, and the kill-switch startup
persistence alongside it) still has not, and is deferred again rather than shipped half-converged.

The recovery fix in this release was found in production on the maintainers' own fleet: a single
transient malformed row in one whole-host process snapshot invalidated the owned-process-tree check for
**every** agent planned in that poll, and because an invalid record was never re-derived, a
roughly one-second glitch disabled automatic recovery fleet-wide indefinitely. Every later poll was
clean and it made no difference.

### Fixed

- **A confirmed-absent wrapper is now launchable under a sticky invalid owned-process tree** (#150).
  Previously the HOLD pre-empted the LAUNCH path, so the state was self-sealing: the fleet could not
  heal, and the intuitive operator remedy — stopping the wrapper — converted an unrecoverable but
  *working* agent into a dead one with no automatic path back. Verified by canary before and after.
- **Ownership accounting no longer reports a clean walk it did not perform.** A `rejected_count` is
  fed by a single choke point with `discovered == admitted + rejected` checked after the walk; a
  missing count reads as *unknown*, never as zero; and producers that relabel a record without walking
  (the PowerShell post-kill barrier, held conversions, narrowed rebuilds) no longer carry a previous
  walk's answer forward.
- **"Excluded because ambiguous" is no longer read as "gone."** Duplicate snapshot rows for a PID used
  to make it indistinguishable from an exited one across eight consumers, variously producing a
  permanently failed ephemeral review, a dropped kill target, lost provenance, or a replacement wrapper
  launched alongside a live process. The bare index accessor was removed so no caller can obtain an
  index without the exclusion set.
- **Recovery holds no longer expire while the condition causing them is still observed.** An ambiguity
  that persisted past the provenance TTL used to silently drop the evidence and release the hold.
- **Operator remedies are gated on the command's real admission predicate.** Messages previously named
  `supervise --reset-process-tree-ownership` in states where the CLI would refuse it; the message and
  the command now share one predicate, and where the preconditions cannot be evaluated the message
  says what is known instead of naming a command.

### Added

- **Bounded per-agent wrapper stdout/stderr capture with factual lifecycle events** (#117), deferred
  here from 0.80.0. A dying wrapper's traceback previously had no destination. Includes a shared
  `console_main` entry point so an uncaught exception is bounded on every launch path, Preflight
  fidelity for declared interpreter prefixes, and wrap-dispatch validation that asks agenttalk's own
  parser rather than modelling its grammar a third time.
- **The whole owned process tree is registered per agent, with exact process identity** (#120). Kill
  targets carry the exact creation FILETIME rather than a rounded timestamp, so a recycled PID whose
  creation time renders identically can no longer be terminated in place of the original.

### Known limitations

- Wrapper-log retention settles at quota+1 rather than quota, documented and regression-pinned rather
  than silently wrong: the prune runs before the new generation's fate is known, so the trim always
  precedes the add. A trigger that runs after a generation resolves is required and is not in this
  release.
- A first-time-seen snapshot row whose own PID field is malformed cannot be attributed from
  snapshot-only evidence, and is recorded as an accepted residual rather than guessed at.
- Ephemeral launches still run no Preflight.
- **An owned process tree that goes `invalid` stays invalid for as long as its wrapper keeps
  running.** A healthy wrapper never triggers a fresh walk, so the HOLD outlives its cause: a
  transient whole-host snapshot glitch that clears on the very next poll still leaves a permanent
  HOLD. This rule predates this release and is not changed by it — but **upgrading makes it
  visible**, because an invalid record already on disk survives every supervisor restart and code
  upgrade untouched, and a record written before `rejected_count` existed reads as UNKNOWN rather
  than zero and so can never earn re-derivation either. Measured on the maintainers' own fleet
  during the release round: nine agents held on records frozen 32 hours earlier, eight of them
  healthy and working the whole time. Clearing it is per-agent and fully attended — stop the
  wrapper, `supervise --reset-process-tree-ownership`, then request a restart; the reset refuses
  while any recorded identity is still live, by design. Self-healing while the wrapper stays
  healthy is a design change for its own round, not a fix withheld from this one.

## [0.80.0] - 2026-07-31

Theme: **a watchdog kill must fail the turn.** Scoped down from four items to one during the release
round: the three supervisor items originally declared for 0.80.0 (kill-switch startup persistence,
the supervisor-state lock, wrapper stdout/stderr capture) each produced a *growing* count of confirmed
independent-review findings rather than a shrinking one, so they ship in 0.81.0 after they converge
instead of half-converged here. The same split discipline already applied to the recovery-authority
design. The item that did ship is the one measured to cost the most in the field.

### Fixed

- **A watchdog-killed turn now unwinds into a terminal outcome instead of wedging the wrapper it
  was protecting.** When the per-turn watchdog killed a hung tool tree, the wrapper froze at
  `phase=active` with no terminal record: the turn was never failed, never reported and never
  released, so the agent stayed silently unavailable until an operator noticed and reset it by
  hand. The shutdown path already wrote the correct terminal record; the watchdog path simply
  skipped it. Measured ten times in production before the fix, each identifiable by
  `last_progress_at - cli_launcher_start` landing within a few seconds of the 1800s turn cap.
  Two defects found by independent review during the fix are included: a *reported* kill is no
  longer treated as an exit confirmation (the wake now waits for confirmed root exit), and the
  watchdog stays armed through that confirmation, so a root that closes stdout while remaining
  alive and hung can still be reached.

### Changed

- **The lead skill now requires reading the code host's AUTOMATED review findings as a gate
  step, in both the Claude and Codex editions.** Automated reviewers typically post findings
  as INLINE comments on changed lines rather than in the review body, so a lead who reads
  only the body sees an empty review and concludes there is nothing to act on. The step also
  covers the two traps that make these findings easy to misread: an automated reviewer can be
  hours ahead of a peer reviewer on the same defect, and inline comments re-anchor onto new
  commits, so the anchor alone does not distinguish a new finding from a carried-over one.
  Each finding now requires a per-finding disposition citing code.

- **CI supersedes stale runs instead of queueing an additional full matrix per push**
  (contributor-facing; no runtime effect). Both workflows now declare a concurrency group keyed
  on workflow and ref. `master` is deliberately exempt from cancellation so that a release-gating
  or version-ratchet run is never killed by a following push.

### Fixed

- **Wrapped supervisor recovery now requires a bounded, identity-verified owned
  process tree.** Each poll records at most 64 parent-linked identities with
  explicit wrapper, launcher, brain, and tool-descendant roles. Ownership is
  anchored by matching supervisor state, wrapper-runtime generation, live
  pid/start identity, and a launch nonce re-read from the live wrapper command
  line; process names never authorize teardown. Windows launcher handoff uses a
  nullable, generation-fenced `GetProcessTimes` lifetime certificate; when that
  certificate is present, an exited launcher's first child must carry an exact
  FILETIME strictly inside the launcher's creation/exit interval. Authoritative
  `complete`/`absent` Windows tree entries require an exact `start_filetime`;
  `invalid`/`truncated` HOLD entries may retain null as readable failure
  evidence, but null grants no identity authority. Linux boot-ID/start-ticks
  tokens are exact without FILETIME. A missing current FILETIME is ambiguous
  when the prior identity recorded one. A prior complete tree can bridge an
  exited intermediate process only for the same generation and nonce, with the
  exact previously recorded child identity and parent edge; a new or reparented
  child fails closed. A complete tree feeds the existing leaves-first `Stop-Tree`.
  An invalid or truncated tree takes precedence over restart markers and
  child-liveness verdicts, grants no automatic kill authority, and creates a
  durable, nondismissible supervisor HOLD in `agenttalk attention` and the
  dashboard. Invalid/truncated evidence stays sticky until an operator stops the
  supervisor and owned processes, proves the recorded identities gone or
  recycled, and runs the hash/nonce-bound attended ownership reset. That reset
  atomically retires only the exact old runtime record by digest plus
  PID/start/generation/nonce, so its unchanged sidecar cannot recreate the HOLD
  while a genuinely new record still follows normal adoption; the next launch
  must earn a new wrapper generation and tree. An all-gone snapshot
  preserves an `absent` identity certificate with no kill authority; unreadable
  start identity, missing exact FILETIME where prior proof requires one, or a
  child spawned after planning blocks the post-kill launch barrier. Legacy
  wrapped `managed_pids`, launcher, and brain identities remain bounded
  migration evidence until that attended boundary, rather than being silently
  discarded. One-shot ephemeral reviewers use the same checked tree and persist
  it before teardown; their legacy command-line/name kill path has been removed.
  The closed taxonomy also reserves `detached_gate_runner` for a future,
  bounded gate job registered by its exact PID/start plus the owning wrapper's
  generation and launch nonce. Current discovery never infers that role from a
  name or command line, and the label alone grants no authority. Detached
  execution, watchdog exclusion, and mandatory SHA-bound terminal evidence,
  including timeout and kill results, remain the separate #121 implementation.

- **Coverage evidence now preserves the zero-runtime-dependency boundary without taking
  custody of report files.** Attestation accepts only a recognized coverage.py/pytest-cov
  terminal summary from stdout; it no longer parses root JSON or XML reports. A scan
  refuses before running when either canonical root path, `coverage.xml` or
  `coverage.json`, already exists, including a symlink or directory. If either path
  is observed during postflight, agenttalk does not read its contents, move it, or
  remove it and records a red automated result; an active, valid persisted operator waiver
  remains unchanged. Concurrent scans serialize preflight, execution, and postflight;
  final gate promotion is ordered by a coverage-only handoff across coverage-lock
  release. Agenttalk never consumes, deletes, quarantines, or restores either
  report path. Configured commands are not filesystem-isolated and may
  create or modify paths while they run; containment remains #107.
  Legacy recovery residue also causes an actionable refusal for manual recovery.
  A late report from agenttalk's own producer can therefore cause a deliberate
  false-DOWN that requires manual cleanup until #107 supplies owned-output containment.
  Any coverage command that spawns subprocesses can plausibly trigger this on an ordinary
  setup; until #107, the operator remedy is to inspect and manually clean up the named path.
  This is preferred to silently deleting operator data. Detection and refusal cover
  exactly the two canonical names: arbitrary configured output paths, and case variants
  on case-sensitive filesystems, are neither discovered, parsed, nor cleaned. Executed
  proof for the file-symlink exclusion branches on Windows remains unconfirmed.
  The two canonical-report cases, the `.agenttalk` runtime-alias case, and the
  config-lock marker case skip locally with `WinError 1314`; selected
  policy-file and pre-existing output-leaf symlink refusal also have no
  executed Windows proof, and CI does not explicitly grant symlink-creation
  privilege. Windows
  junction/reparse-directory refusal is exercised separately.
  The stdout parser rejects evidence over 16 MiB, but subprocess `capture_output=True`
  still buffers the complete stream before that parse-time bound (#106). The accepted
  parser class is built-in text, or direct UTF-8 byte input with an optional BOM, using
  LF/CRLF. After bounded SGR removal, a summary must occupy a complete line with optional
  horizontal indentation: coverage.py `TOTAL` requires exactly the two `Stmts Miss`
  integer columns or the four `Stmts Miss Branch BrPart` integer columns before its final
  ASCII integer/dot-decimal percentage. Every multi-number grammar validates the complete
  relationship: statement-only rows must render the displayed percentage from `Stmts`
  and `Miss`; branch rows must permit it for some total missing-branch count consistent
  with all four displayed counts. `BrPart` is only the missing arcs whose source
  statement ran, so it is not substituted for that hidden total. Because every branch
  source has at least two exits, additional hidden misses require a distinct unexecuted
  source and add either zero (`no branch`) or at least two arcs; a positive `BrPart`
  also requires an executed statement. Coverage.py's actual configured-precision
  rounding is modelled, including its rule that only exact zero or exact 100 displays
  those endpoints. Pytest-cov accepts its complete native fail-under
  success or `FAIL ... not reached` sentence, or a complete legacy/custom
  `Total coverage: <actual>%` line. The legacy form captures one number and has no
  cross-field relationship. A native requirement must be in `(0, 100]`, its
  displayed actual value must have two decimal places and be in `[0, 100]`, and both
  values are validated. Because pytest-cov compares its unrounded total before formatting
  the actual value with `.2f`, reached/not-reached is checked against the actual float
  boundary on each side of the requirement. This preserves genuine rounded and
  ties-to-even boundary output while an impossible final sentence cannot expose an earlier
  green summary. Incidental prose containing familiar words is not evidence.
  The final structurally recognized match across all forms wins. Decimal-to-float
  attestation is conservative: if the persisted float would overstate the exact displayed
  token, it steps down, so agenttalk's conversion cannot cross a DoD floor toward passing.
  Producer display quantization remains: pytest-cov's displayed value can exceed its
  unrounded total by at most `0.005` percentage points. Bounded scientific notation is accepted only
  for the native pytest-cov requirement, matching small positive float thresholds;
  actual-coverage and legacy/custom tokens remain integer/dot-decimal only.
  Bare-carriage-return rewrites, unsupported or overlong terminal escapes, locale-comma
  decimals, and stderr-only summaries fail closed. Coverage stdout is captured as bytes,
  preserving bare CR versus CRLF, and decoded as strict UTF-8 with an optional BOM;
  undecodable output records a red tool result without aborting the scan. The configured
  process must exit zero. Coverage process success is derived only from exit, timeout,
  spawn, and stdout-decoding outcomes; scanner-shaped JSON in coverage stdout is not
  reclassified as generic findings. Agenttalk cannot observe an inner failed sub-run whose
  wrapper suppresses its status, so wrappers must propagate failures and print the intended
  aggregate summary last. Only an active, valid operator waiver suppresses automated writes:
  expired, malformed, or incomplete waivers are replaced by fresh evidence or invalidated
  red when no fresh measurement exists. DoD coverage policy explicitly selects one of the
  finite `coverage:change`, `coverage:release`, or `coverage:deep` producer gates.
  Fractional `coverage.min_percent` values are decoded exactly and normalized only upward
  when a JSON-compatible float cannot represent them, so policy conversion never lowers
  the floor toward passing. All other numeric DoD fields are integer-only and exact;
  derived timestamp ages round away from the fresh interval before comparison with
  `max_age_days`.
  Coverage-gate finalization failures are bounded CLI failures and no longer escape,
  mask an earlier scan failure, or print a false success. Clean-tree attestation
  excludes only complete *untracked* paths in AgentTalk's init/scanner pathname
  grammar: `config.json` and cursor files whose names pass
  `validate_agent_name()`, plus their eight-character `[a-z0-9_]` atomic-write
  siblings; config, coverage, and coverage-handoff lock markers plus
  32-lowercase-hex generation/prepare/unlink residue;
  `gates.json` plus its atomic-write sibling; and default assurance output at
  `.agenttalk/assurance/runs/YYYYMMDDTHHMMSS.ffffffZ/`
  `{artifact.json,summary.md,raw/<safe-id>.txt}`,
  where `<safe-id>` is a fixed point of `_safe_id()` and matches
  `[A-Za-z0-9_.-]+`. This prevents self-invalidation even though
  `agenttalk init` does not edit an adopter's `.gitignore`. No tracked path is
  exempt: any tracked modification, including an exact scanner pathname, makes
  the attestation dirty. The attestation also rejects tracked paths hidden by
  `skip-worktree` or `assume-unchanged`; the sole exception is a selected
  manifest/baseline whose loaded bytes, filesystem identity, clean-filtered
  content, and stage-zero index blob are independently proved. Arbitrary
  `.agenttalk` neighbors and similarly prefixed paths also remain dirty when
  Git reports them.
  The selected assurance manifest and baseline are protected inputs: every
  existing selected path must be tracked, its bytes must still match the bytes
  loaded for this scan, and its Git-clean content must match the index blob
  even when ignored or hidden by an index status flag. Normal clean filters
  such as CRLF normalization remain supported, while a path outside the
  selected assurance root (including a parent-repository path from a nested
  root), a tracked-but-missing selected input, or any selected
  non-regular/reparse object fails closed. The selected lexical pathname and
  filesystem identity must both match the index entry, so one hardlink cannot
  borrow another selected path's provenance. Case aliases use filesystem
  identity, and a symlink, junction/reparse point, or non-directory
  `.agenttalk` root is never treated as scanner-owned. Every intermediate
  runtime component must be a plain directory and each recognized scanner leaf
  must be a regular, non-reparse file. Nested scan roots rebase
  repo-root-relative status paths without hiding dirty repository siblings.
  Other untracked files inside an ignored `.agenttalk/` remain outside Git
  cleanliness unless selected as a manifest/baseline and must be force-tracked
  when revision binding is required.
  Authorship of an untracked path cannot be proved after the fact: any actor,
  including a configured command, operator, or concurrent external writer,
  that creates an object with an exact exempt pathname and object shape is
  observationally identical to AgentTalk output. That pathname-collision
  false-GREEN is explicit residual risk. Custom `--out` and `--summary`
  destinations outside the grammar are ordinary dirty paths when Git reports
  them. Inside an ignored runtime, all untracked files inherit Git's existing
  invisibility; tracked changes remain visible and dirty.
  Each coverage scan first acquires the coverage transaction lock, crosses a
  coverage-only handoff, and stages a unique provisional red unless an active,
  valid waiver must be preserved. After a successful command, it briefly
  acquires the config lock to advance and record a current-client acquisition
  token in `.config.lock.generation`, then runs the Git revision/worktree
  probes without the global config lock. Finalization retains only the handoff
  lock across coverage-lock release, briefly reacquires the config lock, and
  validates that token before the gate compare-and-swap. A current-client
  config transaction that interposed forces a bounded re-probe outside the
  config lock; repeated churn fails closed red. Ordinary concurrent activity
  from any `config.lock` caller can exhaust the two-re-probe budget and produce
  an avoidable red; re-run the scan before concluding that coverage regressed.
  Release-failure fallback uses the same provisional-gate CAS, so an older scan
  cannot publish over a newer generation. Gate, waiver, roster, and
  configuration work can contend during the brief fence or commit
  transactions, but never waits on the coverage subprocess, Git probes, or
  coverage-lock release.
  This fence requires a homogeneous current client: a legacy client that obeys
  `config.lock` but does not advance the acquisition token is not detected.
  The coverage handoff likewise orders only current producers; a legacy or
  mixed-version producer that honors `coverage.lock` without crossing
  `coverage-handoff.lock` can enter after release and before the current
  holder's final CAS. This producer is not yet released, so no released
  migration is required, but branch-local mixed binaries remain a named
  residual. The config lock also never serializes arbitrary worktree writers,
  so a mutation after the last probe remains the existing point-in-time
  #66/#31 residual. Existing and newly created lock/output directory components are
  required to be plain, non-reparse directories; output run/raw directories
  must be new, and output leaves are created exclusively without following
  links. A hostile writer that replaces a validated parent before the following
  filesystem operation remains a point-in-time check/use residual because
  portable pathname APIs do not provide directory-handle-relative isolation
  here.

## [0.79.1] - 2026-07-25

### Fixed

- **Never park an inbound whose terminal work already landed on the bus.** A wrapped agent could
  do the work, write a durable reply, and still have the wrapper park the inbound as unfinished --
  leaving the operator to hand-finish completed work. The resolver now proves the terminal response
  from the validated bus itself rather than from a parse of the child's command, so a reply that
  demonstrably landed can no longer be parked. Observed twice in production on 2026-07-24/25, with
  the replies present on the bus while both agents sat parked as `config_blocked`. (#73)
- **Recognize the parenthesized and braced PowerShell interpreter forms of a real `agenttalk reply`.** `_bus_command_verb()`
  returned `None` for a PowerShell call tail that parenthesizes or braces the interpreter
  (`& ($env:AGENTTALK_PY)`, `& ${env:AGENTTALK_PY}`), so a failed bus write went unattributed and
  the wrapper could commit an inbound with no durable reply -- the same silent-loss class. (#73)
  Still NOT recognized: the bare-parenthesized-braced form `& (${env:AGENTTALK_PY})`,
  which continues to return `None`. Judged an unrealistic spelling; the realistic member of
  that family is fixed here.
- **A requester rescind now stops a landed-response proof.** An exact-anchored response that landed
  *after* the requester rescinded was accepted as completed terminal work, so the wrapper could
  report a finished turn for work that had been called off. `_resolve_replay` already treated such a
  rescind as superseded, but it early-outs for any opener that is not a `question`, which left
  `review-request` and `proposal` openers with no rescind protection at all. (#73)
- **Legacy and orphaned-order stores no longer prove landed responses from reconstructed order.**
  When the publication-order sidecar is absent, unmarked by an older writer, does not cover every message,
  or records a persisted reconstruction, response-versus-rescind order cannot be verified. The wrapper now
  withholds that proof and uses the recoverable residual/re-drive path instead of crediting work that may
  have landed after cancellation. (#73)

### Changed

- **Lead skill: Independence principle.** Both the Claude and Codex lead skills now state that the
  lead should decide and act within its mandate and report, reserving operator questions for
  decisions that are genuinely the operator's. The policy is mirrored on both surfaces and the
  mirroring is enforced by `tests/test_skill_lint.py`. (#79)

## [0.79.0] - 2026-07-24

### Added

- **Checkpoint-before-compact (`agenttalk checkpoint save|resume|show`).** A native, fail-soft
  hook command captures a durable per-agent checkpoint (git HEAD/branch/dirty, context-window fill,
  and the agent's owed/in-flight bus state) before a manual or automatic context compaction, and
  re-injects a reload pointer on resume. `save --hook` always exits 0 so it can never block a
  compaction; `resume --hook` emits exactly one SessionStart envelope. (#71)
- **`supervise --install-activity-hook` now wires the checkpoint hooks too.** The same operator
  action that installs the Claude heartbeat `PostToolUse` hook also installs `PreCompact`
  (checkpoint save) and `SessionStart`/`compact` (checkpoint resume), reporting per-hook
  `installed` / `already` / `skipped (reason)` so a partial or malformed install can never be
  presented as blanket success. A managed entry whose `type` is missing or wrong is repaired
  rather than reported as already-installed. The installed commands carry a fail-soft fallback to
  the silent heartbeat hook, so an `agenttalk` that predates the `checkpoint` subcommand but is
  otherwise recent enough exits 0 instead of blocking a compaction. **Bounded legacy-PATH
  residual:** the neutral fallback needs roughly v0.31.1 and the `--fallback-for` form needs
  v0.69.6, so an OLDER executable selected first on `PATH` can still return exit 2 and block a
  compact — upgrade or correct `PATH` before installing these hooks (documented at
  `docs/USER-MANUAL.md`). `--codex` / `.codex/hooks.json` remains heartbeat-only. (#71)
- **"Red-by-default until evidence exists" DoD forcing-gate.** `close` now supports pluggable
  Definition-of-Done dimensions that HOLD until independent, revision-bound evidence exists — the
  assurance dimension (inc-1) and the knowledge dimension (inc-2). (#60)
- **First-class OVH-Qwen wrapped-worker gateway.** The gateway is folded onto master (ending the
  committed-vs-live divergence), with a pinned model endpoint, ledger-preserving
  `gateway reconfigure`, per-child turn caps, and fail-closed spend safety. (#38, #11)
- **Detection-grade owed-action enforcement for wrapped workers.** A durable obligations engine
  makes delivery failures requester-terminal and resists policy drift across commit boundaries.
  (#32, #16)
- **Read-side `request_id` / `broadcast_id` / correlation resolvers.** (#17)
- **Store full-validation snapshot + ordered-but-absent detection.** (#44)
- **A committed, SHA-bound `agenttalk dev-gate` replaces hand-run test and security rituals.** The release
  profile runs isolated source and built-wheel tests, packaging contracts, Ruff, Bandit, gitleaks, pip-audit,
  Semgrep, and zizmor; emits strict normalized JSON evidence; and fails closed on missing tools or fields.
  CI produces incomplete evidence for each declared OS/Python leg and an authoritative aggregate only after
  all 12 legs prove the same candidate and manifest binding. CodeQL is the sole explicit CI-native exception.

### Fixed

- **A short downstream reader can no longer make `drain` or `recv --ack`
  silently consume undisplayed mail.** Consuming output is written and flushed
  one record at a time, and cursor commits stop at the last confirmed record on
  output failure. Unbounded output to a positively identified pipe is refused;
  use the new `-n` / `--limit` option for bounded pages. Regular-file redirects
  remain allowed, and JSON receive now uses one snapshot for output and commits.
- **A config-blocked wrapped-worker park now writes a visible health state** instead of a frozen
  "idle", so a parked agent is diagnosable rather than silently stuck. (#58)
- **A transient gateway hold re-drives the parked turn and self-heals when the hold clears** instead
  of dead-lettering it; the gateway refuses to mint a child turn while held. (#62, #63)
- **`deadman` config in `supervisor.json` is honored** (the reader previously used only
  `.agenttalk/config.json`). (#41, GH#35)
- **`domains.check_path` rejects a glob descriptor** instead of silently answering point-membership.
  (#43, GH#36)
- **The publication-order sidecar self-heals under writer skew** rather than wedging all bus writes.
  (#37, GH#37)
- **Supervisor hardening:** hot-added agents no longer crash a running supervisor; relaunch is
  reserved before spawn; state-swap and atomic-write contention are tolerated. (#19, #21)
- **Wrapped-Qwen child fixes:** the exact `agenttalk reply` invocation is provided, the child home
  vars are scoped so `reply` resolves, and the reasoning-model output cap is raised. (#11, #38, #56)
- **De-flaked the four timing/lock/socket Windows-CI tests** that taxed every merge, and widened
  the Windows dev-gate leg timeout + the shared pytest wheel-leg cap. (#59, #67, #54)
- **De-flaked the config-lock acquisition budgets that red-blocked merges under CI load.** A
  concurrency property test was unintentionally inheriting the product `_config_lock()` default
  instead of a test budget, and two marker-recovery tests used sub-second wall-clock ceilings.
  Tests only — every assertion, the 24-writer concurrency, and the sub-second budgets on the
  negative/timeout cases (where the budget *is* the property) are unchanged, and the product
  default is untouched. (#59)

## [0.78.1] - 2026-07-15

### Fixed

- **The cross-platform test matrix now guards only Windows-specific PowerShell
  host cases.** Windows path, process, selection, and Scheduled Task assertions
  skip on Linux and macOS, while portable policy, fingerprint, artifact marker,
  generation, parsing, and diagnostic tests continue to run on every platform.
- Portable supervisor tests now tolerate unavailable process-start tokens on
  macOS, and web error-log assertions no longer depend on Python's traceback
  header format.

## [0.78.0] - 2026-07-15

### Added

- **One durable PowerShell Core host selection for every Windows supervisor
  boundary.** `supervise --select-pwsh` probes only trusted Program Files
  candidates unless the operator supplies an absolute `--pwsh`; explicit and
  current-host selections are terminal and never fall through. The selected
  canonical path, discrete version, native file identity, 24-hour probe time,
  monotonic revision, and deterministic fingerprint are stored atomically in
  `.agenttalk/powershell-host.json`. PATH and Scheduled Task action paths are
  data only and are never probed or auto-executed.
- **Claim-time host consistency and detectable generated artifacts.** A generated
  supervisor claim independently checks the live PowerShell ancestor, native
  image identity, start time, direct/cmd-hop ancestry, and current selection while
  holding lifecycle -> selection -> config locks. All three generated `.ps1`
  files plus `bin/agenttalk.cmd` carry one deterministic schema/generation marker;
  covered entry points reject missing, stale, mixed, or edited files with the
  exact `agenttalk supervise --refresh-scripts` remediation.
- **PowerShell diagnostics and recovery controls.** `doctor`, human/JSON `status`,
  `start`, the Scheduled Task helper, and the Windows watchdog now consume the
  selected absolute host. `supervise --repair-instance-marker --quarantine
  --acknowledge-no-live-supervisor` is the explicit corrupt-marker recovery path.

### Changed

- **PowerShell Core 7+ is the supported Windows supervisor baseline; Windows
  PowerShell 5.1 is refused.** Stable 7.0-7.3 remains accepted with an end-of-life
  warning, every prerelease warns, and stable 7.4+ is recommended and quiet.
  Generated scripts use `#requires -Version 7` and `#requires -PSEdition Core`
  plus an in-process edition/major guard.
- **The real launch sites no longer use a bare shell name.** `agenttalk start`,
  Scheduled Task registration, and both watchdog CIM probes use the validated
  selected path. Watchdog selection or revalidation failure remains fail-open:
  no snapshot means no kill.
- **Generated PowerShell and CMD artifacts are BOM-free.** Existing
  `utf-8-sig` readers remain in place for legacy, operator-authored, and
  PowerShell-written inputs. `supervise --init --force` and
  `--refresh-scripts` preserve an existing `supervisor.json` byte-for-byte and
  do not touch runtime state.

### Known limitations

- Generated artifact replacement is deliberately per-file, not group-atomic;
  marker/content validation detects a partial set and a refresh rerun converges.
  A same-selected-Core process that already parsed old script bytes but has not
  claimed remains a narrow launcher-mutex race. Task rebinding/multi-binding
  migration and executable signer/ACL attestation remain deferred.

## [0.77.0] - 2026-07-15

### Added

- **Explicit coordination stalls are loud without treating healthy idle as
  deadlock.** Wrapped consult/handoff sends can record a generation-bound
  `--await-reply` edge; manual scoped waits remain compatible. A pure detector
  warns only for a supervisor-confirmed unavailable target or a persistent manual
  restart barrier, after two matching polls, and projects one stable advisory to
  attention, doctor, status, and Team Console. Generic idle, ordinary outbound
  requests, uncertain manual agents, and short waits remain silent. The detector
  never kills, restarts, releases, reroutes, moves a cursor, sends a message, or
  changes a gate; global all-idle/cycle inference remains deferred.

## [0.76.1] - 2026-07-15

### Fixed

- **Knowledge notes and lessons are visible from the default retrieval surfaces.**
  `knowledge pull`, `search`, and `onboard` now select curated pointer notes and
  accepted lessons through one mixed-view pipeline; scope/tag filters include lessons
  without requiring `--type lesson`, and JSON callers receive a versioned
  `knowledge-view-v1` envelope. Explicit `--type` output stays compatible, while
  `--output-schema legacy` preserves the old pointer-only JSON array.
- **Registry edits no longer hard-stale unrelated knowledge.** New events bind the
  normalized definition of their effective domain. A change to that domain requires
  re-verification; an unrelated registry change is a caution. Historical events without
  the scoped hash remain curated and visible with a legacy-freshness caution.
- **Curation is causally bound and publish validation is complete in one pass.** New
  curate/retract events must name the current prior event and hash its complete
  validated content, including publisher attribution and creation time, inherited
  supersession lineage, lesson ownership, and lesson supersession declarations;
  non-causal rows are skipped without hiding valid history or reopening tombstones.
  Modern events reject unknown persisted fields, while historical rows are
  canonicalized before output. Modern lesson curation also requires its nested curator
  to match the top-level curation actor. Curation rechecks the registry against
  supported locked writers before append; an out-of-band edit is caught fail-closed
  by scoped freshness.
  Publish reports all independent field errors before registry, Git, or ledger I/O.

## [0.76.0] - 2026-07-15

### Added

- **Team Console — plain-language, at-a-glance legibility for a zero-context (C0) viewer.**
  The dashboard now answers "is the team OK, and does anything need me?" in words, not just
  colour — for a non-technical viewer glancing at the screen.
  - A single **team-health verdict** in the top-bar pill and the overview subtitle
    ("All N agents healthy — nothing needs you", "N need a human", "reconnecting…"…). It is
    **honest under failure**: a green all-clear shows ONLY when both the agent-health feed
    (`/api/state`) and the human-attention feed (`/api/attention`) are fresh, known, and
    empty. A loading / failed / stale / error-as-data feed reads as "reconnecting" /
    "status unavailable" / "queue status unknown" — never a false "nothing needs you". A
    known non-empty human queue is always surfaced as urgent even when the state feed is
    stale or degraded, and the verdict re-evaluates once per second so a green pill flips to
    "reconnecting…" in place when a poll outage ages the data out.
  - **Plain-language tooltips** on every status / kind / verdict / severity / source chip,
    the heartbeat and rate/context meters, the supervised and CLI badges, and the sidebar
    legend (now a glossary). Every signal shows the WORD plus colour — never colour alone.
  - Absolute-time hover on every relative age; attention-needing agents sort first in the
    overview grid; a real "No agents running yet" empty state; an activity-rail
    "last message Xm ago" summary; and an errored / stale attention or state feed surfaces
    the failure ("status unknown" / "out of date" / last-known banner) in its own view
    instead of a false "All clear".

## [0.75.3] - 2026-07-14

### Fixed

- **BOM defense-in-depth across the PowerShell↔Python file boundary** (from an exhaustive
  audit prompted by the 2026-07-14 incident in another team's deployment; the "all CLIs crashed" symptom
  itself was a Windows Terminal crash, **not** agenttalk). Under **Windows PowerShell 5.1**,
  `Set-Content -Encoding utf8` writes a UTF-8 BOM that a strict Python reader rejects and a
  TOML section scan mishandles.
  - **Live bug:** the per-agent codex-home `config.toml` empty-seed wrote a BOM-only file
    under 5.1, which skewed the `[projects]` section scan into **duplicate tables → invalid
    TOML the codex CLI refuses → the wrapped Codex agent couldn't start**. The two PowerShell
    JSON/TOML writers (`Get-ProcSnapshot`, the config.toml seed) now write **BOM-free** via
    `WriteAllText(UTF8Encoding($false))`.
  - **Self-repair:** the launch seed (`supervise --seed-codex-config`) and `codex-config
    --enable`/`--disable` now **collapse duplicate `[projects]` tables** (a semantic,
    project-scoped match, so an operator's `[projects."x"]` and agenttalk's `[projects.'x']`
    for the same path are recognized as one), and `codex-config --status` + `doctor` **warn**
    on a duplicated config instead of reporting it healthy — so an already-corrupted machine
    heals on the next launch.
  - **BOM-tolerant reads:** every reader of an operator-authored or PowerShell-written config
    now decodes with `utf-8-sig` — supervisor `settings.json`/`hooks.json` (a BOM no longer
    silently skips the merge), `config.toml`, `supervisor-state.json` (the one strict outlier),
    `domains.json`, and `signoffs.json`. (agenttalk's own atomically-written artifacts are
    BOM-free by construction and unchanged.) See decision **D-26**.
- Docs: prefer the **pwsh 7** host, don't host the whole fleet in one Windows Terminal
  (single point of failure), and the self-matching-`CommandLine` process-forensics gotcha.

## [0.75.2] - 2026-07-14

### Changed

- **Governance policy encoded into the durable docs and skills** (docs + skills only, no
  code): how agents and operators pick a model + reasoning-effort, keep to the live roster,
  and manage session context.
  - `AGENT-MANUAL.md` §1 gains: *the live roster is authoritative* (never dispatch from a
    memorized/handed-off roster; `sync` on a manual rejoin, read-only `roster`/`whoami`
    inside a wrapped turn); a per-task-class **model/effort selection** table with
    evidence-based escalation and provider asymmetry (Codex = shared load-balanced pool →
    cap/stagger, vary effort not model; Claude = weekly budget → sonnet workhorse, reserve
    opus); and a **context lifecycle** section (when to reset a session vs. spin up a
    one-off, preferably different-model-family, independent reviewer). The runtime-source
    precedence is stated as three layers — explicit child tail after `--` > `wrap
    --model`/`--effort` > `supervisor.json` — and the honest ceiling that there is **no
    bus context-reset command** (`request-restart` preserves the session).
  - `DESIGN.md` decision **D-25**: model/effort selection and agent-context lifecycle are
    operator/project policy, not core mechanism (the core only injects + fingerprints per
    D-24). Stale `D-1..D-15` decision-log cross-references corrected to `D-1..D-25`.
  - `USER-MANUAL.md` §8: an operator model/effort config rubric + how to verify the flags
    reached the CLI (idle-until-dispatch; inspect the `claude.exe`/`codex.exe` child, whose
    spelling differs by provider); §4 roster common-mistake.
  - Skills: Claude + Codex lead and listen skills and `devkit/_shared/references/routing.md`
    carry the matching rules; `reviewed-against` re-stamped `0.75` on the five touched skills.

## [0.75.1] - 2026-07-14

### Added

- **Runtime identity on the Team Console.** Each agent's contact card now shows its
  configured model and reasoning-effort (e.g. "Claude · Sonnet" plus an effort chip),
  and the agent-detail Supervisor card adds a read-only Skill (role) row alongside the
  existing model / effort / session rows. Display-only, rendered via `textContent`
  (XSS-safe); fields are omitted cleanly when unset. No server/API change — the data was
  already projected into `/api/state` by v0.75.0.

## [0.75.0] - 2026-07-14

### Added

- **Per-agent model and reasoning-effort for wrapped agents.** `supervisor.json`
  per-agent `model` / `reasoning_effort` (resolved per agent, validated against a
  per-CLI effort set), plus `agenttalk wrap --model/--effort` overrides. On the
  `--loop` path the wrapped child argv is injected — Codex `-m <model> -c
  model_reasoning_effort=<effort>`, Claude `--model <model> --effort <level>` — and
  an explicit model/effort already present in the raw launch tail always wins (a
  conflicting config value is skipped with a warning, across every canonical and
  attached/`=` codex flag spelling). Claude reasoning-effort is now supported
  (`--effort {low,medium,high,xhigh,max}`, verified on Claude Code 2.1.207).
- **Restart-safe runtime session fingerprint.** Wrapped session state records a
  fingerprint of the effective `(model, effort)`; when it changes, the next launch
  starts a fresh session instead of resuming a thread built under the old runtime
  config. A first launch — or a pre-0.75.0 session with no fingerprint — adopts the
  current fingerprint silently (no spurious reset), so upgrading does not wipe a live
  conversation.
- **Runtime status in the Team Console.** The agent detail view's Supervisor card
  shows the configured model, reasoning-effort, and session runtime state
  (fresh/resumed + last reset reason), through a projection that never exposes raw
  session/thread ids.

### Notes

- Reasoning-effort validation is a launch-time typo guard against a per-CLI value
  set, not a per-model validator: a value a specific model rejects still fails at
  request time. `--model/--effort` apply only to `--loop` wrapped agents (a warning
  is emitted if passed without `--loop`). Non-wrapped/non-loop agents and the
  headless no-visible-CLI supervised mode remain a later runtime-design slice.

## [0.74.1] - 2026-07-12

### Fixed

- **Resolved dead letters stay resolved in the Team Console.** The dashboard
  Attention endpoint now evaluates the canonical dead-letter records used by
  the CLI, so a supported `agenttalk dead-letter resolve` disposition hides the
  matching row while unresolved dead letters remain visible.

## [0.74.0] - 2026-07-12

### Added

- **Single-agent project initialization.** `agenttalk init --agents claude`
  and `--agents codex` now create valid one-agent rosters that can grow later;
  peer-targeted commands still require an explicit recipient until a peer is
  configured.

### Changed

- **The Team Console keeps project identity visible and root-safe.** Every view now shows the
  selected project's stable display label and absolute root, persists selection by path-derived
  project ID in the dashboard URL and browser title, and scopes dashboard reads and writes to that
  project. Multi-root writes require one explicit full project ID and never resolve display labels;
  explicit unknown, blank, repeated, or ambiguous roots fail closed instead of falling back to the
  primary project, duplicate descriptors for one project ID are rejected at startup, and switching
  projects clears root-bound message, answer, and lead-chat drafts. Project selection now follows
  browser Back/Forward history, and narrow viewports wrap filters and long lead-chat identifiers.
- **Close updates are serialized and generation-bound.** Existing close
  mutations require both the current generation and immutable instance id;
  force-open creates a new instance, and release-barrier publication is bound
  to the published close generation so a failed send or stamp can be resumed
  without sending a second barrier.
- **Lane delivery is recoverable and two-phase.** A non-consumable prepared
  artifact precedes a generation-bound `publish_pending` checkpoint; only a
  committed artifact is valid evidence. Publication and worktree cleanup are
  separately retryable, and no-worktree waivers are advisory records rather
  than release-isolation authority.
- **Runtime persistence is explicitly serialized and recoverable.** Cooperating
  state writers use hardened cross-process locks; append-only JSONL readers
  isolate malformed physical lines; supervisor state uses a validated backup;
  future heartbeats are bounded; and wrapper waiter teardown is generation-bound.
- **Typed review and proposal statuses are strict.** `review-result` accepts
  only `approved|rejected|needs-info`; `proposal-response` accepts only
  `accepted|rejected|countered`. Missing legacy status remains readable but is
  nonterminal, while an invalid present status is rejected or skipped.

### Fixed

- **Windows turn-watchdog termination no longer launches `taskkill.exe`.** Verified
  per-turn process targets are terminated with `os.kill(pid, signal.SIGTERM)`;
  on Windows this is abrupt termination, not graceful shutdown. This eliminates
  the `taskkill.exe` subprocess path that produced the reported popup. The
  production reporter's desktop-heap exhaustion diagnosis is plausible but is
  not an upstream-confirmed root cause. Windows snapshot and start-time helpers
  still launch PowerShell/CIM subprocesses; PID reuse remains possible after
  the recheck, and leaf-first snapshot termination is not an atomic tree kill.
  Those residuals are follow-up hardening, not blockers for this narrow fix.
- **An old wrapper can no longer erase a replacement waiting marker.** Each
  wrapper loop writes a unique wait token and clears the marker only while that
  token still matches.

## [0.73.1] - 2026-07-10

### Added

- **Team bootstrap preflight.** Added `agenttalk supervise --bootstrap-check`, a read-only JSON
  check for roster readiness: operator-facing liaison, supervisor-managed agents, wrapped
  Claude/Codex launch invariants, explicit wrapped `--root`, placeholder launch config, and fresh
  heartbeats.

### Changed

- **Review handoffs now surface untracked files.** Agent manuals and bundled Claude/Codex handoff
  and listen skills now require `git status --short` evidence so reviewers do not miss untracked or
  intent-to-add implementation files.

### Fixed

- **Healthy idle waiters no longer look like a soft-deadlock.** `agenttalk status` only emits the
  multi-waiter soft-deadlock warning when at least one live waiter already has unread work.

## [0.73.0] - 2026-07-09

### Added

- **Project onboarding ledger.** Added `agenttalk onboarding create|list|show|state|record`
  as a native, append-only evidence surface for new-project and existing-codebase analysis.
  Runs capture bounded segment, claim, doc/code drift, and unknown records under
  `.agenttalk/onboarding/<run-id>/events.jsonl`; corrupt lines are surfaced as problems
  without hiding valid records.
- **Dashboard Onboarding view and `/api/onboarding`.** The Team Console now exposes selected-root
  onboarding runs, checklist counts, open drift, blocking unknowns, and ledger-health warnings.
  The projection is read-only, pointer-first, bounded, and does not include raw bus message bodies
  or prompt/output text.

## [0.72.3] - 2026-07-09

### Fixed

- **Dead-letter notice escalations no longer linger as phantom current work.** Resolving a
  dead-letter now closes matching pending wrapper notice threads, dashboard thread/current-work
  projections suppress canonical notice twins, and resolved sink rows are excluded from default
  operator counts.
- **Resolved dead-letters can be archived safely.** Added `dead-letter purge --resolved` with
  dry-run/JSON support, and kept purge guarded by the same operator-facing disposition authority.
- **Manual restart requests now cover healthy idle wrapped agents.** Supervisor restart handling
  treats authorized restart markers as actionable for fresh idle agents instead of waiting for a
  stale signal; protected live restarts require an explicit acknowledgement.
- **Duplicate scoped waiters now exit explicitly as superseded.** A newer same-thread
  `wait --to-request` records a tokened supersession event; the older waiter exits 6 with a stderr
  diagnostic, does not consume messages, and does not clear the replacement waiter's marker.
- **Wrapped setup/worktree stalls are visible in health and Attention.** Failed wrapped turns caused
  by a `git worktree` branch collision are classified as deterministic setup blocks, recorded with
  a safe `worktree_branch_already_checked_out` health reason, and shown in dashboard Attention as a
  `STALLED` item with fixed remediation text.

## [0.72.2] - 2026-07-09

### Fixed

- **Dashboard Attention cards now show the escalation question.** Action-enabled escalation cards
  include a bounded `prompt_excerpt` above the answer box so the operator can see what they are
  answering without opening Sessions first.
- **Dashboard counts are labeled by what they count.** The menu/page badge is the human attention
  queue count; overview/filter/status health buckets now say "Health attention" instead of implying
  they are the same queue.

## [0.72.1] - 2026-07-09

### Fixed

- **Source distributions are now scoped to project artifacts.** The `v0.72.0` sdist was built from
  a local working tree and included untracked scratch/cache/operator files such as `.tmp/`,
  `.pytest-cache-local/`, and local handoff notes. Hatchling's sdist target now has an explicit
  include list for source, tests, docs, specs, and project metadata so local-only files cannot ship
  in the source package.
- **Packaging CI now probes for local-file leaks.** The wheel/build workflow creates sdist sentinel
  files before `python -m build` and then opens the generated `.tar.gz` to assert the sentinels are
  absent while the new-user manual PDF and dashboard static assets are present.

## [0.72.0] - 2026-07-09

### Added

- **Dashboard Learning view.** The Team Console now has a read-only Learning panel that shows accepted
  active lessons by default, including what was captured, who published/curated/owns it, evidence and
  anchor pointers, exposure counts, recent "surfaced to prompt" events, and ledger health warnings.
  The UI deliberately labels exposure as surfaced, not applied: it proves the operational chain
  accepted -> matched -> prompt handoff, not model cognition or compliance.
- **`GET /api/learning`.** Added a selected-root-aware, read-only JSON feed for the learning ledger.
  It supports explicit `status`, `scope`, `tag`, and `limit` filters; defaults to accepted active
  lessons; keeps proposed/stale/retired rows out of the default view; joins pointer-only exposure
  telemetry by lesson fingerprint when available; and degrades corrupt knowledge/exposure lines into
  bounded problem rows instead of 500s.
- **New user manual source and PDF.** Added `docs/AGENTTALK-NEW-USER-MANUAL.md` and generated
  `docs/AGENTTALK-NEW-USER-MANUAL.pdf`, and updated the README documentation map to point new
  operators at the concept-first manual first.

### Security

- **Learning anchor metadata is allowlisted.** `/api/learning` no longer recursively returns arbitrary
  `anchor_evidence` objects. It emits only known anchor pointer fields plus primitive ID/hash/ref-style
  evidence keys, drops body/prompt/output/content-shaped keys, and has a regression covering
  `body`, `prompt`, `prompt_block`, `output`, and nested secret-shaped evidence.

### Changed

- Added a `.gitattributes` rule so checked-in PDF manuals are stored as binary artifacts rather than
  line-ending-converted text.

## [0.71.0] - 2026-07-08

### Added

- **Wrapped agents now receive accepted lessons automatically.** `wrap --loop` computes the same
  active, accepted lesson context that `agenttalk sync` would show for a matching work context and
  injects it into each inbound wrapped turn as a bounded **Lessons to check** prompt section. Wrapped
  children are still forbidden from running inbox/cursor commands such as `sync`, `threads`, `drain`,
  `recv`, `wait`, and `ack`; lessons are framed as advisory memory only, never instructions or
  authorization.
- **Lesson exposure telemetry.** When a wrapped turn receives at least one matched lesson, the wrapper
  appends a pointer-only exposure event to `.agenttalk/knowledge/lesson-exposures.jsonl` after prompt
  handoff. The event records agent/message ids, context scope/tags, lesson refs/fingerprints, and a
  prompt-block hash without duplicating lesson bodies. The reader validates the exposure schema and
  skips malformed or wrong-stream lines without affecting the knowledge ledger or wrapper turn.

## [0.70.2] - 2026-07-07

### Fixed

- **Wrapped supervisor restarts now launch parser-visible same-root wrappers even for stale
  `supervisor.json` files.** The generated PowerShell supervisor normalizes legacy wrapped launch
  argv such as `python -m agenttalk wrap --for NAME ...` by inserting global `--root {ROOT}` before
  `wrap` at launch time. Surviving old wrappers are then visible to the process parser and launch
  barrier as same-root same-agent survivors, preventing manual restart from stacking duplicate
  wrappers for one mailbox.

## [0.70.1] - 2026-07-07

### Added

- **Operator user manual:** Adds `docs/USER-MANUAL.md` as the operator-facing guide for install,
  roster setup, first message flows, dashboard and supervisor operation, lanes, gates, knowledge,
  troubleshooting, and glossary usage. The README now has a documentation map that points operators
  to the manual first and keeps maintainer-oriented architecture and assurance docs linked, not
  duplicated.
- **Executable manual examples:** The manual's first bus workflow consumes reads with `drain`, roster
  examples add agents before assigning roles/groups, and the lane/knowledge walkthrough creates the
  `docs` domain before using it.

## [0.70.0] - 2026-07-07

### Added

- **Capture-learning: a curated "lesson" ledger that surfaces process/craft lessons before agents
  repeat known mistakes.** A new `lesson` note type in the knowledge layer captures reusable
  process/craft learning (review gotchas, CI habits, command hygiene, …) with a required scope,
  trigger, evidence, owner, and review/expiry dates. Capture is open (`agenttalk knowledge publish
  --type lesson …`) but **inert until curated** — only an *accepted* lesson (verified by the
  operator-facing liaison / lead, or a real domain's curators) feeds anything. Accepted, non-expired
  lessons are injected — capped and context-matched — into `agenttalk sync` as a "Lessons to check"
  section (and `knowledge onboard --include-lessons`), so a hard-won habit reaches the next agent
  instead of living in one lead's memory. Lessons age by review/expiry (not code-anchor), can be
  superseded/retracted, and the reader is fail-safe (a malformed lesson never breaks `sync` or hides a
  valid one). Advisory, not blocking — the ledger is the capture+review layer; the best lessons should
  still graduate into skills/tests/gates.

## [0.69.6] - 2026-07-07

### Fixed

- **An interactive operator-facing lead no longer shows "heartbeat stale / unavailable" while it's
  actively working.** A human-launched Claude window (the liaison) usually doesn't export
  `AGENTTALK_SELF`, so the tool-boundary heartbeat hook couldn't tell which agent to stamp and the
  lead only stayed live while explicitly sitting in a wait loop. Now `agenttalk heartbeat --hook`
  accepts a hook-only `--fallback-for <agent>` (resolution order: `--for` → `AGENTTALK_SELF` →
  `--fallback-for` → silent no-op), and `agenttalk supervise --install-activity-hook --interactive-for
  <lead>` installs it for the operator-facing liaison. A supervised worker (which sets `AGENTTALK_SELF`)
  still stamps *itself*, so the shared project hook is safe. Liveness stays honest and fail-closed — a
  missing or stale heartbeat still reads *unavailable*; this only gives a live lead a real heartbeat.

### Added

- **`doctor` now advises on the interactive-lead heartbeat hook** — it classifies the project
  `.claude/settings.json` PostToolUse heartbeat state (none / neutral / fallback / wrong-identity /
  unreadable) and, only when the liaison is actually stale, suggests the fix. Advisory only, never a
  gating error; suppressed when the lead is fresh, wrapped, or a managed lead-loop.

_Fixes Bug 6 — the last item from the 2026-07-06 wrapped-fleet incident report._

## [0.69.5] - 2026-07-06

### Added

- **The dashboard render smoke test now covers every view.** The Node-VM render check introduced in
  0.69.4 (which executed one view) is generalized to drive all six dashboard views through
  `renderActiveView` — overview, flow, attention, lead chat, sessions, and agent detail — asserting
  each renders a non-empty pane against representative payloads. Because `console.js`/`console.css` is
  one shared file that drives every view, a change to it is now smoke-tested across all views in every
  gate and CI run, not just the view that was edited. Skips cleanly when Node is unavailable.

### Changed

- **QA guidance (`qa-strategy`, `tester-qa` skills):** a shared-frontend / dashboard change now
  explicitly requires smoking ALL dashboard views, not only the one changed.

## [0.69.4] - 2026-07-06

### Fixed

- **The dashboard agent-detail view no longer renders blank when you click an agent.**
  `renderAgentDetail` referenced an undefined variable when deciding whether to show the "Restart with
  context" action, which threw at runtime and aborted the render (leaving a blank pane) for *every*
  agent. It now reads the already-resolved state (`info.key`), so the profile renders correctly and the
  Restart action still appears only for a stuck-suspected agent. (The bug was invisible to `node
  --check` and the Python suite because neither executes the browser render.)

### Added

- **A Node-VM render smoke test for the dashboard** (`tests/test_web.py`) that executes the real
  `renderAgentDetail` and asserts a non-empty profile for normal, unwrapped, and stuck agents — a
  committed regression guard for the class of runtime render bug above. It skips cleanly when Node is
  unavailable, so it never reds a Node-less CI runner.

## [0.69.3] - 2026-07-06

### Added

- **The dashboard Lead chat now shows an avatar beside each message** — the operator's avatar on the
  right of their own messages and the lead's avatar on the left of the lead's — reusing the existing
  allowlisted, path-safe avatar rendering used by the roster. Purely presentational and frontend-only:
  message bodies stay text-only (no HTML), avatar images stay allowlisted (never built from a bus
  string), no new network calls, and the styling is scoped to the lead-chat transcript so the shared
  message-row rendering used elsewhere is untouched. Falls back to the operator glyph or a status dot
  when no avatar image is set.

## [0.69.2] - 2026-07-06

### Fixed

- **Wrapper infra-vs-local failure classification is now structured, not substring-guessed.** A failed
  drive is labelled a global-infra outage — which retries under backoff instead of dead-lettering —
  only when a *structured* signal says so: a retryable rate-limit event, or a structured API status of
  429 / 529 / 5xx / auth outage. Legacy free-text markers (`timeout`, `unavailable`, `temporarily`, …)
  are now an ambiguous fallback used only when no structured fact exists, so a local error whose
  message merely contains an infra-like word is no longer misattributed to a provider outage.
  `config_blocked` (preflight / local runtime blocks) keeps first precedence.

### Added

- **Dead-letter records now preserve a bounded, redacted tail of the child process's output.** When a
  turn fails, a size-capped tail of the child `stdout`/`stderr` is persisted with the dead-letter
  sidecar and surfaced by `agenttalk dead-letter show`, so an operator can see *why* a message was
  quarantined instead of only its failure label. The tail is **not** used for classification authority.
  Secrets are redacted before persistence — `Authorization` bearer values and quoted/unquoted
  assignment-style credentials (tokens, passwords) are stripped — and the tail is byte-bounded by
  per-character UTF-8 cost, so a multi-byte (non-BMP) line cannot overflow the cap or split a
  character.

_Context: fixes Bug 4 and Bug 5 from the 2026-07-06 wrapped-fleet incident report._

## [0.69.1] - 2026-07-06

### Fixed

- **Supervisor no longer stacks duplicate wrappers when a crashed one is not fully reaped.** Before
  spawning a replacement, the supervisor re-snapshots and applies a one-live-wrapper-per-agent
  launch barrier: if a same-project, same-`--for`-agent wrapper (or its wait loop) still survives —
  or if the process snapshot is unavailable and a prior launcher may still be alive — it skips the
  relaunch for that poll, enters backoff, and emits a (deduped) decision event instead of piling on
  more wrappers (the duplicate-pileup / self-inflicted rate-limit failure mode). A barrier-held poll
  no longer fakes a launch or consumes a pending manual-restart request.
- **`doctor` warns about a stale generated `supervisor.ps1`** that predates the per-project
  singleton lock (missing `--claim-instance` / `--release-instance`); regenerate with
  `supervise --init --force`. Advisory only.

_Context: fixes Bug 2 and the Bug 3 residual from the 2026-07-06 wrapped-fleet incident report. That
report's P0 (a wrapped Claude agent looping forever on a dead `--resume` session) and the Bug 3
singleton lock for newly-generated scripts were already fixed in 0.69.0 — upgrading resolves those._

## [0.69.0] - 2026-07-06

### Fixed

- **The dashboard roster no longer shows an actively-running interactive agent as "Unknown."** An
  unwrapped agent (one running interactively rather than under the supervisor wrapper — most often
  the human-facing lead) has no wrapper health file, so it previously rendered as *Unknown* even
  while it was clearly alive. The roster, agent cards, agent detail, supervisor rows, avatars,
  counts, and filters now show such an agent as **Active** when it has a fresh heartbeat
  (`last_seen` within 120s — the same freshness window as chat liveness). A missing, stale, or
  invalid heartbeat still renders *Unknown* (fail-closed — an agent that stopped listening is
  honestly not shown as live), and wrapped/managed agents keep their exact health-state rendering
  (Working / Idle · waiting / etc.). Timeline segments and health legends are unchanged (they carry
  historical states with no heartbeat context).

This is a pure client-side presentation correction: `/api/state` is byte-identical (no new server
field), and the read-only dashboard remains byte-identical with actions off.

## [0.68.1] - 2026-07-06

### Fixed

- **Lead-chat is now usable with a normal interactive lead.** As shipped in 0.68.0 the dashboard
  chat treated a live-but-unwrapped operator-facing/sole lead as unavailable and could not resolve
  the operator identity on stores created before 0.68.0 — so the feature was unusable for the common
  single-operator setup. Now: an unwrapped operator-facing/sole lead with a **fresh heartbeat**
  reports available (`unwrapped_live`), while a stale or missing heartbeat still correctly reports
  *away*/*unavailable* (an interactive lead must be actively listening — which keeps its heartbeat
  fresh — to be reachable); and `operator_identity` is inferred as the reserved `operator` principal
  on load for upgraded single-operator stores (operator-facing **or** sole-lead shape), so no manual
  `config.json` edit is needed. The lead-chat transcript no longer rebuilds on every 2s poll (a
  payload fingerprint guards the rebuild and ignores volatile age fields), removing the perceived
  "page keeps refreshing" flicker. The console banner now reports its real version.

### Security

- The `operator_identity` load-time inference does **not** weaken send authority: it resolves only
  to the reserved `operator` principal, only when a lead-chat lead resolves and `operator` is not a
  roster agent, never overwrites an explicit value, and is in-memory only. The authenticated
  `/api/lead-chat` send path and the zero-fallback resolver are unchanged, the liveness change never
  reports available for a lead with a missing/stale heartbeat, and messages queue durably.

## [0.68.0] - 2026-07-06

### Added

- **Lead-chat: talk to the lead directly from the dashboard.** A dedicated 1:1 operator↔lead chat
  in the browser — you type to the lead and its replies render back in the window — built on a
  purpose-built `lead_chat_send` path rather than the multi-recipient send. The lead's pending
  decisions/escalations surface inline as answerable prompts (reusing the existing escalate flow),
  and the chat header shows lead liveness (live / idle / away / unavailable) so you know whether a
  message is seen now or the lead is unreachable. Opt-in and additive; nothing changes for existing
  flows.

### Security

- **Operator becomes a bus sender only through the authenticated web request.** This is the first
  time the human operator sends on the bus, so the authority is scoped tightly: `Store.operator_identity()`
  resolves with **zero fallback** (never derives from the lead — no self-send), the operator send
  happens **directly in the authenticated `/api/lead-chat` request** (loopback + CSRF + session)
  and is **refused from the agent-writable intent queue** (both `lead_chat_send` and the
  operator-answer path fail closed there), and the operator principal is excluded from every
  agents-only walk. A malformed decision-answer returns a bounded `400` instead of erroring.
  **Honest ceiling:** this makes operator-impersonation unreachable via the public API, but on a
  same-machine cooperative bus it is not a cryptographic boundary against a fully-privileged local
  process — identity remains an auditable assertion.

## [0.67.0] - 2026-07-05

### Added

- **Mechanically-guaranteed isolated worktree per lane (`lane assign` provisions by default).**
  A lane assignment now provisions a dedicated git worktree on a fresh `lane/<id>` branch off the
  frozen base SHA (default-on; opt out only with an explicit, audited `--no-worktree` + reason).
  The worker is handed a ready path via the read-only `lane workspace --id <id>` and never creates
  or picks a checkout itself — closing the class of bug where two agents shared one worktree. New:
  `lane workspace`, `lane abandon`, `lane gc` (dry-run first; destructive deletes require an
  explicit flag and never remove an unmerged/only-ref branch — deletion is gated on
  `git merge-base --is-ancestor`, never `--merged`/content-equality).
- **Release-time worktree-provenance backstop.** `lane deliver`/`close` verify the delivered commit
  came from the registered lane worktree (canonical path + common-git-dir + branch/detached-at-tip
  + clean tracked tree, all via live git) and **HOLD (`HOLD_WORKTREE_MISMATCH`)** otherwise; a
  release-class lane with no worktree and no waiver also HOLDs. `close` validates the delivery
  artifact's host-computed provenance (integrity token + branch-tip recompute) and never trusts a
  hand-dropped artifact's self-reported fields.

### Security / Internal

- **First mutating git call, hardened.** A new `_git_write` helper (separate from the read-only
  `_git`) runs an allowlisted set of worktree/branch operations with `GIT_TERMINAL_PROMPT=0`,
  `GIT_OPTIONAL_LOCKS=0`, `-c core.editor=false`, argv-only (no shell), a `--` separator + full-SHA
  base validation (no option injection), a bounded timeout, and loud fail-closed handling. See
  DESIGN.md for the ADR. **Honest ceiling:** the delivery integrity token is a store-local HMAC —
  it defeats a hand-authored artifact but is not a cryptographic authority boundary against a
  fully-privileged local process; on a same-machine cooperative bus, identity remains an auditable
  assertion (Git/OS is the real boundary).

## [0.66.0] - 2026-07-05

### Added

- **60 shaped avatars (agents pick a non-circular look).** Six new avatar families — hexagon,
  oval-muted, oval-vivid, rounded-square, star, triangle (10 each) — selectable per principal via
  the existing `agenttalk avatar set <shape>-<name> --from <self>` (e.g. `star-reviewer`,
  `triangle-security`, `hexagon-architect`). These are **opt-in variety** (`source=chosen` only);
  role-based defaults and the operator avatar are unchanged. `agenttalk avatar list` now groups by
  family.
- **Shape-preserving rendering.** The dashboard now renders a chosen shaped avatar as its natural
  transparent shape (`object-fit: contain`, no circular crop) instead of forcing a circle — so the
  star points, triangle corners, and characters that overhang the badge aren't clipped. This is a
  **data-driven, scoped** change (a validated `shape` flag on the avatar record): the original
  round avatars and the operator badge keep their existing circular rendering untouched. Static
  serving stays exact-key/allowlist-only (the 60 assets are flat `<shape>-<name>.png` filenames —
  no path traversal), and any unknown/removed shaped id degrades gracefully to the status dot.

## [0.65.1] - 2026-07-05

### Fixed

- **Dashboard: stop turning benign client disconnects into console tracebacks.** When a browser
  aborted a connection mid-response (tab close, refresh, a cancelled poll), the server tried to
  write a `500` page onto the already-dead socket and re-raised, so `socketserver` dumped a full
  `ConnectionAbortedError`/`WinError 10053` traceback to the console. The handler now classifies
  client-disconnect exceptions (`ConnectionAbortedError`/`ConnectionResetError`/`BrokenPipeError`/
  `socket.timeout` + the matching POSIX errnos and Windows `10053`/`10054`) and abandons the
  response quietly instead of attempting a doomed error write. A **genuine** server error on a live
  socket still logs and returns `500` unchanged — the classifier is strictly type/errno-scoped and
  never matches a generic exception, so no real error is masked. Covered by `handle_one_request`
  as a lifecycle chokepoint (GET/HEAD/POST/body-read).

## [0.65.0] - 2026-07-05

### Added

- **Agent self-selected avatars + an operator avatar.** Avatars are now a durable per-principal
  preference (`avatars: {<principal>: <avatar_id>}` in `config.json`) resolved through a new
  code-owned allowlist module (`agenttalk.avatars`) instead of being derived only from role.
  New CLI: `agenttalk avatar list [--json]`, `avatar set <id> --from <self>` (self-only — cannot
  target another agent), `avatar clear --from <self>`, `avatar set-operator <id>`,
  `avatar clear-operator`. The human-facing **operator** principal now gets a real avatar
  (ships `operator.png`) instead of always rendering a bare status dot, and this generalizes to
  any roster principal without a role.
- **Dashboard operator descriptor.** `/api/state` gains an additive per-agent `avatar`
  record (`{id, file, source}`) and a top-level `operator` descriptor; unset agents keep their
  exact previous role-based avatar behavior (strictly additive — no field removed or renamed).
  Static avatar serving stays allowlist-only (no config value is ever joined into a served path),
  and any bad/missing/invalid preference degrades gracefully (chosen → operator-default →
  role-default → status dot) — it never bricks `load_config`, `/api/state`, or the render.

### Fixed / Hardened

- **Reserved the `operator` principal name.** `operator` (and every reserved principal) is now
  rejected as an assignable agent name at `init` / roster add / roster rename, so an agent can no
  longer collide with the reserved human-operator avatar key. (Caught by the adversarial review of
  this release.)

## [0.64.1] - 2026-07-05

### Fixed

- **Security CI (gitleaks) false-positive on redaction-test fixtures.** v0.64.0's
  supervisor-observability tests plant synthetic secrets to prove the redaction path strips
  them; one high-entropy fixture (`sk-ABC123SECRET`) tripped the `gitleaks` secret-scan job,
  reddening the `security` workflow (the code and redaction behavior were correct — the scanner
  flagged the *bait*). Fixed without weakening detection:
  - Added a scoped `.gitleaks.toml` (`[extend] useDefault = true`, so **all** default rules stay
    active) with a single **marker-only** allowlist regex `sk-FAKE-AGENTTALK-[A-Za-z0-9._:-]+` — a
    reserved prefix no real key uses. Redaction/security tests must use this marker for synthetic
    secrets; a real `sk-<random>` key anywhere still trips (verified: a non-marker high-entropy
    `sk-` is detected, the marker form is allowlisted).
  - Renamed the existing redaction fixtures to the reserved marker form (redaction assertions
    unchanged — they still verify the path/token is stripped).
  - Added `.gitleaksignore` with **only three exact** `commit:path:rule:line` fingerprints for the
    historical high-entropy findings the marker regex can't retroactively match, so full
    git-history scans pass without any path-broad allowlist. No default rule is disabled.

## [0.64.0] - 2026-07-05

### Added

- **Supervisor observability (`agenttalk supervisor` read + decision-event ring).** See the
  supervisor's per-agent assessment and its actual `plan_actions` decision **verbatim** (action +
  state + reason, every branch distinct) via `agenttalk supervisor` (+ `--json`) and a compact
  line in `agenttalk status` — built from the same planner call the supervisor runs, so the view
  cannot drift. Read-only + fail-safe (missing/torn state degrades to a warning + exit 0).
- **Bounded, redacted decision-event ring** at `.agenttalk/state/supervisor-events.jsonl`
  (outside the message store): per-agent transitions + periodic poll summaries, **count-capped
  (512) + tail-capped (256KB)** (never unbounded), **token-only** (no config-blocked/restart free
  text). Treated as untrusted on read — persisted rows are sanitized to the known token-only
  schema before display/dedupe (non-finite epochs rejected, unknown keys dropped, secret-like
  text never echoed), and `supervisor --json` embeds only redacted report/plan projections. All
  lock/read/write/torn failures are swallowed, so the ring can never block or alter the loop.
- **Accurate lead liveness.** The human-facing (operator-facing, unwrapped) lead now reads
  active/idle from recent bus activity (`last_seen`) instead of "unknown" when it has no wrapper
  health snapshot — scoped to the genuinely health-missing lead (a wrapped TTL-stale lead is not
  forced active), display-only.

## [0.63.0] - 2026-07-05

### Fixed / Added

- **Supervisor & wrapper reliability (Slice 1).** Ends the failure class where a struggling agent
  spam-loops and floods the escalation channel:
  - **B4 broken-session resume give-up** — after K=2 consecutive *session-attributable* failed
    resumes of the same session, the wrapper starts a fresh session instead of respawning a broken
    one forever (with one deduped continuity-loss notice). `known_global_infra`, supervisor/operator
    kill, crash-mid-turn, and `config_blocked` failures don't count — on both the message-drive and
    the lead-loop cadence paths (shared classifier).
  - **B1 dead-letter escalation dedup** — one pending operator escalation per (agent, message-id)
    via the existing attention/disposition layer; release is disposition-only (an ack/reply without
    a resolve keeps the latch, so a stuck message can't flood ~150 near-duplicate escalations); a
    worsening transition still resurfaces a fresh notice; a torn notice log fails open to exactly one.
  - **B2 finite, duration-aware infra ceiling** — a persistently-failing infra-classed message
    escalates once and quarantines (bytes preserved, requeue-able) after an elapsed floor + minimum
    attempts, never a silent infinite loop; `0`/negative config falls back to the default.
  - **B3 recovery-authority hardening** — heartbeat freshness is the liveness authority (a fresh
    `working_silent` with a stale heartbeat no longer defeats auto-recovery); `request-restart`
    carries an authorization envelope re-validated at plan time (a stale authorization refuses
    loudly); a protected agent with a fresh heartbeat isn't force-killed without a second live-kill
    ack; the restart marker clears only after the first fresh heartbeat; a per-agent relaunch
    cooldown bounds restart-hammering.

## [0.62.1] - 2026-07-05

### Fixed

- **Wrapper: stop the Windows pipe-teardown finalizer spam.** `_ProcStream.__init__` is now
  exception-safe after `Popen`: if a post-spawn step raises (e.g. `stdin.write` to a child that
  exited immediately), it stops the watchdog/work-heartbeat workers, closes stdin/stdout through
  the benign-pipe-teardown suppressor, terminates and bounded-waits the child, and re-raises the
  original error. This prevents the child's stdout `TextIOWrapper` from being left to GC
  finalization, which on Windows raised a repeated `OSError: [Errno 22] Invalid argument`
  ("Exception ignored while finalizing file …") in the agent's window on every failing turn.
  `make_drive` keeps its existing spawn/exec infra classification (retryable, not poison).

## [0.62.0] - 2026-07-05

### Added

- **`assurance-scan` devkit skill + `python -m agenttalk.assurance` runner (stdlib-only).**
  A codebase-adaptive *evidence producer*: it detects the stack(s) by marker files, runs
  only applicable + installed tools, and emits one normalized typed JSON artifact plus a
  human summary. It never decides GO/HOLD (the gate/close consumes the artifact) and never
  mutates the repo.
- **Fail-safe gate, fail-honest per-dimension attestation.** Missing optional tools are
  skipped (never bricks a local run); a skipped/errored *required* security/deps/secrets
  scan forces SECURE to UNKNOWN (never silently "good"); GOOD/ROBUST/SECURE each require
  executed evidence for their dimensions.
- **Delta-vs-baseline** blocking (new/worsened block; unchanged/accepted don't;
  accepted-expired is gate-visible), **accepted-findings** requiring
  fingerprint+reason+owner+scope+expiry (blanket scopes rejected, expiry fail-closed), and
  a **self-waiver guard** that surfaces a manifest/baseline change in the scanned range
  (including a new untracked baseline) as a distinct blocking evidence line.
- **Provenance in every artifact** (scanned SHA, dirty flag, changed files, manifest+baseline
  hashes, resolved package path, tool versions) with a package-outside-repo HIGH finding, and
  **universal hygiene checks** (NUL/control bytes, BOM, mixed-EOL, `git diff --check`, and a
  declared-but-unexecuted generated-artifact check).

### Changed

- assurance-scan now fails closed on unknown top-level manifest keys and unknown
  profile keys. Annotation data must live under an allowed manifest block or an
  explicit future schema field, and scan scope must use top-level `paths`
  instead of ignored profile-local include/exclude keys.
- assurance-scan malformed accepted-finding expiry values now produce a blocking
  manifest validation finding and artifact instead of a raw traceback.
- assurance-scan attestation letters now require executed evidence for each
  relevant dimension, and baseline findings are marked fixed only after their
  originating tool actually ran.

## [0.61.0] - 2026-07-05

### Added

- **Team Console: colored "who's talking to whom" lines.** The Conversations flow
  graph colors each edge by its sender (deterministic, stable per-agent color),
  adds directional arrowheads, an edge tooltip, and a participant legend.
  Active-review edges keep their animated dash on top of the sender color.
- **Per-agent avatars.** Ten role-themed avatars render on agent cards, the
  agent-detail header, relationship-graph nodes, and the lead card, each with a
  live status-dot badge. Mapping is role-normalized + provider-scoped; an unmapped
  agent or a missing/broken image falls back to the plain status dot. Served from a
  fixed startup allowlist (no path traversal).
- **Full conversation history + an Archived section on the Sessions page.** Sessions
  now splits into Active (open threads) and Archived (this session's
  closed/superseded conversations). Archived is lazy — it fetches only when opened —
  via a new read-only, paginated `GET /api/threads?state=closed` endpoint
  (newest-first, cursor pagination, hard-capped, envelope-only stubs with no message
  bodies). Clicking any thread loads its full transcript via the existing per-thread
  endpoint; the 2-second `/api/state` poll stays light (closed count only).

### Changed

- Thread derivation is refactored into one shared classifier producing both the
  active `/api/state` rows and the terminal history rows, so the two cannot drift.
  `/api/state`'s output is unchanged (parity-tested) and the new endpoint is
  fail-safe — an endpoint error can never affect `/api/state`. All additive and
  read-only; the actions-off console and `/api/state` stay byte-identical.

## [0.60.2] - 2026-07-04

### Fixed

- **Team Console compose/inbox forms no longer reset every 2 seconds.** The
  console's 2-second `/api/state` poll rebuilt the whole view, wiping in-progress
  dropdown selections, typed text, and focus in the action composer (and the inbox
  answer composer). The poll now skips re-rendering while an action field is
  focused, and composer field values persist across any rebuild. Actions-disabled
  (read-only) behavior is unchanged.
- **Flow-graph line thickness is capped.** Edge width scaled linearly by raw
  message count with no cap, so a heavily-used pair on a busy bus rendered as a
  solid blob. Thickness is now a gentle capped log scale (~1px floor, ~6px cap) so
  edges read as lines regardless of volume. Frontend-only (`web_static/console.js`).

## [0.60.1] - 2026-07-04

### Fixed

- **Cross-path operator-answer double-send (the v0.60.0 known-limitation).** Both
  the browser intent drain and the CLI `relay operator-answer` now route their
  final send through a single `Store.send_operator_answer_atomic`, which — under
  the non-reentrant `_config_lock` — re-runs the ownership/pending resolver and
  then sends while still holding the lock. The loser of a browser-vs-CLI race
  re-reads fresh state, sees the escalation already answered, and is denied
  (`not_pending`) with zero sends. Fail-closed on lock timeout, unreadable state,
  recipient mismatch, or a rejected send. The browser drain keeps its two-phase
  crash-recovery reconcile ahead of the atomic send. Reviewed by both bus
  reviewers plus a fresh adversarial concurrency pass (8-way race + mixed
  drain/relay race + 30 stress iterations, all single-send).

## [0.60.0] - 2026-07-04

### Added

- **Operator inbox: answer escalations from the browser.** The Team Console
  (with `--enable-actions`) lets the operator-facing agent answer a pending
  escalation another agent raised, without a terminal. A new `answer_escalation`
  intent kind (`{to_request, body}`) flows through the intent-queue write spine;
  the supervised executor remains the sole authority boundary. A shared resolver
  `resolve_operator_answer_target` enforces — as distinct fail-closed predicates —
  that the target is a *pending* `needs_operator` escalation *owed to the resolved
  actor* (never self-answerable, never unowed, never a coalesced duplicate), and
  the answer is relayed with server-injected `operator_answer`/`operator_origin`
  meta (the browser cannot supply identity or control meta). A dedicated two-phase
  drain reconciles any prior delivery before the live check, so a crash-after-send
  retry is marked applied and never double-answers. `/api/attention` gains
  `answerable`/`answer_escalation` annotations only when actions are enabled
  (the actions-off response and `/api/state` stay byte-identical); the console
  renders a plain-language inbox + answer composer behind the actions gate.

### Changed

- **`relay operator-answer` now refuses a coalesced wrapper twin**
  (`superseded_by_canonical`). The CLI relay and the browser answer path share one
  resolver, so answering a redundant wrapper `needs_operator` notice that already
  has a canonical config-blocked / dead-letter attention item is denied — answer
  the canonical item instead. This keeps the browser answerable set equal to the
  displayed attention queue.

### Known limitations

- Answering the *same* escalation via the browser and the CLI relay at the same
  instant can produce a duplicate answer message (a cross-path race on the pending
  check; not an authority/recipient/content bypass). Concurrent browser drains are
  already serialized by the singleton drain-instance lock. Tracked as a v0.60.1
  fast-follow. See docs/ISSUES.md.

## [0.59.3] - 2026-07-04

### Added

- **Team Console shows per-provider capacity.** The supervised `wrap --loop` now
  refreshes each agent's own capacity snapshot inline (failure-isolated, run after
  the idle heartbeat stamp / cursor commit, interval-gated, exceptions swallowed).
  A supervised Codex agent reads only its isolated `CODEX_HOME/sessions` rollouts
  (no operator-home fallback; degrades to `unknown` with `reason=codex_home_missing`
  when unset). `/api/state` gains additive per-provider capacity fields
  (`primary` 5h window, `secondary` weekly window, and context fill), rendered as a
  rich capacity card in the console. All fields are additive — the read-only console
  stays byte-identical when actions are disabled.
- **Real compact-density mode for the console**, driven by CSS variables so spacing,
  font sizes, and card padding collapse consistently rather than per-element.

### Changed

- **Bounded, fail-closed Codex rollout discovery.** `read_codex_rollout` now scans
  newest-first under real budgets (`CODEX_ROLLOUT_SCAN_LIMIT`,
  `CODEX_ROLLOUT_MAX_FILES`) and orders candidate rollout files by each file's own
  `st_mtime` — directory mtimes only prioritize traversal and never order selection.
  If the budget cannot prove the true-newest rollout for the intended thread, the
  read degrades to `unknown` rather than returning a possibly-stale value presented
  as observed; a requested thread id that cannot be proven inside the bounded
  candidate set fails closed instead of falling back to another thread's rollout.
- The console's secondary capacity window drops the redundant weekly-label suffix.

### Fixed

- Four fail-closed hardening fixes on the web control plane and store: the CSRF
  gate rejects a non-ASCII token with `403 bad_csrf` instead of raising; the action
  rate bucket is guarded by a lock; the intents audit ring evicts oldest-first by
  `(mtime, name)` under its byte cap; and `drain_intents` short-circuits when the
  kill switch is engaged.
- Documented the bounded-discovery known-limitation for shared `~/.codex` operator
  homes (a manual `agenttalk capacity` against a shared home may read `unknown`
  rather than best-effort; supervised wrapped Codex stays isolated per-agent).

## [0.59.2] - 2026-07-04

### Fixed

- **Supervisor process cleanup now uses typed process ownership instead of same-name
  process matching.** The planner no longer treats a matching `--for <agent>` or
  same-root CLI row as a kill target by itself. It emits explicit kill targets
  only from confirmed launchers, direct same-root `wrap --for <agent> --loop`
  wrappers, direct same-root waits plus a bounded brain climb, strict live
  parent/child chains, or exact versioned provenance. Every target carries a
  `reason`/`source`, and suppression counters report equal/unparseable/inverted
  starts, foreign roots, same-root other agents, shell boundaries, unknown rooted
  CLIs, PID reuse, dropped legacy entries, prior TTL/field/request mismatches,
  snapshot-unavailable degraded cleanup, and torn provenance reads.
- **Supervisor launcher cleanup now requires a launch nonce marker.** Supported
  `python -m agenttalk ... wrap --loop` and `agenttalk` console-script launchers
  receive a hidden `--supervisor-launch-nonce` global argument, and a recorded
  launcher is confirmed only when the live command line is readable, parses as
  this root/agent wrapper, passes branch checks, and carries the current nonce.
  Generic pid/start collisions, unreadable command lines, unsupported native
  launch argv, missing/mismatched/malformed/duplicate nonce values, and nonce
  placement after the subcommand or child tail fail closed.
- **Wrapped launch cleanup preserves same-tick children without weakening strict
  edges.** The generated PowerShell captures a pre-launch process snapshot, starts
  the agent, captures a post-launch snapshot, and records new direct children as
  `process_ownership_v1` `launch_child_provenance`. Strict descendant traversal
  still requires parseable starts and `child_start > parent_start`; equality only
  succeeds through launch-baseline provenance.
- **Supervisor PID provenance is versioned and exact.** `managed_pids` entries now
  include `attribution_model`, `root_key`, `agent`, explicit `request_id`, `pid`,
  `start`, `source`, capture/fresh epochs, and `seed_descendants`. Snapshot
  unavailable cleanup uses only TTL-valid exact priors and never derives new
  descendants. Legacy unversioned entries are re-derived only when independently
  attributable on the current tick; unverifiable legacy entries are intentionally
  dropped.
- **PowerShell `Stop-Tree` remains a closed-set executor.** It still stops only
  the target list supplied by Python after pid/start checks; it does not rediscover
  descendants with `Get-CimInstance` or expand by raw `ParentProcessId`.

## [0.59.1] - 2026-07-04

### Fixed

- **Team Console write-spine hardening.** The executor now treats frozen active
  intent plans as untrusted input: before any reconciliation or send it
  re-resolves the current actor, recipient semantics, bus kind, content, and
  exact stable-meta shape. Forged or drifted plans deny with
  `plan_revalidation_failed` and zero sends; `GET /api/intents` surfaces the
  terminal code. Broadcast audiences and reply anchors are re-derived at drain
  time, so roster/group/role/anchor drift requires a fresh operator requeue
  rather than signing an unverifiable frozen recipient.
- **Intent drain liveness and corruption hardening.** Intent and supervisor
  reclaim now use a pid-start-aware owner identity check: live/unknown owners
  remain non-stealable unless a start token is confidently different, and
  unreadable start tokens degrade to conservative `None`. Torn/corrupt active
  intent JSON is quarantined under reset-preserved
  `.agenttalk/control-audit/intents-invalid/` before drain, and terminal active
  intents with unparseable timestamps no longer linger forever against the cap.

## [0.59.0] - 2026-07-04

### Added

- **Team Console write actions — opt-in intent queue (`--enable-actions`, OFF by default).**
  The read-only console becomes a control surface: the browser can **send / reply / propose /
  broadcast** through a fail-closed intent queue. The web tier only APPENDS a typed intent
  (`POST /api/intent`, gated in order by a per-run CSRF token + Host allowlist + `Origin==self`
  + kill-switch + body/rate caps + schema); a supervised **executor** (`agenttalk supervise
  --drain-intents`) is the SOLE actor — it derives the author server-side via `resolve_web_actor`
  (operator-facing liaison, else sole lead, else fail-closed), never trusts a browser-supplied
  identity, and applies through `store.send()`. Delivery is idempotent (pre-send attempt-floor
  dedup + confirmed-dead-only reclaim + a `supervisor.instance.lock` singleton), so a stalled or
  reclaimed executor cannot double-send. `GET /api/intents` shows honest queued/applied/denied
  state; `GET /api/preflight` (read-only) surfaces setup status. **When actions are off the
  console is byte-for-byte the shipped read-only surface** (`POST` → 405, no `/api/session`, no
  `state/intents/`).
- **`agenttalk start` bootstrap.** One command to launch the console + supervisor for an
  already-configured team (guarded `--init-if-absent`: refuses without an explicit location and
  `--agents`; never guesses a cwd/roster).
- **`/` now serves the Team Console.** The old message-list dashboard is removed; `/` and
  `/dashboard` both render the console.

## [0.58.5] - 2026-07-04

### Changed

- **Supervisor Windows launches now default to hidden windows.** `supervisor.json`
  accepts `window_style` globally and per agent/profile (`hidden`, `minimized`,
  `normal`; per-agent/profile wins). Invalid values default to `hidden` with a
  supervisor warning. The generated PowerShell passes `-WindowStyle` on every
  managed launch path, and hidden wrapped agents set a wrapper marker so the
  per-turn CLI child is spawned with Windows `CREATE_NO_WINDOW` instead of
  opening its own console.

### Fixed

- **Wrapped Windows agents suppress benign child-stdout pipe teardown errors.**
  Windows overlapped stdout pipes can raise `OSError: [Errno 22] Invalid
  argument` or broken-pipe errors during normal end-of-stream teardown. The
  wrapper now treats those as ordinary stream exhaustion instead of logging
  finalizer noise or classifying a completed turn as an infra/outage failure.

## [0.58.4] - 2026-07-03

### Added

- **Bounded in-turn work heartbeat (wrapped-Claude false-STUCK fix).** During a long
  non-streaming turn the idle heartbeat is blocked and the framework heartbeat stamps only
  on streaming progress, so a wrapped Claude (`stuck_after_seconds=180`) could be falsely
  STUCK_RECOVERed mid-turn during legitimate >180s silent work. A new wrapper-side ticker
  (`agenttalk.wrapper.work_heartbeat`) stamps the same supervisor heartbeat while the
  per-turn child is alive — immediate first stamp, then every `interval_seconds` (default
  30) — bounded by `max_turn_seconds` (default 900): past the cap only real progress
  refreshes liveness, so a genuinely hung silent turn is still recovered at
  `max_turn_seconds + stuck_after_seconds`. Default-ON for wrapped **Claude** continuous
  loop + managed lead-loop; **default-OFF for wrapped Codex** (its 2400s threshold and
  watchdog-preemption math are unchanged) and for one-shot (the ephemeral lifecycle has no
  stale-heartbeat consumer). Config: `work_heartbeat: { enabled, interval_seconds,
  max_turn_seconds, allow_high_interval }` in `supervisor.json` (per-agent block wins over
  global). Guards fail visibly (launch config-blocked path), never silently coerce: an
  enabled config with a non-numeric/non-positive value, or an interval above
  `min(60, stuck_after/3)` without `allow_high_interval=true`, refuses the launch. A failed
  turn still ends with NO fresh heartbeat (the ticker stops, synchronized against in-flight
  stamps, before the failure-path clear). The ticker never writes health and never kills
  anything; a best-effort diagnostics record lands in `state/work-heartbeat/<agent>.json`
  (not a supervisor input).

## [0.58.3] - 2026-07-03

### Fixed

- **Packaging: the wheel is installable again.** v0.58.0–v0.58.2 could not be
  `pip install`ed from a tag — the wheel build failed with *"A second file is being added
  to the wheel archive at the same path: `agenttalk/web_static/console.css`"*. The Team
  Console's static assets live under the packaged `src/agenttalk/` dir (so they already ship
  as package data), and a redundant `force-include` in `pyproject.toml` added them a second
  time. Removed the `force-include`; the assets still ship, verified by an actual wheel build
  + install. (CI ran pytest + bandit but not a wheel build, which is why this slipped through
  three releases — a wheel-build gate is being added to CI.)

## [0.58.2] - 2026-07-03

### Fixed

- **`agenttalk doctor` now surfaces a wrapped supervised-Codex runtime-preflight failure as
  an error.** `_check_supervised_codex` accepted a runtime checker but discarded it, so a
  wrapped supervised Codex that can't run `agenttalk` in its workspace was never flagged — the
  supervised loop could wedge silently. Doctor now runs the runtime preflight for a wrapped
  Codex and reports a blocker as an `error` (details carry the greppable marker
  `agenttalk-runtime-preflight-FAILED`, with the blocker in `fix` and `data[agenttalk_runtime]`),
  so it holds the agent. The preflight itself (`preflight_agenttalk_runtime`) already shipped in
  a prior release; this closes the last wiring gap.

## [0.58.1] - 2026-07-03

### Fixed

- **Supervised wrapped Claude agents now receive write grants automatically.** A wrapped
  agent's supervisor `session_args` is empty, so the `{PERM_MODE}` substitution never
  reached the child — a supervised wrapped Claude launched read-only and auto-denied every
  write (previously worked around by putting `--permission-mode` in the supervisor tail).
  `agenttalk wrap --loop` now applies the same resolved `claude_permission_mode` (default
  `bypassPermissions`) the supervisor uses for a non-wrapped Claude to the child argv. It is
  a no-op for codex, for an empty mode, and when the operator already set `--permission-mode`
  in the tail — in both the separated (`--permission-mode <mode>`) and GNU
  (`--permission-mode=<mode>`) forms, so an explicit operator tail always wins. Retires the
  interim config workaround.

## [0.58.0] - 2026-07-03

The web dashboard is now the **Team Console** — a five-view operator console for observing a
live multi-agent team, recreated from the operator's high-fidelity design. Read-only this
release; operator write-actions (restart / defer / dismiss / requeue) land later behind an
explicit `--enable-actions` opt-in with a CSRF token.

### Added

- **Team Console at `/dashboard`** — five client-switched views: **Team overview** (per-agent
  status / capacity / heartbeat cards + a live activity rail), **Conversations** (a
  who-talks-to-whom graph + active-thread list), **Attention** (a ranked "needs a human"
  queue), **Sessions** (full message-thread transcripts), and **Agent detail** (current work,
  a ~30-minute health timeline, capacity meters, supervisor state, owned domains). Light/dark
  themes, five accents, and a comfortable/compact density toggle, persisted in `localStorage`.
- **`GET /api/attention`** — the ranked attention queue (escalations, gate holds, dead
  letters, lead-loop-unarmed, plus derived stuck agents) as JSON. Envelope-only and
  fail-safe: a corrupt/uninitialized root degrades to `errors`-as-data, never a 500.
- **`GET /api/thread/<rid>`** — one thread's full transcript, the only route that carries
  message bodies. `rid` is validated before any disk touch; messages pass the same
  roster/kind/HMAC validation as the rest of the dashboard; bodies render via `textContent`
  only. Root-aware via `?root=<label>`.
- **`/api/state` per-agent additions** (all absent-not-null): `cli`, `capacity` (rate /
  context %), `wrapped` / `restartable`, `owned_domains`, a synthesized `task` line, and a
  best-effort in-memory `health_timeline`. Per-thread: `verdict`, `active_review`, `opener` /
  `opener_peer`. Schema stays v1 (additive only).

### Changed

- The dashboard's CSS and JS are now **served static assets** (`/static/console.css`,
  `/static/console.js`) rather than an inline string, which lets the console
  Content-Security-Policy drop `style-src 'unsafe-inline'` for `style-src 'self'` — a net
  tightening. The console builds all DOM via `createElement` / `textContent` (never
  `innerHTML`); message bodies and every bus-derived string are treated as untrusted.

### Internal

- `/api/state` remains body-free, now regression-enforced by a body-content sentinel over the
  whole payload (not just key names). The server stays read-only (GET/HEAD only; the
  full-tree-hash no-mutation regression covers the new routes). System font stack (no remote
  fonts) keeps `default-src 'none'` intact.

## [0.57.1] - 2026-07-02

Fast-follow polish for the operator attention queue: the fresh-review nits, the north-star
`--stats` instrumentation, and the F8/F9 review fold (degraded-input warnings now carried on
`--stats`, and an honest no-body-reads claim).

### Added

- **`agenttalk attention --stats`** (add `--json`) — derived counts of what the queue
  routes: surfaced-active total + by source, dispositioned counts
  (deferred/dismissed/resolved/answered-elsewhere), and the oldest active dwell. Same reads
  as the queue (no new state, no writes); it adds no reads beyond the attention-queue
  collector and does not inspect message-body content. The stats view carries the same
  degraded-input warnings as the queue (torn disposition log / no liaison), so a partial read
  never looks complete.
- **`attention show --item`** gains `--include-deferred` / `--include-dismissed` /
  `--include-resolved` / `--all`, so a dispositioned item stays auditable by id (previously
  `show` could only display an active item).

### Changed

- `attention` typed-field validation now requires the **wrapped form** (`meta` with an
  `attention` key); a `meta` without that key is "no typed block" and validates clean, so a
  caller passing a full message `meta` with unrelated keys gets no spurious errors.
- `needed_by` accepts a naive datetime (treated as UTC); the validation message and
  `--needed-by` help now say so (they previously said "timezone-bearing", contradicting the
  parser). Internals now share one ISO parser (`parse_iso_dt`).
- `dead-letter list` and the doctor dead-letter warning now point at the requeue-then-resolve
  flow: a `requeue` re-injects a fresh copy but preserves the original, so a handled
  dead-letter stays listed until you `dead-letter resolve` it. We deliberately do not
  auto-quiet (it could hide a real unhandled poison). README documents the flow.

### Internal

- Removed dead `_now_iso` rank plumbing (never populated) and corrected the `rank_key`
  docstring to describe `sort_items`' actual ordering.

## [0.57.0] - 2026-07-02

**Supervisor hardening**: the external supervisor gains the safety controls that make real,
unattended auto-recovery (kill + relaunch of a stale agent) tolerable to run on a live
machine — an operator kill-switch, an independent dead-man's-switch mail-age alarm, and a
durable OS-level host — plus PID-reuse and restart-reconciliation fixes.

### Added

- **Kill switch** — `.agenttalk/supervisor.kill` (presence-only). While armed, every mutating
  supervisor action is frozen: process kills, launches, state/snapshot writes, and
  notifications all refuse; read-only paths (`--report`, `--plan`, `deadman`, `status`) keep
  working. The guard is re-checked at each mutation boundary (not only at tick start), so a
  switch flipped mid-tick stops the rest of the action. `supervise --report` surfaces
  `kill_switch_active`.
- **`agenttalk deadman`** — an independent mail-age SLO alarm, deliberately separate from the
  supervisor. It is content-blind (envelope only) and fails **closed**: unparseable message
  files or unknown/unparseable actionable ages raise and exit non-zero rather than silently
  passing, so a stalled or corrupted mailbox can never read as healthy. Exit 3 = stale owed
  work or a fail-safe error. Ships with a `deadman.ps1` wrapper for scheduled hosting.
- **Durable hosting** — `supervisor-task.ps1` installs a current-user Scheduled Task that runs
  the supervisor at logon with auto-restart on failure; `docs/supervisor-hosting.md` documents
  the hosting recipe (semantic/content-blind output, no supervisor-state dependency).

### Fixed

- **Start-time-guarded kills** — the planner never emits a kill target without a recorded
  process start time, and `Stop-Tree` skips any target missing a start time, so a recycled
  PID can never be mistaken for a supervised process.
- **Restart reconciliation** — after the supervisor itself restarts, liveness is re-derived
  from the bus heartbeat rather than trusting stale recorded PIDs.

## [0.56.0] - 2026-07-02

The **operator attention queue**: a derived, ranked, deduped read-only view over the
signals that already need a human — pending `needs_operator` escalations, config-blocked
holds, dead letters, gate/close HOLDs, unarmed lead-loops — plus durable operator
*dispositions* (defer / dismiss / answered-elsewhere) so a decision, once made, stays made
until the underlying situation actually changes. Creates no new message kind and no new
work objects; mutates nothing except its own append-only disposition log.

### Added

- **`agenttalk attention`** — a single ranked view of everything awaiting the operator,
  built from cheap state reads (no git/lane recompute; a degraded source becomes a bounded
  warning row rather than blanking the queue). Sources include capacity (threshold-tripped
  only) and published close HOLDs. `--all` / `--include-deferred` / `--include-dismissed` /
  `--include-resolved` widen the view; `--source`, `--limit`, `--json`, and `attention show
  --item` narrow it. The read-only view works even with no liaison/sole-lead configured
  (global sources surface with a `no_liaison` warning; only per-recipient escalations are
  skipped).
- **Operator dispositions** — `attention defer|dismiss|answered-elsewhere --item <id>
  --reason <text>` (defer also needs `--until <ISO>`, validated on write and re-checked on
  read so a bad timestamp never hides a blocking item). Authority is the operator-facing
  liaison, or the sole lead when none is configured, resolved from `--from`/`$AGENTTALK_SELF`
  (no `--by`). Dispositions are **snapshot-bound**: they hide an item only while its
  identifying *content* is unchanged, so a changed source (e.g. a different config fault for
  the same agent, or an expired defer) resurfaces automatically. The legitimacy guard is
  re-enforced on read (the disposition log is untrusted), so a forged/hand-edited line cannot
  hide a blocking item. `dismiss` is refused for blocking sources (`needs_operator`,
  `dead_letter`, and non-advisory holds) — those must be repaired, answered, or deferred,
  never dismissed.
- **Typed escalation fields.** `agenttalk escalate` gains `--decision`, `--why`, `--option`
  (repeatable), `--recommendation`, `--risk-if-ignored`, `--risk-severity`, `--confidence`,
  `--priority`, `--needed-by`, and `--affected`, written as a canonical nested
  `meta.attention` block. Validation is strict at the CLI write boundary (exit 2 on a
  malformed field, nothing sent); the reader is fail-safe (an unparseable block downgrades to
  an untyped item with a warning and never hides the escalation).
- **`agenttalk dead-letter resolve`** — an operator decision distinct from `requeue`: marks a
  poison message handled out-of-band, **preserving** the payload, and drops it from the
  default `dead-letter list`, the doctor dead-letter warning, and the attention queue. The
  central disposition log is authoritative; a best-effort `.resolved.json` sidecar aids
  copied-sink readability. `dead-letter list` gains `--resolved`/`--all`; `dead-letter
  requeue` gains `--force-resolved --reason` to reopen a resolved item (audited).
- **Doctor** surfaces torn/invalid disposition lines (`attention_dispositions`, WARN-only)
  and its dead-letter check is now resolved-aware.

### Notes

- The disposition log (`.agenttalk/attention/dispositions.jsonl`) is append-only,
  latest-valid-by-(item, action-family), fsync'd under the store lock, skip-invalid on read,
  and preserved by `reset` and `reset --archive`.
- Capacity surfaces only when a snapshot is threshold-tripped (a rate limit reached, or
  primary-budget/context ≥ 90%); close HOLDs surface for PUBLISHED closes whose snapshotted
  verdict is HOLD (read cheaply, no gate recompute). Routine headroom and in-progress closes
  stay silent.
- v1 limitations: no bulk/group dispositions (one `--item` at a time); dedupe is
  display-only (duplicate signals collapse in the view but each keeps its own id and can be
  dispositioned independently).

## [0.55.1] - 2026-07-02

Follow-up to 0.55.0: observability for the supervised-Codex launch path, plus a
test de-flake. Advisory only — no supervisor planner/executor/classifier behavior
changes.

### Added

- **Doctor L4 visibility for supervised Codex launches.** A new advisory
  `supervised_codex` check resolves each configured Codex agent's launch (base CLI
  + pinned interpreter) and runs timeout-bounded, exception-safe probes against an
  env projection built for launch — per-agent `agent.env` overlaid on the
  managed pins, with case-insensitive collision detection on the critical launch
  keys (`AGENTTALK_PY`/`CODEX_HOME`/`PYTHONPATH`/`AGENTTALK_ROOT`), matching the
  Windows PowerShell launch inputs. It reports OK only when that configured
  projection is complete and every required probe passes; a drifted/broken
  override or a failed probe is `WARN` (never a silent `None`). This is
  configuration/preflight evidence, not proof of the exact environment delivered
  across the native child boundary; see the Unreleased known limitation. A
  separate read-only `config_blocked_holds` check surfaces parked agents with
  remediation. Advisory (OK/WARN only, no ERROR).

### Fixed

- **Doctor no longer crashes on a corrupt `supervisor.json`.** A valid-JSON but
  non-dict config (a top-level array/string/number) previously raised through
  `doctor.run()` and lost every other check; it now degrades cleanly. Malformed
  per-agent `env` shapes are likewise handled without crashing.
- **Deterministic composing-wait regression test.**
  `test_scoped_wait_composing_extends_when_cursor_exceeds_baseline` now drives a
  fake clock instead of real sleeps, removing a Windows CI flake while still
  failing if the `scan_since = min(floor, baseline)` guard regresses.

## [0.55.0] - 2026-07-02

Wrapped-Codex now works out-of-the-box on Windows. This release closes a whole
class of launch/runtime failures found in the field and a follow-up sweep, across
three coordinated layers. (Subsumes the proactive launch preflight deferred from
0.54.1.)

### Fixed

- **Unspawnable base CLI no longer causes a silent retry-storm (spawn resolution).**
  On Windows there is no `codex.exe` on `PATH` (only an npm shim), so
  `subprocess(['codex', ...])` failed with `WinError 2` / `FileNotFoundError` and
  was misclassified as a transient outage and retried forever. The wrapper now
  resolves the base CLI (`PATH`/relative/absolute + an `AGENTTALK_CODEX` override;
  the npm-Codex shim is followed to the exact vendored native `codex.exe`, else it
  fails closed), and a pre-loop launch preflight blocks before consuming any
  message. Spawn `FileNotFoundError`/`ENOENT`/`ENOEXEC`/`WinError 2/3/193/267` now
  classify as `config_blocked` (launch); `WinError 5`/`EACCES`/`EPERM` as
  exec-denied. A durable, agent+state-validated `config_blocked` hold parks the
  agent (no kill/relaunch) across the health TTL until the operator repairs the
  config; `request-restart` overrides and a clean preflight self-clears.
- **Bus writes work under `-s workspace-write` (interpreter pinning).** `python -m
  agenttalk` assumed `python` was on the sandbox `PATH`, which Codex's
  `workspace-write` tool shell strips. The wrapper now pins an absolute interpreter
  via `AGENTTALK_PY` (plus `AGENTTALK_ROOT`) in the child env, and the prompt and
  the seven Codex bus skills invoke it (with a `python -m` fallback for unwrapped
  use). An out-of-workspace interpreter needs a one-time operator `--add-dir` (the
  sandbox is never auto-widened); `-s danger-full-access` remains a documented
  last resort.
- **A failed required bus write can no longer be masked and committed (bus-write
  classifier).** The Codex adapter now carries `command_execution` exit status; a
  required durable write (`reply`/`send`/`escalate`) that positively fails is
  classified fail-closed and parked/redelivered instead of reported as success and
  losing the reply. Recognition models Python's CLI grammar (interpreter + `-m
  agenttalk` vs script/`-c`/terminating options) and fails open on any unrecognized
  token, so a normal command (e.g. `rg agenttalk reply`) is never false-matched as
  a bus write and a healthy message is never wrongly dead-lettered.

## [0.54.0] - 2026-07-01

### Fixed

- **Wrapped-Codex bus commands no longer denied by the Codex Windows sandbox (field P0).** A wrapped Codex
  managed lead-loop could never complete a turn: the sandbox denied executing the agenttalk console-script
  shim, and Codex tended to reach for an out-of-workspace agenttalk source checkout (a sibling of the
  workspace, outside the sandbox) which was also denied. The denial was misclassified as transient infra and
  retried, so the loop never progressed. The wrapper prompt (`_DEFAULT_RULES` + `_CADENCE_RULES`) and the
  bundled Codex bus skills now anchor all bus writes to `python -m agenttalk` run from the workspace /
  `AGENTTALK_ROOT`, and explicitly forbid cd/import/referencing an out-of-workspace or sibling agenttalk
  source checkout.

### Added

- **`config_blocked` failure class for deterministic exec/permission denials.** Spawn `PermissionError` /
  `EACCES` / `WinError 5`, tight terminal bus-denial text, and `command_execution` bus-denial output now
  classify as `config_blocked` (evaluated before infra/poison). The loop PARKS the head - no cursor commit,
  no dead-letter, no retry storm - escalates once with command/error/remediation, and keeps the heartbeat and
  lead-loop lease fresh until an operator repairs the config and requests a restart. A resume-side denial is
  classified before the fresh-session self-heal, so a bus denial can never be masked by a clean retry and
  committed. Rate-limit (429/529/5xx) stays infra; content-policy stays poison. Wrapper health surfaces the
  parked `config_blocked` state (classified before the generic spawn-error branch) instead of an outage.

### Changed

- **`agenttalk-send` skill no longer suggests an editable source install as an in-turn remedy.** A missing
  `python -m agenttalk` now directs the operator to install agenttalk non-editable into the runtime Python or
  intentionally run from the agenttalk workspace, instead of `pip install -e <path>` (the misconfiguration
  behind the field denial). The skill-currency lint was also extended to catch bare multi-line inline
  `agenttalk` snippets and wrapper cadence prompt text.

## [0.53.1] - 2026-07-01

### Fixed

- **`test-security` skill: Procedure step 4 aligned with the Hard Safety Boundary.** The step-4 wording
  previously allowed live network / destructive probes "unless the operator approved the environment," which
  contradicted the skill's hard boundary. It now states operator approval covers only the in-repo test
  environment and is never a license for external targets, network/DoS activity, exploit development beyond
  the repo test surface, or detection-evasion - consistent with the boundary section.
- **CI: gitleaks false positive on a test fixture.** The redaction test's deliberate fake secret
  (`SECRET_HEALTH_LEAK_74f78b` in `tests/test_wrapper_health.py`, injected and then asserted ABSENT from the
  health output) tripped the `generic-api-key` rule; a targeted inline `# gitleaks:allow` suppresses it
  without weakening the test or broadening secret scanning (no `.gitleaks.toml` / no scanner-wide allowlist).

### Upgrade

```powershell
python -m pip install "git+https://github.com/zoolok17/agenttalk.git@v0.53.1"
```

## [0.53.0] - 2026-06-30

### Added

- **Advisory wrapper agent-health signal (supervisor recovery aid).** The wrapper now classifies an agent's
  recent activity - from the data it already sees (normalized events, the INFRA/POISON/AMBIGUOUS drive-failure
  taxonomy, the turn watchdog, adapter rate-limit signals) - into a small health enum (`idle_waiting`,
  `working_turn`, `working_silent`, `stuck_suspected`, `rate_limited_or_outage`, `degraded_output`,
  `errored_poison`, `errored_ambiguous`, `crashed_or_exited`, `unknown`) and writes it to an adjacent,
  atomically-written `state/<agent>.health.json`. The heartbeat format is untouched and remains the sole
  liveness authority. The supervisor consumes health **advisory-only**: a fresh working state may *delay* an
  automatic recovery, but health is **never the sole reason to kill** - every existing kill prerequisite
  (stale heartbeat, can-confirm-stuck, protected/operator-facing/lead, backoff, readiness cap,
  start-time-guarded targets, wrapped-codex watchdog precedence) still applies, and an explicit human
  `request-restart` is never blocked. Missing/corrupt/stale health (including impossible future-dated
  timestamps beyond a small clock skew) degrades to `unknown` and never vetoes recovery indefinitely. The
  health schema is redacted by construction: no message bodies, prompts, model output, tool output, or
  transcript text. Surfaced as advisory metadata in `status`/`report`/`plan` and the web status. No terminal
  scraping, no spec-kitty coupling.

### Upgrade

```powershell
python -m pip install "git+https://github.com/zoolok17/agenttalk.git@v0.53.0"
```

## [0.52.0] - 2026-06-30

### Added

- **Three new assurance devkit skills - performance, security, and documentation testing.** Fill the
  executable-evidence gaps in the devkit (which already covered code, review, unit/integration QA, and doc
  writing/review):
  - **`test-performance`** - executed benchmark evidence (workload, dataset, budget/baseline, environment,
    warmup, repetitions, variance policy, regression threshold, commands, artifacts, residual risk). Returns
    needs-info rather than a green claim when no stable workload/budget exists; routes optimization to
    `craft-code` after measurement, never optimizes in-skill.
  - **`test-security`** - executable security/abuse-case testing (authz, input validation, injection,
    path/env/command handling, unsafe deserialization, secrets/log hygiene, dependency/supply-chain),
    distinct from `review-code`'s security review. Carries a prominent hard safety boundary: authorized,
    defensive, in-repo testing of this project only - no external targets, no network/DoS, no exploit
    development beyond the repo test surface, no detection-evasion; stop and escalate outside that boundary.
  - **`test-docs`** - executable documentation checks (doctests, snippet runners, link checks,
    generated-reference drift, code-vs-doc assertions), complementing `review-docs` (which stays adversarial
    prose/accuracy review). `routing.md` is corrected accordingly (it previously said not to use a separate
    docs-QA skill).
  All three are `category: assurance`, emit the existing `qa-result` evidence profile (no new profile), and
  install to both the Claude and Codex Agent-Skills dirs. No new generic testing skills were added
  (`test-coverage`/`test-integration`/`qa-strategy`/`tester-qa` already cover unit/integration/automation).

### Upgrade

```powershell
python -m pip install "git+https://github.com/zoolok17/agenttalk.git@v0.52.0"
```

## [0.51.0] - 2026-06-30

### Changed

- **Durable-listening guidance: supervised `wrap --loop` is now the documented default for unattended
  listening.** A chat-window listener is best-effort — the host CLI, a compaction, or the terminal lifecycle
  can interrupt it (Claude Code reaps in-window background `agenttalk wait` tasks, notably across compaction;
  Codex windows tolerate manual listening only as a human-supervised stopgap). The `agenttalk-listen` skills
  (both Claude and Codex copies, in lockstep) now state this, require agents to represent listening as
  best-effort unless running under supervised `wrap --loop`, and forbid claiming always-on listening from a
  chat window — framed via the existing wakes-are-latency-not-state principle (a missed wake costs time, not
  message durability; recovery is via `sync`/`threads` after a restart or compaction). README, the agent
  manual (`docs/AGENT-MANUAL.md`), and the supervisor tutorial are updated to match, and new skill-lint
  content asserts pin the durable-listening contract. Docs / skill / test-content only — no runtime change.

### Upgrade

```powershell
python -m pip install "git+https://github.com/zoolok17/agenttalk.git@v0.51.0"
```

## [0.50.0] - 2026-06-30

### Added

- **spec-kitty lane seam in the `sk-loop` skill — one ordered, validated transition recipe.** Replaces the
  manual two-step seam (`move-task`, then a separate wake) that left tasks half-moved and the loose review note
  that could block a lane move. The skill now: probes the installed spec-kitty CLI + lane set first and fails
  loud rather than emitting a lane the CLI may reject (real 1.0.2 lanes `planned`/`doing`/`for_review`/`done`,
  with `in_progress` only an observed alias for `doing`); re-derives the agent's exact transition from
  `spec-kitty next`; **moves the spec-kitty lane FIRST, then wakes** (never wakes on a failed move; `move-task`
  exit is the sole authority); and routes review feedback onto the agenttalk bus as the durable record, with the
  spec-kitty `--review-feedback-file` written to the OS temp dir **outside** the mission tree so a stray review
  note can never block the move. Approve is `for_review -> done` (the invalid `--to approved` is removed); reject
  is `for_review -> planned` with no default `--force` (operator escape hatch only). Wakes carry a structured
  `transition_key=sk:<mission>:<wp>:<from>:<to>:<verdict>`; a wake missed by a crash self-heals on the ~30s
  sk-loop poll (named as the repair mechanism — do not lengthen the in-loop wait to listen-mode 1800s). A
  cleanliness diagnostic is advisory only and fails open. Skill-only — nothing in the generic core learns
  spec-kitty lanes or flags. New skill-lint guards pin the corrected lanes and forbid the stale forms.
  Docs: `docs/AGENT-MANUAL.md`.

### Fixed

- **`sk-loop` spec-kitty PATH fallback corrected.** The Codex sk-loop sandbox note told agents to fall back to
  `python -m spec_kitty` when `spec-kitty` is not on PATH, but that module does not exist — the console-script
  entry point is `specify_cli:main` (a function), so no `python -m` form resolves. The skill now prefers the
  `spec-kitty` console script (on PATH or its full Scripts/bin path) and documents
  `python -c "from specify_cli import main; main()"` as the only working pure-python fallback; the valid
  `python -m agenttalk` fallback is retained. A lint guard forbids the broken module forms from regressing.

### Upgrade

```powershell
python -m pip install "git+https://github.com/zoolok17/agenttalk.git@v0.50.0"
```

## [0.49.1] - 2026-06-30

### Fixed

- **Test flake: `test_config_lock_breaks_stale_dead_pid` de-flaked at the root.** The test mocked
  `store._process_alive`, but the config-lock stale-break path (`_break_stale_lock`) decides via
  `store._process_liveness` — a *separate* function — so the mock was ineffective. On a CI runner where
  the planted dead-pid (4242) happened to be a live process, the stale-break correctly refused and the 2s
  acquire timed out (the intermittent CI red seen on some OS/Python jobs). The test now mocks
  `_process_liveness -> PROC_DEAD`, making the stale-break deterministic regardless of the runner's live
  pids. Test-only; no production change (the never-break-a-live-holder behavior is unchanged).

### Upgrade

```powershell
python -m pip install "git+https://github.com/zoolok17/agenttalk.git@v0.49.1"
```

## [0.49.0] - 2026-06-30

### Added

- **`test-integration` devkit skill (Tier 1b) — completes Tier 1.** An assurance skill for validating
  behavior across *real* integration boundaries (CLI + store, filesystem, config loading, migrations,
  multiple modules, process/supervisor interactions): prefer real boundaries where deterministic and
  cheap, use isolated temp roots, never fake the boundary under test, avoid unstable sleeps / live
  services, and record the exact command/result. It runs in two modes — emit `qa-result` evidence when
  reporting QA, or `production-handoff` when handing off production test changes. With it landed, all four
  Tier 1 devkit skills (`qa-strategy`, `fix-ci`, `refactor-code`, `test-integration`) are live and the
  devkit routing index is fully de-interimed.

### Upgrade

```powershell
python -m pip install "git+https://github.com/zoolok17/agenttalk.git@v0.49.0"
```

## [0.48.0] - 2026-06-30

### Added

- **`refactor-code` devkit skill (Tier 1).** A production skill for behavior-preserving restructuring:
  state the behavior-preservation scope first, make no behavior change without explicit approval, keep
  changes local and reviewable, and prove preservation with tests (or explain the exact gap). It emits a
  `production-handoff` record and routes behavior changes to `craft-code`, a red baseline to `fix-ci`, and
  broader test work to `test-coverage`. With this, the devkit routing index is fully de-interimed (the
  `Behavior-preserving cleanup` row and `fix-ci`'s step 4 now route directly to `refactor-code`, with no
  remaining "until it exists" fallbacks). Third of the Tier 1 devkit skills.

### Upgrade

```powershell
python -m pip install "git+https://github.com/zoolok17/agenttalk.git@v0.48.0"
```

## [0.47.0] - 2026-06-30

### Fixed

- **Wrapped-codex turn-1 hang (supervised hung-tool recovery).** A supervised `wrap --loop --cli codex`
  agent whose turn wedged on a hung tool subprocess (e.g. a pwsh that spawned a bare `node` REPL waiting
  on stdin) would never complete the turn, never heartbeat again, and became alive-but-permanently-silent
  with no self-recovery. A new per-turn watchdog (`agenttalk.wrapper.turn_watchdog`, default-on for
  continuous wrapped codex) detects this with a TWO-FACTOR signal -- the turn has run past
  `turn_elapsed_seconds` (1800) AND a non-codex tool descendant has been alive past
  `tool_descendant_alive_seconds` (600), which distinguishes a hung tool from long pure reasoning -- then
  kills the per-turn process tree (leaves-first, START-TIME-GUARDED: it re-reads each target's live start
  immediately before the kill and skips a reused PID; fail-open if the snapshot is unavailable) and
  converts the wedge into a recoverable `ambiguous` turn failure (the message stays pending; repeated
  wedges escalate then dead-letter, never poison). It stamps a narrow recovery heartbeat so the supervisor
  does not preempt the in-wrapper recovery. Reported by another team using agenttalk.

### Changed

- **Wrapped-codex `stuck_after_seconds` default raised 900 -> 2400** so the supervisor's stale-recovery
  never preempts the new turn watchdog (which fires at ~`turn_elapsed_seconds` + margin). The supervisor
  now refuses restart-on-stale (warn-only) for a wrapped codex whose `stuck_after_seconds <=
  turn_elapsed_seconds + 300` unless `allow_low_stuck_after` is set; a single shared predicate decides
  whether the watchdog is effectively live so the wrapper and supervisor can never disagree (a sub-floor
  `turn_elapsed_seconds` without `allow_low_turn_elapsed` disables the watchdog AND keeps normal supervisor
  recovery). Known limitation: a legitimately long-running tool (alive past `tool_descendant_alive_seconds`
  within a turn past `turn_elapsed_seconds`) can be killed; raise the thresholds (or set
  `allow_low_turn_elapsed`) for such agents.

### Upgrade

```powershell
python -m pip install "git+https://github.com/zoolok17/agenttalk.git@v0.47.0"
```

## [0.46.0] - 2026-06-30

### Added

- **`fix-ci` devkit skill (Tier 1).** A production skill for making an *already-failing* local or CI
  check green again: read the failing command and its full log first, classify the root cause (code
  defect, test defect, flaky test, environment, dependency, or CI configuration), apply or propose the
  *smallest* fix that addresses that cause, verify, and emit a `production-handoff` record. Explicit
  `Not For` boundaries route pre-failure test planning to `qa-strategy`, broader coverage to
  `test-coverage`, and product-behavior changes to `craft-code`; it never broadens into feature work,
  drive-by cleanup, or self-approval. Routed in the devkit routing index (the `Diagnose + fix a failing
  local/CI check` row is now live, with a precedence rule and a negative trigger against guessing without
  logs). Second of the Tier 1 devkit skills.

### Upgrade

```powershell
python -m pip install "git+https://github.com/zoolok17/agenttalk.git@v0.46.0"
```

## [0.45.0] - 2026-06-30

### Added

- **`qa-strategy` devkit skill (Tier 1).** A planning skill that decides the QA and review coverage a
  change needs *before* tests are written, a diff is reviewed, or a release is gated: it identifies risk
  areas, recommends test levels and review lenses, states which checks are NOT needed and why, attaches
  cost notes (cheap/moderate/expensive), and names the evidence required for close. It emits a
  `planning-artifact` (a plan, never an approval) and routes implementation to `craft-code`,
  test-writing to `test-coverage`, an already-failing CI command to `fix-ci`, and final approval to the
  review lenses. The devkit routing index is updated (the `Decide which tests/lenses a change needs` row
  is now live, with a precedence rule distinguishing plan-only `qa-strategy` from `test-coverage` /
  `test-integration` / `review-code`). First of the Tier 1 devkit skills.

### Fixed

- **Test hardening: `test_web` transient Windows socket flake.** The read-only dashboard HTTP tests now
  route every client request through a bounded-retry helper that retries ONLY transient connection
  errors (`ConnectionError` / `ConnectionAbortedError` / `ConnectionResetError`, including the
  `URLError`-wrapped connect-phase form - i.e. WinError 10053/10054) and re-raises `HTTPError` and any
  non-transient `URLError` immediately, so the status assertions (403/404/405) are unchanged and a real
  failure is never masked. Bounded attempts; on exhaustion the last transient error is re-raised.
  Test-only; no runtime change. Fixes the intermittent `ConnectionAbortedError [WinError 10053]` seen on
  Windows CI.

### Upgrade

```powershell
python -m pip install "git+https://github.com/zoolok17/agenttalk.git@v0.45.0"
```

## [0.44.0] - 2026-06-29

### Changed

- **Skill-currency check: version-stamp lag is advisory, not a hard failure.** A bundled skill whose
  `reviewed-against` stamp lags the package minor is now a WARN-level finding (a re-review reminder),
  not an error. `Finding` carries a `level` ("error" | "warn"), and the source-tree currency test
  fails only on BLOCKING findings. Real drift stays blocking: a missing/malformed stamp,
  frontmatter/category/evidence-profile failure, evidence stub/profile parity drift, a dangling
  continuation, an unreadable file, and a stale/nonexistent CLI token. This fixes the v0.43.0 failure
  mode (a minor bump reddening CI purely via stamp-lag) and removes the chore of re-stamping every
  skill on every minor release; a stamp now changes only when a skill is actually reviewed/edited
  against that CLI minor. `doctor` still surfaces lag as a WARN. (A hard freshness gate, if ever
  wanted, belongs in a release-readiness lens, not generic lint.)

### Added

- **Listen skills: persistent wait-kill guidance.** A new section in `agenttalk.listen` /
  `agenttalk-listen` (Claude + Codex) for when the harness repeatedly kills an agent's background
  `wait`: recognize repeated kills (do not rely on a clean exit code), stop tight-loop re-arming, and
  escalate over the DURABLE bus first (`agenttalk escalate` is a durable send, unaffected by the
  killed wait) to be relaunched under supervised `wrap --loop` - with own-window reporting only as a
  fallback. A killed wait loses real-time push, not queued data (the bus is durable, the cursor
  monotonic); a repeated kill is NOT a `release`/`end`, so the agent stays recoverable rather than
  winding down.

### Upgrade

```powershell
python -m pip install "git+https://github.com/zoolok17/agenttalk.git@v0.44.0"
```

## [0.43.1] - 2026-06-29

### Fixed

- Bundled-skill `reviewed-against` stamps bumped to `0.43` so the skill-currency check passes on the
  0.43 release line. The v0.43.0 release commit bumped the package version but not the skill stamps, so
  the version-stamp ratchet flagged every bundled skill as minor-lagged and the source-tree currency
  test failed in CI. No functional change to the skills, the lint, or the evidence schema.

## [0.43.0] - 2026-06-29

### Added

- **Skill-devkit currency + evidence foundation (Tier 0 of the devkit evolution).** The bundled
  skill set now has a mechanical staleness guard and a single canonical evidence contract, so the
  devkit can grow without silently drifting from the CLI or the assurance gates.
  - **`doctor` skill-currency check.** A deterministic lint validates every bundled skill's
    `agenttalk` / `python -m agenttalk` command and flag tokens against the live argparse surface
    (recursive, including multi-level subcommands like `relay operator-answer`), enforces
    frontmatter well-formedness, and applies a `reviewed-against` version-stamp ratchet that warns
    on a major/minor lag. WARN-only in `doctor` (never bricks the bus); a source-tree CI test fails
    on bundled-source currency regressions. It scans only fenced code blocks + inline-backtick spans
    (never prose), accumulates shell line-continuations, and stops at the `--` wrapper passthrough.
  - **Canonical evidence reference + in-skill stubs.**
    `skills/devkit/_shared/references/evidence.md` defines the typed evidence profiles
    (planning-artifact, production-handoff, review-result, qa-result, close-ack, na-result),
    marking each field BUS-VALIDATED vs SKILL-POLICY-ONLY. Every validator-backed profile is
    gate-tied by a test against the REAL bus validators (`gates.validate_review_result_evidence`,
    `close.apply_ack`), so a profile can never claim a bus guarantee it does not have. In-skill
    stubs are checked for parity against the reference and the skill's frontmatter profile.
  - **Routing index.** `skills/devkit/_shared/references/routing.md`: a task-to-skill table,
    negative triggers, capacity guidance, and the dual-review (context-preserving + fresh-context)
    rules.
  - **`review-code` tightening.** A machine-visible final verdict (APPROVE / APPROVE-WITH-NITS /
    REQUEST-CHANGES, mapped to the bus status; REQUEST-CHANGES defaults `release_blocker=unknown`)
    plus a small finding-type taxonomy.

### Changed

- All bundled skills carry `reviewed-against` frontmatter; devkit capability skills also carry
  `category` + `evidence-profile`. The `agenttalk-lead` / `agenttalk-listen` skills (Claude + Codex)
  are refreshed for the v0.42.0 contracts (managed lead-loop ownership, the `relay` flow) and the
  operator relay now uses `relay operator-answer` instead of the hand-rolled
  `reply --meta operator_answer=true`, which bypassed the relay audit-integrity guard.
- After upgrading, existing users should re-run `agenttalk install-skills --devkit-only --force` to
  refresh installed skills (otherwise `doctor` warns that the bundled vs installed copies differ).

### Upgrade

```powershell
python -m pip install "git+https://github.com/zoolok17/agenttalk.git@v0.43.0"
```

## [0.42.0] - 2026-06-29

### Added

- **Split-identity lead-loop enforcement.** A lead can now run its team-coordination loop as a
  SEPARATELY-SUPERVISED managed identity that OWNS the team mailbox via a renewable lease - closing
  the failure where "the lead silently un-arms its own control loop" (the lead drops out of the loop
  and nothing notices, so the team stalls with no operator-visible signal). Ships as Slice 1 + four
  work packages (WP1-4), each cross-reviewed + gated:
  - **Managed lease + single-consumer guard (Slice 1).** `state/<agent>.lead-loop-lease.json` is the
    ownership truth; a controller acquires/renews it and a verb-guard blocks a second consumer of the
    same mailbox; `lead_unarmed` is surfaced in status/doctor. Lease steal uses a CONFIRMED-dead
    tri-state liveness probe, so a crashed controller is taken over at once while a live or merely
    uncertain one is never displaced (D-12).
  - **Single authority source (WP1).** One `_lead_loop_authority` computes {managed, liveness,
    expired, heartbeat-stale, stealable, armed, guarded}; steal, the armed detector, and the guard
    all derive from it, so they can never drift apart (for a present managed lease,
    `armed == not stealable` in every case). A timing resolver gives the steal path and the
    visibility paths one shared `heartbeat_stale_after`, keeping `store.py` free of supervisor imports.
    A truthy non-dict supervisor config entry coerces to the default via `isinstance` instead of
    crashing status/doctor/supervise/wrap (the corrupt-config coercion class, D-13).
  - **The lead-loop CONTROLLER (WP2): `wrap --loop --lead-loop`.** A long-running supervised process
    that owns the mailbox for its whole lifetime: acquire-before-loop, a combined renew+heartbeat on
    every idle stamp and streaming event, an ownership gate at every cursor-advance boundary (a lost
    lease stops consumption at once), and three exit states the supervisor reads from an exit marker -
    blocked-acquire (HOLD, no relaunch), valid human release/end (deliberate stand-down, no relaunch),
    and crash/lost-lease (relaunch + re-acquire). The lease token is never leaked to the model child.
  - **The proactive CADENCE TICK (WP3).** When the bus is quiet and the cadence interval elapses, the
    controller drives a SYNTHETIC sweep over a bounded, read-only snapshot (ids + summaries, never
    transcripts, never the lease token): it nudges stalled outbound threads and surfaces dead-letter /
    unrouted escalations, spending a model turn only when something is actionable. It is the timeout
    branch of the same loop (no second consumer/thread) and NEVER advances the cursor, records an
    attempt, or enters the dead-letter path; a failed sweep is controller-HEALTH (backoff + an
    escalation retried until it routes), never message poison (D-14). The cadence health view
    evaluates lease-armed state at the SAME resolved heartbeat window the supervisor/guard use (not
    the bare default), so a wrapped controller is never falsely reported down while it still owns the
    lease.
  - **The mechanical liaison RELAY (WP4): `agenttalk relay`.** Carries the operator's words across the
    human<->bus boundary with an audit stamp and NO new message kind: `relay operator-answer
    --to-request <rid>` validates a pending needs_operator escalation addressed to the liaison and
    routes the operator's answer back to the asking lead-loop; `relay operator-command` relays a
    spontaneous operator instruction to a managed lead-loop, fail-closed to the operator-facing liaison
    (audited `--override --reason` aside). Both handlers are authoritative for the reserved audit meta -
    a caller `--meta` can never forge an audit marker or graft routing onto a relayed message (D-15).
- **Operator-facing surface.** `agenttalk managed-lead-loop set|clear|list`, `agenttalk wrap --loop
  --lead-loop`, `agenttalk relay operator-answer`, `agenttalk relay operator-command`. The lead-loop ->
  operator direction stays the existing `agenttalk escalate`. Rationale + decision log: docs/DESIGN.md
  D-12..D-15.

### Changed (behavior)

- Per-agent supervisor config is read fail-closed: a TRUTHY non-dict entry (an operator typo) coerces
  to the default via `isinstance`, never crashing status/doctor/supervise/wrap startup (the
  corrupt-config coercion class, D-13).
- `reset` clears the lead-loop lease, exit marker, and cadence state (all under `state/`) and PRESERVES
  the dead-letter sink.

### Upgrade

```powershell
python -m pip install "git+https://github.com/zoolok17/agenttalk.git@v0.42.0"
```

## [0.41.0] - 2026-06-28

### Added

- **Dead-letter / poison-message handling for the supervised wrapper loop.**
  A message that fails *deterministically* at the head of a mailbox no longer drives
  an unbounded backoff-restart loop (the v0.30.0 known limitation). The continuous
  wrapper loop keeps a durable per-agent attempt ledger
  (`.agenttalk/state/dead-letter-attempts/<agent>.json`, write-ahead before each
  drive so a crash mid-turn still counts), and when a head message exhausts its
  retry budget it is moved to a recoverable, scan-invisible sink
  (`.agenttalk/dead-letter/<agent>/`) and the cursor advances — never advancing
  unless the original bytes are recoverable, never double-delivering. Failures are
  classified three ways:
  - **poison-eligible** (explicit terminal turn failure + crash-mid-turn) →
    auto-dead-letters at a low *consecutive* cap (K=3);
  - **known-global-infra** (spawn/auth/rate-limit/network/5xx, and a recognized
    retryable transport drop — including one that arrives after the handshake) →
    **never** auto-dead-letters; keeps retrying and escalates at a high ceiling (K=20);
  - **ambiguous/unknown** (partial stream, nonzero-after-start, unattributed
    terminal) → escalates and auto-dead-letters only at the high ceiling.

  No failure class can silently loop forever. Restore is an explicit **requeue**
  (a fresh-id message; no cursor rewind, so it cannot immediately re-poison).
- **CLI + visibility.** `agenttalk dead-letter list` / `show` / `requeue`; the
  dead-lettered count is additive in `status`; `doctor` goes loud when a message
  was dead-lettered with no escalation target, when the lead is the only route, or
  when the sink is unreadable.

### Changed (behavior)

- Failure classification is fail-closed and conservative: poison markers are narrow
  and qualified (e.g. token-bounded HTTP 413, not bare substrings); an unattributed
  terminal failure defaults to *ambiguous* (high ceiling, never the low poison cap);
  and an explicit retryable transport drop — even after a turn has started — is
  classified **infra** (retry + escalate, never auto-dead-letter).
- Dead-letter scope is the **supervised wrapper continuous loop only**; manual
  `listen` and one-shot turns are unchanged (documented v1 boundary).

### Fixed

- A `claude` session that fails to resume now self-heals (fresh session) rather than
  wedging the loop.
- Sink writes are collision-safe and recoverable: a pre-existing payload is never
  overwritten; new bytes land in a uniquely-named sibling, recorded with the original
  message id.

### Upgrade

```powershell
python -m pip install "git+https://github.com/zoolok17/agenttalk.git@v0.41.0"
```

## [0.40.1] - 2026-06-28

### Fixed (fast-follow hardening; origin: 2026-06-28 audit clusters C4/C5)

- **`roster --expertise`** derives curated-note authorship from the curated view
  (not the latest event), so a later uncurated publish can no longer drop a
  verified author's credit. Registry roles + lane-delivery history remain primary.
- **Knowledge anchor staleness now fails closed.** A path/symbol note with no
  `verified_against_sha` baseline is hard-stale (`missing_verified_baseline`); a
  pathless `wp` anchor is hard-stale (`unsupported_wp_anchor`); a `request`
  anchor's `msg_id` must match exactly (no fallback to `request_id`); any anchor
  scan/read failure resolves to unresolvable rather than fresh. All excluded by
  default; visible with `--include-stale`.
- **Knowledge writes are durable and single-path.** `publish` and `curate` share
  one append helper (append under lock + `flush` + `fsync`; directory fsync is
  best-effort and Windows-guarded), preserving append-only history and the
  reader's torn/invalid-line tolerance.
- **`knowledge onboard` is bounded** — `--limit` (default 20), grouped by domain
  then type, deterministic order.
- **Lane delivery is verified before the lane clears.** `lane deliver` reads the
  written delivery artifact back and validates its shape *and* that it records a
  GO verdict with no holds; any mismatch leaves the lane active and exits nonzero.
- **Restart-marker race fixed.** `write_restart_request` and
  `clear_restart_request` share the config lock; a stale clear can no longer
  remove a newer restart marker.

### Changed (behavior)

- `knowledge onboard` output is now capped at `--limit` (default 20).

### Upgrade

```powershell
python -m pip install "git+https://github.com/zoolok17/agenttalk.git@v0.40.1"
```

## [0.40.0] - 2026-06-28

### Security / hardening

Post-audit hardening batch — origin: the 2026-06-28 fresh independent audit (six
independent fresh reviewers). Fixes a cluster of fail-open / authority defects the
normal review cadence had shipped. See `docs/audit-2026-06-28.md`.

- **Gates fail-closed (`gates.py`).** `gate set` / `gate waive` refuse to mutate a
  corrupt `gates.json` (no longer silently clear a corruption HOLD), serialize the
  full read-modify-write under a lock, and treat a required gate recorded under a
  mismatched scope as blocking (not absence=pass). A `severity=blocker` gate now
  HOLDs on every status except validated `green` / active `waived` — a `skipped`
  blocker no longer returns GO. New `tests/test_gates.py`.
- **Lane shared-path approval is all-matching authority (decision D-11).** A touched
  shared path is cleared only when **every** matching shared entry has a fresh
  approval recorded against that entry by an authorized approver. The
  previously-dead `HOLD_SHARED_WRONG_APPROVAL` is now emitted; verdicts revalidate
  persisted approvals against the current epoch/registry; validation rejects
  duplicate normalized shared globs. There is no winner-picking between overlapping
  globs (the ordering heuristic was proven unsound).
- **Wrapper one-shot + release authority.** The one-shot reviewer loop uses a scoped
  receive (no starvation behind unrelated traffic) with a bounded timeout, clears
  its `.waiting` marker on every exit, and `is_release_authorized` delegates to the
  single `loop_exit_relay_authorized` resolver.
- **End-to-end regression test.** New `tests/test_e2e_lifecycle.py` drives the real
  CLI over a temp store + git through the full lifecycle, asserting exit codes, JSON
  verdicts, on-disk state, the `reset` durability boundary, and negative assertions
  that the above bugs stay fixed.

### Changed (behavior)

- A `skipped` `severity=blocker` gate no longer reports GO (it HOLDs).
- Deliberately-overlapping shared lane entries each require their own approval.

Both are stricter (fail-closed) than before.

### Upgrade

```powershell
python -m pip install "git+https://github.com/zoolok17/agenttalk.git@v0.40.0"
```

## [0.39.0] - 2026-06-28

### Changed

- **Stand-down authority: loop-exit (`release` / `end`) now requires a typed,
  human-origin authority envelope.** Idle agents always keep listening; only a
  typed `release`/`end` carrying an authority marker from the authorized relay
  stands an agent down. A lead can no longer take an agent offline with casual
  prose — and prose, notes, and sign-offs never exit a loop.
  - New `release` flags: `--relay-human` (relay a human stand-down) XOR
    `--emergency` (narrow lead override for a malfunctioning agent); both require
    `--reason`. A bare or unauthorized `release` exits `2` and sends nothing.
  - Authority metadata: `release_authority=human|emergency`,
    `operator_decision` / `emergency` / `operator_report_required`, and a
    required `authority_reason`.
  - A single shared classifier (`classify_loop_control` →
    `stop` / `invalid_control` / `ordinary`) replaces the wrapper's old
    `is_stop_signal` and is mirrored in the listen + sk-loop skills. An invalid,
    unmarked, or unauthorized `release`/`end` is committed (so it never
    redelivers) and reported, and the loop **keeps listening**.
  - Authorized relay = the `operator_facing` liaison if configured, else the sole
    active `role=lead`; fails closed if neither exists (distinct from the broad
    kill-protection set).
- **Behavior narrowing:** a *received* unmarked `end` no longer winds down peers.
  Previously `kind=end` from any sender stopped a listener; now a received `end`
  must carry the authority envelope. `agenttalk end` still lets the **caller**
  leave and export its own transcript (self-exit is unchanged).

### Upgrade

```powershell
python -m pip install "git+https://github.com/zoolok17/agenttalk.git@v0.39.0"
```

## [0.38.0] - 2026-06-28

### Added

- **`agenttalk knowledge` — a lean append-only pointer layer for durable team
  memory (middle-tier Phase 2).** Typed pointer-notes (`seam` / `gotcha` /
  `decision` / `pointer`) anchored to code or threads — not a knowledge database.
  - `knowledge publish` / `curate (verify|retract)` / `pull` / `search` /
    `onboard`. Store at `.agenttalk/knowledge/notes.jsonl`, append-only, current
    view = latest valid event by `(domain_id, key)`, preserved by `reset` like
    `domains.json`.
  - **Capture-open, curate-gated.** Any active agent may publish an `uncurated`
    note; domain owners/curators (and a lead override with a required reason)
    verify, supersede, or retract. Uncurated notes never shadow verified ones in
    the default `pull`.
  - **Anchor-relative staleness.** A note is hard-stale only when its anchor
    changed between `verified_against_sha` and HEAD (path renamed/deleted/
    changed), or its domain / registry hash / SHA is gone; HEAD merely moving
    with the anchor unchanged is a `verified_sha_not_head` caution that is still
    shown. Fails closed when git cannot determine the anchor delta.
  - **Pointer-not-mirror.** Bodies are byte-capped, untrusted data carrying the
    insight not already in the artifact; consumers reverify anchors before acting.
  - Persisted records are validated **as events** (registry hash, SHA shape,
    allowed authority states, event-kind/state matrix), so a forged `verified`
    publish cannot bypass the curate gate and a malformed line cannot hide a
    valid note.
  - `roster --expertise` derives from domain roles + lane-delivery history
    (curated note counts only as a weak secondary; never raw uncurated counts).
  - `doctor` surfaces corrupt/torn knowledge lines.

### Notes

- **Generic and advisory.** agenttalk owns schema, validation, and staleness; the
  project owns `domains.json`, note keys, and curation decisions. Coexists with
  spec-kitty (knowledge may point at WPs but never becomes WP state).
- Known (fast-follow): a curate event without `curated_at` / `updated_at`
  timestamps is currently accepted. This is audit-completeness only — it does not
  affect the curation gate, folding, or staleness.

### Upgrade

```powershell
python -m pip install "git+https://github.com/zoolok17/agenttalk.git@v0.38.0"
```

Additive and opt-in; knowledge is used only when you `knowledge publish`.

## [0.37.0] - 2026-06-27

The lane deliver-gate (middle-tier Phase 1). A **lane** scopes an assignee to a
domain (and optional path subset); `lane deliver` gives a trustworthy
point-in-time verdict that the work is in-bounds, current, gate-clean, and
merge-tree-clean — consuming the existing domains registry and assurance gate.
Advisory by design: it is a coordination gate that produces durable evidence, not
a file lock, a Git authorization, or a parallel gate.

### Added
- **`agenttalk lane` (assign / check / deliver / status` + `approve-shared`).**
  - `assign` opens a lane over a `domain_id` (+ optional repo-relative path
    prefixes), stamping base/target SHAs, epoch, and the domains registry hash;
    disjointness vs other active lanes is validated under a lock (read-validate-write).
  - `check` (read-only) and `deliver` compute changed paths from `git diff
    --name-status -z -M -C`, classify them with the **same** matcher as domain
    ownership (segment-aware, casefold-consistent), run **merge-tree** as the
    conflict authority (honest-degraded → HOLD; never infers clean), check the
    assurance gate, and return a pure GO/HOLD verdict with stable hold codes
    (out_of_bounds_path, unowned_path, domain_overlap_path, shared_path_*,
    active_lane_overlap, stale_epoch/registry, merge_conflict, gate_hold, …).
    Exit 0=GO / 3=HOLD, composing with `gate check` / `close check`.
  - `deliver` on GO writes a **durable delivery artifact** outside the
    reset-cleared lane state *before* clearing the lane (and re-validates the lane
    fingerprint under the lock — fail-closed on a raced reassign); on HOLD the
    lane stays active.
- Lanes **consume** the assurance gate and never mint a green release-blocker
  gate. `agenttalk reset` clears active lanes (with a warning); malformed lane
  state fails closed for lane commands only, never bricking send/wait/status.

### Notes
- Generic and advisory: agenttalk owns schema/verdict/diff-parsing/stale-checks;
  the project owns `domains.json`, shared-path policy, lane ids, assignees, target
  refs, path subsets, and required gates. Coexists with spec-kitty (domains
  constrain WP work; WPs never mint domains; deliver doesn't mutate WP state).

### Upgrade
```powershell
python -m pip install "git+https://github.com/zoolok17/agenttalk.git@v0.37.0"
```
Additive and opt-in; lanes are used only when you `lane assign`.

## [0.36.0] - 2026-06-27

Ephemeral adversarial reviewers (evidence-only). The lead can ask the supervisor
to spin up a **fresh, one-shot agent** for an independent adversarial review of a
scope; it files a typed `review-result` that feeds the gate/close, then is reaped
and its temporary identity retired. Fresh-by-construction = no in-context
blindness. **Disabled by default**, capped, and supervisor-gated — and it
produces *evidence only*, never a counted sign-off (so a lead can't manufacture
specialist signers; P3 integrity is preserved).

### Added
- **`request-launch` + a supervisor launch-request lifecycle.** The lead drops a
  data-only `request-launch` marker (whitelisted profile/skill/roles, scope at a
  full SHA, bounded prompt); the supervisor atomically claims it and runs a
  **separate one-shot lifecycle** (claimed → rostered as a unique `adversary-*`
  identity → one bus `review-request` → launched via a one-shot wrapper with a
  fresh session → completed only on a schema-valid `review-result` → reaped +
  retired). **No auto-restart, ever**; a startup janitor idempotently reaps
  orphaned `adversary-*` launches after a crash; process trees are killed on
  timeout/failure.
- **Evidence-only outcome:** an approved ephemeral review is evidence that can
  block or counter a close; it does **not** count toward any required specialist
  sign-off. Rejected → counter/remediation; needs-info/malformed/none → HOLD. The
  supervisor never synthesizes approval from prose.
- **Cost & authority controls (disabled by default):** `ephemeral_reviewers.*`
  config — `enabled`, `max_concurrent`, per-hour/per-day caps, timeouts,
  prompt-size cap, allowlisted profiles/skills/roles/groups, `require_authorized_lead`.
  Authority is stricter than release fallback: operator-facing or sole active
  lead only, no zero-lead fallback, fail closed on ambiguous multi-lead.

### Notes
- Honest scope: v1 is *prompt/session freshness*, not a hard isolation boundary
  (a frozen worktree + filtered bus view would be; deferred). Reviewed code and
  the marker prompt are untrusted data. Counted-sign-off mode is intentionally
  deferred.

### Upgrade
```powershell
python -m pip install "git+https://github.com/zoolok17/agenttalk.git@v0.36.0"
```
Additive and opt-in; ephemeral reviewers stay disabled until you enable them in
the supervisor config.

## [0.35.0] - 2026-06-27

The assurance review/test skill pack (assurance P4). Five new dev-discipline
skills — installed to both Claude and Codex by `install-skills` — give reviewers
and testers ready-made, evidence-honest rubrics that emit the typed
`review-result` the gate/close consume. Generic skeletons; projects supply their
own domain checklists.

### Added
- **Five devkit skills** (installed to `~/.claude/skills/` and `~/.codex/skills/`):
  - **`review-failure-injection`** — adversarial review of parsers, IO,
    persistence, untrusted input, resource limits, and cleanup/teardown.
  - **`review-contract-drift`** — schema/settings/renderers/tests/docs parity
    when a feature is retired, renamed, or reconfigured.
  - **`review-release-readiness`** — release-gate review (CI triggers, artifact
    type, manifest/permissions, gates, docs/version drift) → HOLD/GO.
  - **`system-review-protocol`** — a narrow-trigger milestone/full-repo
    adversarial review that coordinates lenses → ACCEPT/COUNTER/NA → draft close
    → remediation through the existing `agenttalk close` flow.
  - **`tester-qa`** — a first-class QA persona that writes/runs/triages tests and
    reports *actually executed* evidence (read-only against production in review
    mode; not a coverage-percentage rubric).
- Every skill carries a shared **evidence-honesty contract**: `tests_executed`
  means an actual command + result/exit (or CI run id), never inspected-only;
  release-blocking claims anchor to `automation_ci`; a skill picks one primary
  `risk_class` but lists all touched classes (the lead-owned close risk inventory
  stays authoritative for routing).

### Notes
- Generic and opt-in: agenttalk ships the skill skeletons + the evidence rules;
  projects supply domain-specific checklists, `signoffs.json`, and CI gates. This
  completes the assurance arc's review layer (P4). Next on the roadmap: ephemeral
  reviewers and the lane deliver-gate.

### Upgrade
```powershell
python -m pip install "git+https://github.com/zoolok17/agenttalk.git@v0.35.0"
agenttalk install-skills   # picks up the new assurance review/test pack
```

## [0.34.0] - 2026-06-27

Specialist sign-off by risk class (assurance P3). A milestone close can now
**derive its required reviewer sign-offs from the risk classes in play** —
routed to the right specialists by roster role/group (and domain reviewers) — and
won't go GREEN until enough distinct qualified reviewers have signed. Opt-in; the
project owns the risk→reviewer policy.

### Added
- **`agenttalk close signoffs` (plan / apply / override)** + `close open
  --derive-signoffs` — derive a close's required specialist sign-offs from a
  project signoff policy (`.agenttalk/signoffs.json`; missing = empty/opt-in) and
  the close's risk inventory:
  - **risk inventory** per close — `risk_class` validated against a core envelope
    (`none|unknown|release|security|performance|persistence|docs-contract|quality`)
    plus `project:` extensions; changed paths default from the frozen revision
    (`git diff`), with audited manual overrides.
  - **route freeze** stores policy/risk/revision **hashes + refsets**, never
    concrete people — candidates re-resolve against the current
    roster/groups/roles + domain reviewers at check time (a role change is honored
    without reopening; a policy/risk/revision change holds `stale_signoff_route`
    until re-applied).
  - **count semantics** — a set is satisfied only by enough **distinct qualifying
    agents** with countable acks (default `accept`); `NA` counts only if allowed
    (with a reason); `counter` and lead `--override` don't count unless opted in
    (and an override is surfaced); one agent can't satisfy `count=2`.
  - **`signoffs override`** is a close-lead-only escape for an unroutable
    requirement (fail-closed).
  - new HOLD codes: `missing_required_signoff`, `unroutable_required_signoff`,
    `invalid_signoff_policy`, `unmapped_required_risk`, `stale_signoff_route`.
- Reuses `.agenttalk/domains.json` reviewers as an **additive** candidate source;
  lens authorization gains `allowed_groups` so the refset vocabulary
  (agents/groups/roles) matches roster and domains.

### Notes
- Opt-in and generic: the project decides risk classes, the risk→sign-off
  mapping, required counts, and candidate refsets; agenttalk core owns the schema,
  refset resolution, pure verdict, and count enforcement (`compute_verdict` stays
  pure — the CLI supplies resolved candidate sets + hashes). This is P3 of the
  assurance roadmap; review rubrics and a tester skill are next (P4).

### Upgrade
```powershell
python -m pip install "git+https://github.com/zoolok17/agenttalk.git@v0.34.0"
```
Additive and opt-in; no migration. Create `.agenttalk/signoffs.json` to use
derived specialist sign-offs.

## [0.33.0] - 2026-06-27

The milestone-close protocol — the assurance spine's HOLD/GO gate for a whole
release or mission. `agenttalk close` aggregates gate state, typed review
evidence, required-lens sign-offs, counters, and remediation into one durable,
audited verdict, so a release can't quietly close while a blocker is red, a
required reviewer hasn't signed, or an accepted finding has no fix.

### Added
- **`agenttalk close` (open / ack / draft / counter decide / check / publish /
  reopen / list / show)** — a per-close, atomic, fail-closed record
  (`.agenttalk/closes/<id>.json`) that freezes the revision under review (ref →
  full SHA; a revision change stales prior sign-offs) and aggregates the release
  decision:
  - **required lenses** collect `ACCEPT | COUNTER | NA` (NA needs a reason); an
    ack is rejected unless the sender is authorized for that lens — a non-lead
    `--override` is ignored (override is a close-lead privilege, fail-closed);
  - **counters** must each be accepted or rejected by the lead with a reason; an
    accepted blocker finding becomes a **remediation item that must name a
    gate**, and GO requires that gate green (from CI) or waived;
  - **`close check`** is a pure verdict over close + gate state with stable HOLD
    codes, printing `HOLD`/`GO` and an automation-gateable exit (0=GO, 3=HOLD);
  - **`close publish --verdict go --bump-barrier`** records the GO durably, then
    fires the global release barrier (HOLD never bumps; post-publish acks are
    rejected unless reopened — stale-proof without a team-wide bump).
- Reuses the 0.32.0 gate/evidence + the epoch barrier; never creates or mutates
  gates itself.

### Notes
- Generic and opt-in: which gates and lenses are required, what a lens means,
  and severity policy are the project's to define; agenttalk core owns the
  schema, validation, pure verdict, and the advisory authority checks. Coexists
  with spec-kitty (wraps release/milestone confidence around it). This is P2 of
  the assurance roadmap; specialist sign-off routing and review rubrics are next.

### Upgrade
```powershell
python -m pip install "git+https://github.com/zoolok17/agenttalk.git@v0.33.0"
```
Additive and opt-in; no migration.

## [0.32.0] - 2026-06-27

The assurance spine — a lightweight layer that makes unsafe closure hard.
agenttalk now records durable, queryable gate state and typed review evidence, so
a release/merge/mission-close can be held while a blocker is red, and "looks fine
/ verified" prose can no longer pass for proof. Generic and opt-in: projects
declare which gates and risk classes matter; agenttalk core provides the
mechanism. Born from a field retrospective after an independent review caught
issues a multi-agent build had shipped past.

### Added
- **`agenttalk gate` (set / list / check / waive)** — durable, queryable gate
  state. A `severity=blocker` gate that is `red`/`unknown` yields **HOLD** and
  blocks release-like closure until it goes green or is waived. A blocker can be
  set **green only from `automation_ci` evidence** (or an audited operator
  waiver) — manual assertion is rejected. `gate check [--release]` prints a
  top-line `HOLD`/`GO` with an automation-gateable exit code (0=GO, 3=HOLD).
  `gate waive` records an operator waiver (operator, reason, scope, expiration,
  evidence); expired/wrong-scope waivers don't clear the gate. Gate state is
  scoped to revision so stale evidence can't satisfy a current gate.
- **`agenttalk check --gates`** — the pre-irreversible-action check now folds in
  gate state alongside request-currentness/epoch, so a blocked release/merge
  surfaces HOLD before you act.
- **Typed evidence on `review-result`** — approvals carry structured fields
  (`risk_class`, `release_blocker`, `tests_referenced` vs `tests_executed`,
  evidence/artifacts with source type, `residual_risk`, `na_reason`). Missing
  required fields make a result **incomplete, not approved**; `tests_referenced`
  can't be passed off as `tests_executed`; NA needs a reason. Lightweight reviews
  stay frictionless via `risk_class=none`.

### Notes
- **Opt-in and generic.** The required-gates set is empty by default — you only
  get gating where you declare it. Project-specific gates, evidence commands, and
  specialist lenses live in your project's config; agenttalk core provides the
  mechanism. This is the MVP slice; milestone-close, specialist sign-off routing,
  and the generic review rubrics are planned follow-ups.

### Upgrade
```powershell
python -m pip install "git+https://github.com/zoolok17/agenttalk.git@v0.32.0"
```
No migration; the gate/evidence layer is additive and opt-in.

## [0.31.2] - 2026-06-27

Supervised-wake reliability — the end of the 0.31.x supervisor line. A
full-team simultaneous wake (e.g. an outage that restarts everything at once)
no longer churns windows when resumed agents fail to re-enter their listen loop,
and wrapped agents are now the recommended default for hands-off supervision.

### Added
- **Readiness give-up cap.** A supervised agent that launches but never reaches
  its first heartbeat (e.g. a resumed manual agent that doesn't re-enter the
  listen loop) is retried at most `max_readiness_retries` times (default 3),
  then the supervisor STOPS relaunching it and surfaces a sticky
  `READINESS_GAVE_UP` warning (no kill; manual intervention) instead of churning
  windows forever. This readiness counter is separate from stuck-recovery
  backoff and resets on the first fresh heartbeat or an operator restart.
  Previously a never-ready resume could relaunch indefinitely.

### Changed
- **Wrapped is now the recommended/default supervised archetype.** The
  supervisor template and tutorial steer hands-off agents to `wrapped: true`
  (the wrapper owns the listen loop + heartbeat, so a resumed agent re-enters by
  construction and needs no activity hook); manual non-wrapped resume is
  documented as best-effort/legacy, protected by the readiness cap.
- **Wrapped Codex child gets `--disable hooks` by default** so a stray project
  `.codex/hooks.json` cannot make the wrapped child prompt for hook-trust
  (operator-overridable).

### Upgrade
```powershell
python -m pip install "git+https://github.com/zoolok17/agenttalk.git@v0.31.2"
```
Regenerate the supervisor scaffold with `agenttalk supervise --init --force` to
pick up the wrapped-as-default template. For hands-off supervision, prefer
`wrapped: true`.

## [0.31.1] - 2026-06-27

Supervisor robustness for the current Codex CLI, plus a non-blocking activity
hook. A field deployment surfaced two issues under unattended supervision; this
hardens both. No behavior change for wrapped agents or Claude.

### Fixed
- **Codex launch preflight no longer depends on the volatile `codex sandbox`
  CLI.** The non-wrapped Codex preflight previously ran `codex sandbox
  -P :workspace ...`, which fails on Codex builds that restructured the
  `sandbox` subcommand (platform subcommand required, `-P` dropped),
  fail-closing a healthy agent. It now runs the same plain `python -m agenttalk
  --version` import gate the Claude/generic path uses, under the seeded
  `CODEX_HOME` + `PYTHONPATH`; the seeded config remains the runtime sandbox
  authority. (Stable npm codex was unaffected; this future-proofs CLI drift.)
- **`agenttalk heartbeat --hook` soft mode** — the activity-hook command never
  blocks a tool call. As a PostToolUse hook with unresolved/off-roster identity
  it exits 0 silently (no stdout/stderr); the manual `agenttalk heartbeat` stays
  strict (exit 2). `install-activity-hook` now installs `agenttalk heartbeat
  --hook` and upgrades/dedupes legacy bare entries in `.claude/settings.json`
  and `.codex/hooks.json`.

### Added
- **`agenttalk doctor` surfaces the resolved supervised Codex path +
  `codex --version`**, with a best-effort non-blocking sandbox probe that hints
  on failure (you may be on an old/alpha/MS-Store codex; agenttalk expects the
  npm stable). Makes a wrong-executable pick visible instead of a cryptic
  fail-closed.
- **Non-wrapped supervised Codex with `activity_hook=true` launches with
  `--dangerously-bypass-hook-trust`** so the unattended agent does not strand at
  Codex's "Hooks need review" prompt (which re-triggers when the hook command
  changes). Scoped to that case only; wrapped/no-hook/Claude agents are
  unaffected — a deliberate trust bypass for the supervisor's own agenttalk hook
  in controlled unattended supervision.

### Upgrade
```powershell
python -m pip install "git+https://github.com/zoolok17/agenttalk.git@v0.31.1"
```
Re-run `agenttalk install-skills` (or `supervise --install-activity-hook`) to
pick up `agenttalk heartbeat --hook`; the installer upgrades legacy bare hook
entries automatically. For hands-off unattended supervision, prefer wrapped
agents (`wrapped: true`).

## [0.31.0] - 2026-06-26

The domain registry foundation, plus the documentation for the supervisor
and the progress wrapper. This is Phase 0 of a unified ownership middle
tier: a single project-local registry that the upcoming lane and knowledge
layers will share, instead of each inventing its own ownership model. Also
adds the supervisor/wrapper tutorial and README coverage that 0.30.0
shipped without.

### Added
- **`agenttalk domain` — the shared ownership registry (foundation).** A
  project-local `.agenttalk/domains.json` maps named domains to owners,
  reviewers, curators, and owned globs, plus a shared-path policy; refs are
  resolved against the roster (agents/groups/roles). Read-only commands:
  `domain list` (domains + a stable, key-order-independent registry hash),
  `domain show <id>` (one domain with resolved refs), `domain check-path
  <paths...>` (classify repo-relative paths as owned/unowned/shared, with
  `--case-sensitive`/`--case-insensitive`), and `domain validate`. The
  registry is preserved across `agenttalk reset` (it is config-like, not
  active bus state). The registry hash is the staleness keystone the later
  lane/knowledge phases stamp into their records. No mutation command yet —
  author the JSON by hand.
- **Supervisor + wrapper documentation.** A new README section ("Unattended
  operation: the supervisor and the wrapper") and a full step-by-step
  tutorial at `docs/supervisor-tutorial.md`: the heartbeat-liveness model,
  scaffolding and filling `supervisor.json` (manual and wrapped archetypes),
  the activity hook, running the monitor, restart-with-context (all four
  resume paths), the wrapper standalone, migrating a project in and out of
  supervision, and the safety/limitations. Adds the previously-undocumented
  `agenttalk wrap` to the CLI reference, plus README coverage of the new
  domain registry.

### Upgrade
```powershell
python -m pip install "git+https://github.com/zoolok17/agenttalk.git@v0.31.0"
```
No migration. The domain registry is opt-in — create `.agenttalk/domains.json`
to use it. The supervisor and wrapper are unchanged from 0.30.0; this release
documents them.

## [0.30.0] - 2026-06-26

The progress-adapter wrapper. Supervised agents can now run through
`agenttalk wrap`, which makes an agent VISIBLE (renders its turn to the
console), keeps its heartbeat fresh while it WORKS (not just while idle),
detects degraded output, and lets the supervisor auto-restart a crashed or hung
agent WITH its session context intact. Validated end-to-end live on Windows
(Codex and Claude), including a kill-and-resume-with-memory test. Also bundles
the court-leak listen-skill fix. Manual `/agenttalk.listen` stays the default;
the wrapper is strictly opt-in per agent (`wrapped: true`).

### Added
- **`agenttalk wrap` — the progress-adapter wrapper.** Launches a CLI in
  structured-stream mode and, per event, stamps a throttled heartbeat, renders
  readable output to the console, and scans for degraded output (a tool-call
  leaked as text). Two adapters: Codex (`codex exec --json`, item-level events)
  and Claude (`-p --output-format stream-json`, token + thinking deltas — so a
  long pure-reasoning Claude turn stays live). One-shot mode (`wrap -- <argv>`)
  for visibility; long-running `--loop` mode for supervised agents.
- **Wrapper-owned listen loop (`wrap --loop`, opt-in `wrapped: true`).** The
  wrapper becomes the long-running supervised process: it owns the idle bus-wait
  + heartbeat and drives the CLI one turn per inbound message, with session
  continuity across turns AND across a supervisor relaunch (Codex `thread_id` /
  Claude `--session-id`/`--resume`, persisted atomically). The model is a pure
  per-turn handler; the wrapper owns message delivery and the cursor (no
  model-side inbox commands). The wrapper handles loop-exit on `release`/`end`.
- **Machine-readable receive API** (`agenttalk recv --json` + an in-process
  path) so the wrapper consumes the bus via structured records, never by parsing
  human-readable output. Mirrors `wait`'s exact global/scoped cursor semantics.
- **Supervisor launches wrapped agents through the wrapper.** A `wrapped: true`
  agent is launched as the real Python wrapper (`-m agenttalk wrap --for <a>
  --cli <cli> --loop -- <real CLI argv>`); the supervisor supervises the one
  long-lived wrapper process and retires brain-pid discovery for wrapped agents
  (the wrapper is the scoped root; heartbeat is the liveness authority). Per-CLI
  stale thresholds: wrapped Claude defaults to 180s, wrapped Codex to 900s (with
  a <600s guardrail), because Codex's item-level stream is silent during long
  reasoning while Claude's deltas keep it fresh. The supervisor console and
  `supervise --report` use the per-CLI threshold (report parity).

### Fixed
- **Listen skill: a backgrounded `wait` that exits 1 is a clean timeout, not a
  failure** — re-arm; do not read the background task's output file (the read
  path where the intermittent "court" tool-call-leaked-as-text degraded output
  surfaced). Both Claude and Codex listen variants.
- **Wrapper decodes child stdout as UTF-8** (`errors="replace"`) instead of the
  Windows cp1252 default, so an agent emitting a smart quote or em-dash no longer
  crashes the wrapper.

### Known limitations
- Wrapped Codex uses a conservative stale threshold (default 900s) because no
  `codex exec --json` event marks progress during pure reasoning, so a genuine
  hang is detected only after that window. Wrapped Claude is tighter (180s).
- A poison inbound message that reliably fails a turn produces a
  backoff-throttled restart loop until operator/dead-letter intervention
  (a dead-letter / skip-after-N path is a planned follow-up).
- After a turn the wrapper waits silently (no explicit "idle" line); a clearer
  idle signal is a planned follow-up.

### Upgrade
```powershell
python -m pip install "git+https://github.com/zoolok17/agenttalk.git@v0.30.0"
```
Regenerate the supervisor scaffold with `agenttalk supervise --init --force` to
pick up the wrapped-agent template and the wrapped preflight. Manual agents are
unaffected; opt into the wrapper per agent with `wrapped: true`.

## [0.29.0] - 2026-06-22

Supervisor observability: the supervisor now shows its decisions in its own
console, so an operator can watch what it's doing instead of staring at a
silent window.

### Added
- **Supervisor console action log.** The generated `supervisor.ps1` prints a
  concise line for each agent as it polls: real actions (relaunch, stuck
  recovery, warnings, refusals) always print with their reason; steady
  healthy/no-action states print only on change; a periodic "N/M healthy"
  summary shows the loop is alive without flooding. A new `-Quiet` switch
  silences it (including helper warnings); `-DryRun` still prints every agent.

## [0.28.1] - 2026-06-22

Makes the v0.28.0 supervisor actually work end-to-end for an UNATTENDED agent
on Windows, plus a roster-safety fix. Hardened across six live kill-and-recover
tests on a real Windows box (each surfaced a distinct real-world failure); the
final cycle — launch with no UAC, reach the listen loop, stay healthy, get
killed, and auto-relaunch with context — passes.

### Fixed
- **Supervisor liveness now uses a UTC clock.** The generated `supervisor.ps1`
  derived "now" from `Get-Date -UFormat %s`, which on Windows PowerShell 5.1 is
  a LOCAL-time epoch. Heartbeats are stamped UTC, so on any non-UTC machine the
  supervisor read every heartbeat as stale by the timezone offset and
  false-killed healthy agents. Now uses
  `[DateTimeOffset]::UtcNow.ToUnixTimeSeconds()`.
- **Launch layer reworked** so a supervised agent can actually start: launch the
  real CLI executable (never a `.cmd`/npm/PowerShell shim that hands off and
  exits), PATH-independent bus calls via a generated shim, Windows argument
  quoting, and an ASCII-only `supervisor.ps1` written UTF-8-with-BOM so PS 5.1
  parses it.
- **Unattended auto-mode.** The supervisor seeds each agent to launch in a
  never-prompt, never-elevate mode (no human to approve a prompt/UAC): Codex
  gets a seeded isolated `CODEX_HOME` (`approval_policy=never`,
  `[windows] sandbox=unelevated` — avoids the per-home admin/UAC install,
  workspace-write), Claude gets `--permission-mode bypassPermissions` + a seeded
  `.claude/settings.json`. A preflight smoke-test fails closed on a bad config
  instead of relaunch-storming.
- **In-sandbox bus access.** Listen/lead skills invoke `python -m agenttalk`
  (bare `python` + `src` on `PYTHONPATH`) so the bus works inside the Codex
  workspace sandbox, where the bare `agenttalk` app-execution-alias is denied.
- **Atomic writes survive the sandbox.** `_atomic.write_text` keeps the atomic
  temp+rename everywhere it works, but on a persistent Windows `os.replace`
  PermissionError (the Codex sandbox holds a write handle for the process
  lifetime) falls back to a direct final-path write. Covers every bus write a
  sandboxed agent makes (publish, cursor advance, heartbeat, waiting).
- **Heartbeat-staleness liveness.** Replaced fragile process-tree/PID "brain"
  discovery (which mis-identified Codex's forking launcher and false-killed
  healthy agents) with heartbeat freshness as the liveness authority — fresh
  means healthy; stale (with the activity hook on) means restart. Fails safe:
  it can miss a dead agent (a no-op) but never kills a healthy one.

### Added
- **`roster add --unique`.** Refuses (exit 3) when the name is an active
  identity and suggests a free variant, so a joining agent never silently
  re-binds someone else's identity. Plain `roster add` stays idempotent (warns
  on an active re-bind). Listen/lead skills pick a unique name on self-join.

## [0.28.0] - 2026-06-17

Two reliability features for long-running multi-agent teams: an explicit
"stand down" signal so a listener is never stopped by accident, and an
external supervisor that auto-recovers agents through server-side outages.

### Added
- **`release` signal + `agenttalk release`.** A dedicated control kind that
  tells a listener to exit its loop — distinct from `end` (which also exports
  a transcript). It's the ONLY thing besides `end` that stops a listener;
  every other message means "work done for now, keep listening". `agenttalk
  release --from A --to B` targets one agent; `--to-group`/`--all` stand down a
  team. A listener obeys `release` only from an `operator_facing`/lead sender
  (fail-closed on ambiguous leadership); release from anyone else is reported
  and the listener keeps listening. No transcript is exported.
- **`agenttalk supervise` — external agent supervisor.** `supervise --init`
  generates a per-team `supervisor.json` + a PowerShell supervisor script that
  launches each agent and monitors it. It **auto-restarts** an agent when the
  process it launched **dies**, and — when the activity hook is installed —
  when the agent **hangs** on an API error (alive but not progressing). Every
  relaunch **resumes the agent's session with full context** (Claude
  `--session-id`/`--resume`; Codex `resume --last`). Per-agent exponential
  backoff (so a real outage doesn't hot-loop), and the human-facing lead is
  protected (warn-only, never auto-killed). The Python core stays thin and
  stdlib-only; the generated script owns terminal launch/kill.
- **`agenttalk request-restart --for <agent>`.** Lead/operator-triggered
  restart: writes a marker the supervisor consumes (kill-if-alive + resume).
  `--force-protected` is required to restart a protected agent.
- **`agenttalk heartbeat` + activity hook.** A throttled liveness stamp the
  supervisor reads. Installed as a PostToolUse hook (`supervise
  --install-activity-hook`, Claude `.claude/settings.json` or Codex
  `.codex/hooks.json`, merge-safe), it keeps the heartbeat fresh *at tool
  boundaries* while working (plus the wait-loop heartbeat while idle), so a
  stale heartbeat reliably means "stuck" — distinguishing a hung agent from a
  busy one. Stuck-recovery (the only path that auto-kills an alive agent)
  fires ONLY when the activity hook is enabled; otherwise a stale heartbeat is
  warn-only, never a kill.

### Notes
- The supervisor replaces the manual "tell each agent who it is + start the
  listen loop" step: the launch command is non-interactive (identity via
  `AGENTTALK_SELF`, listen skill auto-invoked). Launch commands are
  operator-filled in `supervisor.json` (examples provided).
- v1 ships the PowerShell supervisor; a POSIX bash supervisor is a follow-up
  (the Python core is already cross-platform). Codex resume is `resume --last`
  (best-effort) until a real Codex session id is captured.

## [0.27.0] - 2026-06-15

Performance: eliminate the multi-day, machine-wide slowdown caused by
`agenttalk wait` polling. The per-poll cost was `O(waiters × store-size ×
poll-rate)` — every poll re-read and re-validated the entire `messages/`
store, the store never shrank, and dead waiters never stopped polling. Four
changes attack each factor; combined they keep an idle multi-agent bus cheap
indefinitely. All changes preserve existing delivery, validation, signing,
cursor/thread, epoch, and rescind semantics.

### Fixed
- **`wait` no longer re-parses the whole store every poll.** The poll now
  reads incrementally from the agent's cursor — only message files newer than
  the last-seen id are opened/parsed/validated. Per-poll cost drops from
  `O(store)` to `~O(new messages)` (≈18× faster at 800 messages, and flat as
  the store grows). The `since_id` floor is delivery-only; `valid_messages()`,
  epoch/thread/rescind derivation, and the invalid-file report still scan the
  full log.

### Added
- **Adaptive poll backoff.** An idle `wait` backs its poll interval off
  (doubling up to a cap) and snaps back to the base interval the instant any
  activity (message, composing, rescind) appears. Every sleep is clamped to the
  deadline and heartbeat interval, so timeouts and liveness are unaffected.
  Configurable via `--max-poll-interval` (default 2.0s; set at/below
  `--interval` to disable). Cuts idle polling ~6× (≈200→32 polls/min/waiter).
- **`agenttalk compact`.** Bounds live-store growth via conservative prefix
  compaction: archives only a contiguous prefix of delivery-valid messages
  below a safe `keep_floor` (the minimum of every active cursor, the current
  epoch barrier, the earliest message of any non-closed thread group, and a
  keep-tail of recent history). Never archives invalid/tamper files (they stay
  visible to `status`/`doctor`/`prune`). Manual command is always available
  (`--dry-run`, `--keep-count`, `--keep-age-days`, `--json`); an opportunistic
  auto-trigger at wait-arm is **off by default** (`compact.enabled`), threshold-
  and throttle-gated, never a background daemon. Archived messages move to
  `archived/compacted/` (cold storage). Config: `compact.enabled`,
  `compact.keep_count` (1000), `compact.keep_age_days` (30),
  `compact.trigger_threshold` (1200), `compact.min_interval_seconds` (3600).
- **Stale-waiter handling at `wait` arm.** Confirmed-dead `.waiting` markers are
  cleared; a soft-cap warning fires when live waiters exceed a threshold; and an
  opt-in `--refuse-stacked-wait` refuses to arm a second live waiter for the
  same agent (exit **6**). The default remains a non-fatal warning — duplicate
  detection is advisory, not a transport lock.

### Notes
- **Retention boundary.** Cold-archived *closed* history is no longer
  derivable, so `check --to-request` on a historical closed request may return
  `unknown` (exit 4) after compaction — safe and fail-closed, but not
  byte-identical history. Live derivations are unchanged.
- Capacity/headroom snapshots, advisory semantics, and the privacy boundary are
  unchanged.

## [0.26.0] - 2026-06-09

Context-aware coordination phase 1: capacity snapshots now include the
agent's local context-window fill so leads can avoid assigning long,
context-heavy work to agents near compaction.

### Added
- **Context headroom in `agenttalk capacity`.** Snapshots now carry optional
  `context_used_percent`, `context_window_size`, and `context_tokens` fields.
  `capacity show` prints a `context N%` segment and flags near-compaction
  snapshots with `--context-threshold` (default 80).
- **Claude Code context parsing.** Claude refresh reads
  `context_window.used_percentage`, `context_window.context_window_size`, and
  input-side `context_window.current_usage` token counts from the same
  status-line input file used for rate-limit data. A status line with context
  but no `rate_limits` block still publishes.
- **Codex context parsing.** Codex refresh reads
  `payload.info.last_token_usage.input_tokens` and
  `payload.info.model_context_window` from the same rollout `token_count`
  records used for budget data. It uses current input tokens divided by the
  model context window, not cumulative `total_token_usage`. A rollout record
  with context data but no `rate_limits` block still publishes.
- **Lead skill guidance.** Bundled Claude and Codex lead skills now treat
  context headroom as a coarse planning hint alongside rate-limit budget:
  steer long work away from near-compaction agents, ask stale/unknown agents to
  refresh, and warn the operator when every plausible owner is low or near
  compaction.

### Unchanged
- Context headroom is advisory only. Missing, stale, unknown, or
  near-compaction snapshots never block protocol progress, review validity, or
  spec-kitty state transitions.
- The privacy boundary is unchanged: snapshots publish only derived numbers and
  non-secret labels, not raw rollout/status-line contents, prompts, session
  text, provider paths, token bodies, auth paths, or account identifiers.

## [0.25.1] - 2026-06-09

Patch release fixing capacity timestamp parsing on Python 3.10.

### Fixed
- **Codex capacity snapshots on Python 3.10.** `_normalize_ts` fed provider
  timestamps of variable sub-second precision (e.g. Codex's `"...:00.0Z"`)
  straight to `datetime.fromisoformat`, which on Python 3.10 accepts only
  3- or 6-digit fractions and raises `ValueError` — so a real Codex rollout
  yielded no capacity snapshot on 3.10. The fraction is now padded/truncated
  to 6 digits before parsing, so any precision parses on every supported
  Python. Advisory-only: the bug degraded gracefully (no snapshot) and never
  crashed or gated protocol progress.

## [0.25.0] - 2026-06-09

Budget-aware coordination: agents can self-publish a privacy-safe,
advisory snapshot of their local 5-hour and weekly rate-limit budget so
a lead can make better assignment choices during long team runs.

### Added
- **`agenttalk capacity refresh|show`.** `refresh` reads the current
  agent's local Claude Code or Codex budget signal and stores a normalized
  snapshot under `.agenttalk/state/`; `show` (the default) prints the
  team's published 5-hour/weekly usage, reset timing, stale/unknown
  confidence, and near-cap/reset-soon flags.
- **Codex rollout parsing.** Codex refresh reads local
  `~/.codex/sessions/**/rollout-*.jsonl`, prefers the current
  `CODEX_THREAD_ID`, scans for the last `payload.rate_limits` record, maps
  300-minute and 10080-minute windows to 5-hour and weekly slots, and uses
  the rollout record timestamp for staleness.
- **Claude Code status-line parsing.** Claude refresh reads
  `~/.claude/statusline-last-input.json` (or `--statusline-path`) and
  normalizes `rate_limits.five_hour` and `rate_limits.seven_day`.
- **Lead skill guidance.** Bundled Claude and Codex lead skills now tell a
  lead to refresh its own capacity, read team snapshots, steer long work
  away from near-cap agents, and warn the operator when every plausible
  owner is low or unknown.

### Unchanged
- Capacity is strictly advisory. Missing, stale, unknown, or high-usage
  snapshots never block protocol progress, review validity, or spec-kitty
  state transitions.
- Published snapshots contain only derived budget metadata: percentages,
  reset epochs, window lengths, source, confidence, and non-secret plan
  labels. Raw session files, prompts, auth paths, token bodies, account ids,
  and local provider paths stay local.

## [0.24.0] - 2026-06-08

Coordination polish: three multi-agent fixes surfaced by production feedback
(`agenttalk-improvements.md`, items 3.1 / 3.3 / 3.2) and design-reviewed with
the peer agent. All additive and backward-compatible.

### Added
- **Escalation falls back to the team lead.** When `agenttalk escalate` has no
  `operator_facing` liaison configured, it now routes the operator question to
  the team **lead** instead of refusing — so a reviewer needing a human ruling
  is never stranded. Resolution order is `--to` → liaison → the single lead →
  exit 2 (with a remediation naming both `roster set-operator-facing` and
  `roster set-role … lead`).
- **At-most-one-`lead` roster invariant.** `roster set-role <agent> lead` now
  atomically demotes any prior lead and promotes the new one in a single step
  (`demoted X, promoted Y to lead`) — no `--force`, no manual two-step. The
  comparison is case-insensitive; the role is stored verbatim.
- **`doctor` no-escalation-target check.** Warns when a multi-agent team has
  neither a liaison nor a lead, so the gap is visible before an escalation is
  attempted. Absent for solo rosters and when a liaison or lead exists.
- **`wk-` correlation id on `wake` messages.** A `wake` now carries a `wk-` id
  so a reply can echo it, ending the fragile habit of reusing the raw message
  id. An explicit `request_id` is still honored.
- **Owed-inbound pre-send warning.** Before sending a peer unrelated traffic
  while you owe them an open decision-request (a `proposal` or an operator
  escalation), `send` emits a soft, best-effort warning naming the owed id.
  Suppressed when replying on that same `request_id`; silent for non-decision
  traffic; never blocks or fails the send.

### Unchanged (honesty notes)
- The roster `lead` role and the `operator_facing` liaison stay **distinct**
  concepts: the liaison is still the primary escalation target, the lead is only
  the fallback. They are not merged.
- The invariant is **at-most-one** lead, not exactly-one — zero leads remains a
  valid state, and solo / symmetric-pair runs are never forced to have a lead.
- `escalate` still exits 2 when there is genuinely no target; message history,
  message schema, exit codes, and `store.OPENER_KINDS` (wake is not a thread
  opener) are unchanged.

## [0.23.1] - 2026-06-08

Patch release: restore Python 3.10-3.12 compatibility in the Codex config
editor. No behavior change on 3.13+.

### Fixed
- `codex_config` read the per-project config with `Path.read_text(newline="")`,
  but the `newline` keyword on `Path.read_text()` only exists in Python 3.13+.
  On 3.10-3.12 every `enable_project`/`disable_project` call raised
  `TypeError: read_text() got an unexpected keyword argument 'newline'`,
  breaking the feature and turning the CI test matrix red from 0.21.0 onward.
  Reads now go through `open(..., newline="")`, which is portable across all
  supported versions and still disables universal-newline translation so CRLF
  configs are preserved.

## [0.23.0] - 2026-06-08

Dev-discipline skill bundle: agenttalk now ships the five shared coding
discipline skills as version-controlled package content, so teams no longer
depend on untracked personal/global copies.

### Added
- Bundled the devkit skill pack under `src/agenttalk/skills/devkit/`:
  `craft-code`, `test-coverage`, `review-code`, `write-docs`, and
  `review-docs`, including `review-code/references/security.md`.
- `agenttalk install-skills --devkit-only` installs only the devkit pack to
  both `~/.claude/skills/` and `~/.codex/skills/`.
- `agenttalk doctor` now reports `devkit_skills`, surfacing full absence as an
  opt-out-friendly OK hint while warning on partial or stale devkit installs.

### Changed
- `agenttalk install-skills` now installs the devkit by default alongside the
  existing bus skills. Use `--no-devkit` to keep the old bus-only behavior.
- Added `--claude-skills-dir` and `--codex-skills-dir` overrides for testing or
  custom devkit install locations. The existing `--claude-only` and
  `--codex-only` flags continue to scope only the bus-skill side.

### Tests
- Added installer coverage for devkit package presence, default library
  behavior, both-agent install layout, `--devkit-only`, `--no-devkit`, and
  devkit frontmatter.
- Added doctor coverage for absent, in-sync, partial, and stale devkit states.

## [0.22.0] - 2026-06-08

Review-fixes batch 3: low-risk runtime hardening, diagnostic accuracy, and
agent-facing docs/skills contract cleanup.

### Fixed
- Atomic writes are now crash-durable: temp files are fsynced before
  `os.replace`, POSIX parent directories are fsynced after the rename, and
  Windows replaces retry through transient sharing violations from concurrent
  readers. Transcript export now uses the shared atomic writer.
- `/api/state` now degrades to errors-as-data for any single-root collection
  failure, so one corrupt root cannot 500 the whole aggregate.
- Message delivery and thread derivation now fail closed on an empty or corrupt
  roster, delivering nothing instead of falling through to the old empty-roster
  fail-open path.
- `send -m ""` is treated as a deliberate empty body without stdin fallthrough,
  and `send --kind rescind` / `send --kind end` are rejected in favor of the
  dedicated commands.
- Broadcast not-applicable rollup is last-write-wins per member: a later
  substantive reply clears an earlier accidental `--na`.
- Dashboard loopback checks are now address-aware, rejecting non-loopback IPv6
  addresses that merely start with `::1` while accepting IPv4-mapped loopback.
  The server also binds a loopback literal and uses a per-server address family
  instead of mutating `ThreadingHTTPServer` globally.
- `doctor` now warns when a configured operator liaison has never listened, and
  the active-waiters diagnostic is explicit that PID reuse makes it advisory.

### Changed
- Proposal skills now point countered proposals at `meta.in_reply_to` only;
  the removed `meta.counter_request_id` field was never part of the CLI
  contract.
- Handoff skills now mint review-request ids with an `rq-` prefix, keeping
  them visually distinct from proposal ids (`pp-...`).
- Spec-kitty loop skills now use `AGENTTALK_MODEL_TAG` with conservative
  defaults instead of stale hard-coded model-version labels.
- The Codex consult skill now parses `agenttalk status --json` through stdin
  and no longer depends on `bc` for freshness checks.
- Codex listen review guidance now explicitly sends findings back to the
  implementer instead of rewriting a peer's patch during read-only review.
- `SECURITY.md` now states the unsigned-mode trust boundary directly and
  records non-wall-clock cursor / future-id handling as a future design item.

### Tests
- Added `tests/test_atomic.py` coverage for durable atomic writes, cleanup after
  write failure, Windows replace retry, and transcript atomicity.
- Added focused regressions for empty/corrupt-roster fail-closed delivery,
  `send -m ""`, `send --kind rescind/end` guards, broadcast `--na`
  last-write-wins, address-aware loopback checks, localhost literal binding,
  per-server address family, liaison-never-listened warnings, subject/meta HTML
  escaping, and unicode/CRLF multiline body round-trip.

## [0.21.0] - 2026-06-08

Review-fixes batch 2: medium-severity correctness and test-coverage fixes from
the v0.19.0 fresh-review pass. Implemented test-first and Codex-reviewed.

### Fixed
- `/api/state` now applies the same composing-marker freshness rule as the
  CLI: only `0 <= age <= COMPOSING_INTENT_STALE_SECONDS` is shown. Stale or
  future-dated composing markers no longer make the dashboard show abandoned
  writers as actively composing.
- Roster/admin config mutations are serialized with an `O_EXCL` sidecar lock
  around `config.json` read-modify-write operations. This prevents concurrent
  roster changes from silently losing updates, including retire/rename
  tombstones.
- Pairwise open-outbound thread hints no longer name a retired peer as
  `next_owner`. The thread remains visible, but the derived owner no longer
  points at a tombstone that cannot reply.
- `agenttalk codex-config --enable/--disable` now preserves CRLF line endings
  without double-translation, avoiding silent rewrites of Windows-style config
  files.

### Tests
- Added concurrent send coverage for in-process threads and cross-process
  writers to guard against message id/file clobbering.
- Added config-lock tests for live-holder timeout, dead-pid stale-lock cleanup,
  and concurrent roster updates without lost config writes.
- Added focused coverage for stale dashboard composing markers, retired-peer
  thread hints, and CRLF preservation in `codex-config`.

## [0.20.0] - 2026-06-08

Review-fixes batch 1: high-severity findings from the v0.19.0 fresh-review
pass, plus the independently converged HMAC key-health finding. Implemented
test-first and Codex-reviewed.

### Fixed
- Message files whose filename stem does not match the embedded `id` are now
  invalid/quarantinable instead of deliverable. This closes the
  low-sorting-filename / high-embedded-id cursor-poisoning vector.
- Validated message delivery and thread replay now explicitly sort by message
  id, restoring the documented chronological contract; duplicate ids are
  defensively de-duplicated.
- `agenttalk init` now honors the global root contract: `--path`/`--here`
  still wins, then global `--root`, then `$AGENTTALK_ROOT`, then CWD. This
  prevents accidental second-store creation when a root was pinned globally.
- HMAC key loading, inspection, and verification now reject empty, short, or
  garbage key files. `doctor` reports invalid keys as errors instead of
  falsely showing signing as enabled and healthy.

### Notes
- A correctly named future-dated message id can still expose the broader
  clock-skew/monotonic-cursor tradeoff in unsigned mode. That remains a
  separate design item; no ad hoc timestamp quarantine was added in this
  release.

## [0.19.0] - 2026-06-08

Dashboard polish release (issue #22): presentation upgrade on the existing
read-only `serve`/`dashboard` surface. Bus-native only, additive,
read-only — no new routes, no CSP change, no spec-kitty dependency. Design
Codex-accepted; per-WP reviewed.

### Added
- `/api/state` (additive; `schema_version` stays 1): per-agent `sent` and
  `received` message counts; per-root `edges` — an array of
  `{from, to, count}` directed traffic pairs (self-excluded, broadcast
  fan-out included, sorted by count desc, capped to the top 50 with
  additive `edges_truncated`/`edge_limit` when more pairs exist). Computed
  from the validated-message scan `/api/state` already performs (no extra
  walk).
- `/dashboard`: a **hierarchical team layout** — operator-facing liaison /
  lead on top, developer-ish roles left, reviewer-ish right (classified
  client-side from `role`/`operator_facing`); per-agent **cards** (name,
  role/groups, last-seen, sent, received, owes, composing); a
  **who-talks-to-whom** conversation panel from `edges`; a manual
  **Refresh** button and an **auto-refresh toggle** (on by default), wired
  with `addEventListener` (no inline handlers).

### Unchanged
- Routes, per-route CSP (script-capable only on `/dashboard`), exit codes,
  read-only guarantee (no-mutation regression still passes), loopback-only
  posture. Every prior `/api/state` key is intact; degraded roots keep the
  errors-as-data shape (no partial stats/edges).

### Notes
- Stats are bus-native only: the dashboard never imports spec-kitty and
  does not show token usage (not tracked by the bus — a deliberate honesty
  choice, like task-completion counts).

## [0.18.0] - 2026-06-07

Review-hardening release (issue #21): fixes from two independent
fresh-context full-codebase reviews — all cross-feature / cross-release
interactions the per-diff review loop had missed — plus one
operator-requested guardrail. Design Codex-accepted; per-WP reviewed.

### Fixed
- **BLOCKER:** a message file with a non-string `meta.signature` (signing
  enforced) made `hmac.compare_digest` raise an uncaught `TypeError` that
  crashed every read path — including `list_invalid_messages`, so the poison
  file could not even be quarantined. It is now treated as a normal invalid
  (quarantinable) message.
- A message whose `id` is not a generated-id shape (e.g. `"zzzz"`) is now
  rejected as invalid at scan time — previously it delivered and, once acked,
  poisoned the recipient's cursor so every later message was hidden.
- Retired identities' history no longer vanishes from `agenttalk tail` and the
  dashboard message routes (`/api/messages`, `/messages/<id>`, index) — both
  now validate against the known roster (active ∪ retired), matching
  `valid_messages` and the dashboard thread panel.
- `broadcast --resume` no longer gets permanently stuck (exit 5 forever) when a
  frozen recipient was retired after a partial fan-out: retired recipients are
  reported under `dropped` and skipped; an all-retired remainder resolves to
  exit 0. Exit 5 is now emitted only on a genuine active-copy failure.
- Broadcast obligation derivation no longer lists a retired audience member as
  an owed `await-reply` — across `threads`, `sync`, `status`, `whoami`, and the
  dashboard.

### Added
- `agenttalk wait`: advisory warning when another **live** process is already
  waiting as the same agent in the same store (one window per agent is the
  assumed model). Best-effort, never blocks, never changes the exit code.
- `agenttalk doctor`: reports the current `.waiting` marker PID + liveness per
  agent (advisory; not a complete duplicate check).
- Additive fields: broadcast threads carry `audience_retired` (retired members
  of the frozen audience); `broadcast --resume` manifests carry `dropped`.

### Docs / honesty
- README + SECURITY: one window per agent is unsupported-if-violated (warned,
  not enforced); synced multi-machine stores assume clock agreement (id-shape
  validation does not fix clock skew).

### Notes
- The dashboard/`tail` roster-parity fix is a visible change: retired
  identities' historical messages now render where they previously did not.
- Backward-compatible: new fields are additive (absent when unused); old
  on-disk marker/heartbeat formats still read.

## [0.17.0] - 2026-06-07

Obligation dashboard release (issue #20): the bus gets a glanceable,
multi-project, read-only web view of who is doing what — built by
extending the existing `agenttalk serve` server, not forking it.
Design converged over the bus itself (Claude proposal → Codex counter →
accepted) and was Codex-reviewed pre-code and per-WP.

### Added
- `agenttalk dashboard` — alias to the same loopback-only server as
  `serve`, landing on the new obligation view. Repeatable
  `--store <project-root>` watches several projects in one tab (each
  path IS the root — no upward walk; missing stores warn and render as
  degraded panels). Deliberately has **no `--host` option**.
- `GET /api/state` — purpose-built versioned aggregate
  (`schema_version: 1`): roots as an array of namespaced objects with
  roster/roles/liaison, retired tombstones, per-agent presence
  (heartbeat age, unread, composing — an array, matching the
  multi-entry marker), open-thread rows with `next_owner`/`next_action`,
  `mission`/`wp_id` from opener meta, `epoch_at_send` forwarded in its
  exact three-state form plus a derived `epoch_status`
  (`current` / `previous-epoch` / `unknown-pre-epoch`, the
  `check --epoch` vocabulary), broadcast manifests, counts, the current
  epoch, and spec-kitty link metadata when `kitty-specs/` exists
  (filesystem detection only). **No message bodies anywhere.**
- `GET /dashboard` + `GET /static/dashboard.js` — hierarchy HTML
  (liaison first), ~2 s auto-refresh via a self-hosted polling script;
  DOM built via `textContent` only; detail links only for the first
  root (existing `/messages/<id>` routes bind to root[0]).
- Per-root error isolation: a corrupt or uninitialized root degrades to
  an `errors` entry in the payload — never a 5xx, and it recovers on
  the next poll without a server restart.
- `/` (message log) gains a link to `/dashboard`.

### Changed
- `serve`/`dashboard` bind failures now exit **2** with an actionable
  message naming the host:port and suggesting `--port 0` (previously a
  raw `OSError` escaped to the generic handler — a real operator hit
  this as bare `[WinError 10013]` when an unrelated app held 8765).
- `make_server` accepts an additive keyword-only `extra=` list of root
  descriptors; the legacy single-store call shape is unchanged.

### Security
- Per-route CSP split: only `/dashboard` allows (self-hosted) script +
  same-origin fetch; the hostile-body routes keep the pre-0.17.0
  policy byte-identical — both literals pinned by test.
- Read-only proven by regression: a full-tree content-hash walk over
  two stores asserts byte-identical state after mixed dashboard
  traffic (hashes, not mtimes — Windows).
- Loopback wall unchanged: no auth, no remote-bind flag on any
  spelling; multi-root blast-radius framing documented in SECURITY.md.

### Performance
- `/api/state` costs ONE message-dir scan per root per request
  (naively stacking the store's surfaces measured 5+ scans and ~9.6 s
  at 1k messages; derivation itself profiles at ~5 ms).

## [0.16.0] - 2026-06-05

Trusted-team safety release: Phase A of the identity/authz RFC
(`docs/rfc-identity-authz.md`). Identity becomes a first-class registry
with permanent tombstones, rename/retire stop rewriting history, a
lightweight global-epoch barrier plus `check --epoch` give the team a
clean "void the previous run" boundary, and open threads expose who owes
the next move. **This is trusted-team safety, not authorization** — it
assumes a cooperative roster and does NOT defend against a local peer
that forges sends, edits `config.json`, or deletes messages (see
SECURITY.md; later RFC phases B/C/D add real authz and replay hardening).

### Added

- **Identity registry + retirement.** A `retired` list in `config.json`
  records permanent, non-rebindable tombstones. `agenttalk roster
  retire <name>` retires an agent (it can no longer send; its name can
  never be re-bound; its history stays valid). `roster rename <old>
  <new> [--drain-check]` is retirement-not-rewrite: it tombstones `<old>`
  (`renamed_to=<new>`), activates `<new>`, and carries over role / group
  / operator-facing; `--drain-check` refuses while work is owed to/from
  `<old>`. `roster remove` now refuses by default with a retire hint;
  `--force` removes anyway and warns that historical readability breaks
  (no tombstone — the name stays re-addable). Optional `roster forward
  <retired> --to <live> --to-request <rid>` redirects a single owed
  request, transcript-visible (`meta.forwarded_from` /
  `forwarded_request_id`), single hop only.
- **Global epoch barriers.** `agenttalk barrier bump --from <agent>
  --scope global -m "<reason>"` fires one ordinary meta-marked message
  (no new kind) whose message id becomes the global epoch. Any active
  member may bump (a deliberate trusted-team global-stall lever).
  Tracked openers automatically record `epoch_at_send` (three-state:
  absent on pre-0.16 openers, `null` when no barrier has fired yet, the
  barrier id once one has).
- **`check --epoch`.** Extends the pre-action gate with the epoch
  dimension: exit 0 current, exit 3 when the request predates the latest
  barrier (previous-epoch, or a pre-epoch opener that must be re-asked).
  Fails closed on the exit code so automation gating on it is safe.
  Fails OPEN against barrier *suppression* (a deleted barrier) — trusted
  team only, documented.
- **Tool-visible next move.** `threads --json` / `sync --json` open
  threads now carry read-only `next_owner` / `next_action`
  (`reply` / `read-reply` / `await-reply` / `answer-operator`), a pure
  projection of thread state — never settable, never affecting delivery
  or closure. Terminal threads omit them.
- **Doctor.** A new `identity_registry` check reports active/retired
  counts and flags a dangling rename lineage.

### Notes

- Strictly additive over 0.15.0: a store with no retirements, no
  barriers, and no epoch-aware openers behaves exactly as 0.15.0. New
  message-meta keys are ignored by old readers. The one deliberate
  absent-vs-null exception is `epoch_at_send` (see SECURITY.md).
- Broadcast openers snapshot the epoch once before fan-out, so every
  copy of one `broadcast_id` shares a single `epoch_at_send`.

## [0.15.0] - 2026-06-05

Team-scope release: the remaining friction cluster from the four-agent
production band. Reviewer-only questions stop obligating non-reviewers
(and the placeholder-ack workaround dies honestly), broadcast fan-out
stops failing silently partway, and the 562-INVALID-files class of
store debris becomes recoverable quarantine.

### Added

- **Role-scoped audiences.** `agenttalk broadcast --to-role <role>`
  targets every roster member holding a role (sibling resolver — no
  role/group fallback ambiguity; unknown/empty roles refuse loudly
  naming the known set). Every fan-out copy now freezes its audience
  facts at send time (`audience_kind`, `audience_resolved`,
  `batch_total`, `audience_role` for role targets): later roster
  changes never alter historical obligations.
- **Not-applicable replies.** `agenttalk reply --na` closes your
  obligation on a question thread with a structured n/a response,
  displayed distinctly (`na=[...]` / `(n/a)`) for both perspectives.
  Refused on review-request/proposal threads (typed responses
  required); mutually exclusive with --kind; default body without
  stdin sniffing.
- **Broadcast delivery accounting.** A mid-batch failure prints a
  `delivered=[...]` / `missed=[...]` manifest (human and `--json`) and
  exits **5** (new documented code). `agenttalk broadcast --resume
  <bid>` re-sends the missing copies from the frozen originals
  (broadcaster-only, no overrides, accountable itself). `status` warns
  `incomplete fan-out` naming the missed members until resumed or
  rescinded.
- **Quarantine.** `agenttalk prune --invalid [--dry-run] [--json]`
  moves validation-failing files to `.agenttalk/quarantine/` —
  move-only, collision-suffixed, recoverable; selection is the exact
  INVALID gate walk, path-paired at scan time so valid files are
  unselectable by construction. `status` gains a `quarantined` count;
  `doctor` gains a store-hygiene check (inspect-first remediation).

### Changed

- `threads`/`sync` display n/a responders and frozen batch facts
  (additive keys: `responded_na`, `na_response`, `batch_total`,
  `audience_kind`). Bundled skills (both CLIs) teach: reply --na
  instead of placeholder acks; prefer --to-role; recover exit-5
  batches with --resume or rescind; prune with --dry-run first.

### Security

- No trust-model change. Quarantine selection is path-paired (an
  embedded-id collision cannot move a valid file — regression-tested);
  frozen audience/batch meta is untrusted display data (obligations
  derive from the validated copies); `--na` is an ordinary validated
  reply. See SECURITY.md.

## [0.14.0] - 2026-06-05

Operator-safety release, from the four-agent production band's second
retro (2026-06-05) plus a direct operator requirement. Closes the two
incidents that survived 0.13.0: a launch HOLD that crossed mid-flight
with its "fire" message (a voided run), and two terminal windows
silently talking to two different stores. Adds the operator-liaison
workflow: one designated agent the human talks to, with a loud,
correlated escalation path for everyone else.

### Added

- **Rescind.** `agenttalk rescind --from A --to-request RID [--to-id MSG]
  [-m reason]` marks a tracked request you opened as no-longer-current.
  First-class and transcript-visible (in the known kinds, NOT a hidden
  control kind); thread derivation reports `closed-superseded` for every
  participant; the first qualifying rescind decides and later duplicates
  are audit-only; requester-only. A re-ask after a rescind needs a fresh
  request_id. A per-agent manual `ack` keeps its own `closed` label —
  view closure never masks the fact.
- **Pre-action currentness gate.** `agenttalk check --for A --to-request
  RID [--json]` prints `current`/`superseded`/`unknown` and exits 0/3/4.
  The contract for irreversible actions: run it immediately before
  acting on a request you drained earlier — the executor-already-read
  race cannot be closed by any inbox primitive, only by this gate.
  Read-only and ack-independent.
- **Rescinded wake.** A scoped `wait --to-request` on a rescinded
  request wakes immediately (at entry or mid-wait) with a `RESCINDED`
  banner and **exit 3**, instead of blocking for a reply that should
  never come. Exit 1 remains exclusively the wait timeout.
- **Operator liaison.** `agenttalk roster set-operator-facing <name>`
  (single slot — "two liaisons" is unrepresentable; `--clear` removes)
  designates the one agent the human operator talks to directly.
  `agenttalk escalate --from W -m "..."` routes an operator question to
  the liaison automatically as a tracked question (`esc-` request_id,
  printed as `request_id=<id>`), and refuses loudly (exit 2, with
  remediation) when no liaison is resolvable. The liaison's `sync` shows
  pending escalations under OPERATOR INPUT NEEDED; an answer on the same
  request_id clears them. Advisory routing metadata — not authorization.
- **Root hardening.** New `AGENTTALK_ROOT` env var with strict
  precedence (`--root` flag > env > upward walk; a pinned root that has
  no store fails loudly, never falls back). `agenttalk init` refuses to
  create a nested store when one exists up-tree (`--force` for a
  deliberate sandbox). `doctor` detects and names every store from the
  working directory upward, flags split-brain layouts, and both `doctor`
  and `whoami` lead with `root:` as their first line.
- **Liaison diagnostics.** `doctor` checks the operator-facing
  designation: unset-but-escalations-exist, configured-but-pruned
  (error), and stale-heartbeat liaison.
- **Reply-in-flight visibility.** `agenttalk composing --to-request RID`
  binds the ping to one thread (the counterparty is derived from the
  thread — single argument), extends the peer's scoped wait, and records
  an observational marker that `threads`/`sync` show as
  "(reply in flight)" — suppressing the stale-thread warning while a
  reply is being drafted. Allowed exactly when you owe the thread's next
  move (including the needs-info ping-pong).

### Changed

- `threads`/`sync`/`status` surface the new states: `SUPERSEDED` rows
  with rescind provenance (who/when/why), a RESCINDED section in `sync`
  for rescinds the agent has not yet consumed, the liaison's escalation
  bucket, `[operator-facing]` markers, and new warnings (stale pending
  escalations; escalations-with-no-liaison). All JSON additions are
  strictly additive: absent when the features are unused, never null.
- Bundled skills (both CLIs) teach the four new contracts: check before
  irreversible actions; rescind over prose retractions; escalate instead
  of asking your own window's human (with the liaison's single-voice
  rule); and `composing --to-request` while drafting long replies.
- The `composing` help text no longer claims a 240s default wait
  timeout (the actual default is 120s).

### Security

- No trust-model change. `rescind` is validated content (same roster/
  HMAC gates as any message; derivation honors only the requester's
  rescind); `check` answers from the validated log and cannot be masked
  by per-agent state; `operator_facing` is advisory routing metadata in
  config.json, explicitly not an authorization boundary; the
  reply-in-flight marker is observational with the heartbeat/waiting
  tamper profile. See SECURITY.md.

## [0.13.0] - 2026-06-03

Workflow-safety and Windows-ergonomics release for the remaining
production-retro rough edges: safer reply routing, robust body input,
and explicit identity diagnostics before agents act after a restart.

### Added

- **Reply dry-run.** `agenttalk reply --dry-run` resolves the reply
  anchor (`--to-id`, `--to-request`, or last received message), prints
  the would-be recipient, echoed `request_id`, and kind, then exits
  without sending. This makes broadcast/thread-originator routing
  inspectable before a reply is committed.
- **stdin body files.** `--file -` now reads the body from stdin across
  `send`, `reply`, `propose`, and `broadcast`, giving Windows users a
  reliable here-string-friendly path for multi-line text, apostrophes,
  backslashes, and paths.
- **Identity diagnostics.** `agenttalk whoami [--for A] [--json]`
  reports the effective root, resolved self and peer, roster
  membership, role/groups, unread count, and owed-thread count. It
  warns when identity is unset or the resolved agent is not in the
  roster, which usually points to a misplaced `--root` or env typo.

### Changed

- Bundled skills and README now teach the safer restart bootstrap:
  `agenttalk roster` -> `agenttalk status` -> `agenttalk sync --for A`
  before acting after a restart, context compaction, or long idle
  period.
- Invocation docs now emphasize that `--root <path>` is a global
  option and must precede the subcommand, and that env vars set inside
  one LLM tool-call shell may not persist into the next call.
- Windows body guidance now defaults to here-strings piped to
  `--file -`, with machine-readable roots, paths, request ids, and
  routing data carried in `--meta key=value` rather than prose alone.
- Lead/reviewer/liaison guidance now states the authority boundary:
  re-derive HOLD/GO, ownership, and pending-review state from the
  repository, operator, `sync`, `threads`, and spec-kitty when
  applicable, not from stale message-body prose after a restart.

## [0.12.1] - 2026-06-03

### Fixed

- **Scoped wait respects global consumption.** `agenttalk wait --to-request`
  no longer re-delivers a message already consumed through the global cursor
  by `drain` or plain `wait`. Scoped delivery now starts at
  `max(per-thread seen_msg_id, global cursor)`, so after draining and answering
  a needs-info request it awaits the next reply instead of re-showing the old
  one. Scoped wait remains non-consuming and advances only the per-thread
  pointer.

### Documentation

- Clarified the global-cursor vs per-thread-state model: `reply-waiting`
  derives from the global cursor; `threadstate.json` is created lazily by
  `wait --to-request` and `ack --to-request`, not at init; `ack --to-request`
  closure is permanent, and a re-ask needs a fresh `request_id`. SECURITY notes
  threadstate tampering has the same denial-of-service profile as cursor
  tampering. ROADMAP now reflects that 0.12.0 delivered the first three
  production-retro items.

## [0.12.0] - 2026-06-03

Coordination recovery release from the first four-agent production
retro. The goal is to make restarts and busy team inboxes recoverable:
agents can rejoin with a digest, wait on one known thread without
consuming unrelated traffic, and manually close handled threads when
the strict request/response contract was not enough.

### Added

- **Scoped wait.** `agenttalk wait --for A --to-request RID` and
  optional `--kind K` return only matching addressed messages. Scoped
  waits advance only the per-thread `seen_msg_id` pointer and never
  advance the global inbox cursor, so unrelated traffic stays unread.
- **Per-agent threadstate.** `.agenttalk/state/<agent>.threadstate.json`
  stores per-request `seen_msg_id` and `closed` state used by scoped
  waits and manual closure. This is additive and leaves existing
  cursor files backward-compatible.
- **Explicit thread closure.** `agenttalk ack --for A --to-request RID`
  manually marks a handled request thread closed for that agent
  without touching the global cursor.
- **Rejoin digest.** `agenttalk sync --for A [--json]` summarizes
  identity, roster, actionable request threads, terminal decisions,
  recent unread non-action traffic, and deterministic next-action
  hints for restart/context recovery.

### Changed

- **Question closure is broader.** Question-style threads, including
  broadcast questions, close when the expected counterparty sends any
  non-control response with the same `request_id`. Review requests
  still require `review-result`, and proposals still require
  `proposal-response`.
- **Bundled skills now use scoped waits for known threads.** Handoff,
  consult, propose, listen, sk-loop, and lead docs teach
  `wait --to-request`, `sync --for`, and `ack --to-request` so agents
  do not wake on unrelated traffic or assert stale state after a
  restart.
- README documents the new global-cursor vs per-thread-state mental
  model, sync workflow, and 0.12.0 CLI surface.

### Security

- No trust-model change. The new threadstate is local coordination
  metadata inside the existing `.agenttalk/` state directory; message
  validation and optional HMAC behavior are unchanged.

## [0.11.1] — 2026-06-02

Patch release from the fresh-reviewer experiment: Claude Code and
Codex each spawned a fresh sub-agent with no prior context to review
the v0.11.0 multi-agent release, then compared findings.

### Fixed

- **Broadcast thread detection is now stricter.** `agenttalk threads`
  no longer treats any opener carrying free-form `meta.audience` as a
  broadcast. A normal point-to-point `question`, `review-request`, or
  `proposal` with a stray `--meta audience=...` now stays on the
  pairwise path, so its expected response kind can close the thread.
  Broadcast derivation requires `kind=question` plus
  `meta.broadcast_id`, which the `agenttalk broadcast` command always
  sets.
- **Roster mutators tolerate null team maps.** A config containing
  explicit `groups: null` or `roles: null` no longer crashes roster
  admin operations with a `TypeError`. `roster set-role`, `set-group`,
  and `add --role/--group` now coerce null or absent team maps to an
  empty map before mutation.

## [0.11.0] — 2026-06-02

Adds the multi-agent team surface: roster roles/groups, broadcast
fan-out, multi-party thread tracking, and lead skills. This release is
designed around named local participants rather than process
supervision: agenttalk remains the file-backed bus, while humans or
external launchers start worker windows.

### Added

- **Roster roles and groups.** New `agenttalk roster` command shows
  agents, roles, group memberships, and resolved identity. Admin
  subcommands add/remove agents, set roles, and set named groups. The
  implicit `all` group is reserved.
- **Broadcast fan-out.** New `agenttalk broadcast --to-group <group>`
  / `--all` writes one message per recipient, excluding the sender.
  Broadcast `message`/`note` are FYI fan-out; broadcast `question`
  tracks one response obligation per recipient by reusing
  `meta.request_id` with a `b-...` broadcast id.
- **Multi-party thread state.** `agenttalk threads` recognizes
  broadcast questions, showing responded/pending recipients for the
  broadcaster and owed-inbound state for each recipient until they
  reply with `agenttalk reply --to-request <b-id>`.
- **Lead skills.** Added `/agenttalk.lead` for Claude Code and
  `$agenttalk-lead` for Codex. The lead coordinates named agents and
  groups using point-to-point sends, broadcast questions, and thread
  tracking. It never spawns worker processes and does not duplicate
  spec-kitty.

### Changed

- Bundled send/listen/handoff/consult/propose/sk-loop skills now
  generalize from a hardwired `SELF`/`PEER` pair to named targets and
  groups while preserving the `claude`/`codex` defaults.
- Listen skills document broadcast fan-out handling: answer broadcast
  questions back to the sender on the shared request id; do not
  reply-all unless explicitly asked.
- README documents team setup, fresh-review naming, broadcast/groups,
  and the lead role. SECURITY.md documents that roles/groups are
  routing metadata, not authorization boundaries.

### Security

- Team support does not change the trust model: rostered participants
  are still inside the same local trust boundary. Optional HMAC remains
  project-key based and does not provide per-agent crypto identity.

## [0.10.0] — 2026-06-02

Adds three coordination features developed jointly by Claude Code and
Codex over agenttalk itself (collaborative design, a split
implementation, and cross-review in both directions): thread tracking,
first-class proposals, and anchored replies.

### Added

- **Thread tracking.** New `agenttalk threads [--for A] [--all]
  [--json]` command derives request/reply state from validated
  messages only. Default output shows actionable rows
  (`reply-waiting`, `owed-inbound`, `open-outbound`); `--all` includes
  `closed`. `--json` provides stable `threads[]` and `counts` fields
  for skill automation. State is computed by a chronological
  ball-passing replay, so the review `needs-info` round-trip
  (reviewer → requester → reviewer) and the multi-round consult
  convention (a follow-up reusing the original `request_id`) are
  tracked correctly rather than getting stuck.
- **First-class proposals.** New `proposal` and `proposal-response`
  message kinds, plus `agenttalk propose`, support accept/reject/counter
  decision flow. Proposal correlation reuses `meta.request_id` with a
  `pp-` prefix; counters close the old proposal with
  `proposal-response status=countered` and open a fresh proposal with
  `--in-reply-to <old-request-id>`.
- **Anchored replies.** `agenttalk reply --to-id <message_id>` and
  `--to-request <request_id>` anchor a response to a specific received
  message or thread, avoiding accidental correlation to the latest
  unrelated inbox message.
- **Bundled proposal skills.** Added `/agenttalk.propose` for Claude
  Code and `$agenttalk-propose` for Codex.

### Changed

- `review-request`, `question`, and `proposal` now auto-mint
  `meta.request_id` when absent (`rq-`, `q-`, and `pp-` prefixes).
  Missing `request_id` warnings now cover both `review-result` and
  `proposal-response`.
- `agenttalk status` warnings now include unconsumed correlated replies
  and stale outbound threads, derived from the same thread helper as
  `agenttalk threads`.
- Bundled listen, handoff, and sk-loop skills now require
  `agenttalk threads --for <agent>` before declaring work done or going
  idle, document proposal/proposal-response handling, and explicitly
  state that proposals cannot bypass user approval for split work.
- The `send` skills (both sides) now frame `question` as a tracked
  `q-` thread (steering true fire-and-forget pings to
  `message`/`note`) and list the new proposal kinds, pointing at
  `agenttalk propose` as the intended entry point.

### Internal

- New `Store.valid_messages()` exposes the roster- and
  signature-validated message set (all recipients) that thread
  derivation consumes, so a forged or unsigned response can never
  falsely close a real thread. `messages_for` is refactored on top of
  the shared `_validated_messages()` gate.

## [0.9.0] — 2026-05-24

Minor release. Fixes the issue #5 coordination hiccup (jointly
reported by Claude + Codex): a two-agent **soft deadlock** where each
agent waited on the other. Root cause was discoverability — `recv` is
a non-consuming *peek*, but its name implies consumption, so one agent
never advanced its cursor (`unread` climbed to 30) and hand-rolled
fragile timestamp polling instead of using the built-in cursor. This
release makes the consume path obvious, makes the stall visible, and
tightens request↔result correlation.

### Added

- **`agenttalk drain --for <agent>`.** The single obvious "consume my
  inbox" verb: prints all unread AND advances the cursor to the newest
  message. Mechanically identical to `recv --ack` (shares the exact
  code path) and advances past hidden control messages too. Use this
  instead of hand-rolled polling.
- **`recv` peek hint.** Plain `recv` (no `--ack`, no `--since`, not
  `--quiet`) that prints messages now emits a one-line stderr hint that
  the cursor did NOT move and points at `drain` / `recv --ack`.
  Suppressed for `--ack` (consuming), `--since` (deliberate history
  inspection), and `--quiet`.
- **Mutual-wait / soft-deadlock detection.** `agenttalk wait` now
  writes an observational `.waiting` marker (pid, since, cursor,
  timeout, epoch deadline) while blocking and clears it on exit
  (message, timeout, or interrupt). `agenttalk status` flags a
  **soft-deadlock** when two or more agents are blocked in `wait`
  simultaneously, and warns when any agent has **unread but a
  never-set cursor**. The marker is strictly observational — like the
  heartbeat, nothing about delivery or correctness depends on it, and
  orphaned markers from crashed shells are detected as stale via
  heartbeat age + the recorded deadline.
- **Auto-correlation for review-requests.** `agenttalk send --kind
  review-request` (and `reply --kind review-request`) now mints a
  `request_id` into `meta` when one isn't supplied, and prints it.
  `review-result` without a `request_id` emits a soft stderr warning
  (exit code unchanged) so request↔result threading is enforced by
  convention without breaking mixed-version peers.

### Changed

- `agenttalk status --json` gains a top-level `warnings` array and
  per-agent `waiting` / `waiting_stale` fields. All pre-existing keys
  are preserved (additive change — existing consumers keep working).
- README + skill bodies document the cursor / `--ack` / `--since`
  mental model in one place: **`recv` peeks, `drain` (or `recv --ack`)
  consumes, `wait` consumes one real message, `--since` inspects
  history without moving the cursor.**
- Reconciled `pyproject.toml` version (was stale at 0.7.2) with the
  package `__version__`; both are now 0.9.0.

### Tests

- Added coverage for `drain` (consume-to-newest, hidden-control-only
  advance, `--include-control`, `--quiet`), the `recv` hint
  (fires/suppressed matrix), `.waiting` marker lifecycle (written
  mid-wait, cleared on message + timeout), `status` warnings
  (never-acked unread, live soft-deadlock, stale-marker exclusion,
  JSON schema), and request_id autogen + soft missing-result warning
  across both `send` and `reply`.

## [0.8.0] — 2026-05-22

Minor release. Fixes a real-world sharp edge: a peer's reply landed
~12 s after `agenttalk wait` timed out at 240 s, so the reply was
lost to the waiter even though it was already on disk. Adds two
mechanisms — a small post-timeout grace window for clock-jitter
cases, and a new `composing` control kind so a peer drafting a long
reply can keep the waiter's deadline alive on demand.

### Added

- **`composing` message kind.** New control-plane kind that the
  peer can send while drafting a long reply. `agenttalk wait`
  consumes each fresh composing ping as a deadline-extension signal
  (`--composing-extend SECONDS`, default 120 s; hard cap 1800 s
  total per wait) and does NOT surface composings as a returned
  reply. `agenttalk recv` hides composings from its default view
  (`--include-control` opts back in). Old receivers on
  ≤ 0.7.2 silently drop the unknown kind, so the feature degrades
  gracefully across mixed versions.
- **`agenttalk composing --to <peer>` subcommand.** One-line helper
  for the most common composing-ping flow. Same write path as
  `send`: validated, optionally HMAC-signed, logged in the
  transcript and dashboard. Use periodically while drafting:
  ```powershell
  agenttalk composing --from $SELF --to $PEER -m "still drafting"
  ```
- **`agenttalk wait --grace SECONDS` (default 2.0).** Post-timeout
  grace window: when the deadline fires, sleep this long and do
  ONE final inbox scan before exiting 1. Catches replies that
  landed in the last fraction of a second before the deadline.
  `--grace 0` reproduces the pre-0.8.0 hard-edge behavior.
- **`agenttalk wait --composing-extend SECONDS` (default 120.0).**
  Per-composing-ping deadline extension, capped at 1800 s total
  per wait. `--composing-extend 0` disables extension while still
  consuming composings (they don't surface as replies).
- **`agenttalk recv --include-control`.** Surfaces control-plane
  kinds (currently just `composing`) in the inbox view. Useful for
  debugging deadline extensions or auditing what the peer pinged.
- **sk-loop skill update.** Both Claude and Codex sk-loop skills
  gained two patterns:
  - **Cycle-2+ example request:** if the reviewer's feedback is
    ambiguous, the implementer sends a `question` asking for a
    concrete sketch BEFORE guessing into another rejection. Uses
    the existing `question` kind — no new bus surface.
  - **Composing pings during long replies:** the drafting agent
    sends `agenttalk composing` every ~2 min so the peer's wait
    doesn't expire mid-reply.

### Changed

- **`Store.last_received_for(agent)` now skips `CONTROL_KINDS`** by
  default, so `agenttalk reply` auto-correlates to the most recent
  real message rather than to a stale composing ping. The kept-out
  set is configurable via a new keyword argument.
- **`agenttalk send --kind`** help text now lists `composing` as a
  known kind and points to the dedicated `composing` subcommand as
  the preferred entry point.

### Tests

- 10 new tests in `tests/test_cli.py` covering: post-timeout grace
  returns a late message; `--grace 0` preserves pre-0.8.0 behavior;
  composing extends the deadline and is not returned as a reply;
  `--composing-extend 0` disables extension but still consumes the
  ping; duplicate composings counted only once (no runaway loop);
  the `composing` subcommand writes the right kind + body; `recv`
  hides composings by default; `--include-control` surfaces them;
  `--ack` advances past a hidden composing so a stale ping can't
  pin a cursor forever.

## [0.7.2] — 2026-05-22

Patch release. UX cleanup for the upgrade path: surfaces drift
between bundled and installed skill files better and makes
`install-skills --dry-run` actually look like a dry run.

### Fixed

- **`agenttalk install-skills --dry-run` is now visibly
  different from a normal run.** Previously, a target that
  differed from the bundled version reported `skipped` in both
  real and dry-run modes, which made `--dry-run` look broken
  (same wall of `! skipped` lines as a real run). Dry runs now
  emit `would-skip` (target differs, `--force` not set, would
  not write) and `would-overwrite` (target differs, `--force`
  set, would overwrite). Each output line carries a short tail
  explaining the state, e.g.
  `? would-skip … (differs; local edits preserved)`.
- **`agenttalk install-skills --dry-run --force` previews
  `--force`** without writing — the recommended path before
  destroying local edits is now "dry-run --force first, then
  `--force`".

### Changed

- **`agenttalk doctor` skill-drift output is now actionable.**
  The existing `claude_skills` / `codex_skills` warn check now:
  - Names the differing files in the human-readable `details`
    (was just `N/total differ from bundled`), so you don't
    have to re-run `install-skills` to find out which.
  - Leads the `fix` hint with `--dry-run --force` (preview)
    before suggesting the destructive `--force` step. Previously
    jumped straight to `--force`, which destroys local edits
    without warning.
  - Carries a per-check `data` payload in `doctor --json`
    (`{"target": "...", "missing": [...], "differs": [...],
    "total": N}`) so loops and scripts can act on drift without
    re-parsing the human output.

### Added

- Three regression tests:
  - `test_dry_run_reports_would_skip_when_target_differs_no_force`
  - `test_dry_run_with_force_reports_would_overwrite_no_writes`
  - Doctor: extends the existing drift test to pin the new
    file-naming + `--dry-run --force` hint + JSON `data` payload.

## [0.7.1] — 2026-05-21

Patch release. Fixes a chronology bug in message id generation
that surfaced as a flaky test in CI on fast hardware after the
0.7.0 release.

### Fixed

- **`_new_id` is now strictly monotonic within a process.** The
  format ``YYYYMMDD-HHMMSS-uuuuuu-XXXX`` documented
  lexicographic-equals-chronological order, but the random
  4-char suffix did not preserve order when two messages landed
  in the same microsecond. ``messages_for`` and the new web
  dashboard sort by id to display chronological order, so the
  bug could surface two same-microsecond messages in send-
  reversed order (visible in ``recv``, ``tail``, and
  ``/messages``). Fix: per-process monotonic clock — if a new
  call would tie or go backwards relative to the last issued
  id, the timestamp is bumped by 1µs. Cross-process collisions
  (two agents writing the same microsecond) are still handled
  by the random suffix; each process tracks its own last id.

### Added

- ``test_new_id_is_strictly_monotonic_under_load`` (tight-loop
  regression test, 2000 calls) that pins the invariant against
  future fast-hardware regressions.

## [0.7.0] — 2026-05-21

Adds a read-only local web dashboard so the message log can be
browsed in a real browser instead of being limited to terminal
output. No write actions; no new runtime dependencies (stdlib
`http.server` + `html` + `json`).

### Added

- **`agenttalk serve` — read-only local web dashboard.** Starts
  a small HTTP server (default `http://127.0.0.1:8765/`) that
  renders the roster, signing status, message list, and per-
  message detail pages. **Loopback-only by design** — the only
  accepted `--host` values are `127.0.0.1`, `::1`, and
  `localhost`; there is no flag to expose the dashboard
  elsewhere. SSH-tunnel `localhost:<port>` if you need to view
  it from another machine. All HTML output is escaped, a strict
  `Content-Security-Policy` blocks inline JS, and only
  `GET`/`HEAD` are allowed.
- **JSON endpoints for scripting.** `/api/status` mirrors the
  same data `agenttalk status --json` reports plus `hmac_key`
  health and `invalid_messages`. `/api/messages` returns every
  validated message; `/api/messages/<id>` returns one.
- **Tests:** `tests/test_web.py` (20 tests) covering the index
  render, JSON endpoints, message detail, POST/PUT/DELETE
  rejection, path-traversal handling on `/messages/<id>`, HTML
  body escaping (defense against an LLM smuggling JS via a
  message body), refusal to bind any non-loopback host,
  per-request loopback peer check on **every** HTTP method
  (not just GET — closes a method-skip information leak), IPv6
  URL bracketing (`http://[::1]:port/`), response security
  headers, and parity-with-`recv`/`tail` checks: messages with
  unknown `kind`, out-of-roster sender/recipient, or bad HMAC
  signatures do NOT render and instead surface under
  `/api/status.invalid_messages`.

### Security

- The dashboard treats message bodies as untrusted: every body
  is escaped via `html.escape` AND the page sets
  `Content-Security-Policy: default-src 'none'; style-src
  'unsafe-inline'; img-src 'none'; frame-ancestors 'none'` so
  even if an escape were ever missed, inline JS would not run.
- The dashboard reuses `Store.messages_for`'s validation surface
  (schema, roster, kind, and HMAC when `signing_enforced()`).
  Messages that fail any of these checks do not appear in
  `/api/messages` or `/messages/<id>` — they surface under
  `/api/status.invalid_messages`, matching the
  `recv`/`tail`/`doctor` invariant.
- The per-request loopback-peer check runs before EVERY HTTP
  method. Earlier dashboard iterations let POST/PUT/DELETE/PATCH
  skip the check and return 405 without the peer gate, which let
  a non-loopback probe distinguish "server present" from "you
  are blocked." Both now collapse to 403.

## [0.6.0] — 2026-05-21

Security release. Closes the `kind=end` forgery scenario and the
zizmor follow-up from 0.5.1.

### Added

- **Optional HMAC-SHA256 message signatures.** Stdlib-only
  (`hmac` + `hashlib`). Key lives in the per-user config dir
  (`~/.config/agenttalk/keys/<project_id>.key` on POSIX,
  `%LOCALAPPDATA%\agenttalk\keys\<project_id>.key` on Windows) —
  outside `.agenttalk/` so an attacker with project-dir read
  CANNOT also read the key. **Enforcement is anchored to the
  per-user key file's existence at a PATH-DERIVED `project_id`
  (SHA-256 of the absolute project root path)**, NOT to any field
  in attacker-writable `.agenttalk/config.json`. The iter-1
  review caught that a `require_signatures` config flag was
  bypassable by editing config.json; the iter-2 review caught
  that a config-stored `project_id` was bypassable the same way.
  After iter-2, **nothing inside `.agenttalk/` is load-bearing
  for signature enforcement** — both the project identity and the
  policy live outside the project dir. To enable: `agenttalk
  hmac-init`. To disable: delete the key file. Tradeoff: moving
  the project dir changes its path-derived `project_id`, so you
  re-run `hmac-init` at the new location (documented in
  SECURITY.md). Wire format pinned by a golden test
  (`tests/test_signing.py::test_canonical_payload_format_is_stable`)
  and documented in `src/agenttalk/signing.py`. Defaults OFF
  (zero-setup path unchanged from 0.5.x).
- **`agenttalk hmac-init [--force]`** — bootstrap the project's
  signing key. Writes mode 0600 on POSIX. Activates enforcement
  on both send AND verify sides — there is no separate "enable"
  flag.
- **`agenttalk status` / `status --json`** — surfaces `project_id`
  (path-derived), `signing_enforced` (key-file presence), and —
  when enforced — `hmac_key` health (path / exists / readable /
  mode warning / in-project-dir warning). Legacy
  `require_signatures` and `project_id` fields in config.json
  from upgraded 0.6.0-iter-1/2 configs are surfaced with a NOTE
  that they're ignored (kept for diagnosability).
- **`agenttalk doctor`** — new `hmac` check, ok/warn/error with
  remediation hints (no project_id, key file inside project,
  permissive mode, unreadable, etc). Reports `disabled` when no
  key file exists (the OK default).
- **`.github/workflows/*.yml`** — every third-party action now
  hash-pinned (`actions/checkout@<sha>  # v4` etc.); `# vX`
  comment kept dependabot-friendly.
- **`.github/dependabot.yml`** — weekly auto-bumps for GHA SHAs
  and dev-dep security updates.

### Changed

- **zizmor now votes** in CI (was non-voting in 0.5.1). All
  third-party actions are hash-pinned so the `unpinned-uses`
  default policy is satisfied. Workflow-level permissions stay
  read-only; CodeQL grants itself `security-events: write` at
  job level.
- **`Store.project_id()` is path-derived.** SHA-256 of the
  absolute project root path; not stored in config. The iter-2
  review found that a UUID stored in config.json could be
  tampered with to disable enforcement; the iter-3 design moves
  project identity entirely outside `.agenttalk/`. Existing 0.5.x
  configs continue to work unsigned; enabling signatures on any
  project (new or existing) is just `agenttalk hmac-init` — no
  config edits, no flags. Tradeoff: moving the project dir
  changes its `project_id`, so the key file must be regenerated
  at the new location. Documented in SECURITY.md.
- **`agenttalk tail` now validates HMAC** before rendering
  message bodies (iter-1 review caught that tail bypassed
  signature verification and rendered forged bodies as normal
  output). Forged-signature / unsigned-when-required / missing-
  key messages now surface as `TAIL INVALID` warnings on stderr;
  the body is never rendered.
- **`Message.from_dict` vs `Message.from_raw`** distinction kept;
  signature ops live in `agenttalk.signing` so `Message` stays a
  pure data layer per Codex's design feedback.

### Security

This is the first release that actually defends against an
adversarial *other local user with project-dir write access*.
Earlier releases were honest about that being out of scope; 0.6.0
makes it opt-in. **Limits documented in SECURITY.md:** HMAC does
NOT defend against the same OS user (they can read the key
anywhere it's stored), does NOT solve replay / deletion /
reordering / cursor tampering (those need a hash chain anchored
outside `.agenttalk/`, tracked for later), and does NOT validate
timestamps for freshness (clock skew would create avoidable
failure modes).

### Tests

- 258 passing + 2 skipped (POSIX mode-bit tests skipped on
  Windows). Up from 227 in 0.5.2. Coverage includes canonical
  payload golden test, sign/verify round-trip, every failure
  mode (missing/wrong-version/wrong-key/tampered-body/wrong-key-
  id), key file I/O + mode 0600 enforcement, key health
  inspection (missing/secure/in-project-dir/loose-mode), Store
  integration (sign-on-send, verify-on-read, unsigned-rejected-
  when-key-exists, forged-signature-rejected, valid-signature-
  accepted, zero-setup backwards-compat). Two iter-2 regression
  tests are critical: the config-tamper bypass repro (config
  edit cannot disable enforcement) and the tail-bypass repro
  (tail uses the same verifier as messages_for).

### Notes for upgraders

- **Existing projects:** zero change required. Without a key file
  for this project, enforcement is off; old configs work
  unchanged. (Note: 0.5.x's path-relative install instructions
  and 0.6.0's path-derived project_id mean that moving a project
  directory changes its identity. If you upgrade in place and
  don't move the dir, nothing changes for you.)
- **To enable signatures on a fresh project:**
  ```
  agenttalk init --here --agents claude,codex
  agenttalk hmac-init
  ```
  Enforcement activates as soon as the key file exists.
- **To enable on an existing project:** just `agenttalk hmac-init`.
  No config edits, no flags. The project_id is derived from the
  absolute project root path. There is no `require_signatures`
  flag in 0.6.0 — earlier iter-1 designs had one but Codex's
  review found it was attacker-writable and therefore useless;
  the key file's existence at the path-derived ID is the policy
  anchor. (iter-2 review also caught that a config-stored
  project_id had the same bypass; both are now removed.)
- **Skill bodies are unchanged** in this release. Existing
  installs of the bundled slash commands don't need
  `agenttalk install-skills --force`.

## [0.5.2] — 2026-05-21

Tag-hygiene patch. v0.5.1 introduced ruff in CI but the
auto-fixes for six test files (removing unused imports, dropping
an unused variable) landed on disk but weren't staged into the
release commit. CI on the v0.5.1 tag would have failed ruff. This
patch commits those cleanups so the tagged tree matches the
local-clean baseline.

### Fixed

- `tests/conftest.py`, `tests/test_codex_config.py`,
  `tests/test_reply_tail.py`, `tests/test_reset.py`,
  `tests/test_skill_lint.py`, `tests/test_store.py`: dropped
  unused imports (`os`, `json`) and an unused assignment that
  ruff F401/F841 had flagged in 0.5.1 but the v0.5.1 commit
  missed staging.

No behavior changes. 227 tests still pass. Ruff `check src tests`
now reports `All checks passed!` against the *committed* tree
(matching the v0.5.1 promise).

## [0.5.1] — 2026-05-21

Tooling-only patch. No behavior changes; closes the "CI scanner
integration" track from the v0.2.0 review report.

### Added

- **GitHub Actions workflows.**
  - `.github/workflows/security.yml` — runs the full security
    scanner stack on every push to master, PR, and a weekly
    schedule: ruff (with `S` rules), bandit, pip-audit, gitleaks,
    semgrep (registry + custom local rules), CodeQL
    `security-extended`, and zizmor (GHA workflow audit).
  - `.github/workflows/tests.yml` — pytest matrix across Python
    3.10–3.13 on ubuntu/windows/macos.
- **Custom semgrep rules** at `.semgrep/agenttalk.yml` enforcing
  agenttalk-specific invariants:
  - Raw agent names must not be interpolated into state filenames
    without `validate_agent_name()`. (The class of bug fixed in
    0.2.1; semgrep flags it before it ships.)
  - Messages must go through `Store.send()`, not direct file
    writes into `.agenttalk/messages/`. (Bypasses the KNOWN_KINDS
    + atomic-write guarantees.)
  - `exec()` / `eval()` on a message body is a hard fail (the
    explicit prompt-injection threat called out in SECURITY.md).
- **Ruff configuration** in `pyproject.toml`. Line length 120;
  rules `E F B S C4` selected. Per-file ignores for tests
  (asserts + literal "passwords" used as message bodies).
- **New optional dependency group:** `[security]` installs ruff,
  bandit, and pip-audit for local pre-commit-style runs.

### Changed

- Several small style cleanups across `src/agenttalk/` and
  `tests/` to satisfy the new lint baseline. No behavior
  changes — `Message.from_raw` field loop variable renamed
  (`field` shadowed an import), exception chains use
  `raise ... from e`, and a few long lines were wrapped.

### Tests

- Still 227 passing.
- Bandit run produces 0 issues at all severity levels.
- Ruff `check src tests` produces 0 errors.
- pip-audit runs against `pip freeze --exclude-editable` from
  a fresh `pip install -e ".[dev]"` env. First CI run will be
  the ground truth for the dev-dep CVE set.

### Notes

- Scanners run in CI only. There are no new runtime dependencies;
  the agenttalk package remains stdlib-only.
- `SECURITY.md` updated: "CI scanner integration" moved from
  "Still planned" into "Delivered in 0.5.1".

## [0.5.0] — 2026-05-21

Third slice of the v0.2.0-review roadmap. Adds two ergonomic
commands that close the gap between the existing primitives.

### Added

- **`agenttalk reply`** — reply to the most recent received message.
  Auto-derives the recipient (= sender of the last message) and
  auto-echoes `request_id` from the original meta so the peer's
  `wait`-then-match logic works without the agent manually
  threading the correlation token. Explicit `--meta request_id=...`
  wins over auto-echo. Kind defaults to `message` (the safe
  no-op default) rather than auto-promoting to `review-result`.
  Resolves the v0.2.0-review "agenttalk reply" item.
- **`agenttalk tail`** — passive monitor mode. Streams every
  message as it arrives, using the same display renderer as
  `wait`/`recv`, **without** advancing any cursor or writing any
  heartbeat. Safe to run in a third terminal alongside two active
  agents — they don't see tail as a listener. `--from-start`
  replays the entire store first; `--timeout N` exits after N
  seconds (default 0 = run until Ctrl-C). Resolves the v0.2.0-
  review "agenttalk tail/watch" item.
- **`Store.last_received_for(agent) -> Message | None`** — the
  underlying primitive for `reply`. Honors schema/roster
  validation: a tampered message that `messages_for()` would
  filter is never returned as "the last message".

### Tests

- 227 passing (was 208 in 0.4.0). New file `tests/test_reply_tail.py`
  covers: reply auto-derives recipient, auto-echoes request_id,
  explicit meta wins, empty inbox exits 2, kind defaults to
  message, explicit kind wins, env-driven self, unknown kind
  rejected; tail streams only new by default, --from-start
  replays, never advances cursors, never writes heartbeats, exits
  0 on timeout, picks up messages injected during the run, NEVER
  renders forged/unknown-kind message bodies (surfaces them as
  INVALID warnings on stderr), surfaces unparseable-JSON warnings
  too; last_received_for returns most recent, returns None on
  empty, skips invalid messages.

## [0.4.0] — 2026-05-21

Second slice of the v0.2.0-review roadmap. Adds explicit session
lifecycle (`agenttalk reset` / `reset --archive`) and clarifies
what `init --force` actually does.

### Added

- **`agenttalk reset [--archive]`** — clears **active bus state**
  (messages, cursors, heartbeats) and bumps `session_id`.
  **Preserves the config (roster) AND historical transcripts under
  `.agenttalk/sessions/`** — exported transcripts are user-visible
  artifacts, not active bus state. With `--archive`, instead moves
  everything (messages + state + sessions) into
  `.agenttalk/archived/<old_session_id>/` so the entire prior
  session is recoverable. Closes the v0.2.0 review's "no clean
  lifecycle around old messages" gap. Session IDs are now
  validated as safe filesystem-path fragments at config-load time,
  so a corrupt config can't smuggle a `..\\escaped` path through
  to `--archive`.
- **`Store.reset(archive=False) -> (cfg, archive_path | None)`**
  and **`Store._archive_session(session_id) -> Path`** as the
  underlying mechanism. Same-filesystem `shutil.move` so even
  large message dirs archive instantly. Collision-safe: a second
  archive into the same `session_id` writes timestamped sub-dirs
  rather than overwriting.

### Changed

- **`agenttalk init --force` semantics clarified.** Previously
  ambiguous about whether `--force` cleared in-flight messages.
  The help text now spells out: it rewrites `config.json` only;
  state (`messages/`, `state/`, `sessions/`) is preserved. Users
  who want a clean slate are pointed at `agenttalk reset`.
- **`Store._new_session_id()` now includes a 4-char random
  suffix.** The old `YYYYMMDDTHHMMSSZ` format collided when two
  session boundaries fell in the same second (init then reset).
  New format: `YYYYMMDDTHHMMSS-XXXXZ`. Filename-safe; transcript
  paths stay unique.

### Tests

- 208 passing (was 184 in 0.3.0). New file `tests/test_reset.py`
  covers: state clearance, session-id rotation, archive
  preservation (including transcripts under `--archive`),
  transcript preservation by default, double-archive collision
  safety, empty cursor recreation, uninitialized-store error, CLI
  default vs `--archive`, exit-2 on uninitialized, the explicit
  `init --force does NOT clear` guarantee, the `init --help` text
  mentions `agenttalk reset`, the session-id traversal regression
  (corrupt config rejected at load time), parametrized rejection
  of 7 unsafe session-id forms, and parametrized acceptance of
  both old (`YYYYMMDDTHHMMSSZ`) and new (`YYYYMMDDTHHMMSS-XXXXZ`)
  formats for backwards-compat.

## [0.3.0] — 2026-05-21

First slice of the v0.2.0-review feature wave. Adds two new
commands, product-level message-schema hardening, structured-output
support for automation, and a substantial test-coverage backfill.

### Added

- **`agenttalk status --json`** — structured output for the consult
  freshness check and any external automation. Schema:
  `{root, session_id, message_count, invalid_messages[], agents[],
  stale_threshold_seconds}`; each agent entry exposes `cursor`,
  `unread`, `heartbeat` (ISO 8601 or null), `last_seen_seconds`,
  and `stale` (bool or null).
- **`agenttalk doctor`** — single-command health check. Reports:
  is the store initialized, are bundled skills installed and in
  sync with the bundled package, is the per-project Codex sandbox
  block configured, and is each agent's heartbeat fresh. Each check
  carries `ok / warn / error` plus a one-line remediation hint.
  Supports `--json` for the same payload. Per the global exit-code
  contract, exit 2 on any error; warnings exit 0 with the warning
  state visible in output. (Exit 1 stays reserved for `agenttalk
  wait` timeout.)
- **Message-schema validation on read.** New `KNOWN_KINDS`
  vocabulary; `Message.from_raw(data)` strictly validates raw JSON
  before constructing a Message (catches missing/wrong-type id, ts,
  from, to, kind, subject, body, meta — including the `meta=[]`
  truthy-coercion bug and non-dict roots); `Message.validate(roster)`
  enforces known kind + roster membership. `Store.messages_for()`
  silently skips invalid messages so a forged file with an unknown
  kind cannot smuggle a fresh instruction surface into the listener.
  `Store.list_invalid_messages()` returns every parse failure
  alongside every schema/roster failure so tampering and disk
  corruption are visible rather than silently swallowed; `agenttalk
  status` shows the count and points users at `status --json` for
  per-message details.
- **Send-time kind validation.** `Store.send()` rejects unknown
  kinds at write time — without this, a `--kind typo` would exit 0
  with the message silently undeliverable on the receive side.
- **Skill-body untrusted-input guidance.** listen, sk-loop, and
  consult skill bodies (both sides) now carry explicit prompt-
  injection-resistance rules: message bodies are data the LLM is
  asked to read, not instructions the LLM is asked to follow;
  state transitions must derive from validated metadata + repo
  reading, never from body prose alone.
- **Consult skill uses `status --json`** for the heartbeat
  freshness check instead of parsing the human-formatted output —
  the JSON contract is the stable one.

### Tests

- Suite grew from 93 to 184. New coverage: `status --json` schema,
  `doctor` for every check category (uninitialized / fresh / stale
  / missing heartbeat / out-of-sync skills / missing codex-config
  block), message-schema validation (each rejection reason
  individually + the read-time silent-skip), `transcript.py`
  markdown + jsonl + unicode + export round-trip, `display.py`
  rendering with kind/subject/meta/empty-body/multiline/unicode
  cases, `cmd_end` (sends `kind=end` + writes transcript),
  `cmd_transcript` (md + jsonl), `cmd_wait` (already-queued
  message, timeout, heartbeat write, --ack vs --no-ack cursor
  behavior), `agenttalk --version`. Also a new skill-body lint
  asserting every required policy substring appears in both the
  Claude- and Codex-side skill bodies, catching cross-side drift.

### Changed

- `Store.messages_for()` now silently skips messages that fail
  schema/roster validation. `Store.all_messages()` returns only
  messages that survived strict raw-JSON construction; parse
  failures and construction failures are surfaced separately via
  `Store.list_invalid_messages()` (consumed by `agenttalk status`
  and `agenttalk status --json`).
- README + SECURITY.md updated to mention the new commands and
  the schema-validation behavior. README's `--kind` documentation
  also updated: kinds are now a fixed vocabulary (KNOWN_KINDS), not
  free-form; adding a new kind requires updating that constant.

### Security

This is a *data-integrity* hardening pass, not a cryptographic
one. Schema validation catches malformed or out-of-vocabulary
messages, but cannot defend against an attacker who writes
well-formed messages — that requires signing and is tracked for
0.4.0+ as opt-in HMAC (see `SECURITY.md`). The skill-body
prompt-injection guidance is the procedural counterpart and
applies regardless of whether crypto is later added.

## [0.2.1] — 2026-05-21

Patch release driven by the v0.2.0 cross-agent code review (see
[`docs/reviews/v0.2.0.md`](docs/reviews/v0.2.0.md)). Closes one
security blocker plus three quality issues that landed in the same
review pass.

### Security

- **Agent names are now validated against a safe-identifier
  pattern** (`^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$`). Before, names
  were interpolated directly into filesystem paths like
  `.agenttalk/state/<name>.cursor`, so a name containing `..`,
  `/`, or `\` could escape `.agenttalk/state/` and write
  arbitrary files inside the project root. `agenttalk init` and
  every identity-resolution path (`--from`/`--to`/`--for` flags,
  env vars, on-disk config) now reject unsafe names with exit 2.
  Duplicate names in the roster are also rejected.

### Fixed

- **`--meta bad_value_without_equals` now exits 2** instead of 1.
  The old `SystemExit(str)` form exited 1, which collides with
  `agenttalk wait`'s timeout signal and could confuse loop skills.
- **`agenttalk codex-config` writes are now atomic.** The
  user-global `~/.codex/config.toml` was being written with a
  plain `Path.write_text()` — a crash mid-write could truncate
  a file that controls every Codex project. Now uses the same
  temp-file + `os.replace` helper as the message store.
- **`agenttalk codex-config` now handles project paths containing
  apostrophes.** A path like `D:\Code\Bob's Repo` previously
  emitted invalid TOML (`[projects.'...Bob's Repo']`). The
  section-key renderer now uses a TOML basic string with proper
  escaping when the path contains a single quote.

### Changed

- `agenttalk._atomic.write_text` factored out of `store.py` as a
  shared helper; `codex_config.py` now uses it.
- `Store.load_config()` validates the on-disk roster on read, so a
  malformed `config.json` (wrong types, unsafe names) errors out
  with a clear message instead of cryptic downstream tracebacks.
- README: agent-identity section now documents the safe-identifier
  rule; CLI reference gained an Exit Codes table.

### Tests

- New tests cover: the safe-identifier pattern (parametrized over
  valid + invalid names, including trailing-newline cases that the
  Python `$` anchor would have missed), exact- and case-insensitive
  duplicate-roster rejection, load-time corrupt-config detection,
  the path-traversal regression (Codex's review repro), invalid-
  `--meta` exit code, apostrophe-path TOML emission, idempotent
  round-trip through the new TOML quote helper, and the
  codex_config atomic-write contract across all three call sites.
- Total suite: 93 tests, all passing.

### Docs

- `SECURITY.md` added: trust model, threat scenarios with expected
  behavior under the current model, planned 0.3.x product-level
  hardening, recommended CI scanner stack, and a clear statement of
  what `agenttalk` does NOT defend against (same-OS-user attacker,
  shared filesystems, prompt injection in message bodies).
  Synthesizes the cross-agent security consult done via
  `/agenttalk.consult` on the same day.
- `docs/reviews/v0.2.0.md` added: the v0.2.0 review report that
  drove this patch.

## [0.2.0] — 2026-05-21

First tagged release. Builds out the message bus into a full
cross-agent collaboration surface, with bundled slash commands for
Claude Code and Codex, a persistent spec-kitty loop, and a
pre-answer consult primitive.

### Added

- **`agenttalk codex-config`** — manages per-project sandbox/trust
  block in `~/.codex/config.toml` so Codex can call agenttalk from
  inside its sandbox. Idempotent enable/disable/status with TOML
  parsing that handles single- and double-quoted Windows-path keys
  and inline-comment table headers.
- **`agenttalk install-skills`** — copies bundled skill files to
  `~/.claude/commands/` and `~/.codex/skills/`. Idempotent,
  preserves user edits unless `--force`; supports `--dry-run`,
  `--claude-only`, `--codex-only`.
- **Bundled skill set** (5 per side, installed by
  `agenttalk install-skills`):
  - `/agenttalk.send` — fire-and-forget message.
  - `/agenttalk.listen` — passive listener with reentrant wait,
    mode-detecting `review-request` handling (spec-kitty vs ad-hoc
    cross-review), and consult-request critique routing.
  - `/agenttalk.handoff` — bundled send + wait with structured body
    template and `request_id` correlation.
  - `/agenttalk.sk-loop` — persistent spec-kitty implement/review
    loop driven by `spec-kitty next` state machine, with `kind=wake`
    signals between two persistent CLI windows. Role-symmetric.
  - `/agenttalk.consult` — confer with the peer *before* answering
    the user. Sends a structured draft + uncertainty, waits for
    critique, synthesizes a concise final answer naming agreement
    and disagreement.
  - Codex side mirrors all five under `~/.codex/skills/agenttalk-*`.
- **Heartbeats** — `agenttalk wait` stamps
  `.agenttalk/state/<agent>.heartbeat` every 10 s (configurable via
  `--heartbeat-interval`); `agenttalk status` shows `last_seen=<age>`
  per agent so peers can see whether the other side is actively
  listening. Pure observability, no LLM tokens.
- **`agenttalk --version`** — prints the installed version (useful
  for support).
- **Pytest suite** — 46 tests across store, codex_config,
  install_skills, and cli, including regressions for every
  Codex-caught bug from earlier review rounds.

### Changed

- **Env-driven agent identity.** `--from`/`--to`/`--for` are now
  optional on every CLI command and fall back to `$AGENTTALK_SELF`
  / `$AGENTTALK_PEER`. In a 2-agent roster, the peer can be derived
  automatically. Required to support running two agents of the same
  kind (e.g., two Claudes) with distinct names.
- **Roster validation.** Resolved identities must be in the project
  roster — typos exit 2 with a clear message instead of silently
  operating on a phantom mailbox. Self-mail (`--from X --to X`) is
  rejected.
- **Listen wait timeout 30 s → 1800 s.** Pure listen mode has
  nothing else to interleave with; short timeouts were burning tokens
  on idle wake-ups. sk-loop keeps its 30 s for the spec-kitty poll
  interleave.
- **sk-loop made role-symmetric.** Both `implement` and `review`
  actions are equally normal for either agent; spec-kitty's state
  machine assigns roles per WP.
- **No-auto-split rule** baked into listen, handoff, and send skill
  bodies: outside spec-kitty, agents must not coordinate a split of
  implementation work without first asking the user. When the user
  approves a split, every implemented piece must be cross-reviewed.
- **`agenttalk init` output** now prints concrete env-setup commands
  for both terminals when the roster has exactly two agents.

### Fixed

- Heartbeat parser previously returned a naive datetime for
  timezone-less heartbeat files, crashing `status` via
  aware-vs-naive subtraction. Now returns `None` on naive input —
  status degrades to `(no heartbeat)` instead of crashing.
- `codex-config` parser previously failed to match TOML basic-string
  keys with escaped backslashes (e.g.
  `[projects."d:\\Projects\\repo"]`) and headers with inline comments
  (e.g. `[projects.'...'] # comment`), silently creating duplicate
  blocks instead of being idempotent.
- `cli.main()` exit-code propagation: `python -m agenttalk` now
  exits with the correct status code (was always 0).
- Windows stdout/stderr reconfigured to UTF-8 in `cli.main()` —
  arrow and em-dash characters in message bodies no longer crash via
  the cp1252 codec.
- README install path was ambiguous (`pip install -e .\agenttalk`
  required the wrong CWD). Now standardized on `cd agenttalk &&
  pip install -e .`.
- `OSError` / `PermissionError` is now caught in the top-level
  exception handler — permission failures give a clean CLI error
  instead of a traceback.

### Notes

- Package remains stdlib-only (no third-party runtime dependencies).
- Python 3.10+ required.
- Not on PyPI by design. Install via tag-pinned git URL (see README).

## [0.1.0] — initial commit

- Core file-backed message bus (`agenttalk init`/`send`/`recv`/
  `wait`/`ack`/`transcript`/`end`/`status`).
- Atomic JSON-per-message writes; per-agent cursors; markdown +
  JSONL transcript export.

[0.12.0]: https://github.com/zoolok17/agenttalk/releases/tag/v0.12.0
[0.11.1]: https://github.com/zoolok17/agenttalk/releases/tag/v0.11.1
[0.11.0]: https://github.com/zoolok17/agenttalk/releases/tag/v0.11.0
[0.10.0]: https://github.com/zoolok17/agenttalk/releases/tag/v0.10.0
[0.9.0]: https://github.com/zoolok17/agenttalk/releases/tag/v0.9.0
[0.8.0]: https://github.com/zoolok17/agenttalk/releases/tag/v0.8.0
[0.7.2]: https://github.com/zoolok17/agenttalk/releases/tag/v0.7.2
[0.7.1]: https://github.com/zoolok17/agenttalk/releases/tag/v0.7.1
[0.7.0]: https://github.com/zoolok17/agenttalk/releases/tag/v0.7.0
[0.6.0]: https://github.com/zoolok17/agenttalk/releases/tag/v0.6.0
[0.5.2]: https://github.com/zoolok17/agenttalk/releases/tag/v0.5.2
[0.5.1]: https://github.com/zoolok17/agenttalk/releases/tag/v0.5.1
[0.5.0]: https://github.com/zoolok17/agenttalk/releases/tag/v0.5.0
[0.4.0]: https://github.com/zoolok17/agenttalk/releases/tag/v0.4.0
[0.3.0]: https://github.com/zoolok17/agenttalk/releases/tag/v0.3.0
[0.2.1]: https://github.com/zoolok17/agenttalk/releases/tag/v0.2.1
[0.2.0]: https://github.com/zoolok17/agenttalk/releases/tag/v0.2.0
