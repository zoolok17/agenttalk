"""Regression tests for cancellation-history advice and publication."""

import json
import contextlib
import io
import os
import pathlib
import sys
from collections import Counter

import pytest

from test_1069_tagged_reask import _cli, _team
from test_1104_rescinded_resend import _send


@pytest.mark.parametrize('requester', [False, True])
def test_idless_rescind_only_blocks_its_requester(tmp_path, requester):
    store = _team(tmp_path)
    _send(store)
    sender, rid = ('lead', 'tk-first') if requester else ('beta', 'other')
    if not requester:
        _send(store, sender='beta', recipient='alpha', rid=rid)
    rescind = _send(store, 'rescind', sender=sender, rid=rid)
    path = store.messages_dir / f'{rescind.id}.json'
    data = json.loads(path.read_text(encoding='utf-8'))
    del data['meta']['request_id']
    path.write_text(json.dumps(data), encoding='utf-8')
    if not requester:
        assert _send(store).meta['request_id'] == 'tk-first'
        return
    before = {p.name for p in store.messages_dir.glob('*.json')}
    with pytest.raises(ValueError) as refusal:
        _send(store)
    text = str(refusal.value).lower()
    assert path.name.lower() in text and 'new request id' in text and 'cancel' in text
    assert 'check whether you meant to cancel the request' in text
    assert 'prune --invalid' not in text and 'damaged' not in text
    assert {p.name for p in store.messages_dir.glob('*.json')} == before
    assert _send(store, rid='new-number').meta['request_id'] == 'new-number'


def test_broadcast_ignores_impossible_damaged_timestamp(tmp_path, capsys):
    store = _team(tmp_path)
    (store.messages_dir / '99999999-999999-999999-zzzz.json').write_text('{bad', encoding='utf-8')
    code, out, err = _cli(capsys, store.root, 'broadcast', '--from', 'lead', '--all', '--kind', 'task',
                          '--meta', 'request_id=fresh-broadcast', '-m', 'work')
    copies = [m for m in store.valid_messages() if m.meta.get('request_id') == 'fresh-broadcast']
    assert code == 0, (out, err)
    assert {m.recipient for m in copies} == {'alpha', 'beta'}


def test_advice_limits_names_and_says_answer_was_sent(tmp_path, capsys):
    store = _team(tmp_path)
    first = _send(store, 'question')
    damaged = []
    for index in range(7):
        message = store.send(sender='lead', recipient='alpha', body=str(index))
        path = store.messages_dir / f'{message.id}.json'
        path.write_text('{bad', encoding='utf-8')
        damaged.append(path.name)
    capsys.readouterr()
    store.send(sender='alpha', recipient='lead', kind='message', body='answer',
               meta={'request_id': 'tk-first', 'in_reply_to': first.id})
    warning = capsys.readouterr().err
    assert 'answer was sent' in warning.lower() and 'and 2 older' in warning
    assert 'send it again' not in warning.lower()
    assert 'leave new requests to the lead' in warning and 'ask again' not in warning
    assert warning.index('agenttalk barrier bump') < warning.index('run agenttalk prune --invalid')
    assert all(name in warning for name in damaged[-5:])
    assert all(name not in warning for name in damaged[:2])
    with pytest.raises(ValueError) as refusal:
        _send(store, 'question')
    # After a reset, repeating the old request could revive work that was called off.
    assert 'use a new request id' in str(refusal.value)
    # #1287: the only invitation to send again is the one that depends on the repair.
    assert str(refusal.value).lower().count('send it again') == 1
    assert 'If the repair was enough, send it again.' in str(refusal.value)
    assert 'and 2 older' in str(refusal.value)


def test_mixed_history_distinguishes_valid_rescind_from_damage(tmp_path):
    store = _team(tmp_path)
    _send(store)
    rescind = _send(store, 'rescind')
    valid = store.messages_dir / f'{rescind.id}.json'
    data = json.loads(valid.read_text(encoding='utf-8'))
    del data['meta']['request_id']
    valid.write_text(json.dumps(data), encoding='utf-8')
    damaged = store.send(sender='lead', recipient='alpha', body='damaged')
    (store.messages_dir / f'{damaged.id}.json').write_text('{bad', encoding='utf-8')
    with pytest.raises(ValueError) as refusal:
        _send(store)
    text = str(refusal.value)
    assert f'{valid.name} (valid rescind)' in text
    assert f'{damaged.id}.json' in text
    assert text.index('agenttalk barrier bump') < text.index('run agenttalk prune --invalid')
    assert 'new request id' in text


def test_idless_rescind_answer_warning_does_not_request_resend(tmp_path, capsys):
    store = _team(tmp_path)
    first = _send(store, 'question')
    rescind = _send(store, 'rescind')
    path = store.messages_dir / f'{rescind.id}.json'
    data = json.loads(path.read_text(encoding='utf-8'))
    del data['meta']['request_id']
    path.write_text(json.dumps(data), encoding='utf-8')
    capsys.readouterr()
    store.send(sender='alpha', recipient='lead', kind='message', body='answer',
               meta={'request_id': 'tk-first', 'in_reply_to': first.id})
    warning = capsys.readouterr().err.lower()
    assert 'answer was sent' in warning and path.name.lower() in warning
    assert 'ask its sender' in warning
    assert 'prune --invalid' not in warning and 'damaged' not in warning and 'send it again' not in warning


