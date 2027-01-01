# Operations guide

For the person who installs agenttalk, keeps a team running, pays for model
service and recovers the machine when something fails. This is a collection of
operating procedures for agenttalk 0.115.0, primarily on Windows.

## In plain words

Keep a separate, fixed copy of agenttalk for running the team. An upgrade changes
which copy runs; it should not erase messages, session records or spending history.
The supervisor keeps agents running, while the paid gateway checks spending before
each provider call. Both can refuse work when their saved evidence is incomplete.
Stop at a refusal, keep the evidence, and use the recovery procedure for that
component. A backup helps recover files; it cannot undo work already done elsewhere.

If agenttalk is already installed, start with this check in your operator shell:

```powershell
agenttalk --version
```

For this guide's release, the expected output is `agenttalk 0.115.0`. If the command is
missing or reports another version, use the explicit Python path below; do not
assume the first command found on `PATH` is the team's runtime.

## Words used in this guide

- **Store**: the `.agenttalk` folder of a project. It holds the messages, the team list and the saved state.
- **Agent**: one member of your team, a Claude or Codex session with a name.
- **Wrapper**: the small program that starts one agent's model tool, passes it messages and records that it is alive.
- **Heartbeat**: a time stamp an agent or wrapper writes now and then to show it is alive. A fresh one does not prove
  the agent is making progress.
- **Supervisor**: the program that watches the team and relaunches stopped agents by fixed rules.
- **Kill switch**: the file `supervisor.kill`. While it exists the supervisor takes no actions. Agents that are already
  running, and the paid gateway, keep running.
- **Runtime**: one fixed, installed copy of agenttalk (a Python environment) that runs the team.
- **Paid gateway** (just "gateway"): a local service that sits between your paid agents and the model provider, counts
  every call and refuses calls that would pass your limits.
- **Ledger**: the gateway's own database of every paid call and amount. It is accounting evidence, not a log.
- **Reservation**: money the gateway sets aside before a call, so a call can never overrun a limit. It is settled when
  the real usage is known.
- **Hold**: a stop on new paid calls, kept until you clear it.
- **Canary**: the first real paid call, which you check by hand against the provider's dashboard.
- **Child cap**: the spending, call and time limit of one paid message. **Quota lease reference**: an identifier from
  a separate controller program that ties one paid message to an approved budget. Leave the rule that requires it
  switched off unless you run such a controller.
- **Maintainer**: the people who publish agenttalk releases and can supply what a release does not ship, such as the
  acceptance client for the first paid call.
- **Liaison**: the agent that speaks to you for the team. **Sole lead**: the team's only lead agent, where there is one.

## Choose a procedure

