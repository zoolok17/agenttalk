"""Regressions for the maintainer's draft-proof recovery decisions."""

import hashlib
import json
from unittest import mock

import pytest

from agenttalk.wrapper import draft_proof, unsent_drafts
from test_1076_snapshot_proof import AGENT, GOOD, Journey, _close_task_for_notice_test


def test_turn_runs_when_marker_directory_is_a_file(tmp_path):
    journey = Journey(tmp_path)
    marker_dir = journey.proof.with_suffix('.turns')
    marker_dir.rmdir()
    marker_dir.write_text('blocked', encoding='utf-8')
    called = []

    def drive(_record):
        called.append(True)
        journey.write('new answer')
        return True

    result = draft_proof.proving(journey.store, AGENT, drive)({'id': 'turn'})
    assert result is True and called == [True]
    digest = hashlib.sha256(b'new answer').hexdigest()
    assert not draft_proof.offerable(journey.store, AGENT, journey.live, digest)


def test_failed_marker_contaminates_an_already_running_turn(tmp_path):
    journey = Journey(tmp_path)
    real_write = draft_proof._atomic_write_text

    def fail_marker(path, *args, **kwargs):
        if path.parent.name.endswith('.turns'):
            raise OSError('marker unavailable')
        return real_write(path, *args, **kwargs)

    def outer(_record):
        def inner(_record):
            journey.write('refused bytes')
            return True

        with mock.patch.object(draft_proof, '_atomic_write_text', fail_marker):
            draft_proof.proving(journey.store, AGENT, inner)({'id': 'inner'})
        return True

    draft_proof.proving(journey.store, AGENT, outer)({'id': 'outer'})
    digest = hashlib.sha256(b'refused bytes').hexdigest()
    assert not draft_proof.offerable(journey.store, AGENT, journey.live, digest)


def test_failed_marker_warning_reaches_health(tmp_path):
    journey = Journey(tmp_path)
    marker_dir = journey.proof.with_suffix('.turns')
    marker_dir.rmdir()
    marker_dir.write_text('blocked', encoding='utf-8')
    journey.send('message', 'tk-health')
    from agenttalk.wrapper import loop
    from agenttalk.wrapper.health import WrapperHealthWriter

    health = WrapperHealthWriter(journey.store, AGENT, 'test', mode='wrapper-loop', min_interval=0)

    loop.run_loop(journey.store, AGENT, lambda _: True, clock=journey.clock.now,
                  now_iso=journey.clock.iso, sleep=journey.clock.sleep, max_polls=1,
                  max_turns=1, usage_limit_park=False, on_health_idle=health.idle)
    data = json.loads(journey.store.health_path(AGENT).read_text(encoding='utf-8'))
    assert 'draft_proof_marker_unavailable' in data['warnings']


def test_turn_started_during_unmarked_turn_cannot_prove(tmp_path):
    journey = Journey(tmp_path)
    original = draft_proof._atomic_write_text
    failed = []

    def fail_first_marker(path, *args, **kwargs):
        if path.parent.name.endswith('.turns') and not failed:
            failed.append(True)
            raise OSError('marker unavailable')
        return original(path, *args, **kwargs)

    def inner(_record):
        journey.write('overlapping answer')
        return True

    def outer(_record):
        return draft_proof.proving(journey.store, AGENT, inner)({'id': 'inner'})

    with mock.patch.object(draft_proof, '_atomic_write_text', fail_first_marker):
        draft_proof.proving(journey.store, AGENT, outer)({'id': 'outer'})
    digest = hashlib.sha256(b'overlapping answer').hexdigest()
    assert not draft_proof.offerable(journey.store, AGENT, journey.live, digest)


def test_damaged_proof_is_preserved_and_later_answer_proven(tmp_path):
    journey = Journey(tmp_path)
    journey.status(GOOD)
    journey.proof.write_bytes(b'{broken')
    journey.status('next good answer')
    assert draft_proof.read(journey.store, AGENT) is not None
    assert any(p.read_bytes() == b'{broken' for p in journey.proof.parent.glob('*.bad'))
    journey.offered(journey.next(), 'next good answer')
    assert len([m for m in journey.store.messages_for('lead') if 'proof' in m.subject.lower()]) == 1


