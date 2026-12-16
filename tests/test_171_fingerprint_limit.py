import os

import pytest

from agenttalk.store import Store
from test_1069_tagged_reask import _team
from test_1102_ambiguous_send import _intercept_pending


@pytest.mark.parametrize('kind', ['task', 'review-request'])
def test_same_fingerprint_rewrite_is_missed_by_this_opener_send(tmp_path, monkeypatch, kind):
    """Pin the external-edit limit; the next send takes a fresh snapshot."""
    def outcome(full):
        store = _team(tmp_path / ('full' if full else 'refreshed'))
        old = store.send(sender='lead', recipient='beta', kind=kind, body='work',
                         meta={'request_id': 'tk-other', 'work_item': 'issue-1', 'stage': 'read'})
        path = store.messages_dir / f'{old.id}.json'
        fired = []

        def gap(_pending):
            before = path.stat()
            content = path.read_bytes()
            changed = content.replace(b'tk-other', b'tk-focus')
            assert changed != content and len(changed) == len(content)
            path.write_bytes(changed)
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
            after = path.stat()
            fields = ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns')
            if not all(getattr(before, f) == getattr(after, f) for f in fields):
                pytest.skip("filesystem detects this rewrite in its fingerprint")
            fired.append(True)

        with monkeypatch.context() as patch:
            _intercept_pending(patch, store, gap)
            if full:
                hook = Store._hook_snapshot

                def fresh(self, *args, **kwargs):
                    result = hook(self, *args, **kwargs)
                    if self is store and result is not None and args[2] is None:
                        return self.valid_messages(), result[1], result[2]
                    return result

                patch.setattr(Store, '_hook_snapshot', fresh)
            try:
                store.send(sender='lead', recipient='alpha', kind=kind, body='work',
                           meta={'request_id': 'tk-focus', 'work_item': 'issue-1', 'stage': 'read'})
            except ValueError as exc:
                result = type(exc).__name__
            else:
                result = 'published'
        assert fired == [True]
        if not full:
            seen = []
            hook = Store._hook_snapshot

            def capture(self, *args, **kwargs):
                result = hook(self, *args, **kwargs)
                if self is store and result is not None:
                    seen.extend(m.meta.get('request_id') for m in result[0] if m.id == old.id)
                return result

            with monkeypatch.context() as patch:
                patch.setattr(Store, '_hook_snapshot', capture)
                store.send(sender='lead', recipient='alpha', body='next send')
            assert seen and seen[0] == 'tk-focus'
        return result

    assert outcome(False) == 'published'
    assert outcome(True) == 'AmbiguousOpenersRefused'
