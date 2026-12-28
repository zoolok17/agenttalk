"""The final damaged-history publication rules."""

import pytest

from test_1069_tagged_reask import _cli, _team
from test_1104_rescinded_resend import _open


@pytest.mark.parametrize('action', ['answer', 'repeat', 'replacement', 'broadcast'])
@pytest.mark.parametrize('when', ['older', 'newer', 'fresh'])
def test_damaged_content_publication_table(tmp_path, capsys, action, when):
    store = _team(tmp_path)
    older = store.send(sender='lead', recipient='alpha', body='older') if when == 'older' else None
    first = None
    if when != 'fresh':
        if action == 'broadcast':
            first = _open(store, 'task', True)
        else:
            meta = {'request_id': 'old-task'}
            if action == 'replacement':
                meta.update(work_item='item', stage='build')
            first = store.send(sender='lead', recipient='alpha', kind='task', body='task', meta=meta)
    damaged = older or store.send(sender='lead', recipient='alpha', body='damaged')
    (store.messages_dir / f'{damaged.id}.json').write_text('{broken', encoding='utf-8')
    before = {p.name for p in store.messages_dir.glob('*.json')}
    capsys.readouterr()

    def send():
        if when == 'fresh':
            if action == 'answer':
                return store.send(sender='alpha', recipient='lead', kind='task-response', body='answer',
                                  meta={'request_id': 'unused-id', 'status': 'accepted'})
            if action == 'broadcast':
                return _open(store, 'task', True)
            if action == 'replacement':
                return store.send(sender='lead', recipient='alpha', kind='task', body='new',
                                  meta={'request_id': 'unused-id', 'supersedes': 'missing-request',
                                        'work_item': 'item', 'stage': 'build'})
            return store.send(sender='lead', recipient='alpha', kind='task', body='new',
                              meta={'request_id': 'unused-id'})
        if action == 'answer':
            return store.send(sender='alpha', recipient='lead', kind='task-response', body='answer',
                              meta={'request_id': 'old-task', 'in_reply_to': first.id, 'status': 'accepted'})
        if action == 'broadcast':
            return _open(store, 'task', True)
        meta = {'request_id': 'old-task'}
        if action == 'replacement':
            meta = {'request_id': 'new-id', 'supersedes': 'old-task', 'work_item': 'item', 'stage': 'build'}
        return store.send(sender='lead', recipient='alpha', kind='task', body='new', meta=meta)

    if when == 'fresh' and action == 'replacement':
        with pytest.raises(ValueError) as error:
            send()
        assert 'prune --invalid' not in str(error.value)
        assert {p.name for p in store.messages_dir.glob('*.json')} == before
    elif when == 'newer' and action != 'answer':
        with pytest.raises(ValueError) as error:
            send()
        assert f'{damaged.id}.json' in str(error.value) and 'prune --invalid' in str(error.value)
        assert {p.name for p in store.messages_dir.glob('*.json')} == before
    else:
        sent = send()
        assert {p.name for p in store.messages_dir.glob('*.json')} == before | {f'{sent.id}.json'}
        error = capsys.readouterr().err
        if when == 'newer' and action == 'answer':
            assert len(error.splitlines()) == 1 and f'{damaged.id}.json' in error and 'prune --invalid' in error
        else:
            assert not error


def _scenario(tmp_path):
    store = _team(tmp_path)
    task = store.send(sender='lead', recipient='alpha', kind='task', body='task',
                      meta={'request_id': 'old-task', 'work_item': 'item', 'stage': 'build'})
    for index in range(5):
        msg = store.send(sender='lead', recipient='alpha', body=f'damaged {index}')
        (store.messages_dir / f'{msg.id}.json').write_text('{broken', encoding='utf-8')
    return store, task


def test_replacement_of_readable_opener_with_newer_damage_is_refused(tmp_path):
    store, _ = _scenario(tmp_path)
    before = {p.name for p in store.messages_dir.glob('*.json')}
    with pytest.raises(ValueError, match='prune --invalid'):
        store.send(sender='lead', recipient='alpha', kind='task', body='new',
                   meta={'request_id': 'new-request', 'epoch_at_send': None, 'supersedes': 'old-task',
                         'work_item': 'item', 'stage': 'build'})
    assert {p.name for p in store.messages_dir.glob('*.json')} == before


def test_answer_of_readable_opener_with_newer_damage_is_sent_with_warning(tmp_path, capsys):
    store, task = _scenario(tmp_path)
    sent = store.send(sender='alpha', recipient='lead', kind='task-response', body='answer',
                      meta={'request_id': 'old-task', 'in_reply_to': task.id, 'status': 'accepted'})
    assert (store.messages_dir / f'{sent.id}.json').exists()
    warning = capsys.readouterr().err
    assert len(warning.splitlines()) == 1 and 'prune --invalid' in warning


@pytest.mark.parametrize(('opener', 'reply'), [('question', 'message'), ('review-request', 'review-result')])
def test_other_replies_warn_after_publication(tmp_path, capsys, opener, reply):
    store = _team(tmp_path)
    first = store.send(sender='lead', recipient='alpha', kind=opener, body='request',
                       meta={'request_id': 'other-request'})
    damaged = store.send(sender='lead', recipient='alpha', body='damaged')
    (store.messages_dir / f'{damaged.id}.json').write_text('{broken', encoding='utf-8')
    capsys.readouterr()
    meta = {'request_id': 'other-request', 'in_reply_to': first.id}
    if reply == 'review-result':
        meta['status'] = 'needs-info'
    sent = store.send(sender='alpha', recipient='lead', kind=reply, body='answer', meta=meta)
    assert (store.messages_dir / f'{sent.id}.json').exists()
    warning = capsys.readouterr().err
    assert len(warning.splitlines()) == 1 and f'{damaged.id}.json' in warning and 'prune --invalid' in warning


