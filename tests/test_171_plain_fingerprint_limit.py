import json
import os

import pytest

from agenttalk.wrapper import loop, obligations
from test_1069_tagged_reask import _team
from test_1102_ambiguous_send import _intercept_pending


def test_plain_send_hook_misses_same_fingerprint_rewrite_until_next_send(tmp_path, monkeypatch):
    """Pin the documented external-edit limit and the next fresh snapshot."""
    store = _team(tmp_path)
    old = store.send(sender='lead', recipient='alpha', body='before', meta={'request_id': 'tk-other'})
    gate = obligations.DetectionCommitGate(store, 'alpha', obligations.PolicySnapshot.inactive('alpha'), fence='test')
    loop.run_loop(store, 'alpha', lambda rec: True, max_polls=1, commit_gate=gate)
    path = store.messages_dir / f'{old.id}.json'
    observed = []
    index = obligations.DetectionCommitGate._index_messages

    def capture(self, messages, **kwargs):
        observed.append({m.id: m.body for m in messages})
        return index(self, messages, **kwargs)

    def gap(_pending):
        before = path.stat()
        content = path.read_bytes()
        changed = content.replace(b'before', b'after!').replace(b'tk-other', b'tk-focus')
        assert content != changed and len(content) == len(changed)
        path.write_bytes(changed)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        after = path.stat()
        if not all(getattr(before, f) == getattr(after, f)
                   for f in ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns')):
            pytest.skip("filesystem detects this rewrite in its fingerprint")

    monkeypatch.setattr(obligations.DetectionCommitGate, '_index_messages', capture)
    _intercept_pending(monkeypatch, store, gap)
    store.send(sender='lead', recipient='alpha', body='new')
    assert observed[-1][old.id] == 'before'
    assert next(m.body for m in store.valid_messages() if m.id == old.id) == 'after!'
    store.send(sender='lead', recipient='alpha', body='next send')
    assert observed[-1][old.id] == 'after!'
    assert json.loads(gate.path.read_text(encoding='utf-8'))['messages'][old.id]['request_id'] == 'tk-other'
