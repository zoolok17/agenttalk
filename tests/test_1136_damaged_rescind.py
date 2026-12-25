"""A damaged cancellation must not be mistaken for absent history."""

import json

import pytest

from agenttalk import signing, store as store_mod
from test_1069_tagged_reask import _cli, _team
from test_1104_rescinded_resend import RID, _later_copy, _open, _send, _unreadable


@pytest.mark.parametrize('broadcast', [False, True], ids=['direct', 'broadcast'])
def test_new_request_with_no_readable_opener_ignores_damaged_files(tmp_path, broadcast):
    team = _team(tmp_path)
    for _ in range(2):
        message = _send(team, 'note', rid='unrelated')
        (team.messages_dir / f'{message.id}.json').write_text('{broken', encoding='utf-8')
    sent = _open(team, 'task', True) if broadcast else _send(team)
    assert sent.meta['request_id'] == RID


@pytest.mark.parametrize('action', ['repeat', 'answer', 'broadcast'])
def test_only_damage_at_or_after_the_readable_opener_matters(tmp_path, action):
    team = _team(tmp_path)
    older = [_send(team, 'note', rid='unrelated') for _ in range(2)]
    first = _open(team, 'task', True) if action == 'broadcast' else _send(team)
    for message in older:
        (team.messages_dir / f'{message.id}.json').write_text('{broken', encoding='utf-8')
    if action == 'answer':
        sent = _send(team, 'task-response', sender='alpha', recipient='lead', in_reply_to=first.id)
    elif action == 'broadcast':
        sent = _open(team, 'task', True)
    else:
        sent = _send(team)
    assert sent.meta['request_id'] == RID


@pytest.mark.parametrize('broadcast', [False, True], ids=['direct', 'broadcast'])
@pytest.mark.parametrize('old_idless', [False, True], ids=['damaged', 'idless-rescind'])
def test_refusal_names_only_damage_not_older_than_the_opener(tmp_path, broadcast, old_idless):
    team = _team(tmp_path)
    older = _send(team, 'rescind' if old_idless else 'note', rid='unrelated')
    first = _open(team, 'task', True) if broadcast else _send(team)
    newer = _send(team, 'note', rid='unrelated')
    old_path = team.messages_dir / f'{older.id}.json'
    if old_idless:
        data = json.loads(old_path.read_text(encoding='utf-8'))
        del data['meta']['request_id']
        old_path.write_text(json.dumps(data), encoding='utf-8')
    else:
        old_path.write_text('{broken', encoding='utf-8')
    (team.messages_dir / f'{newer.id}.json').write_text('{broken', encoding='utf-8')
    with pytest.raises(ValueError) as error:
        _open(team, 'task', True) if broadcast else _send(team)
    assert older.id < first.id < newer.id
    assert f'{newer.id}.json' in str(error.value)
    assert f'{older.id}.json' not in str(error.value)
    assert 'A valid rescind lacks a request id' not in str(error.value)


def test_invalid_json_rescind_blocks_a_repeat(tmp_path):
    team = _team(tmp_path)
    _send(team)
    rescind = _send(team, 'rescind')
    path = team.messages_dir / f'{rescind.id}.json'
    original = path.read_bytes()
    path.write_text('{bad json', encoding='utf-8')
    before = set(team.messages_dir.glob('*.json'))
    with pytest.raises(store_mod.PreparedMessageRefused) as error:
        _send(team)
    assert path.name in str(error.value)
    assert set(team.messages_dir.glob('*.json')) == before
    path.write_bytes(original)
    with pytest.raises(store_mod.RescindedResponseRefused):
        _send(team)


@pytest.mark.parametrize('damage', ['json', 'unknown-kind'])
def test_damaged_rescind_is_rescanned_when_snapshot_refresh_falls_back(tmp_path, monkeypatch, damage):
    team = _team(tmp_path)
    _send(team)
    rescind = _send(team, 'rescind')
    path = team.messages_dir / f'{rescind.id}.json'
    if damage == 'json':
        path.write_text('{bad json', encoding='utf-8')
    else:
        data = json.loads(path.read_text(encoding='utf-8'))
        data['kind'] = 'not-a-message-kind'
        path.write_text(json.dumps(data), encoding='utf-8')
    monkeypatch.setattr(team, '_hook_snapshot', lambda *args, **kwargs: None)
    with pytest.raises(store_mod.PreparedMessageRefused) as error:
        _send(team)
    assert path.name in str(error.value)


