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
