"""All damaged-message advice gives the safe recovery order."""

import json
from pathlib import Path

from agenttalk import cli, doctor
from agenttalk.store import Store


def test_damaged_message_advice_and_recovery_keep_old_work_blocked(tmp_path, capsys):
    store = Store(tmp_path)
    store.init(["alice", "bob"])
    store.send(sender="alice", recipient="bob", kind="question", body="work", meta={"request_id": "q"})
    assert cli.main(["--root", str(tmp_path), "rescind", "--from", "alice", "--to-request", "q"]) == 0
    store.send(sender="alice", recipient="bob", kind="note", body="other")
    withdrawn = next(message for message in store.valid_messages() if message.kind == "rescind")
    damaged = store.messages_dir / f"{withdrawn.id}.json"
    damaged.write_bytes(b"\xff\xfe")
    capsys.readouterr()

    check = ["--root", str(tmp_path), "check", "--for", "bob", "--to-request", "q", "--epoch"]
    assert cli.main([*check, "--json"]) == 3
    advice = json.loads(capsys.readouterr().out)["advice"]
    assert cli.main(check) == 3
    assert advice in capsys.readouterr().out
    assert advice.index("agenttalk barrier bump") < advice.index("run agenttalk prune --invalid")
    assert "cancel" in advice.lower()
    assert "--epoch" in advice
    hygiene = doctor._check_store_hygiene(store)
    assert hygiene.fix == advice
    cli._render_doctor_human(doctor.Report("test", "test", str(tmp_path), checks=[hygiene]))
    assert advice in capsys.readouterr().out
    assert cli.main(["--root", str(tmp_path), "compact", "--keep-count", "0", "--keep-age-days", "0", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["reason"].endswith(advice)
    config = store.load_config()
    config["compact"] = {"enabled": True, "trigger_threshold": 1, "keep_count": 0, "keep_age_days": 0}
    store.config_path.write_text(json.dumps(config), encoding="utf-8")
    cli._maybe_auto_compact(store, now_epoch=0)
    assert advice.replace("\n", " ") in capsys.readouterr().err  # an automatic warning is one line

    root = Path(__file__).resolve().parents[1]
    for name, marker in (
        ("LEAD-GUIDE.md", "| `status`/`doctor` report INVALID messages |"),
        ("AGENTTALK-NEW-USER-MANUAL.md", "| Invalid message files |"),
    ):
        rows = (root / "docs" / name).read_text(encoding="utf-8").splitlines()
        row = next(line for line in rows if line.startswith(marker))
        assert row.index("barrier bump") < row.index("then `agenttalk prune --invalid`")
        assert "cancel" in row.lower()
        assert "--epoch" in row

    for name in (
        "src/agenttalk/skills/claude/agenttalk.lead.md",
        "src/agenttalk/skills/codex/agenttalk-lead/SKILL.md",
        "src/agenttalk/skills/claude/agenttalk.listen.md",
        "src/agenttalk/skills/codex/agenttalk-listen/SKILL.md",
        "docs/USER-MANUAL.md",
        "docs/LEAD-SETUP-BRIEF.md",
    ):
        text = (root / name).read_text(encoding="utf-8")
        start = text.index("prune --invalid --dry-run")
        passage = text[start : start + 700].lower()
        assert passage.index("repair") < passage.index("barrier bump") < passage.index("prune --invalid`", 25), name
        assert "re-ask" in passage.lower(), name

    assert "barrier bump --from <agent>" in advice  # the package prints <agent> (#1271 runs it)
    assert "--epoch --gates" in advice

    assert cli.main(["--root", str(tmp_path), "barrier", "bump", "--from", "alice"]) == 0
    assert cli.main(["--root", str(tmp_path), "prune", "--invalid"]) == 0
    assert not damaged.exists()
    assert cli.main(check) == 3
