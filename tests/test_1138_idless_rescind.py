"""Doctor identifies valid rescinds without a request number."""

import json

from agenttalk import cli, doctor, signing
from test_1069_tagged_reask import _cli, _team
from test_1104_rescinded_resend import _send


def test_doctor_names_valid_idless_rescind(tmp_path):
    team = _team(tmp_path)
    _send(team)
    rescind = _send(team, 'rescind')
    path = team.messages_dir / f'{rescind.id}.json'
    raw = json.loads(path.read_text(encoding='utf-8'))
    del raw['meta']['request_id']
    path.write_text(json.dumps(raw), encoding='utf-8')
    check = doctor._check_store_hygiene(team)
    assert check.data['idless_rescinds'] == [path.name]
    assert check.status == 'warn' and path.name in check.details
    assert check.data['invalid'] == 0
    assert path.name not in [entry[0].name for entry in team.list_invalid_message_paths()]


def _remove_request_id(team, message):
    path = team.messages_dir / f'{message.id}.json'
    raw = json.loads(path.read_text(encoding='utf-8'))
    del raw['meta']['request_id']
    path.write_text(json.dumps(raw), encoding='utf-8')
    return path


def test_prune_leaves_valid_idless_rescind_and_doctor_json_is_additive(tmp_path, capsys):
    team = _team(tmp_path)
    _send(team)
    path = _remove_request_id(team, _send(team, 'rescind'))
    for extra in (['--dry-run'], []):
        code, out, err = _cli(capsys, team.root, 'prune', '--invalid', *extra)
        assert code == 0 and 'nothing to prune' in out and not err
        assert path.exists()
    check = doctor._check_store_hygiene(team)
    report = doctor.Report(agenttalk_version='x', python_version='x', project_root=str(tmp_path), checks=[check])
    saved = report.to_dict()['checks'][0]
    assert saved['status'] == 'warn' and saved['data'] == {
        'invalid': 0, 'quarantined': 0, 'idless_rescinds': [path.name]}
    assert path.name in saved['details'] and 'inspect' in saved['fix']
    cli._render_doctor_human(report)
    text = capsys.readouterr().out
    assert path.name in text and 'inspect' in text


def test_invalid_and_quarantined_counts_stay_separate(tmp_path):
    team = _team(tmp_path)
    _send(team)
    path = _remove_request_id(team, _send(team, 'rescind'))
    invalid = team.messages_dir / 'nonplain-é.json'
    invalid.write_text('{bad', encoding='utf-8')
    team.quarantine_invalid()
    invalid.write_text('{bad again', encoding='utf-8')
    check = doctor._check_store_hygiene(team)
    assert check.status == 'warn'
    assert check.data == {'invalid': 1, 'quarantined': 1, 'idless_rescinds': [path.name]}
    assert path.name in check.details and invalid.name in check.details
    assert '--dry-run' in check.fix and 'valid rescind' in check.fix
    assert path.exists()


def test_signed_tampering_stays_invalid_not_idless(tmp_path, monkeypatch):
    monkeypatch.setenv('AGENTTALK_HMAC_KEY_FILE', str(tmp_path / 'signing.key'))
    team = _team(tmp_path)
    signing.init_key(team.project_id())
    _send(team)
    path = _remove_request_id(team, _send(team, 'rescind'))
    check = doctor._check_store_hygiene(team)
    assert check.data['idless_rescinds'] == [] and check.data['invalid'] == 1
    assert path in [item[0] for item in team.list_invalid_message_paths()]
    assert path.name in check.details


def test_valid_other_kind_without_id_does_not_warn(tmp_path):
    team = _team(tmp_path)
    _remove_request_id(team, _send(team, 'note'))
    check = doctor._check_store_hygiene(team)
    assert check.status == 'ok' and check.data['idless_rescinds'] == []


def test_valid_identified_rescind_does_not_warn(tmp_path):
    team = _team(tmp_path)
    _send(team)
    _send(team, 'rescind')
    check = doctor._check_store_hygiene(team)
    assert check.status == 'ok'
    assert check.data == {'invalid': 0, 'quarantined': 0, 'idless_rescinds': []}


def test_unavailable_signing_key_does_not_trust_idless(tmp_path, monkeypatch):
    monkeypatch.setenv('AGENTTALK_HMAC_KEY_FILE', str(tmp_path / 'signing.key'))
    team = _team(tmp_path)
    signing.init_key(team.project_id())
    _send(team)
    _remove_request_id(team, _send(team, 'rescind'))
    def missing_key(*args, **kwargs):
        raise OSError('injected key read failure')
    monkeypatch.setattr(signing, 'load_key', missing_key)
    check = doctor._check_store_hygiene(team)
    assert check.data['idless_rescinds'] == [] and check.data['invalid'] >= 1