def test_damaged_proof_notice_is_retried_without_duplicates(tmp_path):
    journey = Journey(tmp_path)
    journey.status(GOOD)
    journey.proof.write_bytes(b'{broken')
    original_send = journey.store.send

    def send(*args, **kwargs):
        if kwargs.get('subject') == 'damaged draft proof':
            raise OSError('temporarily unavailable')
        return original_send(*args, **kwargs)

    with mock.patch.object(journey.store, 'send', send):
        journey.status('first good answer')
    journey.status('second good answer')
    journey.status('third good answer')
    assert len([m for m in journey.store.messages_for('lead') if m.subject == 'damaged draft proof']) == 1


@pytest.mark.parametrize('closure', ['closed', 'rescinded', 'superseded'])
def test_unproven_draft_for_closed_task_is_silent(tmp_path, closure):
    from test_1076_snapshot_proof import _TaggedJourney

    journey = _TaggedJourney(tmp_path) if closure == 'superseded' else Journey(tmp_path)
    journey.write('old draft')
    _close_task_for_notice_test(journey, closure)
    assert unsent_drafts.notify_unknown(journey.store, AGENT, journey.live)
    assert not [m for m in journey.store.messages_for('lead') if m.subject == 'stray reply draft notice']


def test_notice_survives_interruption_before_publication(tmp_path, monkeypatch):
    journey = Journey(tmp_path)
    journey.status(GOOD)
    journey.proof.write_bytes(b'{broken')
    original = journey.store.send_operation
    monkeypatch.setattr(journey.store, 'send_operation', mock.Mock(side_effect=OSError('interrupted')))
    draft_proof.record(journey.store, AGENT, {})
    assert any(p.read_bytes() == b'{broken' for p in journey.proof.parent.glob('*.bad'))
    monkeypatch.setattr(journey.store, 'send_operation', original)
    draft_proof.notify_pending(journey.store, AGENT)
    assert len([m for m in journey.store.messages_for('lead') if m.subject == 'damaged draft proof']) == 1


def test_notice_after_publication_interruption_is_not_duplicated(tmp_path, monkeypatch):
    journey = Journey(tmp_path)
    journey.status(GOOD)
    journey.proof.write_bytes(b'{broken')
    original = journey.store.send_operation

    def sent_then_interrupted(*args, **kwargs):
        original(*args, **kwargs)
        raise OSError('interrupted after publication')

    monkeypatch.setattr(journey.store, 'send_operation', sent_then_interrupted)
    draft_proof.record(journey.store, AGENT, {})
    monkeypatch.setattr(journey.store, 'send_operation', original)
    draft_proof.notify_pending(journey.store, AGENT)
    assert len([m for m in journey.store.messages_for('lead') if m.subject == 'damaged draft proof']) == 1


def test_notice_recovered_on_restart_after_proof_write_interruption(tmp_path, monkeypatch):
    from agenttalk.wrapper import loop

    journey = Journey(tmp_path)
    journey.status(GOOD)
    journey.proof.write_bytes(b'{broken')
    real_write = draft_proof._atomic_write_text

    def interrupted(path, *args, **kwargs):
        if path == journey.proof:
            raise OSError('interrupted before proof write')
        return real_write(path, *args, **kwargs)

    with monkeypatch.context() as patcher:
        patcher.setattr(draft_proof, '_atomic_write_text', interrupted)
        with pytest.raises(OSError):
            draft_proof.record(journey.store, AGENT, {})
    assert any(p.read_bytes() == b'{broken' for p in journey.proof.parent.glob('*.bad'))
    loop.run_loop(journey.store, AGENT, lambda _: True, max_polls=0)
    assert len([m for m in journey.store.messages_for('lead') if m.subject == 'damaged draft proof']) == 1


def test_concurrent_notice_retries_publish_once(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    journey = Journey(tmp_path)
    journey.status(GOOD)
    journey.proof.write_bytes(b'{broken')
    with monkeypatch.context() as patcher:
        patcher.setattr(journey.store, 'send_operation', mock.Mock(side_effect=OSError('offline')))
        draft_proof.record(journey.store, AGENT, {})
    barrier = Barrier(2)
    original = journey.store.send_operation

    def synchronized(*args, **kwargs):
        barrier.wait(timeout=15)
        return original(*args, **kwargs)

    with monkeypatch.context() as patcher:
        patcher.setattr(journey.store, 'send_operation', synchronized)
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda _: draft_proof.notify_pending(journey.store, AGENT), range(2)))
    assert len([m for m in journey.store.messages_for('lead') if m.subject == 'damaged draft proof']) == 1


