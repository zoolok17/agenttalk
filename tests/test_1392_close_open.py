"""The close-open result names an unknown worktree state accurately."""

import pytest

from agenttalk import cli, close
from agenttalk.store import Store


@pytest.mark.parametrize(
    ("clean", "word", "saved_state"),
    [(True, "clean", "clean"), (False, "dirty", "not_clean"), (None, "unknown", "unknown")],
)
def test_close_open_reports_cleanliness_without_git(tmp_path, monkeypatch, capsys, clean, word, saved_state):
    store = Store(tmp_path)
    store.init(["lead"])
    store.set_role("lead", "lead")
    monkeypatch.setattr(cli, "_resolve_revision", lambda _root, _ref: ("a" * 40, "sha"))
    monkeypatch.setattr(cli, "_close_clean_detail", lambda _root: (clean, None))

    def no_git(*_args, **_kwargs):
        pytest.fail("close open must not run Git in this test")

    monkeypatch.setattr(cli, "_git", no_git)
    result = cli.main(
        [
            "--root",
            str(tmp_path),
            "close",
            "open",
            "--id",
            "case",
            "--from",
            "lead",
            "--scope",
            "release",
            "--revision",
            "a" * 40,
            "--non-lane-isolation-not-asserted",
        ]
    )
    captured = capsys.readouterr()
    assert result == 0
    assert captured.out.strip() == f"opened close case @ {'a' * 12} (sha, {word}); 0 lens(es), 0 signoff(s)"
    assert ("Git could not report" in captured.err) is (clean is None)
    assert ("worktree is dirty" in captured.err) is (clean is False)
    record = close.load_close(store, "case")
    assert record["revision_clean"] is (clean is True)
    assert record["revision_clean_state"] == saved_state
