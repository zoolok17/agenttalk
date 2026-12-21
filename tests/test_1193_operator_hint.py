import json

from agenttalk import cli
from agenttalk.store import Store
from agenttalk.wrapper import recv_api
from agenttalk.wrapper.prompt import assemble_turn_prompt


def escalation(tmp_path, capsys):
    store = Store(tmp_path)
    store.init(['lead', 'worker'])
    store.set_operator_facing('lead')
    assert cli.main(['--root', str(tmp_path), 'escalate', '--from', 'worker', '-m', 'Choose', '--quiet']) == 0
    capsys.readouterr()
    return store, recv_api.records(store, 'lead')[0]


def test_sync_operator_hint_text_and_json(tmp_path, capsys):
    store, record = escalation(tmp_path, capsys)
    expected = 'relay operator-answer --to-request ' + record['request_id']
    assert cli.main(['--root', str(store.root), 'sync', '--for', 'lead', '--json']) == 0
    result = json.loads(capsys.readouterr().out)
    assert expected in result['threads'][0]['hint']
    assert expected in result['escalations'][0]['hint']
    assert cli.main(['--root', str(store.root), 'sync', '--for', 'lead']) == 0
    assert expected in capsys.readouterr().out


def test_ungated_operator_prompt_recommends_relay(tmp_path, capsys):
    _, record = escalation(tmp_path, capsys)
    record['reply_draft'] = {'path': str(tmp_path / 'draft.md')}
    prompt = assemble_turn_prompt(record, rules='', seat='lead')
    assert 'relay operator-answer --from lead --to-request ' + record['request_id'] in prompt
    assert 'PREFERRED DRAFT CHANNEL' not in prompt
    assert 'agenttalk reply --from lead' not in prompt


def test_gated_operator_prompt_keeps_fixed_reply(tmp_path, capsys):
    _, record = escalation(tmp_path, capsys)
    record['owed_action'] = {'argv': ['agenttalk', 'reply', '--to-id', record['id'], '--operation-nonce', 'nonce']}
    prompt = assemble_turn_prompt(record, rules='', seat='lead')
    assert 'OWED ACTION TRANSPORT' in prompt
    assert '"--operation-nonce"' in prompt
    assert 'relay operator-answer' not in prompt


def test_ordinary_question_keeps_reply_hint(tmp_path, capsys):
    store = Store(tmp_path)
    store.init(['lead', 'worker'])
    store.send(sender='worker', recipient='lead', kind='question', body='ordinary', meta={'request_id': 'q-1193'})
    record = recv_api.records(store, 'lead')[0]
    prompt = assemble_turn_prompt(record, rules='', seat='lead')
    assert 'agenttalk reply --from lead --to-request q-1193' in prompt
    assert 'relay operator-answer' not in prompt