- [Install a fixed runtime](#install-a-fixed-runtime)
- [Switch runtimes or roll back](#switch-runtimes-or-roll-back)
- [Host and recover the supervisor](#host-and-recover-the-supervisor)
- [Set up the paid gateway](#set-up-the-paid-gateway)
- [Understand and change spending limits](#understand-and-change-spending-limits)
- [Stop and recover the paid gateway](#stop-and-recover-the-paid-gateway)
- [A message file is damaged](#a-message-file-is-damaged)
- [Back up and restore](#back-up-and-restore)
- [Move a team to another computer](#move-a-team-to-another-computer)
- [Long conversations and long pauses](#long-conversations-and-long-pauses)
- [Find logs and scheduled tasks](#find-logs-and-scheduled-tasks)
- [Clean up scratch files](#clean-up-scratch-files)

### If something is wrong, start here

| What you see | Go to |
| --- | --- |
| Agents have stopped answering | [Check whether the team has stopped answering](#check-whether-the-team-has-stopped-answering), then [Pause, stop and recover](#pause-stop-and-recover) |
| An agent shows "working" far longer than a turn takes, or agents fail after you updated Claude Code or Codex | [An agent looks stuck](#an-agent-looks-stuck) |
| An agent keeps being relaunched, or the supervisor says its restart budget is spent or a process is still owned | [Pause, stop and recover](#pause-stop-and-recover), steps 4 and 5 |
| An upgrade or a runtime switch went wrong | [Roll a runtime or release back](#roll-a-runtime-or-release-back) |
| `gateway start` timed out, or the gateway is not ready | [The `start` timeout paragraph](#prepare-a-new-windows-machine) and [Stop and recover the paid gateway](#stop-and-recover-the-paid-gateway) |
| The gateway refuses calls, shows a hold or an uncertain call | [Stop and recover the paid gateway](#stop-and-recover-the-paid-gateway) |
| Paid workers stay blocked after a fresh setup | [Accept the first paid call](#accept-the-first-paid-call) |
| `doctor` or a check reports a damaged or unreadable message file | [A message file is damaged](#a-message-file-is-damaged) |
| An error names a `.recover` copy | [Recover team settings or lanes](#recover-team-settings-or-lanes) |
| You need to change the spending limits | [Change limits today](#change-limits-today-an-attended-re-initialization) |
| A backup failed, or you need to restore | [Make and keep a backup](#make-and-keep-a-backup), [Restore manually](#restore-manually) |
| You cannot tell where a log or a task lives | [Find logs and scheduled tasks](#find-logs-and-scheduled-tasks) |

## Before changing a running installation

Use an attended maintenance window. Tell the team which agents will stop and keep
one operator in charge. Run one step, inspect its result, then continue. A nonzero
exit is a stop point unless the procedure explicitly explains it.

Commands are shown for PowerShell and for bash or zsh. The bash commands for installing, backing up, switching
and going back were run with bash on Linux. They were **not tried** with zsh or on macOS. The gateway commands
were not tried with a real paid gateway, and the `systemctl` ones were not run at all.

All paths in angle brackets are placeholders. Replace them before pasting. These
PowerShell variables name the project containing `.agenttalk` and the installed
tool interpreter; they are not model-service credentials:

```powershell
$Project = '<checkout>'
$ToolPy = '<runtime-root>\v0.115.0\Scripts\python.exe'
```

In bash or zsh:

```bash
Project='<checkout>'
ToolPy='<runtime-root>/v0.115.0/bin/python'
```

In this guide, the full form of an operating command is:

```powershell
& $ToolPy -I -m agenttalk --root $Project status
```

```bash
"$ToolPy" -I -m agenttalk --root "$Project" status
```

Use a fresh operator shell, not a model child's shell. An inherited
`AGENTTALK_ROOT` can select a different store; an inherited scratch-store fence
deliberately refuses other stores. Confirm that `AGENTTALK_ROOT`, if set, names
`$Project`, and that no test-store environment is active. Never relax a test
fence to make a rehearsal reach the live store.

Before a change, record the old runtime's absolute path, version, installed
package location, selected PowerShell path, task names and launcher settings.
Take the backups described below. Keep the old runtime until recovery has been
checked. Do not replace a running virtual environment in place.

## Install a fixed runtime

A runtime is a Python environment containing one installed agenttalk release.
It is separate from the checkout in which agents edit files. Python 3.10 or newer
is required. Choose an interpreter supported by your operating system, and on
Windows check that it supplies both `python.exe` and `pythonw.exe`.

1. Choose a released tag and inspect its release notes for migrations and rollback
   restrictions. These example values select this guide's release:

   ```powershell
   $Version = '0.115.0'
   $Source = '<source-checkout>'
   $BuildTree = '<scratch>\agenttalk-release-source'
   $Builder = '<scratch>\agenttalk-wheel-builder'
   $BasePy = '<python-install>\python.exe'
   $Runtime = "<runtime-root>\v$Version"
   git -C $Source fetch origin --tags
   ```

   In bash or zsh:

   ```bash
   Version='0.115.0'
   Source='<source-checkout>'
   BuildTree='<scratch>/agenttalk-release-source'
   Builder='<scratch>/agenttalk-wheel-builder'
   BasePy='<python-install>/bin/python3'
   Runtime="<runtime-root>/v$Version"
   git -C "$Source" fetch origin --tags
   ```

2. Use a new, empty build location. Check out the tag separately from working
   files and record the commit printed by the second command:

   ```powershell
   git -C $Source worktree add --detach $BuildTree "v$Version"
   git -C $BuildTree rev-parse HEAD
   ```

   ```bash
   git -C "$Source" worktree add --detach "$BuildTree" "v$Version"
   git -C "$BuildTree" rev-parse HEAD
   ```

   An annotated tag's object ID can differ from this commit. Keep the commit with
   the release record. Stop if the tag or its source is not the release you chose.

3. Build a wheel, the installable package, in a disposable builder:

   ```powershell
   & $BasePy -m venv $Builder
   & "$Builder\Scripts\python.exe" -m pip install 'build>=1.2'
   & "$Builder\Scripts\python.exe" -m build --wheel $BuildTree
   ```

   ```bash
   "$BasePy" -m venv "$Builder"
   "$Builder/bin/python" -m pip install 'build>=1.2'
   "$Builder/bin/python" -m build --wheel "$BuildTree"
   ```

   Expect `agenttalk-$Version-py3-none-any.whl` in `$BuildTree\dist`. Record its
   SHA-256 with `Get-FileHash`. On Linux use the command below; on macOS the usual command is `shasum -a 256`
   in place of `sha256sum` (not tried). Keep the wheel so recovery need not rebuild it.

   ```bash
   sha256sum "$BuildTree/dist/agenttalk-$Version-py3-none-any.whl"
   ```

4. Create the new runtime and install that wheel, without an editable install.

   **Linux, if this runtime will run a paid gateway:** create the environment with
   `python3 -m venv --copies <runtime>` in place of the first command below, where
   `python3` is the Python you chose. `--copies` puts real files in the environment
   instead of links. Then check that `readlink -f <runtime>/bin/python` prints a
   path inside `<runtime>`; otherwise the gateway can start with the wrong Python
   ([#1246](https://github.com/zoolok17/agenttalk/issues/1246)).

   ```powershell
   & $BasePy -m venv $Runtime
   $NewPy = "$Runtime\Scripts\python.exe"
   & $NewPy -m pip install --no-deps "$BuildTree\dist\agenttalk-$Version-py3-none-any.whl"
   & $NewPy -I -m agenttalk --version
   & $NewPy -I -c "import agenttalk; print(agenttalk.__file__)"
   Test-Path "$Runtime\Scripts\pythonw.exe"
   ```

   In bash or zsh (`pythonw.exe` exists only on Windows, so there is no last line):

   ```bash
   "$BasePy" -m venv "$Runtime"
   NewPy="$Runtime/bin/python"
   "$NewPy" -m pip install --no-deps "$BuildTree/dist/agenttalk-$Version-py3-none-any.whl"
   "$NewPy" -I -m agenttalk --version
   "$NewPy" -I -c "import agenttalk; print(agenttalk.__file__)"
   ```

   For a Linux paid gateway, use these two commands instead of the first one above. The second must print a
   path inside the new runtime:

   ```bash
   "$BasePy" -m venv --copies "$Runtime"
   readlink -f "$Runtime/bin/python"
   ```

   Expect the chosen version, a package path inside this runtime's `site-packages`,
   and `True` on Windows. The package has no mandatory Python dependencies at this
   release; LiteLLM and the model CLIs are separate installations.

5. Check the normal launch environment too. Remove unintended `PYTHONPATH`,
   `PYTHONHOME` and `PYTHONUSERBASE` overrides in the operator/launcher environment,
   then repeat the import check **without `-I`**, from the launch working directory.
   `-I` checks the installation in isolation; it does not prove what a normal
   wrapper or scheduled task will import.

   A new supervisor uses installed mode by default, even if the project contains
   a source checkout. To select source mode explicitly, run
   `agenttalk supervise --init --source-checkout --force`. Source mode adds
   `<checkout>\src` to `PYTHONPATH` and permits local module resolution. Existing
   generated scripts keep their recorded mode until regenerated.

On Linux, use `<runtime>/bin/python` and `<runtime>/bin/agenttalk` instead of the
Windows `Scripts` paths. The supervisor host described here is PowerShell on
Windows; the gateway also has a Linux user-service host described below.

## Switch runtimes or roll back

### Switch the team's tool runtime

Changing a variable in your shell does not change an already-running wrapper.
Your own launch scripts are local operating files, not scripts supplied by this
repository.

Work from top to bottom. Every team does the steps without a label. Do a labelled
step only if it applies to you:

| What you use | Also do these steps |
| --- | --- |
| Agents you start yourself, nothing else | none |
| A supervisor (Windows) | 2, 3, 12, 13 |
| The web page (`serve`, `dashboard` or `start`) | 4, 18 |
| Scheduled jobs that run agenttalk | the job parts of 1, 16 and 19 |
| A paid gateway (Windows or Linux) | 6, 15 |

Install the new runtime first ("Install a fixed runtime"). Set `$Project`,
`$ToolPy` (the **old** Python) and `$NewPy` (the new one). With a supervisor, also
set `$Pwsh`, `$TaskHelper` and, if you installed its scheduled task,
`$SupervisorTask`, as in "Pause, stop and recover". On Linux and macOS there is no
supervisor step. In bash or zsh, set the three names like this, with your own two runtime folders:

```bash
Project='<checkout>'
ToolPy='<runtime-root>/v<old-version>/bin/python'
NewPy='<runtime-root>/v<new-version>/bin/python'
```

**Linux with a gateway:** when you install the new runtime, create its environment
with `python3 -m venv --copies <runtime>` instead of the command given there. Before
you stop anything, check that
`readlink -f <runtime>/bin/python` stays inside `<runtime>`. Otherwise the
gateway can start with the wrong Python ([#1246](https://github.com/zoolok17/agenttalk/issues/1246)).

**Stop everything**

1. Pause new work. Let active turns and queued one-off reviews finish and save
   context for work that must resume. Switch off scheduled jobs that run agenttalk.
2. **Supervisor:** put the kill switch in place ("Pause, stop and recover",
   step 1).
3. **Supervisor:** stop its host. Take the one line that is yours:
   - **Scheduled task:** stop it ("Pause, stop and recover", step 2), then run
     `Disable-ScheduledTask -TaskName $SupervisorTask`. A stopped task still
     starts at your next logon.
   - **Only `start`:** press Ctrl+C in its window. The supervisor that `start`
     launched keeps running: check that the ID `start` printed still belongs to
     it, and stop that process.
   - **Its own window:** stop it there.
4. **Web page:** stop `serve`, `dashboard` or `start` with Ctrl+C, unless step 3
   already did. It runs the old version until you restart it.
5. Stop every wrapper, paid workers included, by its verified process identity. Do
   not kill every Python process on the machine.
6. **Paid gateway:** stop it and remove its old registration now. It reads the
   project the whole time it runs.
   - **Windows:** do steps 1 to 3 of "Move an existing gateway task to another
     runtime".
   - **Linux:** note `task_name` from `gateway status`, run
     `gateway stop --timeout 30` with the old Python and check that it reports
     `stopped: true`. Run `systemctl --user disable <task_name>`. Check that
     `systemctl --user status <task_name>.service` shows it ended, with no
     processes left. This command then ends with exit code 3. That is expected
     here, but only if it shows this unit as `inactive (dead)`; if the unit
     failed, is missing or its state is unclear, stop. Only then remove
     `~/.config/systemd/user/<task_name>.service` and run
     `systemctl --user daemon-reload`.

     The same commands to copy, one at a time (not tried with a real gateway):

     ```bash
     "$ToolPy" -I -m agenttalk --root "$Project" gateway status
     "$ToolPy" -I -m agenttalk --root "$Project" gateway stop --timeout 30
     systemctl --user disable '<task_name>'
     systemctl --user status '<task_name>.service'
     rm "$HOME/.config/systemd/user/<task_name>.service"
     systemctl --user daemon-reload
     ```

**Back up**

7. First clear old scan reports: they can hold found passwords, and the backup copies the ones under
   `.agenttalk`. Look in `.agenttalk/assurance/runs` and in each folder you gave `--out`. A finished scan has a
   folder named after its date and time, with `artifact.json` in it. A scan that was stopped may leave no
   folder, or such a folder with or without that file. Check every scan folder you find: its `raw` folder can
   already hold a password. Move reports you still need to a private place outside the project. Delete only
   folders that you know are scan output, never the folder around them.
   Then back up the stopped project ("Make and keep a backup", steps 1, 2 and 4). This
   includes your launch files and, with a gateway, its ledger.
8. Copy the finished backup to another drive and check the copy with the script in
   "Restore manually", step 2. Do this **before you edit or start anything**: a
   backup on the same drive can share files with the live project
   ([#1243](https://github.com/zoolok17/agenttalk/issues/1243)). `<snapshot-directory>` is the `destination`
   that the backup printed. Copy it, then run the script on the copy:

   ```powershell
   Copy-Item '<snapshot-directory>' '<other-drive>\<timestamp>' -Recurse
   & $ToolPy -I verify-backup.py '<other-drive>\<timestamp>' '<saved-manifest_hash>'
   ```

   ```bash
   cp -Rp '<snapshot-directory>' '<other-drive>/<timestamp>'
   "$ToolPy" -I verify-backup.py '<other-drive>/<timestamp>' '<saved-manifest_hash>'
   ```
9. Write down the old values of `AGENTTALK_PY`, `AGENTTALK_PYTHON` and each
   `launch.windows_file` that selects the wrapper Python, and each agent's
   `auto_restart` in `supervisor.json`. `AGENTTALK_PY` is the model-side bus
   interpreter; `AGENTTALK_PYTHON` can override the generated command shim.

**Switch**

10. From here on, use only the new Python: set `$ToolPy = $NewPy`. In bash or zsh:

    ```bash
    ToolPy="$NewPy"
    ```
11. Point the launchers and wrapper entries at the new interpreter. Keep workspace
    paths, agent identities and session files, and do not replace the real
    Claude/Codex executable after the wrapper's `--` separator. A Claude agent
    with strict permissions names the Python path in its allow and deny rules:
    update those too.
12. **Supervisor:** in `supervisor.json`, set `auto_restart` to `false` for every
    affected agent except the one you will start first, and to `true` for that
    one. Otherwise they all start at once. Start first an agent that is not
    protected (not the liaison or a lead), if there is one.
13. **Supervisor:** remove the kill switch and regenerate the scripts. The host
    stays stopped.

    ```powershell
    Remove-Item "$Project\.agenttalk\supervisor.kill"
    & $ToolPy -I -m agenttalk --root $Project supervise --refresh-scripts
    ```

    This keeps configuration and runtime state. Check the Python path and source
    mode in the result. If it is interrupted, repeat it before you go on.
14. Update the skills, the instructions your assistants read. Preview, save the
    skills you edited yourself, then install, once for every user account that
    runs agents:

    ```powershell
    & $ToolPy -I -m agenttalk install-skills --dry-run --force
    & $ToolPy -I -m agenttalk install-skills --force
    ```

    ```bash
    "$ToolPy" -I -m agenttalk install-skills --dry-run --force
    "$ToolPy" -I -m agenttalk install-skills --force
    ```

    For a skills folder that is not the default, add the matching folder option
    (`install-skills --help` lists them) to both commands.
15. **Paid gateway:** register and start it with the new Python.
    - **Windows:** do steps 4 and 5 of "Move an existing gateway task to another
      runtime". **Skip its step 6**: your workers come back below.
    - **Linux:** run `gateway task-install`. Check that
      `systemctl --user show <task_name>.service -p ExecStart` names the new
      Python and `systemctl --user is-enabled <task_name>.service` says
      `enabled`; if not, keep it stopped and ask ([#1246](https://github.com/zoolok17/agenttalk/issues/1246)). Then run
      `gateway start` and `gateway status`.

      The same commands to copy, one at a time (not tried with a real gateway):

      ```bash
      "$ToolPy" -I -m agenttalk --root "$Project" gateway task-install
      systemctl --user show '<task_name>.service' -p ExecStart
      systemctl --user is-enabled '<task_name>.service'
      "$ToolPy" -I -m agenttalk --root "$Project" gateway start
      "$ToolPy" -I -m agenttalk --root "$Project" gateway status
      ```

    Go on only when `ready` and `worker_spend_ready` are both true.
16. **Scheduled jobs:** point them at the new Python, on Linux too (cron or user
    timers). Leave them switched off.

**Bring the team back**

17. Start one agent, in a new session. With a supervisor, start its host in the one
    way that is yours:
    - **Scheduled task:** run `Enable-ScheduledTask -TaskName $SupervisorTask`,
      then start it with the helper's `-Action start` ("Set up the host").
    - **Only `start`:** run `start` in a separate terminal. It brings back the web
      page as well.
    - **Its own window:** run `supervisor.ps1` there.

    The supervisor does not start a protected agent by itself: ask for it as in
    "Pause, stop and recover", step 4. Check the version and import path in that
    launch context, `status`, `doctor` and a fresh heartbeat. Ask the agent for a
    harmless reply. Stop at the first failure.
18. **Web page:** start it again, unless `start` already brought it back. With a
    separate supervisor, use `start --no-supervisor`, or `serve` or `dashboard`:
    plain `start` would launch a second supervisor.
19. Bring back the other agents one at a time, checking each in the same way. With
    a supervisor, set the next agent's `auto_restart` back to the value you wrote
    down; start yourself the agents you run by hand. For each protected agent use
    the protected restart request while its automatic restart is enabled. Also
    give the first agent its old value back. Then switch the scheduled jobs on.

**If something fails on the way.** Before step 10, keep everything stopped and go
back to the old setup; if step 6 removed the gateway registration, register it
again with the old Python (`gateway task-install`), run `gateway start`, then
`gateway status`, and check that `ready` and `worker_spend_ready` are both true
before the workers come back.
From step 10 on, repair forward: keep the workers stopped, fix the problem and repeat that
step. After a partial refresh, run the refresh again. After a timeout, check the
real registration and status before you try again. If you are unsure, keep
everything stopped and ask.

### Roll a runtime or release back

Follow this one path to its end. Set `$Project`, `$ToolPy` and, with a
supervisor, the values named in "Switch the team's tool runtime".

**Going back from 0.115.0? Check for waiting tasks and review requests before stopping agents.**
Check Claude agents for a lost connection (`kind=outage` in `agenttalk status`). A 0.114.0 wrapper
can start even a withdrawn task or review request when the wait ends ([#1297](https://github.com/zoolok17/agenttalk/issues/1297)). Save unfinished
work and unsent drafts separately. In `agenttalk status --json`, look under `agents` for the receiver
and note the waiting message ID (`usage_limit_park.message_id`).

A 0.114.0 wrapper ignores the request for a fresh start. It can run a waiting task in the old
conversation ([#475](https://github.com/zoolok17/agenttalk/issues/475)). For `task --fresh`, the waiting notice gives the message ID.

In both cases, let the work finish on 0.115.0 or withdraw it with `agenttalk rescind`. After a
withdrawal, run `agenttalk status --json`. Find the receiver under `agents`. Its read position
(`cursor`) must have reached or passed the original message ID. If you cannot confirm this,
keep the receiver on 0.115.0.

Keep the turn journal. Earlier counts stay readable. On 0.114.0 new Codex turns have no token
counts. A missing count means unknown ([#157](https://github.com/zoolok17/agenttalk/issues/157)).

Save any `.recover` copies with the current files. If an error names a copy, follow
[Recover team settings or lanes](#recover-team-settings-or-lanes) before switching.
0.114.0 neither updates these copies nor points you to them. They can fall behind ([#1384](https://github.com/zoolok17/agenttalk/issues/1384)).

An unfinished acceptance check that 0.115.0 can pass over may block new checks on 0.114.0
([#898](https://github.com/zoolok17/agenttalk/issues/898)). Keep its record and repair the newer installation if you need to continue those checks.

**Going back from 0.114.0? Check for a decision covering the whole project.**
If you used `agenttalk close open --all-gate-scopes`, save the record and any published decision.
Finish any review of `.agenttalk/closes/<id>.json` on 0.114.0. Then move that file out of
`.agenttalk/closes`, unchanged. 0.113.0 calls it malformed, even after publication, and can refuse
new `close open --acceptance-plan` checks while it is there. Put it back on 0.114.0.
0.113.0 cannot check or publish it ([#377](https://github.com/zoolok17/agenttalk/issues/377)). On 0.113.0, keep a
separate check name for each part of the project. Recording a result for a different part under
the same name can hide a failure.
Save any unsent reports separately before restarting agents. If a question runs again after an
agent reaches its usage limit, 0.113.0 can overwrite the first report ([#1307](https://github.com/zoolok17/agenttalk/issues/1307)). Check
withdrawn work and requests sent again with the same number before handing out new work
([#252](https://github.com/zoolok17/agenttalk/issues/252), [#287](https://github.com/zoolok17/agenttalk/issues/287), [#1386](https://github.com/zoolok17/agenttalk/issues/1386)).

**Going back from 0.113.0? Pause automatic clean-up first.** Keep it off on 0.112.0.
Do not run `janitor --apply` there. When `scratch.tmp_families` is missing or empty, 0.112.0
can delete old files in a shared temporary folder that 0.113.0 keeps ([#336](https://github.com/zoolok17/agenttalk/issues/336)).
Check for Claude questions waiting for a connection in `agenttalk status` (`kind=outage`).
Let them finish if you can. After the switch, check for unanswered questions. A new connection
failure can make 0.112.0 give up the question sooner ([#1297](https://github.com/zoolok17/agenttalk/issues/1297)).
If a reset stopped halfway, close the program holding the files. Start an agent with
`agenttalk wrap` on 0.113.0 to finish the move and check with `agenttalk doctor` before going back.
Another reset also ends the current session. Discard old `--seen-list` commands. On 0.112.0 a
partly archived reset can report success. Read its output ([#1381](https://github.com/zoolok17/agenttalk/issues/1381)).

**Going back from 0.112.0? Read this first.** Have you run `agenttalk reset` with 0.112.0? Then never use
a request number from before that reset again. 0.111.0 can accept a task that was withdrawn, or a finished
task that belongs to a work item. Back on 0.112.0, such a task can look open even though no final answer to
it can be sent. Look into `.agenttalk/archived/<session id>/` before you give out work.
**Before you go back, look in `.agenttalk` for folders with `.reset-` in their name.** Such a folder means that
a reset could not move everything into the archive. If you find any, close any program that holds the files open.
Start one agent with 0.112.0, using `agenttalk wrap`, to retry the move to `.agenttalk/archived/`. If any folder
remains, resolve the warning and retry the start. Go back only when none is left and the files are in the archive:
0.111.0 can delete these folders, with the messages in them.
Do not run `janitor --apply` with 0.111.0: it can delete leftover working folders that 0.112.0 keeps
([#1366](https://github.com/zoolok17/agenttalk/issues/1366)). A question that got only a `wake`, `release` or `end` message can look closed again
([#1168](https://github.com/zoolok17/agenttalk/issues/1168)); get a real answer to it first.

**Going back from 0.111.0? Do this first, while the agents still run.** With 0.111.0, for each sender, run
`& $ToolPy -I -m agenttalk --root $Project threads --for <sender>` (bash or zsh: `"$ToolPy"` for
`& $ToolPy`), and finish the open group reviews, shown for example as `responded=1/2`. 0.110.0 tracks only
the first reviewer of such a review: that one approval or rejection closes it, even if nobody else has
answered.

1. Stop everything: steps 1 to 5 of "Switch the team's tool runtime". If there is a
   gateway, note what `gateway status` shows, then run `gateway stop`. Disable only
   tasks that exist.
2. Preserve the failing version, logs, current state and a new backup. Record each
   agent's `auto_restart`. Save the backup's details separately, copy the finished
   backup to another drive and check that copy ("Restore manually", step 2) before
   you edit anything.
3. Decide now, before anything restarts. **Prefer repairing the new release.** If you
   do that, leave this rollback procedure here. Fix the problem, then resume the
   switch at the first step whose result no longer holds. With a supervisor that is
   step 13 at the latest: step 1 above put the kill switch back, and the agents do not
   start while it is there. Bring back any stopped gateway and check both readiness
   fields before restarting the team.
   **Going back one version** (0.115.0 to 0.114.0, 0.114.0 to 0.113.0, 0.113.0 to 0.112.0,
   0.112.0 to 0.111.0, 0.111.0 to 0.110.0, 0.110.0 to 0.109.0, or 0.109.0 to 0.108.0). Read the warnings above first. The safe way back is still the copy made before the upgrade;
   what was written since then is lost. Going back also brings back the faults that the newer one repairs.
   From 0.110.0, first get an answer to each question to which only a question, proposal, task or
   review request came back (a plain message counts): 0.109.0 can show it as closed, in a group too, and
   `sync` then no longer lists it.
   0.109.0 also lets `dead-letter requeue` send a withdrawn request again and lets a withdrawn proposal be
   accepted; some printed commands lack `--from` again. A message you marked resolved stays resolved.
   Clean-up can go on holding a question that was sent back and then answered; `ack --to-request` by
   both agents releases it. If a reset was interrupted in 0.109.0, start an agent with `agenttalk wrap`
   in 0.109.0 to retry it. Run `agenttalk doctor` and check that it no longer says a reset was cut short.
   Only then go back to 0.108.0, which cannot resume the reset.
   **Never run a version older than 0.108.0 on a project that 0.108.0 or later has opened**:
   0.107.0, for example, can deliver work that 0.108.0 cancelled, and accept its answer. To
   go back that far, restore a copy made before 0.108.0 first opened the project; checking
   the saved formats alone is not enough.
   Restore a copy with "Restore manually", **steps 1 to 5 only**, into the same folder as
   before (with message signing on this is a must, [#1249](https://github.com/zoolok17/agenttalk/issues/1249)). For any other rollback,
   check whether the old one can read the current saved formats, and restore the same way
   if not.
   A gateway schema migration may deliberately make older code refuse the ledger:
   do not bypass that, edit version fields or restore an older spend balance.
4. With everything still stopped, account for later cancellations, completed work
   and charges. Keep the current spend ledger. If you restored an older copy, these commands
   list every message file that only the newer copy from step 2 has. They look in all folders,
   because agenttalk moves finished work out of `messages`:

   ```powershell
   $Newer = '<folder of the newer copy>'
   $Number = '^\d{8}-\d{6}-\d{6}-\w{4}(?=\.)'
   $Had = [System.Collections.Generic.HashSet[string]]::new()
   Get-ChildItem -LiteralPath "$Project/.agenttalk" -Recurse -File -Force |
       ForEach-Object { if ($_.Name -match $Number) { [void]$Had.Add($Matches[0]) } }
   Get-ChildItem -LiteralPath $Newer -Recurse -File -Force |
       Where-Object { $_.Name -match $Number -and -not $Had.Contains($Matches[0]) } |
       ForEach-Object FullName
   ```

   ```bash
   Newer='<folder of the newer copy>'
   numbers() { find "$1" -type f | sed -nE 's|.*/([0-9]{8}-[0-9]{6}-[0-9]{6}-[A-Za-z0-9]{4})\..*|\1|p' | sort -u; }
   comm -13 <(numbers "$Project/.agenttalk") <(numbers "$Newer") |
       while read -r n; do find "$Newer" -type f -name "$n.*"; done
   ```

   To see what each one is about without opening it, replace the last line, `ForEach-Object FullName` in PowerShell
   or the `while` line in bash and zsh, with the one below. It prints under each path the message's sender, kind and
   subject:

   ```powershell
       ForEach-Object { $_.FullName; Select-String -LiteralPath $_.FullName -Pattern '^  "(from|kind|subject)":' | ForEach-Object Line }
   ```

   ```bash
       while read -r n; do find "$Newer" -type f -name "$n.*" -print -exec grep -E '^  "(from|kind|subject)":' {} \; ; done
   ```

   Some listed files are only notes beside a message. A file with a damaged name is not found.
   Read the listed files and note what to do, but **do it only after step 6**, with the old
   version and before anything starts. Cancel again anything cancelled since then. Work finished
   since then can show as open again; its sender withdraws it:

   ```powershell
   & $ToolPy -I -m agenttalk --root $Project rescind --from <sender> --to-request <number> -m "already done"
   ```

   ```bash
   "$ToolPy" -I -m agenttalk --root "$Project" rescind --from <sender> --to-request <number> -m "already done"
   ```

   A request that somebody only closed with `ack` since then is not in the list, because `ack`
   writes no message; it shows as open again too.
5. Put the old setup back: set `$ToolPy` to the old Python (bash or zsh:
   `ToolPy='<runtime-root>/v<old-version>/bin/python'`), restore launchers,
   permission rules, skills and scheduled jobs (leave the jobs switched off). With
   a supervisor, set `auto_restart` as in step 12 of the switch and renew its
   scripts as in step 13. With a gateway, remove the new registration if there is
   one, and register the old Python again with `gateway task-install` (Windows: "Move
   an existing gateway task to another runtime"; Linux: steps 6 and 15 of the switch).
   Skip every start in those procedures: nothing runs before step 7.
6. Check the version and import path of the old setup.

   ```powershell
   & $ToolPy -I -m agenttalk --version
   & $ToolPy -I -c "import agenttalk; print(agenttalk.__file__)"
   ```

   ```bash
   "$ToolPy" -I -m agenttalk --version
   "$ToolPy" -I -c "import agenttalk; print(agenttalk.__file__)"
   ```
7. Start once. With a gateway, first run `gateway start`, then `gateway status`, and
   continue only when `ready` and `worker_spend_ready` are both true. Then do steps
   17 to 19 of the switch, using your own host type.

Rolling back a local installation does not require moving or deleting a published
Git tag. Keep release artifacts immutable. If a bad release needs a public correction,
publish a separately reviewed corrective release rather than replacing its tag.

## Host and recover the supervisor

The supervisor polls the team's state and applies the configured launch/recovery
rules. A wrapped agent is preferred for unattended work: the wrapper records its
own lifecycle and the model process's progress. A heartbeat alone does not prove
that a model process is making progress.

### Set up the host

Prerequisites: an initialized project, configured roster, installed model CLIs,
and a same-user operator account able to run them. Do not enable automatic agents
until their launch settings and permitted workspace have been reviewed.

1. Generate the configuration and helpers with the chosen runtime:

   ```powershell
   & $ToolPy -I -m agenttalk --root $Project supervise --init
   ```

   This creates `.agenttalk/supervisor.json`, `supervisor.ps1`,
   `supervisor-task.ps1`, `deadman.ps1` and `bin/agenttalk.cmd`. Existing files are
   preserved unless explicitly refreshed. The command also prints an optional hook
   snippet. The activity hook (`supervise --install-activity-hook`) is what lets the
   supervisor treat a stuck agent as stuck: until it is installed and an agent's
   `activity_hook` setting is true, that agent's stale heartbeat gives a warning, not
   a restart. This guide sets agents up through the wrapper, so you can skip the hook
   unless you also run an agent without the wrapper and want it restarted when stuck. Do not use `init --force` as a repair
   shortcut for the whole message store.
2. Edit `supervisor.json`: replace example agents and launch placeholders; use the
   actual roster names. For a wrapped seat, set `wrapped: true`, use the tool
   Python as `launch.windows_file`, and put `-I -m agenttalk --root {ROOT} wrap
   --for <agent> --cli <claude-or-codex> --loop -- <real-cli-path>` in
   `launch.windows_args` as **separate JSON array elements**. Do not add
   `{SESSION_ARGS}`: the wrapper owns session continuity. Choose permissions and
   sandbox settings consciously; unattended agents cannot answer permission prompts.
3. Select a supported PowerShell 7 host:

   ```powershell
   & $ToolPy -I -m agenttalk --root $Project supervise --select-pwsh
   ```

   Read the returned JSON `path` and warnings, then set `$Pwsh` to that absolute
   path (`$Pwsh = '<path-from-the-JSON>'`). Selection records `.agenttalk/powershell-host.json`. Windows PowerShell
   5.1 and PowerShell 6 are refused. Use a supported stable PowerShell 7 release;
   older 7.0–7.3 and prerelease hosts produce warnings. An explicit `--pwsh` path
   is checked without silently falling back to another executable.
4. Inspect the report and proposed actions:

   ```powershell
   & $ToolPy -I -m agenttalk --root $Project supervise --report
   & $ToolPy -I -m agenttalk --root $Project supervise --plan
   & $ToolPy -I -m agenttalk --root $Project supervise --bootstrap-check
   ```

   The bootstrap check reads the whole setup, not only what the plan would launch
   now. It reports each configured entry that still holds scaffold placeholders,
   breaks the wrapped-launch rules or is missing from the roster, and a team with no
   operator-facing liaison (the fix it names is `roster set-operator-facing
   <lead-agent>`). Resolve every item marked `error` before step 5; items marked
   `warn`, such as an identity that is not live yet, are expected before the agents
   have started.

   Resolve configuration and identity errors before starting automatic recovery.
   A bare `--plan` has no executor process snapshot, so it can report unknown
   process evidence; it is not a substitute for the running host's observations.
   A foreground trial uses `$Pwsh -NoLogo -NoProfile -NonInteractive -File
   "$Project\.agenttalk\supervisor.ps1"`, invoked with PowerShell's `&` operator.
   Stop that host before installing/starting a second host.
5. Choose one project-specific task name. `agenttalk-supervisor-example` below is
   an example, not a name every project should share:

   ```powershell
   $SupervisorTask = 'agenttalk-supervisor-example'
   $TaskHelper = "$Project\.agenttalk\supervisor-task.ps1"
   & $Pwsh -NoLogo -NoProfile -NonInteractive -File $TaskHelper -Action install -TaskName $SupervisorTask
   & $Pwsh -NoLogo -NoProfile -NonInteractive -File $TaskHelper -Action start -TaskName $SupervisorTask
   & $Pwsh -NoLogo -NoProfile -NonInteractive -File $TaskHelper -Action status -TaskName $SupervisorTask
   ```

   Inspect each result before the next command. Install refuses an existing task.
   The default name `agenttalk-supervisor` is shared across projects of the same
   Windows user, so pass your chosen name to **every** helper action. The action
   pins the selected PowerShell and this project's script. The task starts at
   logon, allows delayed starts and ignores a second simultaneous instance. If the
   host program fails, Windows restarts it, up to 999 times, one minute apart, so a
   host that fails at once can loop quietly: check `status` and the report instead
   of assuming a running task is a healthy supervisor.

### Pause, stop and recover

These steps use `$ToolPy` and `$Project` (see the top of this guide) and three more values from "Set up the host".
In a new shell, set them again:

```powershell
$Pwsh = '<path-from-select-pwsh>'
$SupervisorTask = '<your-task-name>'
$TaskHelper = "$Project\.agenttalk\supervisor-task.ps1"
```

1. To inhibit new supervisor actions, create the kill switch:

   ```powershell
   New-Item -ItemType File -Path "$Project\.agenttalk\supervisor.kill" -Force
   ```

   Its contents do not matter. Reports remain available. This does **not** stop
   already-running model processes or the paid gateway.
2. For maintenance, stop the host too:

   ```powershell
   & $Pwsh -NoLogo -NoProfile -NonInteractive -File $TaskHelper -Action stop -TaskName $SupervisorTask
   & $Pwsh -NoLogo -NoProfile -NonInteractive -File $TaskHelper -Action status -TaskName $SupervisorTask
   ```

   Confirm the task is no longer Running and its recorded supervisor process is
   gone. Stop a foreground host separately if one was used. Keep the kill switch
   while inspecting processes and repairing configuration.
3. Read `supervise --report`, `supervise --plan`, `status` and `doctor`. A protected
   agent is not automatically killed. Unknown process ownership is a reason to
   stop and investigate, not permission to kill a PID by name.
4. For a normal agent restart after the cause is fixed:

   ```powershell
   & $ToolPy -I -m agenttalk --root $Project request-restart --for '<agent>' --from '<operator-or-lead>' --reason 'operator repaired launch settings'
   ```

   `--from` must be the configured liaison or, when no liaison is configured, the
   sole lead; any other name is refused with "requester is not authorized". An
   operator shell has no agent identity of its own, so without `--from` the command
   stops with "no agent identity". For a protected agent (the liaison or a lead)
   use the protected form, asked by the liaison or, when none is configured, the
   sole lead; the supervisor refuses a restart of a protected agent without it:

   ```powershell
   & $ToolPy -I -m agenttalk --root $Project request-restart --for '<protected-agent>' --from '<liaison-or-sole-lead>' --force-protected --reason 'operator repaired launch settings'
   ```

   A request that a recent heartbeat blocks stays queued, and can take effect
   once the heartbeat grows old. Ask only if you want the restart.
   If that agent still has a fresh heartbeat, restarting it ends a live seat, and
   the supervisor also requires `--acknowledge-live-protected-kill` on the same
   command. Only the liaison can give that acknowledgement; with no liaison
   configured, stop the live seat yourself by its verified process identity first,
   then wait until `supervise --report` shows that agent's heartbeat as stale (its
   heartbeat age passes the agent's stuck-after setting: 120 seconds by default,
   longer for some wrapped agents) before you resume the supervisor. Stopping the
   process does not make the heartbeat stale at once, and the supervisor refuses
   while it is fresh.
   If a refused restart prints a command without your reason, add your own
   `--reason`.
   The command refuses either flag together with `--clear-restart-budget`. The
   request is handled by the supervisor when actions resume. Automatic
   relaunches have a restart budget (default four in one hour). A manual restart
   request re-arms that budget. `--clear-restart-budget` clears only the budget;
   it does not itself kill or launch anything. Do not repeatedly re-arm a crash loop.
5. If process ownership is held, keep the kill switch and host stopped. An
   authorized liaison, or the sole lead where applicable, must verify every
   recorded process/start time is gone and use the attended reset:

   ```powershell
   & $ToolPy -I -m agenttalk --root $Project supervise --reset-process-tree-ownership `
     --from '<liaison>' --for '<agent>' --hold-source-hash '<current-hold-hash>' `
     --verified-launch-nonce '<recorded-nonce>' --acknowledge-no-live-supervisor `
     --acknowledge-owned-processes-stopped --reason 'operator verified the recorded processes are gone'
   ```

   Take the current hash and nonce from the attention queue: run
   `agenttalk attention --json` (with your full-form prefix) and find the
   process-tree item for that agent. Its `source_hash` is the hash. When the item
   carries an `operator_argv`, that is the whole command with the hash and nonce
   filled in; run it only after you have verified the processes are gone. The hash
   changes when the hold changes, so read the queue again if the command reports it
   as stale. This records a
   recovery boundary; it never stops processes for you. Missing or ambiguous
   evidence needs manual investigation, not fabricated acknowledgements.
6. If supervisor state is corrupt, preserve `supervisor-state.json` and
   `supervisor-state.json.bak`. A valid backup can be read as a fallback;
   both invalid means no automatic action. Do not delete both to obtain an empty
   state. Repair with the host stopped and ownership accounted for.
7. To resume, keep the host stopped and, in this order: disable the scheduled task
   (`Disable-ScheduledTask -TaskName $SupervisorTask`; it may already be disabled),
   remove `supervisor.kill`, refresh scripts if the runtime changed, and enable the
   task again as the last action before the host starts
   (`Enable-ScheduledTask -TaskName $SupervisorTask`). Then start the one intended
   host and verify a fresh report. Refresh is itself refused while the kill switch
   is present.

To change the scheduled PowerShell host: stop and prove the old host gone,
uninstall that project's task, select the new PowerShell, refresh scripts,
install and start. Do not register another task alongside the old one. The
uninstall uses the same helper:

```powershell
& $Pwsh -NoLogo -NoProfile -NonInteractive -File $TaskHelper -Action uninstall -TaskName $SupervisorTask
```

### Check whether the team has stopped answering

Run this independently of the supervisor's polling loop:

```powershell
& $ToolPy -I -m agenttalk --root $Project deadman --threshold-seconds 900 --json
```

It checks overdue mail/control work without reading message content or depending
on supervisor state. Exit 0 means no mail or control work is overdue (stale unread
responses count only with `--alarm-unread-response`). Exit 3 is an alarm: such
work is overdue, or the check itself hit an error (read the report's `errors`). Exit 2 means a bad option. Read the report as well. Unread response alarms are
optional with `--alarm-unread-response`. The generated `deadman.ps1` is a helper;
`supervise --init` does **not** install a separate periodic deadman task. If you
schedule it, record that task's name, interval and where its alarm goes.

A deadman on the same machine cannot alert while that machine is off. An
independent host/monitor and an operator-reachable notification route are needed
for that guarantee; agenttalk does not supply them merely by generating the helper.

### An agent looks stuck

- **After you update Claude Code or Codex, restart the wrapped agents.** A wrapped
  agent (one run by `agenttalk wrap`) finds its AI tool's file once, when it starts,
  and keeps using that path for every turn. An update can replace or remove that
  file. Restart each agent the way it was started: when the supervisor runs it, as in
  [Pause, stop and recover](#pause-stop-and-recover), step 4 (a lead or liaison needs the protected form there);
  otherwise by running its `agenttalk wrap` command again.
- **If the AI program gives no output for 120 seconds at the start of a turn,**
  the wrapper reports it in `status`, `overview`, `attention` and the dashboard.
  The notice says whether the wrapper finished sending the task. Only the AI
  program knows how much it read. The warning leaves the program running and
  disappears at the first output. The wrapper logs the time to that first output.
  Try `claude --version` or `codex --version` by hand in the same environment.
  If that hangs too, repair or update the program and follow the restart advice
  in the notice. Never start another copy while the first is running.
- **An agent that goes quiet later in a turn may still be thinking.**
  - A separate watchdog catches one case on Linux and Windows. For a Codex agent run with
    `wrap --loop`, its turn watchdog ends a turn that has run for 30 minutes while
    a program the agent started has been alive for 10. Those are the defaults:
    `turn_watchdog` in `supervisor.json` changes them, and can switch the watchdog
    on for Claude agents, where it is off by default. The watchdog needs a list of
    running processes. It leaves a program, and all it started, alone when that
    program is older than its supposed parent or a start time is unknown.
    Programs started in the same second can still look related. On Linux it uses `ps`. On Windows it uses the PowerShell
    selected for this project when its supervisor was set up. When it cannot get
    that list, it does nothing.
  - **On macOS the watchdog never ends a turn today.** Apple's `ps` lacks a field
    the watchdog reads, so it never gets its list.
  - In every other case you are the watchdog, including every agent on macOS. Look
    at the agent's wrapper log
    ([Find logs and scheduled tasks](#find-logs-and-scheduled-tasks)). Output that
    stopped long ago points to a hung tool, though a quiet log alone does not prove
    it. If you conclude it is hung, restart the agent by hand: when the supervisor runs it, as in
    [Pause, stop and recover](#pause-stop-and-recover), step 4 (a lead or liaison needs the protected form there);
    otherwise by stopping its wrapper process by its process ID and running its
    `agenttalk wrap` command again. Its conversation is kept.

## Set up the paid gateway

**Read this first.** You can do everything in this section yourself except the last
step, the first paid call. That step needs an acceptance client that this release
does not ship (see "Accept the first paid call"). Ask the maintainer for it before
your maintenance window. Until it is done the gateway can be running and "ready",
but every paid worker stays blocked (`worker_spend_ready` is false, with
`dashboard_canary_absent`), and nothing is spent.

This gateway is the built-in OVH/Qwen route, not a general provider selector.
The model and provider endpoint are pinned by the release. The public front listens
only on `127.0.0.1:4000`; LiteLLM listens separately on `127.0.0.1:4001`.

```mermaid
flowchart LR
    W[Trusted wrapper] -->|Permission for one message| F[Local spending front]
    F -->|Reserve before sending| L[(Spend ledger)]
    F --> I[Local LiteLLM]
    I --> P[Paid provider]
    P -->|Usage for settlement| F
```

These controls protect against accidental and interrupted use. They do not isolate
secrets from a hostile process running as the same operating-system user. Use a
dedicated account/machine when that separation is required. Do not expose either
loopback port through a public proxy.

### Prepare a new Windows machine

1. Install and verify the tool runtime above. Install the actual Claude CLI for
   wrapped `ovh-qwen` workers. Separately prepare a trusted LiteLLM environment
   with its proxy dependencies; record and retain its exact package versions.
   It is not bundled with agenttalk. A version-specific install takes the form
   `python -m pip install 'litellm[proxy]==<approved-version>'` inside that separate
   environment. Replace the version with the one approved for your deployment.
2. Choose the Windows user that will run the gateway. Its local application-data
   directories hold the ledger and secrets. These are **per-user, not per-project**;
   a second checkout under the same user is not a second independent installation.
   Confirm that no old installation or listener already uses these locations/ports.
3. Put the provider key in `%LOCALAPPDATA%\agenttalk-ovh\api_key.txt`, accessible
   only to the intended account and required administrators. Use a secure local
   editor/secret provisioner. Never put the key in a command argument, the bus,
   repository, supervisor configuration or a pasted diagnostic. Keep `OVH_KEY` and
   `ANTHROPIC_API_KEY` absent from the supervisor/operator launch environment.
4. Observe the provider dashboard's current month-to-date spend and record when
   and where it was observed. Record the figure excluding VAT: every amount the gateway
   counts is excluding VAT. If your dashboard shows only a tax-inclusive figure, stop
   here and wait for the maintainer's answer on how to convert it; do not initialize
   with a figure you cannot place. Choose the three limits below. Do not reuse another
   machine's opening figure or assume the provider account has no other spend.
5. Initialize once. The following amounts are **examples only**, not recommended
   defaults or an operator budget. Replace all four figures with your approved
   figures and provide your actual observation description:

   ```powershell
   & $ToolPy -I -m agenttalk --root $Project gateway init `
     --litellm-executable '<litellm-runtime>\Scripts\litellm.exe' `
     --opening-eur 2 --opening-evidence 'provider dashboard observed at <UTC time>' `
     --soft-stop-eur 12 --cutoff-eur 15 --ceiling-eur 20
   ```

   There is also an optional `--reasoning-param NAME=VALUE`; leave it out unless the
   maintainer gives you one. Expect `initialized: true`, a generation and policy hash. Save this non-secret
   result. Initialization creates the ledger, markers, configuration and tokens;
   it does not activate a task or write the provider key. A partial existing install
   is refused. Do not delete leftovers and retry without investigating them.
6. Verify/install child caps, register the task and start it, checking each result:

   ```powershell
   & $ToolPy -I -m agenttalk --root $Project gateway cap-install
   & $ToolPy -I -m agenttalk --root $Project gateway task-install
   & $ToolPy -I -m agenttalk --root $Project gateway start
   & $ToolPy -I -m agenttalk --root $Project gateway status
   ```

   Fresh initialization already creates the current child-cap/binding-capable
   ledger. `cap-install` verifies that setup; `binding-install` is for an older
   ledger migration, not a reason to reset a new one. Do not turn on
   `binding-required` until your controller supplies quota lease references.

   The Windows task must use `pythonw.exe` beside the selected `python.exe`.
   LiteLLM starts without a console too. Registration refuses a foreign task and
   never replaces an existing one to fix its action. Record the returned task name.
7. Inspect `ready` and `worker_spend_ready` separately. Operational `ready` can be
   true before a paid verification call has been accepted. New workers remain
   blocked with `dashboard_canary_absent` until the next procedure succeeds.

If `start` times out, **do not immediately run it again**. The command waits about
30 seconds; a cold LiteLLM start has up to 120 seconds. Inspect status and the
registered task. A timeout does not undo a launch, and an absent public listener
alone does not prove no child is still starting. For a deliberate retry, stop with
the owning runtime, prove the task/processes stopped and both ports free, then start
once. Other errors, such as a policy or identity refusal, require their own repair.

### Accept the first paid call

This is an attended, paid check, not an automated installation test.
`canary-verify` compares a call that **already settled**; it does not send one.
There is no shipped `gateway canary-send` command in this release.

1. Keep all paid workers stopped. Arrange an operator-reviewed acceptance client
   for this release before the maintenance window. It must obtain a message-scoped
   child capability through the trusted controller interface, send a bounded call
   through the public front, consume the response completely, and retain its
   settled attempt ID. A plain provider call or the static front token is not a
   substitute. The normal paid wrapper intentionally refuses to bootstrap itself
   before a canary exists. If you do not have that acceptance client, stop here
   and ask the maintainer for one; do not disable the check.
2. Record the dashboard balance (excluding VAT, as at initialization), run the one
   attended acceptance call, and wait until its charge is visible. With other paid work stopped, match that change to
   the settled ledger attempt. The attempt ID is in the ledger's `attempts` table;
   a maintainer can read it using SQLite read-only mode. Do not edit the table.
3. Verify the observed, nonzero change:

   ```powershell
   & $ToolPy -I -m agenttalk --root $Project gateway canary-verify '<attempt-id>' --dashboard-delta-eur '<observed-EUR-change>'
   & $ToolPy -I -m agenttalk --root $Project gateway status
   ```

   Expect `accepted: true`, then both readiness fields true. The observation must
   be within 10% of the tariff-derived settlement. A zero or mismatched value sets
   a durable hold; waiting for a delayed dashboard is safer than submitting zero.
4. Hold the supervisor still while you add workers. Create the kill switch (see
   "Pause, stop and recover", step 1) before you edit anything. A new entry whose
   `auto_restart` is true is launched on the supervisor's next poll, which would start
   paid workers before you have tried one. The kill switch does not stop agents or the
   gateway that are already running.
5. Add paid workers with `roster add <agent> --trust-class external-worker`, or
   `roster set-trust-class <agent> external-worker` for an existing worker. In their
   wrapped-Claude supervisor entries set `backend_profile: "ovh-qwen"`,
   `trust_class: "external-worker"` and `model: "Qwen3.8-27B"`. Keep the ordinary
   Python wrapper launch and real Claude executable tail; do not add an `env`
   object to those entries. This backend does not support `wrap --lead-loop`. Set
   `auto_restart` to `false` on each new worker entry except the one you will try
   first. If that first worker's intended value is false, set it to true for the
   check and back afterwards, or the supervisor starts no worker.

   If the project signs its messages (someone ran `hmac-init` for it), also set
   `AGENTTALK_HMAC_KEY_FILE` to the key file's absolute path in the environment the
   supervisor host starts with. A paid worker runs with its own home folders, so
   without that variable it cannot find the key and its replies go out unsigned,
   and the other seats skip them without a message (checked in a scratch project: the
   unsigned reply never arrived; with the variable set it did). The worker receives
   `AGENTTALK_*` variables from its wrapper; the per-agent `env` entry stays
   forbidden. The variable lets the worker sign for the project, so decide whether
   that is acceptable before you add paid workers to a signed project.
6. Remove the kill switch. The supervisor reads `supervisor.json` on each poll and
   starts, among the new workers, only the one whose `auto_restart` is true (agents
   you configured earlier behave as before). Confirm that worker can
   complete a bounded task. Then set the next worker's `auto_restart` to its intended value,
   one at a time. External workers cannot be leads, operator-facing identities or
   counted approval/signoff authorities. Keep provider and publication credentials
   out of their workspace.

### Move an existing gateway task to another runtime

This changes the host, not the spending policy. Preserve the current ledger,
tokens, binding settings and configuration. Do not run `init` for a normal runtime
upgrade.

1. Stop paid workers and pause their automatic restart. Set `$OldPy` to the Python
   that registered the current task, and `$NewPy` to the verified replacement.
   Read status using the old runtime and copy its `task_name` into `$GatewayTask`.
   Inspect that exact task's action, working directory and principal.

   ```powershell
   $OldPy = '<runtime-root>\<old-version>\Scripts\python.exe'
   $NewPy = '<runtime-root>\<new-version>\Scripts\python.exe'
   $GatewayTask = '<task_name-from-gateway-status>'
   ```

2. Stop using the **old** runtime:

   ```powershell
   & $OldPy -I -m agenttalk --root $Project gateway stop --timeout 30
   ```

   Expect `stopped: true`. Preserve `gateway.kill`. Confirm `runtime.json` is
   absent and both loopback ports are free. A new runtime folder cannot stop a
   task that belongs to the old one.
3. End any still-starting instance of that verified task, then confirm it is not
   running and no gateway child remains before deleting its registration:

   ```powershell
   schtasks.exe /End /TN $GatewayTask
   schtasks.exe /Query /TN $GatewayTask /V /FO LIST
   ```

   An already-stopped result is a state to verify, not a reason to continue past
   arbitrary errors. Only after that verification:

   ```powershell
   schtasks.exe /Delete /TN $GatewayTask /F
   ```

4. If LiteLLM's own executable also moved, rebind it while stopped:

   ```powershell
   & $NewPy -I -m agenttalk --root $Project gateway runtime-rebind --litellm-executable '<trusted-litellm-runtime>\Scripts\litellm.exe'
   ```

   This runs the candidate with your filesystem authority, so use only a trusted
   executable. It changes the manifest's LiteLLM runtime field, not limits or
   tokens. Exit 3 means the probe outcome is unknown; exit 2 is a refusal. Inspect
   the result before retrying. Skip this step if LiteLLM did not move.
5. Register and start using the new interpreter, then check status:

   ```powershell
   & $NewPy -I -m agenttalk --root $Project gateway task-install
   & $NewPy -I -m agenttalk --root $Project gateway start
   & $NewPy -I -m agenttalk --root $Project gateway status
   ```

   Expect the task's action to use the new `pythonw.exe`, both readiness fields
   true, and unchanged saved spending/binding settings. A quiet, older `gateway.log`
   is not a failure: readiness comes from identity and live checks, not log age.
6. Switch the paid workers' launchers and restart one, then the rest.

For rollback, stop using whichever runtime currently owns the task, end and
verify its instance, remove only that registration, rebind LiteLLM back if it
changed, then install/start with the preserved old runtime. Before registration
changed, the old task is still the owner; after deletion there may be no task.
If registration partially failed, query its actual action before choosing the
next step. Never install a second named gateway to work around a mismatch.

### Linux gateway host

The gateway commands also install a systemd user unit, named
`agenttalk-qwen-gateway-<project-hash>.service`, in
`~/.config/systemd/user`. Use the chosen account and `<runtime>/bin/python`.
`gateway task-install`, `start`, `status` and `stop` select that host automatically.
The two loopback ports and spending rules are unchanged. Secrets and the ledger
default beneath `~/.local/share` when `LOCALAPPDATA` is absent. There is no
managed gateway service on macOS: outside Windows these commands expect a systemd
user service.

For a runtime move, stop with the old runtime, verify the unit and its processes
stopped, disable/remove that exact old unit, and run `systemctl --user daemon-reload`
before installing the replacement. Decide separately whether the account's user
service manager must survive logout (systemd lingering); task installation is not
a promise of machine-level boot hosting. Do not run Windows task commands on Linux.

## Understand and change spending limits

Amounts are EUR excluding VAT, with up to six decimal places. Internally,
`1,000,000` micro-EUR means EUR 1. Always supply your approved settings explicitly
at initialization rather than inheriting historical trial defaults.

| Setting | Example only | What happens |
| --- | --- | --- |
| `--opening-eur` | 2 | Records observed month-to-date spend and evidence. This is an opening balance, not extra permission to spend. |
| `--soft-stop-eur` | 12 | Publishes the warning threshold. It does not stop transport automatically; the operator must hold/stop work if that is the chosen policy. |
| `--cutoff-eur` | 15 | Refuses a new reservation that would exceed this gateway's UTC-period allowance. In the opening period, the recorded opening balance is allowed in addition to this cutoff. |
| `--ceiling-eur` | 20 | Refuses a reservation that would exceed cumulative committed spend, including opening spend, plus unresolved reservations across all recorded periods. A new month does not reset this ceiling. |
| Per-turn money cap | Follows the chosen cutoff | One immutable message keeps one durable turn budget across retries/restarts. A turn cannot exceed its cap by starting another process. |
| Per-turn call/time caps | 100,000 calls and 86,400 seconds in this release; not `init` flags | The first reached call, cost or elapsed-time ceiling closes the turn to later calls. Do not describe these as removed, even when configured broadly. |
| Request/output limits | 512 KiB body, 262,144 input context tokens, 32,768 output tokens in this release; not `init` flags | Oversized bodies or token requests are refused; each admitted call reserves the release's worst-case cost before transport. These are gateway limits, not a claim about the provider's advertised maximum. |

Initialization requires `soft-stop < cutoff <= ceiling` **and**
`opening + cutoff + one maximum reservation <= ceiling`. Choose enough room for
the reservation, not just the printed example arithmetic. `gateway status` shows
the installed figures and policy hash; `gateway report --json` gives accounting
figures from one ledger snapshot. Policy refusal is not a request to retry until
it succeeds.

Each machine's ledger enforces its own settings. There is no shared-account
cross-ledger check. If two machines use one provider account, the operator must
allocate a safe combined budget, account for other consumers and adjust the donor
machine before giving another machine more room.

### Change limits today: an attended re-initialization

There is no implemented `gateway limits change` command at this release. The
limit-change design describes future work; its local re-init scripts are not a
packaged, reusable utility. Do not hand-edit ledger metadata, hashes or manifests.
`reconfigure` updates the release-pinned endpoint/reasoning configuration while
stopped; it is not a tariff or limits migration.

1. Agree the new limits, provider opening evidence, a unique backup/run label and
   a rollback plan. Stop **all** users of this account's gateway, inhibit automatic
   restarts, and stop/end the registered task using its owning runtime. Prove the
   task and children stopped, `runtime.json` absent and both sockets free. Preserve
   `gateway.kill` so an unexpected service launch refuses to start (only an explicit
   `gateway start` removes it, so do not run `start` until step 5).
2. Copy and hash-verify the current files to a new protected backup outside both
   the checkout and cleanup roots. Keep an inventory of names and destinations:
   - `%LOCALAPPDATA%\agenttalk-ovh-spend\ledger.sqlite3` and `install.json`, plus
     any SQLite journal/sidecar files present;
   - `%LOCALAPPDATA%\agenttalk-ovh\front_token.txt` and `internal_token.txt`;
   - the project's `.agenttalk/gateway` configuration, manifests and task identity;
   - the exact task definition, runtime paths and worker launcher settings.
3. Rename the originals aside, without overwriting a previous run: the ledger and
   install marker (and journal), both tokens, `litellm.yaml` and
   `install-manifest.json`. Keep `api_key.txt` in place, and keep `gateway.kill`.
   Copying alone is insufficient: `init` refuses existing or partial state.
   Record each completed move. Do not keep going after one fails.
4. If the task's runtime/action must change, remove the old registration using the
   task-switch procedure. If its action is already exactly correct, retain it;
   `task-install` can verify it and refresh its saved policy identity.
5. Run `gateway init` with the approved new figures and current dashboard evidence,
   then `cap-install`. If the old installation required quota lease references, run
   `gateway binding-required --on` now, with a compatible controller ready (it needs the
   child caps that `cap-install` set up). A fresh ledger starts with that rule off, so
   a gateway started before this command would accept a paid turn without a lease
   reference. Only then run `task-install`, one `start` and `status`. Use the
   new-machine instructions, including their timeout handling.
6. Run and accept a fresh paid canary. Initialization creates new tokens, so restart
   workers only after readiness and the canary are confirmed. Retain the old ledger
   as accounting history; the new ledger does not import its attempt history.

**If any step fails:** keep workers stopped. Before any new paid call, stop/end
any new service, set the stop fence, preserve the partially-created files, and
restore the complete original set from the verified copies, including original
tokens/configuration and task ownership. Restore by the inventory, not by assuming
all rename steps finished. Once a new paid call has occurred, the old ledger alone
no longer accounts for the account's spend. Reconcile the new charge and opening
evidence before any rollback; never restore an older ledger merely to regain room.

## Stop and recover the paid gateway

1. For an immediate accounting hold on new calls:

   ```powershell
   & $ToolPy -I -m agenttalk --root $Project gateway hold --reason 'operator investigating accounting'
   ```

   A hold blocks new transport; it does not undo an already-admitted call.
2. To stop the service, use the runtime that owns its task:

   ```powershell
   & $ToolPy -I -m agenttalk --root $Project gateway stop --timeout 30
   ```

   This writes `gateway.kill` (and leaves it there), allows bounded shutdown, and can
   end the task on timeout. Success requires `runtime.json` gone and both exact
   sockets bindable. Be aware that `gateway start` removes `gateway.kill` before it
   starts the service, so the stop file protects a stopped gateway only until the next
   `start`.
   If it says another gateway operation is taking or releasing the lock, wait and
   try again. Remove only the lock file that a message tells you to remove, after
   you have made sure that no such operation is running.
   It never kills a process just because it owns a port. A forced stop can leave
   an uncertain charge to reconcile.
3. If the old runtime is unavailable, create
   `<checkout>\.agenttalk\gateway\gateway.kill` without removing the task first.
   The running service checks it every quarter-second. Wait for `runtime.json` and
   the listeners to disappear; investigate any remaining processes using their recorded
   identities. End/disable the verified registration before maintenance. Do not
   use port ownership alone as kill authority.
4. Inspect `gateway status` and `gateway report --json`. After a stop, `gateway status`
   reports `ready` false and exits 2, because the runtime file and the listener are
   gone; that is the expected result here, so read its output rather than stopping on
   the exit code. They do not call the paid provider, but normal SQLite opens can recover an interrupted journal. “No new
   charge” does not mean “no database bytes can change.” Preserve evidence first
   if you need a byte-for-byte forensic copy.
5. Resolve each uncertain attempt from provider evidence:

   ```powershell
   & $ToolPy -I -m agenttalk --root $Project gateway reconcile '<attempt-id>' --outcome no-send --reason 'provider evidence confirms no send'
   ```

   Use that outcome only with evidence of no send. If the charge cannot be
   established, choose `--outcome charge-reserve` with an honest reason to commit
   the full reserved amount. There is no operator-supplied “actual cost” option.
   Crashes, invalid/missing usage, disconnections and possible sends retain their
   reservation and block further transport; a month boundary does not clear them.
6. Clear a hold only after resolving its cause and every unresolved attempt:

   ```powershell
   & $ToolPy -I -m agenttalk --root $Project gateway clear-hold --reason 'operator reconciled all uncertain attempts'
   ```

   Clearing a hold does not replace a missing or mismatched canary. Re-accept a
   fresh canary where required. Start once and check both readiness fields before
   resuming workers. `start` removes the gateway stop signal when it starts a
   stopped service. Do not manually erase it to bypass recovery checks.

A console task is reported as `task_console_launch`; update its registration.
A foreign task, occupied socket, bad policy or incomplete ledger is a stop point,
not a reason to force-install or run `gateway run` beside the existing service.
The Windows task allows only three failure restarts at one-minute intervals;
persistent problems need operator action.

## A message file is damaged

**Do not set the file aside as your first step.** If it was a cancellation, the
cancelled work then looks valid again. Run these with your usual prefix
(`& $ToolPy -I -m agenttalk --root $Project`).

1. Look, without changing anything: `doctor`, then `prune --invalid --dry-run`.
   Read every file listed.
2. Release a file that another program holds, and repair or restore what you can.
   Look again. **If nothing is invalid any more, stop here.**
3. Otherwise pause work. The lead runs `barrier bump --from <lead>` **first** and
   sees the new number it prints. This marks all older requests as no longer to
   be acted on. If the command fails, stop.
4. Preview again, then run `prune --invalid`. It sets aside **all** invalid files.
5. Ask the senders which work is still wanted. Ask only that again, under **new**
   request numbers.
6. Before acting, the receiver runs
   `check --for <receiver> --to-request <new-number> --epoch --gates` and goes on
   only when it ends with exit code 0.

## Recover team settings or lanes

Since 0.115.0, an interrupted write on Windows can leave a `.recover` copy. Use it only if the error names it.

1. Stop all programs that write to the project's `.agenttalk` folder. Save the damaged file separately.
2. Open the named copy in a text editor. Check the team and settings in `.agenttalk/config.json.recover` or
   the assignments and their status in `.agenttalk/state/lanes.json.recover` against your latest changes.
   The copy can be readable but old. If anything is missing or uncertain, do not copy. Keep everything stopped
   and ask for help.
3. In the same folder, copy `config.json.recover` over `config.json` or `lanes.json.recover` over `lanes.json`.
   Before restarting, run `agenttalk status` for settings or `agenttalk lane status` for lanes in the project folder.
   The command must end without an error. This shows that the file can be read, not that it is up to date.

## Back up and restore

### Make and keep a backup

1. Run the store backup, especially before upgrades or cleanup:

   ```powershell
   & $ToolPy -I -m agenttalk --root $Project backup --json
   ```

   ```bash
   "$ToolPy" -I -m agenttalk --root "$Project" backup --json
   ```

2. Save its `destination`, `manifest_path`, `manifest_hash` and
   `sequence_at_snapshot`, **somewhere other than the backup itself** (`manifest_hash` is
   the fingerprint of the backup's list of files; the restore procedure checks it). Success publishes a timestamped directory only after
   verification. Failure exits nonzero; an incomplete staging directory is not a
   completed backup.
3. Keep a separate protected copy on another storage device/location. The default
   is `%LOCALAPPDATA%\agenttalk\recovery\<project-id>\<timestamp>` on Windows,
   or `$XDG_CONFIG_HOME/agenttalk/recovery` (`~/.config` by default) on Linux.
   `AGENTTALK_RECOVERY_DIR` changes the backup root. Do not point it inside a
   checkout or disposable scratch tree. A same-disk backup does not cover disk loss.
4. Back up separately: the release wheel/runtime record, local launcher files,
   signing keys, provider key/tokens and the **stopped** gateway ledger/markers.
   `backup` copies `.agenttalk`, not those external locations or your source tree.
   Protect these copies as secrets even though most of the message store is not
   a credential store.

The backup briefly fences participating message writers, links the messages and
copies every other file (it links only when its preliminary probe succeeds and the
messages folder is a plain folder), then hashes and verifies the clone.
When that probe fails, it copies bytes while fenced, which can take longer. The
probe links a real store file into the backup folder. If a later link fails,
agenttalk tries copying that file instead. Always check the completed result, especially after changing backup drives.
Lock/guard files are excluded.
The dead-letter resolution sidecar, refused-reply sidecar and tail-follow cursor
are advisory and may be stale. Files written by independent tools or in-place
journals are not a whole-machine transaction: a file written while it is copied can
be caught half-written, and its hash in the manifest still matches. For a
maintenance recovery point, stop their writers too. That prevents a new tear while
the copy runs; a file already damaged before the backup is copied as it is. Do not edit backup files in place: a hardlink backup can
share an inode with its source. A copied, independently stored backup is stronger
protection against later in-place changes.

### Restore manually

There is no restore command today. Do not run `init --force` to reconstruct a lost
store or rotate signing keys as a substitute for recovering them.

These steps use the supervisor's scheduled task name you chose in "Set up the host"
and, if the project has a gateway, the gateway task's name: copy the `task_name` that
`gateway status` prints, as in "Move an existing gateway task to another runtime". They
also use `$ToolPy`, the full path of the Python that runs your agenttalk. In a new
shell, set these again:

```powershell
$ToolPy = '<runtime-root>\v0.115.0\Scripts\python.exe'
$SupervisorTask = '<your-task-name>'
$GatewayTask = '<task_name-from-gateway-status>'
```

In bash or zsh (the two task names are for Windows):

```bash
Project='<checkout>'
ToolPy='<runtime-root>/v0.115.0/bin/python'
```

1. Pause dispatch. Stop the supervisor, the wrappers and other bus writers. Skip the
   commands for a scheduled task that you never installed. If the
   project has a gateway (a `.agenttalk/gateway` folder), stop it too, even when you
   will not restore its ledger: the snapshot holds that folder and step 3 replaces it,
   while a running gateway reads `gateway.kill` four times a second and writes
   `runtime.json` there. Use `gateway stop` with the runtime that owns its task.
   Inhibit the automatic restarts of all of them. For the supervisor that means its
   kill switch and also disabling its scheduled task
   (`Disable-ScheduledTask -TaskName $SupervisorTask`): in the middle of the swap in
   step 3 no kill switch is in place for a moment, and the task would still start at
   your next logon. If the project has a gateway, disable its task too
   (`Disable-ScheduledTask -TaskName $GatewayTask`), for the same reason: its logon
   trigger could start the gateway in that moment, before anybody has checked the
   restored state. On a Linux gateway host the
   unit starts with your user session instead; disable it with
   `systemctl --user disable <task_name>`. Preserve the damaged installation and any
   newer records in a separate directory outside the project folder: they hold your messages.
2. Select a complete snapshot and verify it with the `manifest_hash` you saved when
   the backup was made. The manifest inside the snapshot cannot vouch for itself: a
   replaced snapshot can carry a matching manifest. Save this small script as
   `verify-backup.py` in the folder your terminal is in when you run the commands: every command in this
   guide that uses it looks for it there. It needs only Python's standard library:

   ```python
   import hashlib
   import json
   import os
   import pathlib
   import sys

   snapshot = pathlib.Path(sys.argv[1])
   saved_hash = sys.argv[2].strip().lower()
   root = snapshot.resolve()


   def sha256_of(path):
       digest = hashlib.sha256()
       with path.open("rb") as handle:
           for chunk in iter(lambda: handle.read(1 << 20), b""):
               digest.update(chunk)
       return digest.hexdigest()


   def inside(path):
       """True for a real entry that stays inside the snapshot (not a link out of it)."""
       try:
           path.resolve(strict=True).relative_to(root)
       except (OSError, ValueError):
           return False
       return not path.is_symlink()


   manifest = json.loads((snapshot / "manifest.json").read_text(encoding="utf-8"))
   files = manifest["files"]
   canonical = json.dumps(files, sort_keys=True, separators=(",", ":")).encode("utf-8")
   problems = []
   if hashlib.sha256(canonical).hexdigest() != saved_hash:
       problems.append("the file list does not match the manifest_hash you saved when the backup was made")
   present = set()


   def walk_failed(error):
       problems.append(f"could not read {error.filename}: {error.strerror}")


   for folder, dirs, names in os.walk(snapshot, onerror=walk_failed):
       for entry in dirs + names:
           path = pathlib.Path(folder) / entry
           if not inside(path):
               problems.append(f"a link or an entry outside the snapshot: {path.relative_to(snapshot).as_posix()}")
       present.update(pathlib.Path(folder, n).relative_to(snapshot).as_posix() for n in names)
   for name, wanted in files.items():
       path = snapshot / name
       try:
           ok = inside(path) and path.is_file() and sha256_of(path) == wanted
       except OSError:
           ok = False
       if not ok:
           problems.append(f"changed, unreadable or missing: {name}")
   problems += [f"not in the manifest: {name}" for name in sorted(present - set(files) - {"manifest.json"})]
   print("\n".join(problems) if problems else "OK: every file matches the manifest you saved")
   sys.exit(1 if problems else 0)
   ```

   ```powershell
   & $ToolPy -I verify-backup.py '<snapshot-directory>' '<saved-manifest_hash>'
   ```

   ```bash
   "$ToolPy" -I verify-backup.py '<snapshot-directory>' '<saved-manifest_hash>'
   ```

   Continue only on `OK`. Any other output means the snapshot is not trustworthy: stop
   and ask a maintainer. Do not trust a timestamp alone or restore from a `.tmp-*`
   staging directory.
3. Put a checked copy of the snapshot in place of the store. One block per shell does all of it: it checks that
   `.agenttalk-restore` and `.agenttalk-displaced` do not exist yet, copies the snapshot, checks the copy, makes the
   stop files inside the copy, and only then swaps the folders. The stop files are `supervisor.kill` and, for a project
   with a gateway, `gateway/gateway.kill`. The displaced folder is your old store: keep it.

   **First keep both folders out of Git.** They can hold your whole message history, and a `.agenttalk/` line
   in `.gitignore` does not cover them. Before you run the block, add these two lines to the project's
   `.gitignore`:

   ```text
   .agenttalk-displaced/
   .agenttalk-restore/
   ```

   Set `$Project` first. Then fill in the first two lines and run the whole block. It is one command: nothing runs
   until you have entered its last line.

   ```powershell
   $Snapshot = '<verified-snapshot-directory>'
   $SavedHash = '<saved-manifest_hash>'
   & {
     $ErrorActionPreference = 'Stop'
     $Live = "$Project\.agenttalk"; $Copy = "$Project\.agenttalk-restore"; $Old = "$Project\.agenttalk-displaced"
     if (-not $Project -or -not (Test-Path $Project)) { throw 'Nothing restored: set $Project first.' }
     if ((Test-Path $Copy) -or (Test-Path $Old)) { throw "Nothing restored: $Copy or $Old already exists." }
     Copy-Item $Snapshot $Copy -Recurse
     & $ToolPy -I verify-backup.py $Copy $SavedHash
     if ($LASTEXITCODE -ne 0) { throw 'Nothing restored: the copy did not pass the check.' }
     Remove-Item "$Copy\manifest.json"
     $Stops = @("$Copy\supervisor.kill")
     if ((Test-Path "$Copy\gateway") -or (Test-Path "$Live\gateway")) { $Stops += "$Copy\gateway\gateway.kill" }
     foreach ($Stop in $Stops) {
       if (-not (Test-Path $Stop)) { New-Item -ItemType File -Force $Stop | Out-Null }
       if (-not (Test-Path $Stop -PathType Leaf)) { throw "Nothing restored: could not make the stop file $Stop" }
     }
     $HadStore = Test-Path "$Live\config.json"
     if (Test-Path $Live) { Rename-Item $Live '.agenttalk-displaced' }
     try { Rename-Item $Copy '.agenttalk' } catch {
       $Why = "$_"; $Lost = "NO STORE IN PLACE. Start nothing. Move any new .agenttalk away, then: Rename-Item"
       if (-not $HadStore) { throw "$Lost '$Copy' .agenttalk" }
       try { Rename-Item $Old '.agenttalk' } catch {}
       if ((Test-Path $Old) -or -not (Test-Path "$Live\config.json")) { throw "$Lost '$Old' .agenttalk" }
       throw "Nothing restored, the old store is back: $Why"
     }
     'Restored. The stop files are in place. Go on with step 4.'
   }
   ```

   ```bash
   Snapshot='<verified-snapshot-directory>'
   SavedHash='<saved-manifest_hash>'
   (
     Live="$Project/.agenttalk" Copy="$Project/.agenttalk-restore" Old="$Project/.agenttalk-displaced"
     fail() { echo "Nothing restored: $1"; exit 1; }
     test -n "$Project" && test -d "$Project" || fail 'set Project first.'
     test ! -e "$Copy" && test ! -e "$Old" || fail "$Copy or $Old already exists."
     mkdir "$Copy" && cp -Rp "$Snapshot/." "$Copy/" || fail 'the copy failed.'
     "$ToolPy" -I verify-backup.py "$Copy" "$SavedHash" || fail 'the copy did not pass the check.'
     rm "$Copy/manifest.json" && touch "$Copy/supervisor.kill" && test -f "$Copy/supervisor.kill" ||
       fail 'could not make the stop file.'
     if test -e "$Copy/gateway" || test -e "$Live/gateway"; then
       mkdir -p "$Copy/gateway" && touch "$Copy/gateway/gateway.kill" && test -f "$Copy/gateway/gateway.kill" ||
         fail 'could not make the gateway stop file.'
     fi
     HadStore=no; test -f "$Live/config.json" && HadStore=yes
     lost() { echo "NO STORE IN PLACE. Start nothing. Move any new .agenttalk away, then: mv '$1' '$Live'"; exit 1; }
     if test -e "$Live" || test -L "$Live"; then mv "$Live" "$Old" || fail 'the old store could not be moved aside.'; fi
     if ! { test ! -e "$Live" && mv "$Copy" "$Live"; }; then
       test $HadStore = yes || lost "$Copy"
       test ! -e "$Live" && mv "$Old" "$Live" && test -f "$Live/config.json" || lost "$Old"
       fail 'the copy could not be put in place; the old store is back.'
     fi
     echo 'Restored. The stop files are in place. Go on with step 4.'
   )
   ```

   Go on only when the last line says `Restored`.

   - `NO STORE IN PLACE`: there is no store now. Start nothing. Keep `.agenttalk-restore` and `.agenttalk-displaced`,
     and do the rename that the message gives. When it names `.agenttalk-restore`, that finishes the restore with the
     checked copy; a damaged store that was there before lies in `.agenttalk-displaced`. Then check that
     `.agenttalk/supervisor.kill` exists and, for a project with a gateway, `.agenttalk/gateway/gateway.kill`.
   - Any other ending: the block replaced nothing. You have what you had before, so a store that was already lost is
     still lost. To try again, first delete the leftover `.agenttalk-restore` folder.

   Never delete `.agenttalk-displaced`. Keep `supervisor.kill` until you resume at step 6, and `gateway.kill` until you
   have checked the gateway's restored state (`gateway start` removes it).

   A backup leaves out `auth.json`, `.credentials.json` and `.sandbox-secrets/` in an
   agent's own Codex folder (`.agenttalk/codex-home/<agent>/`), also under a second name
   of the same file, but not a copy saved as another file. Settings (`config.toml`),
   conversations and other files can still hold secrets, so keep every backup private.

   **Restoring an older backup** (made before agenttalk left these out) can bring back an
   old sign-in, and the supervisor keeps an `auth.json` that is there. Before anything
   starts, list what came back, from the project folder:

   ```powershell
   Get-Item .agenttalk\codex-home\*\auth.json, .agenttalk\codex-home\*\.credentials.json, .agenttalk\codex-home\*\.sandbox-secrets -Force -ErrorAction SilentlyContinue | ForEach-Object FullName
   ```

   ```bash
   ls -d .agenttalk/codex-home/*/auth.json .agenttalk/codex-home/*/.credentials.json .agenttalk/codex-home/*/.sandbox-secrets 2>/dev/null
   ```

   Delete what it lists. These commands know only the usual names: a sign-in saved under another name, such as
   `auth-copy.json`, is not listed. So also search the Codex folders by what is in the files. The search prints only
   the names of the files, never what is in them (the first command works in Windows PowerShell 5.1 and in `pwsh`):

   ```powershell
   Get-ChildItem .agenttalk\codex-home -Recurse -File -Force | Select-String -Pattern '(access|refresh|id)_?token|api_?key' -List | ForEach-Object Path
   ```

   ```bash
   grep -rliE '(access|refresh|id)_?token|api_?key' .agenttalk/codex-home
   ```

   Look at each file it names. Delete a sign-in, for example a copy of `auth.json`; a conversation that only mentions
   these words can stay. The search cannot look inside packed or encrypted files, and it misses a sign-in that uses
   other words, so an empty list is no proof that none is left. Keep every copy of the old
   backup private. If others may have seen one: sign out of all affected sessions, revoke and replace the keys and
   tool-server sign-ins that were in it, and check for use you do not know.

   **After restoring a new backup** those files are not there. The supervisor makes `auth.json` again at the
   agent's next start, from its own Codex folder (`CODEX_HOME`, or `%USERPROFILE%\.codex`):
   sign in there with `codex login` if you are not. If the agent used another account, or
   you start it without the supervisor, first set `CODEX_HOME` to the agent's folder and
   run `codex login`. For connected tool servers, set `CODEX_HOME` to that folder and run
   `codex mcp login <server name>` again. The Windows sandbox folder is left to Codex; see
   "Codex sign-ins and secrets are left out" in `BACKUP.md`. An older backup still holds
   these files: protect it like a password, or delete it.
4. Restore into the original absolute project path. With message signing on this is a
   must ([#1249](https://github.com/zoolok17/agenttalk/issues/1249)). In another folder, with the key at its usual place, signing is off
   (`doctor` warns that the messages are signed for another folder), and the messages stay
   visible until you switch it on again, which hides them; with the key in a file named by `AGENTTALK_HMAC_KEY_FILE`, signing stays on
   and the earlier messages are hidden at once. The message files are still there.
   Without signing, still prefer the original path. Project IDs and default signing-key
   locations depend on that path; a move needs an explicit identity/key migration.
   Restore the original signing key securely where needed. Generating a new key
   makes old signatures unverifiable.
5. Account for work after the snapshot: messages already answered, external changes,
   session files and paid calls. Do not restore an old spend ledger over later
   charges. Do not blindly revive saved PID ownership from the backup; verify
   processes and use attended supervisor recovery where necessary.
6. With automatic actions still disabled (the kill switch in place), inspect
   `status`, `doctor` and the supervisor report. Resolve holds and validate the
   task/runtime paths. If the project has a gateway, start it now, while the kill
   switch is still in place, so that no paid worker starts before it. Once you have
   checked its restored state (step 3), enable its task as the last action before the
   start (`Enable-ScheduledTask -TaskName $GatewayTask`; on Linux,
   `systemctl --user enable <task_name>`), then run `gateway start` once, and continue
   only when `gateway status` shows both readiness fields true. Enable it first:
   Windows does not run a disabled task, so the start would fail ("gateway task start
   failed"). Know what a failed `gateway start` leaves behind. If Windows or systemd
   refused the start request (or something failed before it was made), the command
   puts `gateway.kill` back as it was, so the gateway stays protected: enable the
   task and run `gateway start` again. If it cannot put the file back, it says the
   gateway is NOT protected and tells you to run `gateway stop`; do that before
   anything else. Once the request has succeeded, `gateway.kill` stays removed and
   the gateway may be starting, so a readiness timeout ("gateway task did not become
   ready"), an interruption (Ctrl+C) or a message that the start was requested and
   the lock could not be released cleanly all mean the same: run `gateway status`,
   and run `gateway stop` if the gateway should not be running. Resume one agent
   first:
   set `auto_restart` to `false` on every agent's entry in the restored
   `supervisor.json` except that one (if its restored value is false, set it to true
   for the check and back afterwards; a protected agent needs the protected restart
   request, as in "Pause, stop and recover", step 4), then resume as in step 7
   of "Pause, stop and recover". Then set the others back to their restored values
   one at a time. A file restore does not promise exactly-once execution of external
   work.

## Move a team to another computer

This moves one project and its team by hand. There is no command for it. At the end you know which files were
compared and which things were only looked for. You do **not** know that nothing is missing. So keep the old
computer as it is until the owner says otherwise.

**Read before you start**

- Use the same kind of system on both computers and, if you can, the same folder path, user name and drive letter.
  A move between Windows, Linux and macOS was not tried.
- **Never run the team on both computers.** From step 2 on, nothing starts on the old one.
- **Check the format of the new drive before you copy**: in PowerShell `Get-Volume`, on Linux
  `df -T <folder>`, on macOS Disk Utility. exFAT, the usual format of external USB drives, has no hard links (a second
  name for one file), which agenttalk needs: do not keep a team folder there. `init`, changes to the team and the
  start of an agent's wrapper fail, although a `send` can still work on a copied folder
  ([#1346](https://github.com/zoolok17/agenttalk/issues/1346)). exFAT also keeps no journal, so a power cut can
  damage files.
- **Signed messages can rule out a move.** Settle that [before step 1](#before-step-1-can-this-team-move).

Tried on a throwaway project: the PowerShell commands on Windows and the bash commands on Linux. **Not tried:**
macOS, zsh, a real external drive, a real gateway, scheduled tasks, and resuming a Claude or Codex conversation
on another computer.

Set these in each new shell. `ToolPy` is the Python that runs your agenttalk
([Install a fixed runtime](#install-a-fixed-runtime)). `Move` is a folder on an external drive or a share, outside
the project. **It will hold the full text of every message**, in the copy of the project and in two transcripts, and
messages can hold secrets. So choose a place that only you can read, on an encrypted drive if it can get lost:

```powershell
$Project = '<checkout>'
$Move = '<drive>\team-move'
$ToolPy = '<runtime-root>\v<version>\Scripts\python.exe'
```

```bash
Project='<checkout>'
Move='<drive>/team-move'
ToolPy='<runtime-root>/v<version>/bin/python'
```

### Before step 1: can this team move?

Signing works after a move only at **the same path**. Run `doctor` on the old computer:

```powershell
& $ToolPy -I -m agenttalk --root $Project doctor
```

```bash
"$ToolPy" -I -m agenttalk --root "$Project" doctor
```

If its `hmac` line says `enabled` and the new computer cannot use the same path, stop. A person, the owner,
decides ([#1291](https://github.com/zoolok17/agenttalk/issues/1291)):

- the team stays on the old computer; or
- it moves and goes on **unsigned**: the old messages stay readable but nothing proves them, and new ones are not
  signed. Do not take the key along and do not set `AGENTTALK_HMAC_KEY_FILE`. On the new computer `doctor` warns
  that messages are signed for another folder, and `status` has no signing line.

### 1. Write down what belongs to the team

Ask the lead agent, **while it still runs**, to write `HANDOVER.md` in the project folder: where the work stands,
everything it uses outside that folder (programs, work copies, test data, temporary files), its timed reminders,
and what only fits this computer. Ask each other agent the same. If no agent runs, read every file in the lead's
memory folder (not only `MEMORY.md`), note what looks unfinished, and write `HANDOVER.md` yourself. Then check
for yourself and tick:

| Tick | What | Where to look |
| --- | --- | --- |
| ☐ | Project folder, with the store `.agenttalk` | `$Project` |
| ☐ | Unsaved work, stashes, local branches, worktrees | Git commands below, in the project and in every other clone |
| ☐ | Each agent's own clones and worktrees | `launch` entries in `.agenttalk/supervisor.json`; `.worktrees` in the project; `git worktree list` |
| ☐ | Scratch folders | `scratch` in `.agenttalk/config.json`, or `AGENTTALK_SCRATCH` in a launch file; without either, `atk-scratch` beside the project folder |
| ☐ | Claude conversations and notes | `.claude/projects` in your user folder (`CLAUDE_CONFIG_DIR` moves it): one folder for each path an agent worked in, and one for each repository's main folder (notes are kept there). The name is the path with every character that is not a letter or digit written as `-` |
| ☐ | Codex conversations | `.codex/sessions` in your user folder (`CODEX_HOME` moves it); for agents with their own Codex home, `.agenttalk/codex-home/<agent>/sessions`. The shared folder holds every project's conversations; each file names the folder it belongs to |
| ☐ | Your own skills, commands and settings | `.claude`: `skills`, `commands`, `agents`, `CLAUDE.md`, `settings.json`. `.codex`: `skills`, `rules`, `AGENTS.md`, `config.toml`. `.gitconfig` in your user folder |
| ☐ | Launch files and variables | your shortcuts, scripts and shell profile; variables that start with `AGENTTALK_` |
| ☐ | Scheduled jobs, the supervisor | command below |
| ☐ | Paid gateway | `.agenttalk/gateway` exists, and `gateway status` |
| ☐ | The agenttalk wheel file | `direct_url.json` in `agenttalk-*.dist-info`, under the runtime's `site-packages`, names it and its SHA-256; check the file you take against that number |
| ☐ | Programs and files in temporary folders | your temporary folder, and every path the handover notes name |

The team does not need these to work, and the list leaves them out: the supervisor's wrapper logs, the turn journal
and earlier backups ([Where agenttalk keeps files](https://github.com/zoolok17/agenttalk/blob/master/README.md#where-agenttalk-keeps-files)).
They stay on the old computer unless the owner wants that history.

Git, once for the project and once for each other clone:

```powershell
git -C $Project worktree list
git -C $Project status --short
git -C $Project stash list
git -C $Project log --branches --not --remotes --oneline
Get-ChildItem (Split-Path $Project) -Recurse -Depth 4 -Force -Filter .git -ErrorAction SilentlyContinue | ForEach-Object FullName
```

```bash
git -C "$Project" worktree list
git -C "$Project" status --short
git -C "$Project" stash list
git -C "$Project" log --branches --not --remotes --oneline
find "$(dirname "$Project")" -maxdepth 5 -name .git 2>/dev/null
```

The last command looks only beside the project. Run it on every other folder where clones may lie. Run the status
and stash commands in every worktree it shows.

Scheduled jobs and variables:

```powershell
Get-ScheduledTask | ForEach-Object { $a = ($_.Actions | ForEach-Object { "$($_.Execute) $($_.Arguments) $($_.WorkingDirectory)" }) -join ' '; if ($a -match 'agenttalk' -or $a.Contains($Project)) { [pscustomobject]@{ TaskName = $_.TaskName; State = $_.State; ThisProject = $a -match ([regex]::Escape($Project) + '([\\/"'' ]|$)') } } }
Get-ChildItem env:AGENTTALK_* | ForEach-Object Name
Get-ChildItem $env:TEMP | Sort-Object LastWriteTime -Descending | Select-Object -First 30
```

```bash
if jobs=$(crontab -l); then
  printf '%s\n' "$jobs" | grep -nF -e agenttalk -e "$Project" | cut -d: -f1
  echo "cron: list read; the numbers above, if any, are its lines"
else
  echo "cron: NO LIST, see the message above"
fi
unset jobs
grep -rlF -- "$Project" ~/.config/systemd/user ~/Library/LaunchAgents 2>/dev/null
env | grep -o '^AGENTTALK_[A-Za-z0-9_]*'
ls -lt "${TMPDIR:-/tmp}" | head -30
```

Run these in a new shell of your own, not inside an agent. They show variable names only; read a value in the
launch file. For cron they show only the numbers of the lines that name agenttalk or this project. Read those lines
yourself with `crontab -e`; they can hold secrets, so do not paste them anywhere.

After `NO LIST` go on only if the message says that you have no crontab. Any other message, also that the `crontab`
command was not found, means that a job may be hidden, and a job that stays on can start the team on the old computer
again. Stop there, and have whoever manages the computer look for this team's jobs and switch them off first. Do the
same if another account may start the team: these checks may not show every account's jobs.

A job belongs to this team if its action names this project's folder (`ThisProject`, the files `grep` names, the cron
lines with that path). Leave other teams' jobs alone.

### 2. Stop everything

1. Let the agents finish, commit their work and end. Close their windows.
2. Put the kill switches in place. They travel with the copy and keep the new computer quiet until step 6:

   ```powershell
   New-Item -ItemType File "$Project\.agenttalk\supervisor.kill" -ErrorAction SilentlyContinue
   ```

   ```bash
   touch "$Project/.agenttalk/supervisor.kill"
   ```

3. Stop the gateway if there is one (`gateway stop`). Disable this project's scheduled jobs from step 1, and no others.
4. Look for what still runs. No line may belong to the team:

   ```powershell
   Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'agenttalk|claude|codex' -or "$($_.CommandLine)".Contains($Project) } | Select-Object ProcessId, Name
   ```

   ```bash
   ps -eo pid,args | grep -E -e 'agenttalk|claude|codex' | grep -v grep | awk '{print $1, $2}'
   ps -eo pid,args | grep -F -e "$Project" | grep -v grep | awk '{print $1, $2}'
   ```

   The list can show your own shell and other projects. A program started inside the project folder may not show
   the path, so close windows yourself. To identify one process, read its command line on screen
   (`(Get-CimInstance Win32_Process -Filter 'ProcessId=<n>').CommandLine`, or `ps -o args= -p <n>`). It can hold
   secrets: do not paste it anywhere.
5. Keep a record to compare later, and take a store backup:

   ```powershell
   New-Item -ItemType Directory -Force $Move | Out-Null
   & $ToolPy -I -m agenttalk --root $Project status > "$Move\status-old.txt"
   & $ToolPy -I -m agenttalk --root $Project doctor > "$Move\doctor-old.txt"
   & $ToolPy -I -m agenttalk --root $Project transcript --out "$Move\transcript-old.md"
   & $ToolPy -I -m agenttalk --root $Project backup --json
   ```

   ```bash
   mkdir -p "$Move"
   "$ToolPy" -I -m agenttalk --root "$Project" status > "$Move/status-old.txt"
   "$ToolPy" -I -m agenttalk --root "$Project" doctor > "$Move/doctor-old.txt"
   "$ToolPy" -I -m agenttalk --root "$Project" transcript --out "$Move/transcript-old.md"
   "$ToolPy" -I -m agenttalk --root "$Project" backup --json
   ```

   `agenttalk backup` holds only the folder `.agenttalk`: not your source code, Git data, Claude conversations or
   signing key. It is your safety net, not the move. It is written to agenttalk's recovery folder on the **old**
   computer, not to `$Move`; the command prints where. Keep it private: it holds every message and, for agents with
   their own folder in `.agenttalk/codex-home`, their Codex conversations. When the old computer runs
   0.109.0 or older, it can also contain their Codex sign-ins ([#1347](https://github.com/zoolok17/agenttalk/issues/1347)).

### 3. What you never copy

| Never copy | On the new computer |
| --- | --- |
| Claude sign-in: `.claude/.credentials.json` (on macOS, the Keychain), `.claude.json` | Start `claude` and sign in. Add your tool connections (MCP servers) again |
| Codex sign-in: `.codex/auth.json`, and every `auth.json`, `.credentials.json` and `.sandbox-secrets` folder under `.agenttalk/codex-home` | Run `codex login`. Before you start an agent by hand, set `CODEX_HOME` to its folder and run `codex login` there too. Sign in again, there, to each tool server that needs it. The supervisor can bring back only `auth.json`, from its own sign-in; Codex takes care of the Windows sandbox |
| Git, cloud and package-registry tokens | Sign in to each again |
| The gateway's folders (`agenttalk-ovh`, `agenttalk-ovh-spend`, `.agenttalk/gateway`) | [Set up the gateway](#set-up-the-paid-gateway) afresh |

The new gateway starts with an empty ledger, so it does not know what was already spent. Read the month-to-date
figure on the provider's dashboard, and keep the old ledger on the old computer as the record.

**Keys that the owner carries over personally** (the guide's commands must not move them): the signing key of
agenttalk and the project's own keys, such as release or SSH keys and `.env` files. Find the ones inside the
folder, and look in `.git/config` and `git remote -v` for addresses with a password in them:

```powershell
Get-ChildItem $Project -Recurse -Force -File -Include *.env,.env*,*.pem,*.key,*.pfx,*.p12,*.jks,*.keystore,auth.json,.credentials.json -ErrorAction SilentlyContinue | ForEach-Object FullName
```

```bash
find "$Project" -type f \( -name '*.env' -o -name '.env*' -o -name '*.pem' -o -name '*.key' -o -name '*.pfx' -o -name '*.p12' -o -name '*.jks' -o -name '*.keystore' -o -name auth.json -o -name .credentials.json \)
```

Also read your `settings.json` and `config.toml` before copying them: they can hold keys.

**Two different files can have one name.** The new computer may already have its own `id_ed25519` or
`debug.keystore`, used by other work. Never copy over a file that exists. Store yours beside it under another name
and point the project at that name. A wrong key often shows only much later. A file that is read by its name,
such as `.claude/settings.json`: put yours beside it and merge the rules you need by hand.

### 4. Copy and compare

Make one piece for each ticked place: the project folder, each clone or scratch folder outside it, each
conversation folder. Use a new, empty target folder for each piece.

1. Save this as `list-files.py` outside the folders you list. It needs only Python, on both computers:

   ```python
   import hashlib
   import os
   import stat
   import sys

   top = os.path.abspath(sys.argv[1])
   if os.name == "nt":
       top = "\\\\?\\" + top  # long paths
   lines = []


   def add(kind, size, path):
       lines.append((os.path.relpath(path, top).replace(os.sep, "/"), f"{kind} {size}"))


   def is_link(path):
       info = os.lstat(path)
       junction = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", -1)
       return stat.S_ISLNK(info.st_mode) or getattr(info, "st_reparse_tag", 0) == junction


   for folder, dirs, names in os.walk(top, onerror=lambda error: add("UNREADABLE", "-", error.filename)):
       for name in dirs + names:
           path = os.path.join(folder, name)
           try:
               if is_link(path):
                   add("LINK-NOT-FOLLOWED", "-", path)
                   if name in dirs:
                       dirs.remove(name)
               elif name in names:
                   digest, size = hashlib.sha256(), 0
                   with open(path, "rb") as handle:
                       while block := handle.read(1 << 20):
                           digest.update(block)
                           size += len(block)
                   add(digest.hexdigest(), size, path)
               elif not os.listdir(path):
                   add("EMPTY-FOLDER", "-", path)
           except OSError:
               add("UNREADABLE", "-", path)

   text = "".join(f"{facts} {path}\n" for path, facts in sorted(lines))
   with open(sys.argv[2], "w", encoding="utf-8", errors="surrogateescape", newline="\n") as handle:
       handle.write(text)
   print(len(lines), "entries,", sum(facts.startswith("UNREADABLE") for _, facts in lines), "unreadable")
   ```

2. On the **old** computer, list and copy. On Windows, `/XJ` skips junctions and `robocopy` ends with a code below
   8 when it worked (1 means that it copied files):

   ```powershell
   & $ToolPy -I list-files.py $Project "$Move\project.old.txt"
   robocopy $Project "$Move\project" /E /XJ /R:1 /W:1 /XF auth.json .credentials.json /XD .sandbox-secrets "$Project\.agenttalk\gateway"
   $LASTEXITCODE
   ```

   ```bash
   "$ToolPy" -I list-files.py "$Project" "$Move/project.old.txt"
   tar -C "$Project" --exclude=auth.json --exclude=.credentials.json --exclude=.sandbox-secrets --exclude=./.agenttalk/gateway -cf "$Move/project.tar" .
   ```

   Add the names of the project keys you found to `/XF`, or as more `--exclude=` options. For another piece, use
   its folder and another name in place of `project`.
3. On the **new** computer, unpack into a folder that does not exist yet, then list it and compare:

   ```powershell
   if (Test-Path $Project) { "STOP: $Project exists already" } else { robocopy "$Move\project" $Project /E /XJ /R:1 /W:1 }
   & $ToolPy -I list-files.py $Project "$Move\project.new.txt"
   Compare-Object (Get-Content "$Move\project.old.txt") (Get-Content "$Move\project.new.txt") -CaseSensitive | Format-Table -AutoSize -Wrap
   ```

   ```bash
   test ! -e "$Project" && mkdir -p "$Project" && tar -C "$Project" -xpf "$Move/project.tar"
   "$ToolPy" -I list-files.py "$Project" "$Move/project.new.txt"
   diff "$Move/project.old.txt" "$Move/project.new.txt"
   ```

4. **Explain every line that differs.** `<=` or `<` is only on the old side, `=>` or `>` only on the new side.
   Expected: the files you left out; junctions that `/XJ` did not copy (they point outside the folder; find their
   target and decide). Anything else: copy that file again and list again. Do not go on with an unexplained line.
   `UNREADABLE` means the file was **not** compared. A `.pending` file in `.agenttalk/messages` is a send that was
   cut off; nothing reads it as a message. Keep it as it is and name it in step 7.

For a single file, run `Get-FileHash <file>` (`sha256sum <file>`; macOS `shasum -a 256 <file>`) on both computers.

Equal lists say that the listed files are the same. They say nothing about a folder you did not list, or about
permissions and file dates.

### 5. Same path or another path?

Choose the same path if you can. On Windows "same" includes the drive letter and the capitals.

| Depends on the full path | At another path |
| --- | --- |
| Message signing: the key and every signature | **Does not work.** See [before step 1](#before-step-1-can-this-team-move) |
| Claude conversation and notes | Put the old folder under the name made from the new path. Resuming it there was not tried |
| Git worktrees | Run `git -C <new-project> worktree repair <path> <path>` and name **every** worktree's new path, also those inside the project. Its `repair:` lines say what it mended; check with `worktree list`. Never run `git worktree prune` first: it forgets worktrees it cannot find |
| `supervisor.json`, `powershell-host.json`, launch files | Edit every old path in them (not in generated scripts). The host is chosen in step 6.7 |
| Scheduled jobs | Create them again in any case |
| `~/.codex/config.toml` | Run `agenttalk codex-config --enable` again |

**A team with signed messages** (`doctor-old.txt` says signing is enabled):

- **Same path works.** The owner carries the key file over personally to the same place: `agenttalk\keys\` under
  `%LOCALAPPDATA%` on Windows, `$XDG_CONFIG_HOME/agenttalk/keys/` (default `~/.config`) elsewhere. Its name is the
  one on the old computer. If `AGENTTALK_HMAC_KEY_FILE` is set, the key is in that file instead: carry it and set
  the variable again.
- **Do not run `hmac-init` on the new computer.** A new key cannot check the old messages.
- **At another path** a new key hides the old messages; they are still on disk.

### 6. Start on the new computer, one thing at a time

1. Install the same agenttalk version ([Install a fixed runtime](#install-a-fixed-runtime)) from the wheel you
   took along, or build it again from the release tag. Never copy the runtime folder. Install Git, Claude Code and
   Codex. Sign in to each. Run `agenttalk install-skills`. It does not replace a skill file that differs.
2. Copy your own skills, commands and settings, never over an existing file.
3. Git may refuse a copied repository ("dubious ownership", for example on an exFAT drive). Allow that one folder:
   `git config --global --add safe.directory <folder>`.
4. Claude Code deletes old conversation files (setting `cleanupPeriodDays`, 30 days by default). To keep older
   ones, set it higher **before** you start `claude`.
5. Fix the paths (step 5). Then, with the kill switches still in place:

   ```powershell
   & $ToolPy -I -m agenttalk --root $Project doctor > "$Move\doctor-new.txt"
   & $ToolPy -I -m agenttalk --root $Project status > "$Move\status-new.txt"
   & $ToolPy -I -m agenttalk --root $Project transcript --out "$Move\transcript-new.md"
   Compare-Object (Get-Content "$Move\status-old.txt") (Get-Content "$Move\status-new.txt")
   ```

   ```bash
   "$ToolPy" -I -m agenttalk --root "$Project" doctor > "$Move/doctor-new.txt"
   "$ToolPy" -I -m agenttalk --root "$Project" status > "$Move/status-new.txt"
   "$ToolPy" -I -m agenttalk --root "$Project" transcript --out "$Move/transcript-new.md"
   diff "$Move/status-old.txt" "$Move/status-new.txt"
   ```

   The agents, message count and unread counts must match. Ages and paths may differ. Read every new warning in
   `doctor`. Pick one old message in `transcript-old.md` and find it in `transcript-new.md`.
   For a signed team at the same path the `hmac` line of `doctor-new.txt` must say `enabled`; the transcript also lists
   messages that fail the check, so it does not prove this.
6. Start **one** agent, by hand and not through the supervisor: the kill switch stays until step 7. Send it a
   message that asks for a reply, and wait for the answer. Then the next agent.
7. When every agent has answered, remove `supervisor.kill`. If the team uses the supervisor, then write its
   scripts again for this computer and, on Windows, choose its PowerShell; both refuse while the file exists. Do not edit the
   generated scripts.

   ```powershell
   Remove-Item "$Project\.agenttalk\supervisor.kill"
   & $ToolPy -I -m agenttalk --root $Project supervise --refresh-scripts
   & $ToolPy -I -m agenttalk --root $Project supervise --select-pwsh
   ```

   ```bash
   rm "$Project/.agenttalk/supervisor.kill"
   "$ToolPy" -I -m agenttalk --root "$Project" supervise --refresh-scripts
   ```

   Then install the scheduled jobs, set up the gateway, and set the lead agent's timed reminders again.

### 7. The old computer

Keep its files, kill switches and disabled jobs until the team has done real work on the new computer. Then give
the owner three lists: what was compared and equal, what was carried over without comparison (keys, sign-ins done
again), and what was left behind or not looked at (with the backup from step 2).
The owner decides what is deleted, one named piece at a time. The transfer folder `$Move` is one of these pieces: it
holds every message.

## Long conversations and long pauses

**What costs.** Each step sends the history so far again (an unchanged part can be reused). `status` shows its size as
`conversation=`, with `WARN` above 150,000 tokens for Claude and 190,000 for Codex (`conversation_warn_tokens` in
`supervisor.json` changes that). Without a token reading it counts turns, also across fresh starts, and warns above 300.

**When to start an agent fresh:** its next task is a new subject. A good moment is after a pause longer than the cache
lasts (below), because the history is then written again anyway. Ask while no message waits for it, then send the task:

```powershell
& $ToolPy -I -m agenttalk --root $Project status
& $ToolPy -I -m agenttalk --root $Project session fresh --for builder-1 --from lead --reason "new task"
```

Use your own names; only the agent itself, a lead or the liaison may ask. `status` shows `fresh=pending`, then
`fresh=applied`. The agent keeps its files, instructions, messages and knowledge notes, and forgets the conversation. So
the next order must name the notes it has to read.

**How long the cache lasts (Claude).** For the main conversation, one hour by default on a Claude subscription within its
included usage; five minutes past it, with an API key or a cloud provider. To ask for one hour, which costs more to
write, set `CLAUDE_CODE_PROMPT_CACHE_TTL=1h` where the agent is started (Claude Code 2.1.242 or later). An agent started
with `--setting-sources project` skips your personal settings. See
[Claude Code's page on prompt caching](https://code.claude.com/docs/en/prompt-caching).

**How to count it.** Add `--turn-events` to an agent's `wrap --loop` command, or set `AGENTTALK_TURN_EVENTS=1` where it
starts, and restart it. In the turn journal, look under `usage` in each `dispatch_ended` record for Claude
or, since 0.115.0, Codex token counts. Each retry counts again. Timer turns and `--one-shot` runs are left out.
For Codex, the first message in a continuing conversation after a wrapper restart or a timer turn has no count.
The wrapper needs a new starting total. A missing count (`null`) means unknown. See the
[turn journal](../README.md#the-turn-journal-optional) for other gaps and
[Find logs](#find-logs-and-scheduled-tasks).

**Send fewer, fuller messages.** Each separate work message normally starts a turn, and each turn sends the history.

## Find logs and scheduled tasks

Start with status/report commands. Raw output logs can contain prompts, replies
and paths; keep them local and remove private material before sharing excerpts.
Log silence or age does not prove the service is down.

| What you need | Default location or command |
| --- | --- |
| Team state and diagnostics | `status`, `doctor`, `supervise --report`, `supervise --plan` for the chosen root. |
| A wrapper you started by hand crashed | Run `agenttalk status` to see when the last report was saved in local time and where to find it (`.agenttalk/state/wrap-crashes/<agent>.txt`, up to the last 64 KiB). |
| Supervisor decisions | `.agenttalk/state/supervisor-events.jsonl`; foreground console output also reports actions. The generated scheduled host uses `-Quiet`, not a universal `supervisor.log`. |
| Supervisor state/recovery evidence | `.agenttalk/supervisor-state.json`, its `.bak`, and `.agenttalk/supervisor-instance-repairs.jsonl`. These are state/audit records, not files to delete when a warning appears. |
| Supervised wrapper stdout/stderr | `%LOCALAPPDATA%\agenttalk\wrapper-logs\<project-hash>\agent-<agent-hash>\<generation>\stdout.log` and `stderr.log`, with rotated segments. Default retention is four generations; each stream (stdout, stderr) is limited to about 1 MiB per generation, kept in four rotating pieces of about 256 KiB. Manual launches need not have these logs. |
| Optional turn-event journal | Beside wrapper logs under `agenttalk/turn-events/<project-hash>/<agent>/`: `streams.jsonl`, `<generation>-<n>.jsonl`, `status-<generation>.json`. `AGENTTALK_TURN_EVENTS_DIR` (an absolute folder) moves it. The wrapper reports any other value when the journal is requested; `status` and `doctor` report it whenever it is set. The journal is off. A folder that cannot be written is reported when the journal fails to start, not by the setting check. It is optional and may drop events; it is not accounting authority. |
| Gateway runner and LiteLLM | `%LOCALAPPDATA%\agenttalk-ovh\gateway\gateway.log` and `litellm.log`; each has two rotated backups and an approximately 1 MiB file limit. Known secrets are redacted; still inspect before sharing. `gateway.log` receives missing stdout/stderr in the windowless runner. |
| Gateway reasoning counters | `.agenttalk/gateway/reasoning-stripped.jsonl`: counts/attempt IDs, not the removed reasoning text. |
| Gateway identity/configuration | `.agenttalk/gateway/`: `install-manifest.json`, `task-identity.json`, `runtime.json`, `litellm.yaml`, `gateway.kill`. Preserve these during diagnosis. |
| Paid accounting | `%LOCALAPPDATA%\agenttalk-ovh-spend\ledger.sqlite3` and `install.json`; `gateway report --json` and `gateway receipts --after 0 --json` give checked projections. Not ordinary disposable logs. |
| Bus history and audit records | `.agenttalk/messages`, `.agenttalk/archived` (one folder per archived session), `.agenttalk/attention/dispositions.jsonl`, `.agenttalk/knowledge/notes.jsonl` and other store state. Included in store backup subject to its guarantees. |
| Exported transcripts | Destination chosen by `transcript`; default is `.agenttalk/sessions/transcript-<session-id>.md`, or `.jsonl` when that format is selected. A transcript can contain message content. |
| Model CLI diagnostics/session history | The model CLI's own configured home. Isolated Codex homes may be under `.agenttalk/codex-home/<agent>`; paid Claude uses `.agenttalk/gateway/claude-profile`. These are separate from wrapper logs. |

On Linux, wrapper logs normally use `$XDG_STATE_HOME/agenttalk/wrapper-logs`
(`~/.local/state` by default). If a preferred log root is unusable, the resolver
can choose temporary storage or a sibling directory outside the checkout. Check
the selected paths rather than assuming every machine has the first default.
Gateway data uses `$LOCALAPPDATA` if present, otherwise `~/.local/share`.

| Task/host | How it is created and inspected |
| --- | --- |
| Supervisor, chosen project-specific name | Generated `supervisor-task.ps1 -Action install`; inspect with `-Action status` and the same `-TaskName`. No task is installed merely by `supervise --init`. |
| Gateway `agenttalk-qwen-gateway-<project-hash>` | `gateway task-install`; `gateway status` prints the exact name. On Windows its action is the registered runtime's `pythonw.exe`. On Linux it is a systemd user service. |
| Optional deadman schedule | Operator-created; record its name and notification destination. There is no automatically installed deadman schedule. |
| Backups and janitor | Commands only; no automatically installed periodic task. Any local schedule is the operator's own. Never schedule janitor deletion unattended. |

## Clean up scratch files

Report first; deletion is an attended operation with all affected writers stopped.
The janitor can make commits as well as remove directories. It is not a safe
background “free space” job.

1. Ask owners to finish or preserve work. Keep temporary artifacts under the
   configured scratch root, scoped by seat and task. Keep durable backups elsewhere.
2. Run the report:

   ```powershell
   & $ToolPy -I -m agenttalk --root $Project janitor
   ```

   It lists allowed scratch-name families, `.worktrees` candidates, age-gated
   temporary directories, stale scratch task trees and dirty registered worktrees.
   Scratch age uses the newest nested file, not just the directory timestamp.
   Read `FAILED to list` and keep/refusal reasons too: incomplete discovery is not
   proof that nothing remains. A shared scratch root can include other seats' work.
3. Review every candidate and the roots shown. The report names up to 15 candidates for removal,
   oldest first. "And N more marked for removal" means that
   `--apply` looks at those too, although their names are missing here. A later check can still keep any of them.
   The 15 places do not limit what is kept: the report says why it keeps a working folder, but a folder that
   holds several checkouts can appear as one line. Old items kept in the temporary folder have up to 15
   places of their own, and entries marked foreign are listed separately.
   An old lane folder outside
   `.worktrees/` can still be deleted with its data ([#1380](https://github.com/zoolok17/agenttalk/issues/1380)).
   Do not run `--apply` while anything it could remove might contain messages or work that you need. Commit or save wanted work yourself.
   Keep the scratch and temporary folders separate, with neither inside the other. If they overlap, one check
   can say it kept a folder while another selects that folder or its contents for deletion. Do not run `--apply`
   in that case.
   Stop other processes from changing or beginning to use those trees before
   allowing deletion. Do not widen name families simply to silence leftovers.
4. If approved, run `janitor --apply` in that quiet window. A dirty worktree selected
   for removal may have tracked **and untracked** changes WIP-committed to its own
   branch. Default-branch and detached dirty worktrees are refused; commit failures
   keep the work. In a working folder Git still lists, `--apply` keeps the folder if it finds
   `.agenttalk`, `.env` or an ignored file outside the known cache directories. Under the project's own
   `.worktrees/`, it also checks unlisted folders for `.agenttalk` and `.env`. Other ignored files alone do
   not protect an unlisted folder. Known cache directories are disposable, so never store evidence there.
   A registered checkout that an active or pending lane, a launch or supervisor record,
   or a held lane session still names is kept too, by the same activity rules as
   `janitor --release` (#858); the report says `KEPT` with the reason (the sweep says
   `REFUSED (kept)`), and a record that cannot be read or placed keeps the checkout as well.
   A check that breaks says `could not check (<type>): ...`, is counted in `could not check: N`,
   keeps its candidate in the sweep too, and makes the run exit 1 (#909). A folder holding
   several checkouts is kept whole when any one of them is in use. This reads records
   only: it does not prove that no process is running, and it does not protect a checkout
   that Git does not list. Stopping other writers first (step 3) is still the rule.
5. Inspect every result. Failed removals are retained, not force-deleted by changing
   ownership or permissions. A failed removal can be partial: files removed before
   the failure stay removed, so check the work-in-progress commit or your backup
   before relying on what remains. Rerun report mode and record why any remaining item
   is kept. Do not use a broad recursive delete to bypass a refusal.

For a merged checkout, `janitor --release-report` is a separate preview.
`janitor --release '<worktree-path>'` releases one reviewed checkout only when its
release checks pass; it preserves the branch. Both fetch `origin`, so the preview
can update fetched Git metadata even though it removes nothing. A checkout must
be clean and its exact commit included in the fetched default branch; a squash
merge alone does not satisfy that ancestry check. Review the report and stop writers
first. Neither mode replaces a backup, and neither is protection against another
process swapping directories while deletion runs.

## Technical basis

The procedures above were checked against release 0.100.0 and base commit
`077aecdc37f2cfd6592081091e8726afd5fb8eaa`. Command parsing lives in
`src/agenttalk/cli.py`; runtime/host generation in `supervisor.py`; paid accounting
in `ovh_gateway.py`; task identity, readiness and stop/start in
`ovh_gateway_service.py`; backup in `recovery.py`; cleanup in `janitor.py`.
This guide does not make the proposed limit-change commands or local acceptance
scripts part of the shipped CLI.
