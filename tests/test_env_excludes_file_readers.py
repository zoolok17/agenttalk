"""#962: the assurance and checkpoint status reads, and an origin answer that cannot be verified, are never clean."""
# ruff: noqa: F811
import subprocess
import pytest
from agenttalk import assurance, checkpoint, cli, janitor
from agenttalk import git_index_safety as safety
from test_env_excludes_file import _carry_excludes_file, _isolated_git, checkout  # noqa: F401 - fixtures
from test_worktree_release import estate, run  # noqa: F401 - fixtures


@pytest.mark.parametrize('form', ['count-pair', 'parameters'])
@pytest.mark.parametrize('reader', ['assurance', 'checkpoint'])
def test_other_inherited_status_reads_do_not_claim_clean(checkout, monkeypatch, form, reader):
    repo, hide = checkout
    if reader == 'assurance':
        assert assurance._git_worktree_dirty(repo) is True
    else:
        assert checkpoint.collect_git_state(repo)['dirty_files'] == 1
    _carry_excludes_file(monkeypatch, form, hide)
    if reader == 'assurance':
        assert assurance._git_worktree_dirty(repo) is not False
    else:
        state = checkpoint.collect_git_state(repo)
        assert state['dirty_files'] is None
        assert state['head'] and state['branch']
        assert state['reason'] == safety.EXCLUDES_FROM_ENVIRONMENT
        assert str(hide) not in state['reason'] and hide.as_posix() not in state['reason']


def test_assurance_cannot_attest_hidden_new_work(checkout, monkeypatch):
    repo, hide = checkout
    head = subprocess.run(['git', '-C', str(repo), 'rev-parse', 'HEAD'],
                          capture_output=True, text=True, check=True).stdout.strip()
    for key, value in {'CI': 'true', 'GITHUB_ACTIONS': 'true', 'GITHUB_SHA': head,
                       'GITHUB_RUN_ID': '123', 'GITHUB_RUN_ATTEMPT': '1',
                       'GITHUB_REPOSITORY': 'example/test'}.items():
        monkeypatch.setenv(key, value)
    _carry_excludes_file(monkeypatch, 'count-pair', hide)
    provenance = {'git_sha': head, 'git_dirty': assurance._git_worktree_dirty(repo)}
    assert assurance._github_actions_evidence(repo, provenance, canonical_paths_clear=True) is None


@pytest.mark.parametrize('answer', [b'', b'unknown-origin\tignored\n'])
@pytest.mark.parametrize('reader', ['helper', 'janitor', 'cli', 'checkpoint'])
def test_unverifiable_success_is_not_clean(checkout, monkeypatch, answer, reader):
    repo, hide = checkout
    _carry_excludes_file(monkeypatch, 'count-pair', hide)
    real = subprocess.run
    def incomplete(command, *args, **kwargs):
        if '--show-origin' in command:
            return subprocess.CompletedProcess(command, 0, answer, b'')
        return real(command, *args, **kwargs)
    monkeypatch.setattr(subprocess, 'run', incomplete)
    if reader == 'helper':
        assert safety.excludes_file_reason(repo) == safety.EXCLUDES_UNKNOWN
    elif reader == 'janitor':
        assert janitor.is_dirty_worktree(repo) is True
    elif reader == 'checkpoint':
        state = checkpoint.collect_git_state(repo)
        assert state['dirty_files'] is None
        assert state['reason'] == safety.EXCLUDES_UNKNOWN
    else:
        assert cli._worktree_clean(repo) is not True


@pytest.mark.parametrize('answer', [b'', b'unknown-origin\tignored\n'])
def test_release_refuses_unverifiable_success(estate, monkeypatch, answer):
    repo, wt, cfg = estate
    real = subprocess.run
    def incomplete(command, *args, **kwargs):
        if '--show-origin' in command:
            return subprocess.CompletedProcess(command, 0, answer, b'')
        return real(command, *args, **kwargs)
    monkeypatch.setattr(subprocess, 'run', incomplete)
    code, text = run(cfg, wt)
    assert code != 0 and wt.exists(), text


@pytest.mark.parametrize('kind', ['global', 'system', 'harmless', 'failed'])
def test_release_remaining_paired_cases(estate, monkeypatch, tmp_path, kind):
    repo, wt, cfg = estate
    if kind in ('global', 'system'):
        ignore = tmp_path / 'ignore'
        ignore.write_text('*.pyc\n')
        config = tmp_path / 'settings'
        config.write_text('[core]\nexcludesFile = ' + ignore.as_posix() + '\n')
        monkeypatch.setenv('GIT_CONFIG_' + kind.upper(), str(config))
        if kind == 'system':
            monkeypatch.delenv('GIT_CONFIG_NOSYSTEM')
        (wt / '__pycache__').mkdir()
        (wt / '__pycache__' / 'generated.pyc').write_text('disposable cache')
    elif kind == 'harmless':
        monkeypatch.setenv('GIT_CONFIG_PARAMETERS', "'user.name'='Test'")
    else:
        real = subprocess.run
        def broken(command, *args, **kwargs):
            if '--show-origin' in command:
                return subprocess.CompletedProcess(command, 128, b'', b'failed')
            return real(command, *args, **kwargs)
        monkeypatch.setattr(subprocess, 'run', broken)
    code, text = run(cfg, wt)
    assert (code != 0 and wt.exists()) if kind == 'failed' else (code == 0 and not wt.exists()), text


def test_a_global_ignore_file_and_a_harmless_setting_leave_both_readers_unchanged(checkout, tmp_path, monkeypatch):
    repo, _hide = checkout
    (repo / "new.txt").unlink()
    ignore = tmp_path / "my-ignores"
    ignore.write_text("*.log\n", encoding="utf-8")
    config = tmp_path / "global.gitconfig"
    config.write_text(f"[core]\n\texcludesFile = {ignore.as_posix()}\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    (repo / "editor.log").write_text("noise", encoding="utf-8")
    assert assurance._git_worktree_dirty(repo) is False and checkpoint.collect_git_state(repo)["dirty_files"] == 0
    (repo / "real-work.txt").write_text("unsaved", encoding="utf-8")
    assert assurance._git_worktree_dirty(repo) is True and checkpoint.collect_git_state(repo)["dirty_files"] == 1
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "user.name")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "someone")
    assert assurance._git_worktree_dirty(repo) is True and checkpoint.collect_git_state(repo)["dirty_files"] == 1