def test_idless_rescind_replacement_can_be_sent_as_new_work(tmp_path):
    store = _team(tmp_path)
    meta = {'request_id': 'old', 'work_item': 'item', 'stage': 'build'}
    store.send(sender='lead', recipient='alpha', kind='task', body='first', meta=meta)
    rescind = store.send(sender='lead', recipient='alpha', kind='rescind', body='cancel',
                         meta={'request_id': 'old'})
    path = store.messages_dir / f'{rescind.id}.json'
    data = json.loads(path.read_text(encoding='utf-8'))
    del data['meta']['request_id']
    path.write_text(json.dumps(data), encoding='utf-8')
    replacement = {'request_id': 'replacement', 'supersedes': 'old', 'work_item': 'item', 'stage': 'build'}
    with pytest.raises(ValueError) as refusal:
        store.send(sender='lead', recipient='alpha', kind='task', body='new', meta=replacement)
    assert 'omit supersedes' in str(refusal.value) and 'new request id' in str(refusal.value)
    fresh = {'request_id': 'new-work', 'work_item': 'item', 'stage': 'build'}
    assert (store.send(sender='lead', recipient='alpha', kind='task', body='new', meta=fresh)
            .meta['request_id']) == 'new-work'


@pytest.mark.parametrize('changed', [False, True], ids=['unchanged', 'changed'])
def test_question_answer_reads_history_once_during_whole_send(tmp_path, monkeypatch, changed):
    from agenttalk.store import Store

    store = _team(tmp_path)
    first = _send(store, 'question')
    for index in range(60):
        store.send(sender='lead', recipient='alpha', body=str(index))
    names = {path.name for path in store.messages_dir.glob('*.json')}
    assert len(names) == 61
    changed_path = store.messages_dir / f'{first.id}.json'
    publication, open_file = Store._message_publication_lock, io.open
    path_open = pathlib.Path.open
    active, injecting, reads, locked = False, False, [], []

    @contextlib.contextmanager
    def change_before_lock(self, **kwargs):
        nonlocal active, injecting
        if changed:
            injecting = True
            changed_path.write_bytes(changed_path.read_bytes() + b' ')
            injecting = False
        with publication(self, **kwargs):
            active = True
            try:
                yield
            finally:
                active = False

    def record(path, mode):
        if not injecting and 'r' in mode and isinstance(path, (str, bytes, os.PathLike)):
            path = pathlib.Path(os.fsdecode(path))
            if path.parent == store.messages_dir and path.suffix == '.json':
                reads.append(path.name)
                if active:
                    locked.append(path.name)

    def tracked_open(path, mode='r', *args, **kwargs):
        record(path, mode)
        return open_file(path, mode, *args, **kwargs)

    def tracked_path_open(path, mode='r', *args, **kwargs):
        record(path, mode)
        return path_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(Store, '_message_publication_lock', change_before_lock)
    monkeypatch.setattr(io, 'open', tracked_open)
    if sys.version_info < (3, 11):
        monkeypatch.setattr(pathlib.Path, 'open', tracked_path_open)
    store.send(sender='alpha', recipient='lead', kind='message', body='answer',
               meta={'request_id': 'tk-first', 'in_reply_to': first.id})
    assert (len(reads), len(locked)) == (61 + int(changed), int(changed))
    counts = Counter(reads)
    assert counts == Counter({name: 1 + (changed and name == changed_path.name) for name in names})
    assert locked == ([changed_path.name] if changed else [])


@pytest.mark.parametrize('arrival', ['rescind', 'damaged'])
def test_repeat_sees_new_history_between_snapshot_and_lock(tmp_path, monkeypatch, arrival):
    from agenttalk.store import Store

    store = _team(tmp_path)
    _send(store)
    publication, fired, arrived = Store._message_publication_lock, False, []

    @contextlib.contextmanager
    def inject_before_lock(self, **kwargs):
        nonlocal fired
        if not fired:
            fired = True
            message = _send(store, 'rescind' if arrival == 'rescind' else 'note', rid='tk-first')
            arrived.append(message)
            if arrival == 'damaged':
                (store.messages_dir / f'{message.id}.json').write_text('{bad', encoding='utf-8')
        with publication(self, **kwargs):
            yield

    monkeypatch.setattr(Store, '_message_publication_lock', inject_before_lock)
    with pytest.raises(ValueError) as error:
        _send(store)
    assert fired and len(arrived) == 1
    text = str(error.value).lower()
    if arrival == 'rescind':
        assert 'rescinded' in text
    else:
        assert arrived[0].id.lower() in text and 'prune --invalid' in text
    assert len(list(store.messages_dir.glob('*.json'))) == 2