def test_task_cli_refuses_after_real_rescind_becomes_invalid_json(tmp_path, capsys):
    team = _team(tmp_path)
    task = ('task', '--from', 'lead', '--to', 'alpha', '--meta', f'request_id={RID}', '-m', 'work')
    assert _cli(capsys, team.root, *task)[0] == 0
    assert _cli(capsys, team.root, 'rescind', '--from', 'lead', '--to-request', RID, '-m', 'stop')[0] == 0
    rescind = next(message for message in team.valid_messages() if message.kind == 'rescind')
    path = team.messages_dir / f'{rescind.id}.json'
    path.write_text('{bad json', encoding='utf-8')
    before = {p.name for p in team.messages_dir.glob('*.json')}
    code, out, err = _cli(capsys, team.root, *task)
    assert code != 0 and not out and path.name in err
    assert {p.name for p in team.messages_dir.glob('*.json')} == before


@pytest.mark.parametrize('damage', [b'{bad', b'\xff', b'{"kind": "rescind"}'], ids=['json', 'utf8', 'schema'])
@pytest.mark.parametrize('action', ['repeat', 'answer', 'broadcast'])
def test_damaged_rescind_warns_on_answer_and_stops_repeat_and_copy(tmp_path, capsys, damage, action):
    team = _team(tmp_path)
    first = _open(team, 'task', True) if action == 'broadcast' else _send(team)
    rescind = _send(team, 'rescind', recipient=first.recipient)
    path = team.messages_dir / f'{rescind.id}.json'
    original = path.read_bytes()
    path.write_bytes(damage)
    before = {p.name for p in team.messages_dir.glob('*.json')}
    def send():
        if action == 'broadcast':
            return _open(team, 'task', True)
        if action == 'answer':
            return _send(team, 'task-response', sender='alpha', recipient='lead', in_reply_to=first.id)
        return _send(team)
    if action == 'answer':
        sent = send()
        warning = capsys.readouterr().err
        assert len(warning.splitlines()) == 1 and path.name in warning and 'prune --invalid' in warning
        assert {p.name for p in team.messages_dir.glob('*.json')} == before | {f'{sent.id}.json'}
    else:
        with pytest.raises(ValueError) as error:
            send()
        assert path.name in str(error.value)
        assert ('copy not sent' if action == 'broadcast' else 'nothing was published') in str(error.value)
        assert {p.name for p in team.messages_dir.glob('*.json')} == before
    path.write_bytes(original)
    with pytest.raises(store_mod.RescindedResponseRefused):
        send()


def test_a_valid_idless_rescind_is_uncertain_not_invalid(tmp_path):
    team = _team(tmp_path)
    _send(team)
    rescind = _send(team, 'rescind')
    path = team.messages_dir / f'{rescind.id}.json'
    data = json.loads(path.read_text(encoding='utf-8'))
    del data['meta']['request_id']
    path.write_text(json.dumps(data), encoding='utf-8')
    with pytest.raises(store_mod.PreparedMessageRefused) as error:
        _send(team)
    assert path.name in str(error.value) and 'valid rescind' in str(error.value)
    assert path not in [item[0] for item in team.list_invalid_message_paths()]


def test_unknown_message_kind_cannot_hide_a_rescind(tmp_path):
    team = _team(tmp_path)
    _send(team)
    rescind = _send(team, 'rescind')
    path = team.messages_dir / f'{rescind.id}.json'
    data = json.loads(path.read_text(encoding='utf-8'))
    data['kind'] = 'not-a-message-kind'
    path.write_text(json.dumps(data), encoding='utf-8')
    with pytest.raises(store_mod.PreparedMessageRefused) as error:
        _send(team)
    assert path.name in str(error.value)


def test_a_signature_rejected_rescind_is_not_promoted_to_uncertain_history(tmp_path, monkeypatch):
    monkeypatch.setenv('AGENTTALK_HMAC_KEY_FILE', str(tmp_path / 'signing.key'))
    team = _team(tmp_path)
    signing.init_key(team.project_id())
    _send(team)
    rescind = _send(team, 'rescind')
    path = team.messages_dir / f'{rescind.id}.json'
    data = json.loads(path.read_text(encoding='utf-8'))
    del data['meta']['request_id']  # invalidates the signature
    path.write_text(json.dumps(data), encoding='utf-8')
    assert path in [item[0] for item in team.list_invalid_message_paths()]
    assert _send(team).meta['request_id'] == RID