def test_tagged_repeat_reports_ambiguity_before_damage(tmp_path):
    store = _team(tmp_path)
    meta = {'request_id': 'tagged', 'work_item': 'item', 'stage': 'build'}
    store.send(sender='lead', recipient='alpha', kind='task', body='task', meta=meta)
    damaged = store.send(sender='lead', recipient='alpha', body='damaged')
    (store.messages_dir / f'{damaged.id}.json').write_text('{broken', encoding='utf-8')
    before = {p.name for p in store.messages_dir.glob('*.json')}
    with pytest.raises(ValueError) as error:
        store.send(sender='lead', recipient='alpha', kind='task', body='task', meta=meta)
    assert 'ambiguous work openers' in str(error.value)
    assert {p.name for p in store.messages_dir.glob('*.json')} == before


def test_cli_reply_warns_once_and_names_all_damaged_files(tmp_path, capsys):
    store, task = _scenario(tmp_path)
    damaged = [p.name for p in store.messages_dir.glob('*.json') if p.read_text(encoding='utf-8') == '{broken']
    code, _, err = _cli(capsys, store.root, 'reply', '--from', 'alpha', '--to-id', task.id,
                        '--kind', 'task-response', '--meta', 'status=accepted', '-m', 'answer')
    assert code == 0 and len(err.splitlines()) == 1 and 'prune --invalid' in err
    assert all(name in err for name in damaged)


def test_replacement_refusal_prune_and_retry(tmp_path, capsys):
    from test_1069_tagged_reask import _tags, _task

    store = _team(tmp_path)
    assert _task(capsys, store, 'old-task', tags=_tags(item='item'))[0] == 0
    damaged = store.send(sender='lead', recipient='alpha', body='damaged')
    path = store.messages_dir / f'{damaged.id}.json'
    path.write_text('{broken', encoding='utf-8')
    before = {p.name for p in store.messages_dir.glob('*.json')}
    order_before = store._read_message_publication_order()['append_sequence']
    args = ('task', '--from', 'lead', '--to', 'alpha', '--meta', 'request_id=new-request',
            *_tags(item='item', supersedes='old-task'), '-m', 'replacement')

    code, out, err = _cli(capsys, store.root, *args)
    assert code != 0 and path.name in out + err
    assert err.index('agenttalk barrier bump') < err.index('run agenttalk prune --invalid')
    assert {p.name for p in store.messages_dir.glob('*.json')} == before
    assert store._read_message_publication_order()['append_sequence'] == order_before
    assert _cli(capsys, store.root, 'barrier', 'bump', '--from', 'lead')[0] == 0
    assert _cli(capsys, store.root, 'prune', '--invalid')[0] == 0
    assert _cli(capsys, store.root, *args)[0] == 0
    sent = [m for m in store.valid_messages() if m.meta.get('request_id') == 'new-request']
    assert len(sent) == 1 and sent[0].meta['supersedes'] == 'old-task'
    assert store._read_message_publication_order()['append_sequence'] == order_before + 2  # marker and replacement


def test_equal_timestamp_damage_is_not_newer_than_request(tmp_path):
    from agenttalk.store import _damaged_after_opener

    store = _team(tmp_path)
    first = store.send(sender='lead', recipient='alpha', kind='task', body='task',
                       meta={'request_id': 'old-task'})
    suffix = 'zzzz' if first.id[-4:] != 'zzzz' else 'yyyy'
    damaged = store.messages_dir / f'{first.id[:-4]}{suffix}.json'
    damaged.write_text('{broken', encoding='utf-8')
    assert _damaged_after_opener(store.valid_messages(), 'old-task', 'lead')[0] == []


def test_replacement_ignores_damage_older_than_target_with_same_number(tmp_path):
    store = _team(tmp_path)
    store.send(sender='lead', recipient='alpha', kind='question', body='earlier',
               meta={'request_id': 'old-task'})
    damaged = store.send(sender='lead', recipient='alpha', body='damaged')
    store.send(sender='lead', recipient='alpha', kind='task', body='target',
               meta={'request_id': 'old-task', 'work_item': 'item', 'stage': 'build'})
    (store.messages_dir / f'{damaged.id}.json').write_text('{broken', encoding='utf-8')
    replacement = store.send(sender='lead', recipient='alpha', kind='task', body='replacement',
                             meta={'request_id': 'new-request', 'supersedes': 'old-task',
                                   'work_item': 'item', 'stage': 'build'})
    assert (store.messages_dir / f'{replacement.id}.json').exists()


@pytest.mark.parametrize('broadcast', [False, True])
def test_repeat_ignores_damage_older_than_repeated_order(tmp_path, broadcast):
    store = _team(tmp_path)
    store.send(sender='lead', recipient='beta', kind='question', body='earlier',
               meta={'request_id': 'tk-first'})
    damaged = store.send(sender='lead', recipient='alpha', body='damaged')
    _open(store, 'task', broadcast)
    (store.messages_dir / f'{damaged.id}.json').write_text('{broken', encoding='utf-8')
    sent = _open(store, 'task', broadcast)
    assert (store.messages_dir / f'{sent.id}.json').exists()
