"""The wrapper recovers its proof warning and retries a notice during the same run."""

import hashlib
import json

from agenttalk.wrapper import draft_proof, loop
from agenttalk.wrapper.health import WrapperHealthWriter
from test_1076_snapshot_proof import AGENT, GOOD, Journey


def test_health_warning_clears_only_after_later_draft_is_proven(tmp_path, monkeypatch):
    journey = Journey(tmp_path)
    for number in range(3):
        journey.send('message', f'tk-health-{number}')
    health = WrapperHealthWriter(journey.store, AGENT, 'test', mode='wrapper-loop', min_interval=0)
    original = draft_proof._atomic_write_text
    failed = []
    health_at_start = []

    def fail_marker_then_proof(path, *args, **kwargs):
        if path.parent.name.endswith('.turns') and not failed:
            failed.append('marker')
            raise OSError('marker unavailable')
        if path == journey.proof and failed == ['marker']:
            failed.append('proof')
            raise OSError('proof unavailable')
        return original(path, *args, **kwargs)

    def drive(_record):
        if health_at_start:
            data = json.loads(journey.store.health_path(AGENT).read_text(encoding='utf-8'))
            assert 'draft_proof_marker_unavailable' in data['warnings']
        health_at_start.append(True)
        journey.write(f'answer {len(health_at_start)}')
        return True

    monkeypatch.setattr(draft_proof, '_atomic_write_text', fail_marker_then_proof)
    loop.run_loop(journey.store, AGENT, drive, clock=journey.clock.now, now_iso=journey.clock.iso,
                  sleep=journey.clock.sleep, max_polls=5, max_turns=3, usage_limit_park=False,
                  on_health_idle=health.idle)
    assert health_at_start == [True, True, True] and failed == ['marker', 'proof']
    data = json.loads(journey.store.health_path(AGENT).read_text(encoding='utf-8'))
    assert 'draft_proof_marker_unavailable' not in data['warnings']
    digest = hashlib.sha256(b'answer 3').hexdigest()
    assert draft_proof.offerable(journey.store, AGENT, journey.live, digest)


def test_notice_retry_on_later_scan_in_same_wrapper_run(tmp_path, monkeypatch):
    journey = Journey(tmp_path)
    journey.status(GOOD)
    journey.send('message', 'tk-notice-1')
    journey.send('message', 'tk-notice-2')
    original = journey.store.send_operation
    attempts = []
    seen_during_second_turn = []
    turns = []

    def fail_first_notice(*args, **kwargs):
        if kwargs.get('subject') == 'damaged draft proof':
            attempts.append(True)
            if len(attempts) == 1:
                raise OSError('temporarily unavailable')
        return original(*args, **kwargs)

    def drive(_record):
        turns.append(True)
        if len(turns) == 1:
            journey.proof.write_bytes(b'{broken')
            journey.write('new answer')
        else:
            seen_during_second_turn.extend(m for m in journey.store.messages_for('lead')
                                           if m.subject == 'damaged draft proof')
        return True

    monkeypatch.setattr(journey.store, 'send_operation', fail_first_notice)
    loop.run_loop(journey.store, AGENT, drive, clock=journey.clock.now, now_iso=journey.clock.iso,
                  sleep=journey.clock.sleep, max_polls=5, max_turns=2, usage_limit_park=False)
    assert len(turns) == 2 and len(attempts) == 2
    assert len(seen_during_second_turn) == 1
    assert len([m for m in journey.store.messages_for('lead') if m.subject == 'damaged draft proof']) == 1