def test_notice_not_duplicated_when_publication_record_write_fails(tmp_path, monkeypatch):
    import agenttalk.store as store_module

    journey = Journey(tmp_path)
    journey.status(GOOD)
    journey.proof.write_bytes(b'{broken')
    original = store_module._atomic_write_text
    interrupted_writes = []

    def interrupted(path, text, *args, **kwargs):
        if path.parent.name == 'operation-intents' and json.loads(text).get('state') == 'published':
            interrupted_writes.append(path)
            raise OSError('interrupted after message publication')
        return original(path, text, *args, **kwargs)

    with monkeypatch.context() as patcher:
        patcher.setattr(store_module, '_atomic_write_text', interrupted)
        draft_proof.record(journey.store, AGENT, {})
    assert interrupted_writes
    draft_proof.notify_pending(journey.store, AGENT)
    assert len([m for m in journey.store.messages_for('lead') if m.subject == 'damaged draft proof']) == 1


def test_pending_notice_keeps_recipient_after_send_interruption(tmp_path, monkeypatch):
    journey = Journey(tmp_path)
    journey.status(GOOD)
    journey.proof.write_bytes(b'{broken')
    original = journey.store.send
    with monkeypatch.context() as patcher:
        patcher.setattr(journey.store, 'send', mock.Mock(side_effect=OSError('before publication')))
        draft_proof.record(journey.store, AGENT, {})
    monkeypatch.setattr(journey.store, 'send', original)
    monkeypatch.setattr(journey.store, 'operator_facing', lambda: AGENT)
    draft_proof.notify_pending(journey.store, AGENT)
    assert len([m for m in journey.store.messages_for('lead') if m.subject == 'damaged draft proof']) == 1


def test_unrelated_damaged_message_does_not_block_proof_notice(tmp_path):
    journey = Journey(tmp_path)
    journey.status(GOOD)
    other = journey.store.send(sender='lead', recipient=AGENT, body='unrelated')
    (journey.store.messages_dir / (other.id + '.json')).write_text('{broken', encoding='utf-8')
    journey.proof.write_bytes(b'{broken')
    draft_proof.record(journey.store, AGENT, {})
    assert len([m for m in journey.store.messages_for('lead') if m.subject == 'damaged draft proof']) == 1


@pytest.mark.parametrize('raw', [
    b'{broken',
    b'{"schema_version":2,"agent":"beta","proofs":{}}',
    b'{"schema_version":1,"agent":"other","proofs":{}}',
    b'{"schema_version":1,"agent":"beta","proofs":{"bad-name":"abc"}}',
    b'{"schema_version":1,"agent":"beta","proofs":{"20261215-000000-000000-AbCd.md":"bad"}}',
])
def test_each_readable_damaged_proof_is_retained_and_replaced(tmp_path, raw):
    journey = Journey(tmp_path)
    journey.status(GOOD)
    journey.proof.write_bytes(raw)
    draft_proof.record(journey.store, AGENT, {})
    assert draft_proof.read(journey.store, AGENT) is not None
    assert [p.read_bytes() for p in journey.proof.parent.glob('*.bad')] == [raw]
    assert len([m for m in journey.store.messages_for('lead') if m.subject == 'damaged draft proof']) == 1


def test_notice_waits_for_lead_without_blocking_new_proofs(tmp_path, monkeypatch):
    journey = Journey(tmp_path)
    journey.status(GOOD)
    journey.proof.write_bytes(b'{broken')
    with monkeypatch.context() as patcher:
        patcher.setattr(journey.store, 'operator_facing', lambda: None)
        patcher.setattr(journey.store, 'sole_lead', lambda: None)
        draft_proof.record(journey.store, AGENT, {})
    assert draft_proof.read(journey.store, AGENT) is not None
    draft_proof.notify_pending(journey.store, AGENT)
    assert len([m for m in journey.store.messages_for('lead') if m.subject == 'damaged draft proof']) == 1


def test_unexpected_notice_error_keeps_turn_and_allows_later_retry(tmp_path, monkeypatch):
    journey = Journey(tmp_path)
    journey.status(GOOD)
    journey.proof.write_bytes(b'{broken')
    with monkeypatch.context() as patcher:
        patcher.setattr(journey.store, 'send_operation', mock.Mock(side_effect=RuntimeError('temporary failure')))
        draft_proof.record(journey.store, AGENT, {})
    assert draft_proof.read(journey.store, AGENT) is not None
    draft_proof.notify_pending(journey.store, AGENT)
    assert len([m for m in journey.store.messages_for('lead') if m.subject == 'damaged draft proof']) == 1
