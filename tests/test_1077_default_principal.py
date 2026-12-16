"""Regression tests for the gateway task's default Windows principal (#1077)."""

import csv
import ctypes
import dataclasses
import os
import subprocess
from types import SimpleNamespace
from unittest import mock

import pytest

from agenttalk import ovh_gateway_service as service
from test_ovh_gateway_service import FakeCommands, _DEFAULT_LEDGER


def _current_account():
    result = subprocess.run(  # noqa: S603
        ["whoami.exe"], capture_output=True, text=True, check=True, timeout=60
    )
    name = result.stdout.strip()
    assert "\\" in name, "whoami did not return a qualified account"
    return name


def _current_sid():
    result = subprocess.run(  # noqa: S603
        ["whoami.exe", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True, check=True, timeout=60
    )
    row = next(csv.reader(result.stdout.splitlines()))
    assert len(row) >= 2 and row[1].startswith("S-1-"), "whoami did not return a SID"
    return row[1]

def _environment_for_current_account(monkeypatch, *, domain_present):
    current = _current_account()
    domain, user = current.rsplit("\\", 1)
    monkeypatch.setenv("USERNAME", user)
    if domain_present:
        monkeypatch.setenv("USERDOMAIN", domain)
    else:
        monkeypatch.delenv("USERDOMAIN", raising=False)
    return current


@pytest.mark.skipif(os.name != "nt", reason="Windows account SID lookup")
def test_t1_missing_userdomain_default_principal_resolves_to_current_sid(tmp_path, monkeypatch):
    _environment_for_current_account(monkeypatch, domain_present=False)
    current_sid = _current_sid()
    identity = service.expected_task_identity(tmp_path, ledger=_DEFAULT_LEDGER)
    actual_sid = service._resolve_principal_sid(identity.principal)
    assert bool(actual_sid is not None and actual_sid == current_sid), "default is not the current account SID"


@pytest.mark.skipif(os.name != "nt", reason="Windows account SID lookup")
def test_t2_present_userdomain_default_principal_resolves_to_current_sid(tmp_path, monkeypatch):
    _environment_for_current_account(monkeypatch, domain_present=True)
    current_sid = _current_sid()
    identity = service.expected_task_identity(tmp_path, ledger=_DEFAULT_LEDGER)
    actual_sid = service._resolve_principal_sid(identity.principal)
    assert bool(actual_sid is not None and actual_sid == current_sid), "default is not the current account SID"


@pytest.mark.skipif(os.name != "nt", reason="dot-free default is the Windows contract")
def test_t3_missing_userdomain_does_not_use_dot_principal(tmp_path, monkeypatch):
    monkeypatch.delenv("USERDOMAIN", raising=False)
    monkeypatch.setenv("USERNAME", "sample-user")
    monkeypatch.setenv("COMPUTERNAME", "sample-computer")
    identity = service.expected_task_identity(tmp_path, ledger=_DEFAULT_LEDGER)
    assert not identity.principal.startswith(".\\"), "default principal uses the dot account prefix"
    assert bool(identity.principal.strip()), "default principal is empty"


@pytest.mark.skipif(os.name != "nt", reason="Windows account SID lookup")
def test_t4_own_registration_matches_without_userdomain(tmp_path, monkeypatch):
    _environment_for_current_account(monkeypatch, domain_present=False)
    current_sid = _current_sid()
    expected = service.expected_task_identity(tmp_path, ledger=_DEFAULT_LEDGER)
    registered = dataclasses.replace(expected, principal=current_sid)
    xml = service.render_task_xml(registered)
    commands = FakeCommands()
    assert service._registration_matches(commands, xml, registered), "current-account fixture is invalid"
    assert service._registration_matches(commands, xml, expected), "own registration was treated as foreign"


class _OSView:
    """Override the service's platform check without changing pathlib's host OS."""

    def __init__(self, name):
        self.name = name

    def __getattr__(self, key):
        return getattr(os, key)


def _default_with_missing_domain(tmp_path, monkeypatch, platform):
    monkeypatch.setenv("USERNAME", "sample-user")
    monkeypatch.delenv("USERDOMAIN", raising=False)
    monkeypatch.setattr(service, "os", _OSView(platform))
    return service.expected_task_identity(tmp_path, ledger=_DEFAULT_LEDGER).principal


def test_l1_secur32_load_error_falls_back_to_bare_username(tmp_path, monkeypatch):
    def fail_load(*_args, **_kwargs):
        raise OSError("injected DLL load failure")

    monkeypatch.setattr(ctypes, "WinDLL", fail_load, raising=False)
    assert _default_with_missing_domain(tmp_path, monkeypatch, "nt") == "sample-user"


def test_l2_missing_username_entrypoint_falls_back_to_bare_username(tmp_path, monkeypatch):
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_args, **_kwargs: object(), raising=False)
    assert _default_with_missing_domain(tmp_path, monkeypatch, "nt") == "sample-user"


def test_l3_failed_username_call_falls_back_to_bare_username(tmp_path, monkeypatch):
    entrypoint = mock.Mock(return_value=False)
    library = SimpleNamespace(GetUserNameExW=entrypoint)
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_args, **_kwargs: library, raising=False)
    assert _default_with_missing_domain(tmp_path, monkeypatch, "nt") == "sample-user"
    assert entrypoint.called, "the injected failed Windows call was not reached"


def test_l4_non_windows_missing_domain_keeps_dot_qualified_username(tmp_path, monkeypatch):
    assert _default_with_missing_domain(tmp_path, monkeypatch, "posix") == ".\\sample-user"