def test_a_roster_rejected_rescind_is_not_promoted_to_uncertain_history(tmp_path):
    team = _team(tmp_path)
    _send(team)
    rescind = _send(team, 'rescind')
    path = team.messages_dir / f'{rescind.id}.json'
    data = json.loads(path.read_text(encoding='utf-8'))
    data['from'] = 'not-on-roster'
    del data['meta']['request_id']
    path.write_text(json.dumps(data), encoding='utf-8')
    assert path in [item[0] for item in team.list_invalid_message_paths()]
    assert _send(team).meta['request_id'] == RID


def test_a_filename_mismatch_is_not_an_unclassifiable_rescind(tmp_path):
    team = _team(tmp_path)
    first = _send(team)
    mismatch = team.messages_dir / '20999999-999999-999999-abcd.json'
    mismatch.write_text(json.dumps(first.to_dict()), encoding='utf-8')
    assert mismatch in [item[0] for item in team.list_invalid_message_paths()]
    assert _send(team).meta['request_id'] == RID


def test_only_message_shaped_damaged_files_are_possible_rescinds(tmp_path):
    team = _team(tmp_path)
    _send(team)
    (team.messages_dir / 'not-a-message.json').write_text('{bad', encoding='utf-8')
    assert _send(team).meta['request_id'] == RID
    impossible_date = team.messages_dir / '20999999-999999-999999-abcd.json'
    impossible_date.write_text('{bad', encoding='utf-8')
    with pytest.raises(store_mod.PreparedMessageRefused) as error:
        _send(team)
    assert impossible_date.name in str(error.value)


def test_a_damaged_file_older_than_the_request_cannot_cancel_it(tmp_path):
    team = _team(tmp_path)
    (team.messages_dir / '20000101-000000-000000-abcd.json').write_text('{bad', encoding='utf-8')
    _send(team)
    assert _send(team).meta['request_id'] == RID


@pytest.mark.parametrize('kind', ['question', 'review-request', 'proposal'])
def test_damaged_rescind_also_stops_other_direct_openers(tmp_path, kind):
    team = _team(tmp_path)
    _send(team, kind)
    rescind = _send(team, 'rescind')
    path = team.messages_dir / f'{rescind.id}.json'
    path.write_text('{bad', encoding='utf-8')
    with pytest.raises(store_mod.PreparedMessageRefused) as error:
        _send(team, kind)
    assert path.name in str(error.value)


def test_case1_answer_to_later_request_is_a_named_limit(tmp_path, monkeypatch):
    team = _team(tmp_path)
    hidden, later = _later_copy(team, monkeypatch, 'task', 'task', 'alpha')
    with _unreadable(monkeypatch, hidden) as failed:
        answer = _send(team, 'task-response', sender='alpha', recipient='lead', in_reply_to=later)
    assert failed and answer.meta['in_reply_to'] == later


def test_case2_later_broadcast_copy_is_a_named_limit(tmp_path, monkeypatch):
    team = _team(tmp_path)
    first = _open(team, 'task', True)
    rescind = _send(team, 'rescind', recipient='beta')
    hidden = [first.id, rescind.id]
    with _unreadable(monkeypatch, hidden), monkeypatch.context() as old:
        old.setattr(store_mod.Store, '_refuse_cancelled_broadcast', lambda *a, **k: None)
        old.setattr(store_mod.Store, '_refuse_unread', staticmethod(lambda *a, **k: None))
        later = _open(team, 'task', True)
    with _unreadable(monkeypatch, hidden) as failed:
        another = _open(team, 'task', True)
    assert failed and first.id < rescind.id < later.id < another.id


def test_case5_missing_pinned_opener_is_a_named_limit(tmp_path, monkeypatch):
    team = _team(tmp_path)
    first = _send(team)
    rescind = _send(team, 'rescind', target_msg_id=first.id)
    dead = team.dead_letter_dir / 'alpha'
    dead.mkdir(parents=True, exist_ok=True)
    (team.messages_dir / f'{first.id}.json').rename(dead / f'{first.id}.json')
    with _unreadable(monkeypatch, [rescind.id]) as failed:
        later = _send(team)
    assert failed and later.meta['request_id'] == RID
