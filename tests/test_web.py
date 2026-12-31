"""Tests for the read-only web dashboard (`agenttalk serve`).

The dashboard is the v0.7.0 deliverable; it has a security-sensitive
posture (loopback-only, no auth, render-arbitrary-bodies) so the
tests cover both happy-path rendering AND the refusal semantics.
"""
from __future__ import annotations

import concurrent.futures
import errno
import hashlib
import http.client
import inspect
import json
import re
import shlex
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest
from _http_client import small_body_with_headers  # noqa: F401 -- used by name (see _http_client)

from agenttalk import avatars, intents, knowledge as kn, lesson_context as lc
from agenttalk import onboarding as ob
from agenttalk import signing, web
from agenttalk.store import Store


# --------------------------------------------------------------- helpers

def _make_store(tmp_path: Path) -> Store:
    s = Store(tmp_path)
    s.init(["alpha", "beta"])
    return s


def _serve(store: Store, *, host: str = "127.0.0.1", enable_actions: bool = False):
    """Start the server on an ephemeral port in a daemon thread.

    Returns (server, thread, base_url). Caller is responsible for
    ``server.shutdown(); server.server_close()`` in a finally block.
    """
    return web.serve_in_thread(store, host=host, port=0, enable_actions=enable_actions)


def _refresh_envelopes(server):
    # Advance the worker clock, not wall time, after a fixture changes the bus.
    for snapshot in server.envelope_snapshots.values():
        now = snapshot.clock() + 5
        snapshot.clock = lambda now=now: now
        assert snapshot.refresh()


def _urlopen(target, *, timeout: float = 5.0, _attempts: int = 4, _backoff: float = 0.05):
    """``urllib.request.urlopen`` with a bounded retry on TRANSIENT connection errors.

    Windows CI intermittently aborts the connect/accept against the in-thread
    dashboard server (``ConnectionAbortedError`` / ``ConnectionResetError`` -
    WinError 10053/10054). Depending on where the abort lands, urllib surfaces it
    either as a bare ``ConnectionError`` (raised out of ``getresponse``) or wrapped
    in a ``URLError`` (raised out of ``do_open``), so retry BOTH of those forms.
    An ``HTTPError`` is a real HTTP status response - re-raise it IMMEDIATELY so the
    ``pytest.raises(HTTPError)`` 403/404/405 assertions are unaffected - and any
    OTHER ``URLError`` is a real failure, never retried. Off Windows the transient
    errors are not raised, so this is a transparent pass-through (no behavior change).
    On exhaustion the LAST transient error is re-raised, so a persistent/real failure
    still fails the test (no masking).
    """
    last_exc: BaseException | None = None
    for attempt in range(1, _attempts + 1):
        try:
            return urllib.request.urlopen(target, timeout=timeout)  # noqa: S310  # nosemgrep
        except urllib.error.HTTPError:
            raise  # a status response (403/404/405/...), never a transient abort
        except (ConnectionError, urllib.error.URLError) as exc:
            if isinstance(exc, urllib.error.URLError) and not isinstance(
                getattr(exc, "reason", None), ConnectionError
            ):
                raise  # a non-transient URLError - do not mask it
            last_exc = exc
            if attempt < _attempts:
                time.sleep(_backoff * attempt)
    assert last_exc is not None  # unreachable: the loop only exits here via an except
    raise last_exc


def _get(url: str, *, method: str = "GET", timeout: float = 5.0):
    req = urllib.request.Request(url, method=method)  # noqa: S310  # nosemgrep
    return _urlopen(req, timeout=timeout)


def _raw_abort(base: str, request: bytes) -> None:
    parsed = urllib.parse.urlsplit(base)
    assert parsed.hostname is not None and parsed.port is not None
    sock = socket.create_connection((parsed.hostname, parsed.port), timeout=5)
    try:
        sock.sendall(request)
    finally:
        sock.close()


def _server_error_logged_event(
    srv, monkeypatch: pytest.MonkeyPatch,
) -> threading.Event:
    """An explicit signal for a test expecting the server to log a
    traceback to stderr, in place of polling ``capfd`` for a bounded time
    and hoping the write landed (#304: that bound fired once on a loaded
    CI runner, with the traceback only partly flushed).

    ``BaseServer.handle_error`` (stdlib ``socketserver``) is what actually
    prints the traceback, and - for ``ThreadingHTTPServer`` - it runs
    synchronously on the SAME worker thread that handled the request,
    right after the handler's own exception propagates past it. Wrapping
    this one server instance's bound method (restored automatically by
    ``monkeypatch`` - a test-owned hook, not a production change) to set
    an ``Event`` immediately afterward means the test can wait for "the
    traceback has definitely finished printing" directly, instead of
    guessing how long that might take under load.
    """
    logged = threading.Event()
    real_handle_error = srv.handle_error

    def wrapper(request, client_address):
        try:
            real_handle_error(request, client_address)
        finally:
            logged.set()

    monkeypatch.setattr(srv, "handle_error", wrapper)
    return logged


def test_client_disconnect_mid_response_no_traceback_and_server_survives(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    # #379 round 1: the Host must carry the bound port, or the Host gate answers 403 before the asset handler runs
    # and this test stops covering a disconnect while the asset is being served. Record that the handler was reached.
    reached = threading.Event()

    class _Assets(dict):
        def get(self, key, default=None):
            if key == "console.js":
                reached.set()
            return super().get(key, default)

    monkeypatch.setattr(web, "_STATIC_ASSETS", _Assets(web._STATIC_ASSETS))
    s = _make_store(tmp_path)
    srv, _t, base = _serve(s)
    try:
        _raw_abort(
            base,
            b"GET /static/console.js HTTP/1.1\r\n"
            + f"Host: 127.0.0.1:{srv.server_address[1]}\r\n".encode("ascii")
            + b"Connection: close\r\n\r\n",
        )
        assert reached.wait(5), "the static-asset handler was never reached, so no disconnect was tested"
        with _get(f"{base}/api/status") as resp:
            assert resp.status == 200
    finally:
        srv.shutdown()
        srv.server_close()

    err = capfd.readouterr().err
    assert "Traceback" not in err
    assert "ConnectionAbortedError" not in err
    assert "ConnectionResetError" not in err
    assert "BrokenPipeError" not in err


def test_thread_route_real_error_returns_500_and_logs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    def boom(_store: Store, _rid: str) -> dict | None:
        raise RuntimeError("boom")

    monkeypatch.setattr(web, "build_thread", boom)
    s = _make_store(tmp_path)
    srv, _t, base = _serve(s)
    logged = _server_error_logged_event(srv, monkeypatch)
    try:
        with pytest.raises(urllib.error.HTTPError) as exc:
            _get(f"{base}/api/thread/thread-1")
        assert exc.value.code == 500
        # #304: this used to poll `capfd` for up to 5s and could observe
        # the traceback only partly flushed on a loaded CI runner. Waiting
        # on the server's OWN "I just finished printing it" signal instead
        # removes the guesswork; 15s here is only a safety net against a
        # genuine hang, not the mechanism that makes this pass.
        assert logged.wait(timeout=15.0), "the server's error handler never ran"
    finally:
        srv.shutdown()
        srv.server_close()

    err = capfd.readouterr().err
    assert "RuntimeError: boom" in err


def _inject_scan_failure(store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    """A whole-scan failure must not be mistaken for an empty history."""
    def fail(*args, **kwargs):
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "injected scan failure")

    monkeypatch.setattr(store, "_scan_messages_with_paths", fail)


def test_api_messages_scan_failure_is_not_swallowed_into_empty_list(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression fix (connector comment 4150475058 on #246's final head,
    web.py:993): ``_all_messages`` wrapped its scan+validate call in a broad
    ``except ValueError: return []`` meant only to preserve the pre-#246
    empty-roster contract - but a whole scan can raise a ``ValueError``
    subclass, so the SAME catch also
    silently turned a corrupt store into a successful, EMPTY
    ``/api/messages`` response instead of surfacing the failure.

    Before #246 (master 8066212), ``_all_messages`` called the raw scan
    with NO catch at all, so this propagated all the way to ``do_GET``'s
    generic handler: HTTP 500, traceback to stderr. Pin that exact pre-#246
    shape - NOT a 200 with ``messages: []``.
    """
    s = _make_store(tmp_path)
    s.send(sender="alpha", recipient="beta", body="good message")
    _inject_scan_failure(s, monkeypatch)

    srv, _t, base = _serve(s)
    logged = _server_error_logged_event(srv, monkeypatch)
    try:
        with pytest.raises(urllib.error.HTTPError) as exc:
            _get(f"{base}/api/messages")
        assert exc.value.code == 500
        assert logged.wait(timeout=15.0), "the server's error handler did not finish within 15 seconds"
    finally:
        srv.shutdown()
        srv.server_close()

    assert "injected scan failure" in capfd.readouterr().err


def test_message_detail_routes_scan_failure_is_not_swallowed_into_404(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Same regression, the other two routes that funnel through
    ``_all_messages`` with no catch of their own (``_find_message``): before
    #246 these also 500'd on a corrupt store (no catch anywhere in the
    chain); #246's ``_all_messages`` catch degraded ``_find_message`` to a
    confident "message not found" 404 instead - silently wrong, not just
    silently empty.
    """
    s = _make_store(tmp_path)
    m = s.send(sender="alpha", recipient="beta", body="good message")
    _inject_scan_failure(s, monkeypatch)

    srv, _t, base = _serve(s)
    logged = _server_error_logged_event(srv, monkeypatch)
    try:
        for path in (f"/messages/{m.id}", f"/api/messages/{m.id}"):
            logged.clear()
            with pytest.raises(urllib.error.HTTPError) as exc:
                _get(base + path)
            assert exc.value.code == 500
            assert logged.wait(timeout=15.0), "the server's error handler did not finish within 15 seconds"
            assert "injected scan failure" in capfd.readouterr().err
    finally:
        srv.shutdown()
        srv.server_close()


def test_lead_chat_get_decode_failure_behavior_is_unchanged_by_246(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """NOT part of the #246 regression - confirmed and pinned here so a
    future change notices if this ever changes, rather than assuming:
    ``build_lead_chat`` has its OWN broad ``except Exception`` fail-safe
    catch, present IDENTICALLY before #246 (master 8066212), that already
    degraded ANY failure - including a scan decode error - into a graceful
    ``available: False`` / ``error: "lead_chat_unavailable"`` 200 body.
    #246 did not touch this catch (it only added the new, narrower one
    inside ``_all_messages`` itself, fixed above); lead-chat's degrade-to-200
    is unrelated, pre-existing, deliberate "fail-safe JSON, never a broken
    endpoint" behavior - unaffected by this round's fix.
    """
    s = _make_store(tmp_path)
    s.set_role("alpha", "lead")
    _inject_scan_failure(s, monkeypatch)

    srv, _t, base = _serve(s)
    try:
        with _get(f"{base}/api/lead-chat") as resp:
            assert resp.status == 200
            payload = json.loads(resp.read())
        assert payload.get("error") == "lead_chat_unavailable"
        assert payload.get("messages") == []
    finally:
        srv.shutdown()
        srv.server_close()


def test_error_html_swallows_only_disconnect(tmp_path: Path) -> None:
    handler_cls = web._make_handler([web.RootDescriptor(_make_store(tmp_path), "root")])

    handler = object.__new__(handler_cls)
    handler.close_connection = False

    def disconnect(_status: int, _body: bytes, _csp: str | None = None) -> None:
        raise ConnectionAbortedError()

    handler._send_html = disconnect  # type: ignore[method-assign]
    handler._error_html(500, "internal server error")
    assert handler.close_connection is True

    handler = object.__new__(handler_cls)
    handler.close_connection = False

    def explode(_status: int, _body: bytes, _csp: str | None = None) -> None:
        raise ValueError("render failed")

    handler._send_html = explode  # type: ignore[method-assign]
    with pytest.raises(ValueError, match="render failed"):
        handler._error_html(500, "internal server error")
    assert handler.close_connection is False


def test_client_disconnect_classifier_is_type_and_errno_scoped() -> None:
    class WinDisconnect(OSError):
        pass

    win_abort = WinDisconnect("abort")
    win_abort.winerror = 10053  # type: ignore[attr-defined]

    assert web._is_client_disconnect(ConnectionAbortedError())
    assert web._is_client_disconnect(ConnectionResetError())
    assert web._is_client_disconnect(BrokenPipeError())
    assert web._is_client_disconnect(socket.timeout())
    assert web._is_client_disconnect(OSError(errno.EPIPE, "pipe"))
    assert web._is_client_disconnect(win_abort)

    assert not web._is_client_disconnect(Exception("boom"))
    assert not web._is_client_disconnect(RuntimeError("boom"))
    assert not web._is_client_disconnect(ValueError())
    assert not web._is_client_disconnect(OSError(errno.ENOENT, "missing"))


def test_handle_one_request_swallows_only_disconnects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler_cls = web._make_handler([web.RootDescriptor(_make_store(tmp_path), "root")])

    def disconnect(_self: BaseHTTPRequestHandler) -> None:
        raise ConnectionResetError()

    monkeypatch.setattr(BaseHTTPRequestHandler, "handle_one_request", disconnect)
    handler = object.__new__(handler_cls)
    handler.close_connection = False
    handler.handle_one_request()
    assert handler.close_connection is True

    def explode(_self: BaseHTTPRequestHandler) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(BaseHTTPRequestHandler, "handle_one_request", explode)
    handler = object.__new__(handler_cls)
    handler.close_connection = False
    with pytest.raises(RuntimeError, match="boom"):
        handler.handle_one_request()
    assert handler.close_connection is False


def _session(base: str, *, root: str | None = None) -> dict:
    suffix = f"?root={urllib.parse.quote(root)}" if root else ""
    with _get(f"{base}/api/session{suffix}") as resp:
        assert resp.status == 200
        return json.loads(resp.read())


def _post_intent(base: str, token: str, payload: dict,
                 *, origin: str | None = None, method: str = "POST",
                 root: str | None = None):
    data = json.dumps(payload).encode("utf-8")
    suffix = f"?root={urllib.parse.quote(root)}" if root else ""
    req = urllib.request.Request(  # noqa: S310  # nosemgrep
        f"{base}/api/intent{suffix}", method=method, data=data,
        headers={
            "Content-Type": "application/json",
            "X-CSRF-Token": token,
            "Origin": origin or base,
        })
    return _urlopen(req, timeout=5)


def _raw_post(base: str, target: str, *, host: str, origin: str,
              token: str, payload: dict) -> tuple[int, dict[str, str], bytes]:
    parsed = urllib.parse.urlsplit(base)
    conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5)
    body = json.dumps(payload).encode("utf-8")
    try:
        conn.request(
            "POST",
            target,
            body=body,
            headers={
                "Host": host,
                "Origin": origin,
                "Content-Type": "application/json",
                "X-CSRF-Token": token,
                "Content-Length": str(len(body)),
            },
        )
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, dict(resp.getheaders()), data
    finally:
        conn.close()


# --------------------------------------------------------------- routing


def test_root_serves_team_console_shell(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    s.send(sender="alpha", recipient="beta", body="hello world")
    srv, _t, base = _serve(s)
    try:
        with _get(f"{base}/") as resp:
            assert resp.status == 200
            assert resp.headers["Content-Type"].startswith("text/html")
            assert resp.headers["Content-Security-Policy"] == _DASH_CSP
            body = resp.read().decode("utf-8")
        assert 'id="topbar"' in body
        assert "/static/console.css" in body
        assert "/static/console.js" in body
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_status_returns_json(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    srv, _t, base = _serve(s)
    try:
        with _get(f"{base}/api/status") as resp:
            assert resp.status == 200
            payload = json.loads(resp.read())
        assert payload["project_root"] == str(s.root)
        assert payload["project_id"] == s.project_id()
        assert payload["signing_enforced"] is False
        assert payload["agents"] == ["alpha", "beta"]
        assert payload["invalid_messages"] == []
        assert "agenttalk_version" in payload
        # 0.58.x (P2): per-agent health is keyed by the exact roster, and the
        # signing-key inspection is surfaced as hmac_key.
        assert "agent_health" in payload
        assert set(payload["agent_health"]) == set(payload["agents"])
        assert "hmac_key" in payload
    finally:
        srv.shutdown()
        srv.server_close()


def test_dashboard_rejects_non_loopback_host_on_bound_port(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    srv, _thread, base = _serve(store, enable_actions=True)
    parsed = urllib.parse.urlsplit(base)
    assert parsed.hostname is not None and parsed.port is not None
    conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5)
    try:
        conn.putrequest("GET", "/api/session", skip_host=True)
        conn.putheader("Host", f"evil.example:{parsed.port}")
        conn.putheader("Origin", f"http://evil.example:{parsed.port}")
        conn.endheaders()
        response = conn.getresponse()
        response.read()
        assert response.status == 403
    finally:
        conn.close()
        srv.shutdown()
        srv.server_close()


def test_dashboard_rejects_userinfo_disguised_as_loopback_host(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    srv, _thread, base = _serve(store, enable_actions=True)
    parsed = urllib.parse.urlsplit(base)
    assert parsed.hostname is not None and parsed.port is not None
    conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5)
    try:
        conn.putrequest("GET", "/api/session", skip_host=True)
        conn.putheader("Host", f"evil.example@localhost:{parsed.port}")
        conn.putheader("Origin", f"http://localhost:{parsed.port}")
        conn.endheaders()
        response = conn.getresponse()
        response.read()
        # #379 round 1: a Host with a user part is not a valid host[:port] at all, so it is a 400 (it was a 403
        # before the Host gate checked the whole value). Either way it is refused before any handler runs.
        assert response.status == 400
    finally:
        conn.close()
        srv.shutdown()
        srv.server_close()


@pytest.mark.parametrize(
    "host",
    ["127.0.0.1", "localhost", "LOCALHOST", "[::1]", "[::ffff:127.0.0.1]"],
)
def test_dashboard_accepts_supported_loopback_host_forms(
    tmp_path: Path, host: str,
) -> None:
    store = _make_store(tmp_path)
    srv, _thread, base = _serve(store, enable_actions=True)
    parsed = urllib.parse.urlsplit(base)
    assert parsed.hostname is not None and parsed.port is not None
    conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5)
    try:
        authority = f"{host}:{parsed.port}"
        conn.putrequest("GET", "/api/session", skip_host=True)
        conn.putheader("Host", authority)
        conn.putheader("Origin", f"http://{authority}")
        conn.endheaders()
        response = conn.getresponse()
        response.read()
        assert response.status == 200
    finally:
        conn.close()
        srv.shutdown()
        srv.server_close()


def test_api_messages_lists_all(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    s.send(sender="alpha", recipient="beta", body="one")
    s.send(sender="beta", recipient="alpha", body="two")
    srv, _t, base = _serve(s)
    try:
        with _get(f"{base}/api/messages") as resp:
            payload = json.loads(resp.read())
        msgs = payload["messages"]
        assert len(msgs) == 2
        bodies = {m["body"] for m in msgs}
        assert bodies == {"one", "two"}
        # Wire format mirrors store.Message.to_dict (from/to keys)
        assert all("from" in m and "to" in m for m in msgs)
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.parametrize("damage,reason", [(b"{", "JSONDecodeError"), (b"\xff", "UnicodeDecodeError")])
def test_dashboard_keeps_config_error_kind_with_recovery_copy(store, damage, reason):
    (store.dir / "config.json.recover").write_bytes(store.config_path.read_bytes())
    store.config_path.write_bytes(damage)

    errors = [f"project config is unavailable: {reason}"]
    assert web.messages_payload(store) == {"messages": [], "errors": errors}
    assert web.status_payload(store)["errors"] == errors


@pytest.mark.parametrize("config_state", ["corrupt", "empty"])
def test_dashboard_projections_fail_closed_for_unusable_roster(
    tmp_path: Path, config_state: str,
) -> None:
    s = _make_store(tmp_path)
    message = s.send(sender="alpha", recipient="beta", body="must-not-render")
    if config_state == "corrupt":
        s.config_path.write_text("{broken", encoding="utf-8")
    else:
        cfg = s.load_config()
        cfg["agents"] = []
        cfg["roles"] = {}
        cfg["groups"] = {}
        cfg["operator_facing"] = None
        s._write_config(cfg)

    srv, _t, base = _serve(s)
    try:
        with _get(f"{base}/api/messages") as resp:
            messages = json.loads(resp.read())
        with _get(f"{base}/api/status") as resp:
            status = json.loads(resp.read())
        with _get(f"{base}/api/state") as resp:
            state = json.loads(resp.read())

        assert messages["messages"] == []
        assert messages["errors"]
        assert status["agents"] == []
        assert status["errors"]
        root = state["roots"][0]
        assert root["errors"]
        assert "agents" not in root and "recent" not in root
        with pytest.raises(urllib.error.HTTPError) as exc:
            _get(f"{base}/api/messages/{message.id}")
        assert exc.value.code == 404
    finally:
        srv.shutdown()
        srv.server_close()


def test_message_detail_renders_body(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    s.send(sender="alpha", recipient="beta",
           subject="hi", body="UNIQUE_BODY_TOKEN_42")
    valid, _ = s._scan_messages()
    mid = valid[0].id
    srv, _t, base = _serve(s)
    try:
        with _get(f"{base}/messages/{mid}") as resp:
            assert resp.status == 200
            html_body = resp.read().decode("utf-8")
        assert "UNIQUE_BODY_TOKEN_42" in html_body
        assert mid in html_body
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_message_by_id(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    s.send(sender="alpha", recipient="beta", body="payload-x")
    mid = s._scan_messages()[0][0].id
    srv, _t, base = _serve(s)
    try:
        with _get(f"{base}/api/messages/{mid}") as resp:
            data = json.loads(resp.read())
        assert data["id"] == mid
        assert data["body"] == "payload-x"
    finally:
        srv.shutdown()
        srv.server_close()


# --------------------------------------------------------------- security


@pytest.mark.usefixtures("small_body_with_headers")
def test_post_returns_405(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    srv, _t, base = _serve(s)
    try:
        req = urllib.request.Request(f"{base}/", method="POST", data=b"x")  # noqa: S310  # nosemgrep
        with pytest.raises(urllib.error.HTTPError) as exc:
            _urlopen(req, timeout=5)
        assert exc.value.code == 405
        assert exc.value.headers.get("Allow") == "GET, HEAD"
    finally:
        srv.shutdown()
        srv.server_close()


def test_unknown_path_returns_404(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    srv, _t, base = _serve(s)
    try:
        with pytest.raises(urllib.error.HTTPError) as exc:
            _urlopen(f"{base}/nope", timeout=5)
        assert exc.value.code == 404
    finally:
        srv.shutdown()
        srv.server_close()


def test_message_id_traversal_rejected(tmp_path: Path) -> None:
    """A path like /messages/..%2F..%2Fetc%2Fpasswd should 404 long
    before any filesystem touch — the route allowlist + the
    ``_MESSAGE_ID_RE`` regex both gate it."""
    s = _make_store(tmp_path)
    srv, _t, base = _serve(s)
    try:
        with pytest.raises(urllib.error.HTTPError) as exc:
            _urlopen(
                f"{base}/messages/..%2F..%2Fetc%2Fpasswd", timeout=5,
            )
        assert exc.value.code == 404
    finally:
        srv.shutdown()
        srv.server_close()


def test_message_with_html_in_body_is_escaped(tmp_path: Path) -> None:
    """Defense against the LLM smuggling JS through a message body
    into the operator's browser."""
    s = _make_store(tmp_path)
    s.send(sender="alpha", recipient="beta",
           body="<script>alert('xss')</script>")
    mid = s._scan_messages()[0][0].id
    srv, _t, base = _serve(s)
    try:
        with _get(f"{base}/messages/{mid}") as resp:
            html_body = resp.read().decode("utf-8")
        assert "<script>alert" not in html_body
        assert "&lt;script&gt;alert" in html_body
        # CSP belt-and-braces
        csp = resp.headers["Content-Security-Policy"]
        assert "default-src 'none'" in csp
    finally:
        srv.shutdown()
        srv.server_close()


def _hand_write_message(store: Store, doc: dict) -> str:
    path = store.root / ".agenttalk" / "messages" / f"{doc['id']}.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    return doc["id"]


def test_unknown_kind_message_not_rendered_but_surfaced_in_status(
    tmp_path: Path,
) -> None:
    """v0.7.0 iter-1 BLOCKER (Codex review): the dashboard rendered
    messages whose kind/roster validation would have failed in
    recv/tail, because `_all_messages` only applied HMAC verification.
    Iter-2 fix: `_all_messages` mirrors `messages_for`'s validation
    surface (Message.validate + HMAC). This test pins that fix."""
    s = _make_store(tmp_path)
    s.send(sender="alpha", recipient="beta", body="GOOD_MSG")
    bad_id = _hand_write_message(s, {
        "id": "20990101-000000-000000-BADK", "ts": "2099-01-01T00:00:00Z",
        "from": "alpha", "to": "beta", "kind": "execute-now",
        "subject": "", "body": "UNKNOWN_KIND_BODY_NOT_RENDERED", "meta": {},
    })
    srv, _t, base = _serve(s)
    try:
        with _get(f"{base}/api/messages") as resp:
            payload = json.loads(resp.read())
        bodies = {m["body"] for m in payload["messages"]}
        assert "GOOD_MSG" in bodies
        assert "UNKNOWN_KIND_BODY_NOT_RENDERED" not in bodies
        with _get(f"{base}/api/status") as resp:
            status = json.loads(resp.read())
        assert any(inv["id"] == bad_id for inv in status["invalid_messages"])
        with pytest.raises(urllib.error.HTTPError) as exc:
            _urlopen(
                f"{base}/messages/{bad_id}", timeout=5,
            )
        assert exc.value.code == 404
    finally:
        srv.shutdown()
        srv.server_close()


def test_out_of_roster_sender_or_recipient_not_rendered(tmp_path: Path) -> None:
    """v0.7.0 iter-1 BLOCKER (Codex review). A forged on-disk message
    naming a `from` or `to` outside the configured roster must NOT
    appear in /api/messages or /messages/<id>; only in
    /api/status.invalid_messages. Mirrors the CLI invariant."""
    s = _make_store(tmp_path)
    s.send(sender="alpha", recipient="beta", body="LEGIT")
    bad_from = _hand_write_message(s, {
        "id": "20990101-000000-000001-FRMx", "ts": "2099-01-01T00:00:00Z",
        "from": "mallory", "to": "beta", "kind": "message",
        "subject": "", "body": "FORGED_SENDER", "meta": {},
    })
    bad_to = _hand_write_message(s, {
        "id": "20990101-000000-000002-TOnn", "ts": "2099-01-01T00:00:00Z",
        "from": "alpha", "to": "outsider", "kind": "message",
        "subject": "", "body": "FORGED_RECIPIENT", "meta": {},
    })
    srv, _t, base = _serve(s)
    try:
        with _get(f"{base}/api/messages") as resp:
            payload = json.loads(resp.read())
        bodies = {m["body"] for m in payload["messages"]}
        assert "LEGIT" in bodies
        assert "FORGED_SENDER" not in bodies
        assert "FORGED_RECIPIENT" not in bodies
        with _get(f"{base}/api/status") as resp:
            status = json.loads(resp.read())
        invalid_ids = {inv["id"] for inv in status["invalid_messages"]}
        assert bad_from in invalid_ids
        assert bad_to in invalid_ids
    finally:
        srv.shutdown()
        srv.server_close()


def test_invalid_signature_body_not_rendered(tmp_path: Path,
                                             monkeypatch: pytest.MonkeyPatch) -> None:
    """If HMAC is enforced and a message has a bad signature, it must
    not appear in /api/messages or /messages/<id>. Mirrors the
    `tail` invariant from v0.6.0."""
    monkeypatch.setenv("AGENTTALK_HMAC_KEY_FILE", str(tmp_path / "k.key"))
    s = _make_store(tmp_path)
    signing.init_key(s.project_id())
    s.send(sender="alpha", recipient="beta", body="GOOD")
    # Forge an unsigned message via the same helper the iter-2
    # roster/kind tests use — keeps the semgrep
    # `agenttalk-no-direct-message-write` rule satisfied through
    # the existing `_hand_write_message` exemption.
    forged_id = _hand_write_message(s, {
        "id": "20990101-000000-000000-FORG", "ts": "2099-01-01T00:00:00Z",
        "from": "alpha", "to": "beta", "kind": "message",
        "subject": "", "body": "FORGED_NOT_RENDERED", "meta": {},
    })

    srv, _t, base = _serve(s)
    try:
        with _get(f"{base}/api/messages") as resp:
            payload = json.loads(resp.read())
        bodies = {m["body"] for m in payload["messages"]}
        assert "GOOD" in bodies
        assert "FORGED_NOT_RENDERED" not in bodies
        # status must surface the forgery the same way `doctor` does
        with _get(f"{base}/api/status") as resp:
            status = json.loads(resp.read())
        assert any(forged_id in inv["id"]
                   for inv in status["invalid_messages"])
        # detail route returns 404 for the forged id
        with pytest.raises(urllib.error.HTTPError) as exc:
            _urlopen(
                f"{base}/messages/{forged_id}", timeout=5,
            )
        assert exc.value.code == 404
    finally:
        srv.shutdown()
        srv.server_close()


def test_make_server_refuses_any_non_loopback_host(tmp_path: Path) -> None:
    """v0.7.0 iter-2: there is no opt-in to bind elsewhere. Strict
    loopback-only — every non-loopback host raises."""
    s = _make_store(tmp_path)
    for bad_host in ("0.0.0.0", "192.168.1.10", "example.com", "10.0.0.1"):  # noqa: S104
        with pytest.raises(ValueError) as exc:
            web.make_server(s, bad_host, 0)
        assert "loopback" in str(exc.value).lower()


def test_make_server_accepts_loopback_aliases(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    for host in ("127.0.0.1", "localhost", "::1"):
        srv = web.make_server(s, host, 0)
        srv.server_close()


def test_format_url_brackets_ipv6(tmp_path: Path) -> None:
    """v0.7.0 iter-2 fix: ``http://::1:8765`` is invalid (ambiguous
    port boundary); IPv6 hosts must be bracketed."""
    assert web._format_url("::1", 8765) == "http://[::1]:8765/"
    assert web._format_url("2001:db8::1", 80) == "http://[2001:db8::1]:80/"
    # IPv4 and hostnames stay unbracketed
    assert web._format_url("127.0.0.1", 8765) == "http://127.0.0.1:8765/"
    assert web._format_url("localhost", 80) == "http://localhost:80/"


def test_serve_in_thread_ipv6_produces_valid_url(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    try:
        srv, _t, base = web.serve_in_thread(s, host="::1", port=0)
    except OSError as e:
        pytest.skip(f"IPv6 loopback not available in this env: {e}")
    try:
        assert base.startswith("http://[::1]:")
        with _get(f"{base}/api/status") as resp:
            assert resp.status == 200
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.usefixtures("small_body_with_headers")
def test_non_loopback_peer_gets_403_for_every_method(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defense-in-depth: even if a misconfigured upstream proxy or
    a future bug let a non-loopback peer reach the handler, EVERY
    method must trip 403 — including POST/PUT/DELETE/PATCH that
    used to fall straight through to 405 (which leaked existence
    information to LAN probes). v0.7.0 iter-2 regression test."""
    s = _make_store(tmp_path)
    srv, _t, base = _serve(s)
    try:
        monkeypatch.setattr(
            srv.RequestHandlerClass, "_is_loopback_peer",
            lambda self: False,
        )
        for method in ("GET", "HEAD", "POST", "PUT", "DELETE", "PATCH"):
            req = urllib.request.Request(  # noqa: S310  # nosemgrep
                f"{base}/", method=method,
                data=b"x" if method in {"POST", "PUT", "PATCH"} else None,
            )
            with pytest.raises(urllib.error.HTTPError) as exc:
                _urlopen(req, timeout=5)
            assert exc.value.code == 403, f"{method} should 403, got {exc.value.code}"
    finally:
        srv.shutdown()
        srv.server_close()


def test_security_headers_present(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    srv, _t, base = _serve(s)
    try:
        with _get(f"{base}/") as resp:
            h = resp.headers
        assert h["X-Content-Type-Options"] == "nosniff"
        assert h["X-Frame-Options"] == "DENY"
        assert h["Referrer-Policy"] == "no-referrer"
        assert h["Cache-Control"] == "no-store"
        assert "Content-Security-Policy" in h
    finally:
        srv.shutdown()
        srv.server_close()


def test_favicon_returns_no_content(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    srv, _t, base = _serve(s)
    try:
        with _get(f"{base}/favicon.ico") as resp:
            assert resp.status == 204
            assert resp.read() == b""
    finally:
        srv.shutdown()
        srv.server_close()


def test_head_returns_headers_no_body(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    srv, _t, base = _serve(s)
    try:
        with _get(f"{base}/", method="HEAD") as resp:
            assert resp.status == 200
            assert resp.read() == b""
            assert resp.headers["Content-Type"].startswith("text/html")
    finally:
        srv.shutdown()
        srv.server_close()


# ===================================================== 0.17.0 /api/state
#
# Obligation-dashboard coverage (mission obligation-dashboard-0170).
# Contract under test: kitty-specs/obligation-dashboard-0170-01KTHADQ/
# data-model.md (schema v1) + research.md D5/D6/D9.

# The pre-0.17.0 CSP, byte-for-byte. The split-policy tests pin BOTH
# literals so neither can drift silently (FR-009 / research D1).
_LEGACY_CSP = ("default-src 'none'; style-src 'unsafe-inline'; "
               "img-src 'none'; frame-ancestors 'none'")
_DASH_CSP = ("default-src 'none'; script-src 'self'; "
             "connect-src 'self'; style-src 'self'; "
             "img-src 'self'; frame-ancestors 'none'")


def _make_two_stores(tmp_path: Path) -> tuple[Store, Store]:
    a = Store(tmp_path / "proj-a")
    (tmp_path / "proj-a").mkdir()
    a.init(["alpha", "beta"])
    b = Store(tmp_path / "proj-b")
    (tmp_path / "proj-b").mkdir()
    b.init(["lead", "dev"])
    return a, b


def _make_same_named_store_list(tmp_path: Path, count: int) -> list[Store]:
    roots = [tmp_path / f"parent-{index}" / "project" for index in range(count)]
    stores: list[Store] = []
    for root in roots:
        root.mkdir(parents=True)
        store = Store(root)
        store.init(["alpha", "beta"])
        stores.append(store)
    return stores


def _make_same_named_stores(tmp_path: Path) -> tuple[Store, Store]:
    stores = _make_same_named_store_list(tmp_path, 2)
    return stores[0], stores[1]


def _serve_multi(first: Store, *rest: Store):
    extra = [web.RootDescriptor(store=s, label=s.root.name) for s in rest]
    return web.serve_in_thread(first, extra=extra)


def _state(base: str) -> dict:
    with _get(f"{base}/api/state") as resp:
        assert resp.status == 200
        return json.loads(resp.read())


def _assert_no_body_keys(node) -> None:
    if isinstance(node, dict):
        assert "body" not in node, f"body key leaked into /api/state: {node}"
        for v in node.values():
            _assert_no_body_keys(v)
    elif isinstance(node, list):
        for v in node:
            _assert_no_body_keys(v)


def test_api_state_schema_v1(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    s.send(sender="alpha", recipient="beta", kind="review-request",
           subject="review X", body="please review",
           meta={"request_id": "q1", "mission": "demo", "wp_id": "WP01"})
    srv, _t, base = _serve(s)
    try:
        state = _state(base)
        assert state["schema_version"] == 1
        assert set(state) == {"schema_version", "agenttalk_version",
                              "generated_at", "roots"}
        (root,) = state["roots"]
        assert root["errors"] == []
        assert root["path"] == str(s.root)
        assert root["project_id"] == s.project_id()
        assert root["counts"]["messages"] == 1
        assert root["counts"]["open_threads"] == 1
        (row,) = root["threads"]
        assert row["request_id"] == "q1"
        assert row["state"] == "owed-inbound"
        assert row["next_owner"] == "beta"
        assert row["next_action"] == "reply"
        assert row["mission"] == "demo"
        assert row["wp_id"] == "WP01"
        # opener was auto-stamped null by 0.16.0 send(); no barrier yet
        assert "epoch_at_send" in row and row["epoch_at_send"] is None
        assert row["epoch_status"] == "current"
        assert root["epoch"] is None
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_state_absent_not_null(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    srv, _t, base = _serve(s)
    try:
        state = _state(base)
        (root,) = state["roots"]
        for agent in root["agents"]:
            for absent in ("role", "groups", "operator_facing",
                           "last_seen", "last_seen_age_seconds", "composing"):
                assert absent not in agent
        assert "operator_facing" not in root
        assert "spec_kitty" not in root
        _assert_no_body_keys(state)
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_state_unwrapped_fresh_heartbeat_stays_raw_unknown(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    s.write_heartbeat("alpha")
    srv, _t, base = _serve(s)
    try:
        (root,) = _state(base)["roots"]
        alpha = next(a for a in root["agents"] if a["name"] == "alpha")
        assert set(alpha) == {
            "name", "last_seen", "last_seen_age_seconds", "health",
            "unread", "unread_messages", "unread_control", "sent", "received",
        }
        assert alpha["health"]["state"] == "unknown"
        assert 0 <= alpha["last_seen_age_seconds"] <= 120
        assert "wrapped" not in alpha
        assert "unwrapped_live" not in json.dumps(alpha)
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_state_unwrapped_stale_heartbeat_stays_raw_unknown(tmp_path: Path) -> None:
    from datetime import datetime, timedelta, timezone

    s = _make_store(tmp_path)
    old = datetime.now(timezone.utc) - timedelta(seconds=130)
    (s.state_dir / "alpha.heartbeat").write_text(old.isoformat(), encoding="utf-8")
    srv, _t, base = _serve(s)
    try:
        (root,) = _state(base)["roots"]
        alpha = next(a for a in root["agents"] if a["name"] == "alpha")
        assert set(alpha) == {
            "name", "last_seen", "last_seen_age_seconds", "health",
            "unread", "unread_messages", "unread_control", "sent", "received",
        }
        assert alpha["health"]["state"] == "unknown"
        assert alpha["last_seen_age_seconds"] > 120
        assert "wrapped" not in alpha
        assert "unwrapped_live" not in json.dumps(alpha)
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_state_composing_array(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    s.write_composing_intent("alpha", "q-2", "beta")
    s.write_composing_intent("alpha", "q-1", "beta")
    srv, _t, base = _serve(s)
    try:
        (root,) = _state(base)["roots"]
        alpha = next(a for a in root["agents"] if a["name"] == "alpha")
        comp = alpha["composing"]
        assert [c["request_id"] for c in comp] == ["q-1", "q-2"]  # sorted
        for c in comp:
            assert c["peer"] == "beta"
            assert isinstance(c["age_seconds"], (int, float))
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_state_excludes_stale_composing(tmp_path: Path) -> None:
    """A crashed/abandoned composing marker (older than the CLI's active
    window) must NOT show on the dashboard — the CLI applies
    0 <= age <= COMPOSING_INTENT_STALE_SECONDS; /api/state must too,
    or it shows dead writers as 'composing' forever (review C2/M1)."""
    s = _make_store(tmp_path)
    s.write_composing_intent("alpha", "q-fresh", "beta")
    s.write_composing_intent("alpha", "q-stale", "beta")
    cf = s.state_dir / "alpha.composing.json"
    data = json.loads(cf.read_text(encoding="utf-8"))
    data["threads"]["q-stale"]["at"] = "2020-01-01T00:00:00+00:00"  # ancient
    cf.write_text(json.dumps(data), encoding="utf-8")
    srv, _t, base = _serve(s)
    try:
        (root,) = _state(base)["roots"]
        alpha = next(a for a in root["agents"] if a["name"] == "alpha")
        rids = [c["request_id"] for c in alpha.get("composing", [])]
        assert "q-fresh" in rids
        assert "q-stale" not in rids
    finally:
        srv.shutdown()
        srv.server_close()


def test_root_state_degrades_on_unexpected_exception(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A root's collection must degrade to errors-as-data for ANY exception,
    not just OSError/ValueError — one corrupt root must never 500 the whole
    /api/state aggregate (FR-005, review)."""
    s = _make_store(tmp_path)

    def boom(*_a, **_k):
        raise RuntimeError("unexpected non-ValueError failure")

    monkeypatch.setattr(web, "_agent_entries", boom)
    srv, _t, base = _serve(s)
    try:
        state = _state(base)  # must be 200, not 500
        (root,) = state["roots"]
        assert root["errors"]  # degraded, not crashed
        assert "unexpected" in root["errors"][0]
    finally:
        srv.shutdown()
        srv.server_close()


def test_is_loopback_addr_is_address_aware() -> None:
    """The per-request loopback check is address-aware, not string-prefix:
    a non-loopback IPv6 peer that merely starts with '::1' is rejected, while
    the IPv4-mapped loopback form is accepted (review nit)."""
    assert web._is_loopback_addr("127.0.0.1")
    assert web._is_loopback_addr("::1")
    assert web._is_loopback_addr("::ffff:127.0.0.1")    # v4-mapped loopback
    assert web._is_loopback_addr("localhost")
    assert not web._is_loopback_addr("::1a2b:0:0:0:1")  # startswith '::1', NOT loopback
    assert not web._is_loopback_addr("10.0.0.5")
    assert not web._is_loopback_addr("8.8.8.8")
    assert not web._is_loopback_addr("evil.example.com")
    assert not web._is_loopback_addr("")


def test_make_server_localhost_binds_loopback_literal(tmp_path: Path) -> None:
    """`localhost` is bound as the 127.0.0.1 literal, not delegated to the OS
    resolver (a hosts override could otherwise point it off-loopback)."""
    s = _make_store(tmp_path)
    srv = web.make_server(s, "localhost", 0)
    try:
        assert srv.server_address[0] == "127.0.0.1"
    finally:
        srv.server_close()


def test_make_server_ipv6_uses_inet6_without_global_mutation(tmp_path: Path) -> None:
    """IPv6 loopback uses a per-server AF_INET6 subclass and never mutates the
    process-global ThreadingHTTPServer.address_family (review nit)."""
    import socket as _socket
    from http.server import ThreadingHTTPServer
    before = ThreadingHTTPServer.address_family
    s = _make_store(tmp_path)
    try:
        srv = web.make_server(s, "::1", 0)
    except OSError:
        pytest.skip("no IPv6 loopback available")
    try:
        assert srv.address_family == _socket.AF_INET6        # per-server family
        assert ThreadingHTTPServer.address_family == before  # base class untouched
    finally:
        srv.server_close()


def test_message_subject_and_meta_are_html_escaped(tmp_path: Path) -> None:
    """XSS defense isn't only the body: subject and meta keys/values are also
    attacker-influenced (a coding agent can write arbitrary message JSON) and
    rendered into the operator's browser, so they must be escaped too."""
    s = _make_store(tmp_path)
    s.send(sender="alpha", recipient="beta",
           subject="<script>alert('subj')</script>",
           body="ok",
           meta={"<script>k</script>": "<script>v</script>"})
    mid = s._scan_messages()[0][0].id
    srv, _t, base = _serve(s)
    try:
        with _get(f"{base}/messages/{mid}") as resp:
            html_body = resp.read().decode("utf-8")
        assert "<script>alert('subj')" not in html_body      # subject escaped
        assert "&lt;script&gt;alert(&#x27;subj&#x27;)" in html_body
        assert "<script>k</script>" not in html_body         # meta key escaped
        assert "<script>v</script>" not in html_body         # meta value escaped
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_state_epoch_status_three_state(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    # pre-0.16-style opener: hand-written WITHOUT the epoch_at_send key
    _hand_write_message(s, {
        "id": "20200101-000000-000000-OLDx", "ts": "2020-01-01T00:00:00Z",
        "from": "alpha", "to": "beta", "kind": "review-request",
        "subject": "ancient", "body": "old",
        "meta": {"request_id": "q-old"},
    })
    # epoch-aware opener, stamped null by send() (no barrier yet)
    s.send(sender="alpha", recipient="beta", kind="question",
           subject="pre-barrier", body="x", meta={"request_id": "q-null"})
    state_root = lambda b: _state(b)["roots"][0]  # noqa: E731
    srv, _t, base = _serve(s)
    try:
        root = state_root(base)
        assert root["epoch"] is None
        assert {r["request_id"]: r["epoch_status"] for r in root["threads"]} \
            == {"q-old": "current", "q-null": "current"}  # no barrier → nothing stale
        # fire a barrier (one self-addressed meta-marked message, D1/0.16.0)
        s.send(sender="alpha", recipient="alpha", kind="message",
               subject="epoch bump", body="barrier",
               meta={"barrier": {"version": 1, "scope": "global",
                                 "type": "epoch-bump"}})
        cur = s.current_epoch()
        assert cur is not None
        # post-barrier opener stamps the live epoch
        s.send(sender="alpha", recipient="beta", kind="question",
               subject="post-barrier", body="y", meta={"request_id": "q-new"})
        _refresh_envelopes(srv)
        root = state_root(base)
        assert root["epoch"] == cur
        by_rid = {r["request_id"]: r for r in root["threads"]}
        assert by_rid["q-old"]["epoch_status"] == "unknown-pre-epoch"
        assert "epoch_at_send" not in by_rid["q-old"]  # forwarded as ABSENT
        assert by_rid["q-null"]["epoch_status"] == "previous-epoch"
        assert by_rid["q-null"]["epoch_at_send"] is None
        assert by_rid["q-new"]["epoch_status"] == "current"
        assert by_rid["q-new"]["epoch_at_send"] == cur
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_state_thread_dedup_ball_holder(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    s.send(sender="alpha", recipient="beta", kind="review-request",
           subject="review me", body="x", meta={"request_id": "rid-1"})
    srv, _t, base = _serve(s)
    try:
        (root,) = _state(base)["roots"]
        assert len(root["threads"]) == 1  # one row despite two perspectives
        row = root["threads"][0]
        assert row["next_owner"] == "beta"  # absolute name, ball-holder view
        assert row["state"] == "owed-inbound"
        # the reply flips the ball back to the requester (still ONE row)
        s.send(sender="beta", recipient="alpha", kind="review-result",
               subject="done", body="lgtm",
               meta={"request_id": "rid-1", "status": "approved"})
        _refresh_envelopes(srv)
        (root,) = _state(base)["roots"]
        assert len(root["threads"]) == 1
        row = root["threads"][0]
        assert row["next_owner"] == "alpha"
        assert row["next_action"] == "read-reply"
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_state_rescinded_thread_excluded_and_reason_never_leaks(
    tmp_path: Path,
) -> None:
    """Fresh-eyes 0.17.0 hardening pin: a rescinded thread is terminal →
    not a row (counted in closed_threads), and the rescind block — whose
    `reason` carries sender-supplied BODY text — must never appear on
    any /api/state row even if the exclusion invariant ever drifts."""
    s = _make_store(tmp_path)
    s.send(sender="alpha", recipient="beta", kind="review-request",
           subject="doomed", body="x", meta={"request_id": "rid-resc"})
    s.send(sender="alpha", recipient="beta", kind="rescind",
           subject="rescinding", body="SECRET RESCIND REASON BODY",
           meta={"request_id": "rid-resc"})
    s.send(sender="alpha", recipient="beta", kind="question",
           subject="alive", body="y", meta={"request_id": "rid-live"})
    srv, _t, base = _serve(s)
    try:
        raw = json.dumps(_state(base))
        assert "SECRET RESCIND REASON BODY" not in raw
        (root,) = _state(base)["roots"]
        rids = [r["request_id"] for r in root["threads"]]
        assert "rid-resc" not in rids and "rid-live" in rids
        assert root["counts"]["closed_threads"] >= 1
        for r in root["threads"]:
            assert "rescind" not in r
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_state_broadcast_summary(tmp_path: Path) -> None:
    s = Store(tmp_path)
    s.init(["alpha", "beta", "gamma"])
    bid = "bc-1"
    for member in ("beta", "gamma"):
        s.send(sender="alpha", recipient=member, kind="question",
               subject="poll", body="q",
               meta={"request_id": bid, "broadcast_id": bid,
                     "audience": ["beta", "gamma"]})
    # any non-control reply closes a member's broadcast obligation
    s.send(sender="beta", recipient="alpha", kind="message",
           subject="re: poll", body="a", meta={"request_id": bid})
    srv, _t, base = _serve(s)
    try:
        (root,) = _state(base)["roots"]
        (bc,) = root["broadcasts"]
        assert bc["request_id"] == bid
        assert bc["requester"] == "alpha"
        assert bc["responded"] == ["beta"]
        assert bc["pending"] == ["gamma"]
        # broadcasts also appear in threads with the pending set as owner
        row = next(r for r in root["threads"] if r["request_id"] == bid)
        assert row["is_broadcast"] is True
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_state_multi_root_separation(tmp_path: Path) -> None:
    a, b = _make_two_stores(tmp_path)
    a.send(sender="alpha", recipient="beta", kind="question",
           subject="a-thread", body="x", meta={"request_id": "rid-a"})
    b.send(sender="lead", recipient="dev", kind="question",
           subject="b-thread", body="y", meta={"request_id": "rid-b"})
    srv, _t, base = _serve_multi(a, b)
    try:
        roots = _state(base)["roots"]
        assert [r["label"] for r in roots] == ["proj-a", "proj-b"]
        assert [r["path"] for r in roots] == [str(a.root), str(b.root)]
        names_a = {ag["name"] for ag in roots[0]["agents"]}
        names_b = {ag["name"] for ag in roots[1]["agents"]}
        assert names_a == {"alpha", "beta"} and names_b == {"lead", "dev"}
        assert [t["request_id"] for t in roots[0]["threads"]] == ["rid-a"]
        assert [t["request_id"] for t in roots[1]["threads"]] == ["rid-b"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_same_name_root_labels_are_stable_distinct_and_order_independent(
    tmp_path: Path,
) -> None:
    a, b = _make_same_named_stores(tmp_path)
    forward = web.make_descriptors([a.root, b.root])
    reverse = web.make_descriptors([b.root, a.root])

    by_path = {str(desc.store.root): desc.label for desc in forward}
    reversed_by_path = {str(desc.store.root): desc.label for desc in reverse}
    assert by_path == reversed_by_path
    assert len(set(by_path.values())) == 2
    assert a.project_id()[:8] in by_path[str(a.root)]
    assert b.project_id()[:8] in by_path[str(b.root)]


def test_multi_root_explicit_project_id_routes_every_console_get(
    tmp_path: Path,
) -> None:
    a, b = _make_same_named_stores(tmp_path)
    for store, marker in ((a, "from-a"), (b, "from-b")):
        store.send(
            sender="alpha",
            recipient="beta",
            kind="question",
            subject=marker,
            body=marker,
            meta={"request_id": "rid-shared"},
        )
    b.write_intent("send", {"target": "beta", "body": "only-b"})

    srv, _t, base = web.serve_in_thread(
        a,
        extra=[web.RootDescriptor(store=b, label=b.root.name)],
        enable_actions=True,
    )
    try:
        state_roots = _state(base)["roots"]
        assert len({root["label"] for root in state_roots}) == 2
        assert all(root["project_id"][:8] in root["label"] for root in state_roots)
        project_id = urllib.parse.quote(b.project_id())
        paths = (
            "/api/session",
            "/api/intents",
            "/api/preflight",
            "/api/attention",
            "/api/gates",
            "/api/risk-register",
            "/api/ownership",
            "/api/learning",
            "/api/onboarding",
            "/api/lead-chat",
            "/api/threads?state=closed",
            "/api/thread/rid-shared",
        )
        for path in paths:
            separator = "&" if "?" in path else "?"
            with _get(f"{base}{path}{separator}root={project_id}") as resp:
                assert resp.status == 200, path
                payload = json.loads(resp.read())
            assert payload["root_info"]["project_id"] == b.project_id(), path
            assert payload["root_info"]["path"] == str(b.root), path
            assert payload["target_root_project_id"] == b.project_id(), path

        with _get(f"{base}/api/thread/rid-shared?root={project_id}") as resp:
            thread = json.loads(resp.read())
        assert [message["body"] for message in thread["messages"]] == ["from-b"]

        with _get(f"{base}/api/intents") as resp:
            primary = json.loads(resp.read())
        assert primary["root_info"]["project_id"] == a.project_id()
    finally:
        srv.shutdown()
        srv.server_close()


def test_multi_root_session_and_post_mutate_only_selected_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    a, b = _make_same_named_stores(tmp_path)
    srv, _t, base = web.serve_in_thread(
        a,
        extra=[web.RootDescriptor(store=b, label=b.root.name)],
        enable_actions=True,
    )
    try:
        session = _session(base, root=b.project_id())
        assert session["root_info"]["project_id"] == b.project_id()
        with _post_intent(
            base,
            session["csrf_token"],
            {
                "kind": "send",
                "payload": {
                    "target": "beta",
                    "body": "selected project only",
                    "message_kind": "message",
                },
            },
            root=b.project_id(),
        ) as resp:
            assert resp.status == 202
            accepted = json.loads(resp.read())
        assert accepted["root_info"]["project_id"] == b.project_id()
        assert accepted["target_root_project_id"] == b.project_id()
        assert a.list_intents() == []
        assert [record["intent_id"] for record in b.list_intents()] == [
            accepted["intent_id"]
        ]

        selected_chat_roots: list[Path] = []

        class _Sent:
            id = "lead-chat-selected-root"

        def fake_lead_chat(target_store: Store, *, body: str):
            selected_chat_roots.append(target_store.root)
            assert body == "selected lead chat"
            return _Sent(), {"request_id": "lc-selected"}, None

        monkeypatch.setattr(web, "_send_authenticated_lead_chat", fake_lead_chat)
        lead_body = json.dumps({"body": "selected lead chat"}).encode("utf-8")
        request = urllib.request.Request(  # noqa: S310  # nosemgrep
            f"{base}/api/lead-chat?root={b.project_id()}",
            method="POST",
            data=lead_body,
            headers={
                "Content-Type": "application/json",
                "X-CSRF-Token": session["csrf_token"],
                "Origin": base,
            },
        )
        with _urlopen(request, timeout=5) as resp:
            assert resp.status == 202
            lead_chat = json.loads(resp.read())
        assert selected_chat_roots == [b.root]
        assert lead_chat["root_info"]["project_id"] == b.project_id()
        assert lead_chat["target_root_project_id"] == b.project_id()
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.parametrize(
    ("endpoint", "payload"),
    [
        (
            "/api/intent",
            {
                "kind": "send",
                "payload": {"target": "beta", "body": "must not route"},
            },
        ),
        ("/api/lead-chat", {"body": "must not route"}),
    ],
)
@pytest.mark.parametrize("selector", ["omitted", "label", "blank", "repeated"])
@pytest.mark.usefixtures("small_body_with_headers")
def test_multi_root_posts_require_one_full_project_id_without_mutation(
    tmp_path: Path, endpoint: str, payload: dict, selector: str,
) -> None:
    a, b = _make_same_named_stores(tmp_path)
    srv, _t, base = web.serve_in_thread(
        a,
        extra=[web.RootDescriptor(store=b, label=b.root.name)],
        enable_actions=True,
    )
    try:
        token = _session(base)["csrf_token"]
        roots = _state(base)["roots"]
        if selector == "omitted":
            suffix = ""
        elif selector == "label":
            suffix = "?root=" + urllib.parse.quote(roots[1]["label"])
        elif selector == "blank":
            suffix = "?root="
        else:
            suffix = f"?root={a.project_id()}&root={a.project_id()}"
        body = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(  # noqa: S310  # nosemgrep
            f"{base}{endpoint}{suffix}",
            method="POST",
            data=body,
            headers={
                "Content-Type": "application/json",
                "X-CSRF-Token": token,
                "Origin": base,
            },
        )
        with pytest.raises(urllib.error.HTTPError) as exc:
            _urlopen(request, timeout=5)
        assert exc.value.code == 400
        assert json.loads(exc.value.read())["error"] == "bad_root"
    finally:
        srv.shutdown()
        srv.server_close()
    assert a.list_intents() == []
    assert b.list_intents() == []
    assert list(a.valid_messages()) == []
    assert list(b.valid_messages()) == []


def test_single_root_omitted_posts_remain_compatible(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _make_store(tmp_path)
    selected_chat_roots: list[Path] = []

    class _Sent:
        id = "single-root-lead-chat"

    def fake_lead_chat(target_store: Store, *, body: str):
        selected_chat_roots.append(target_store.root)
        assert body == "single root"
        return _Sent(), {"request_id": "lc-single"}, None

    monkeypatch.setattr(web, "_send_authenticated_lead_chat", fake_lead_chat)
    srv, _t, base = _serve(store, enable_actions=True)
    try:
        token = _session(base)["csrf_token"]
        with _post_intent(
            base,
            token,
            {
                "kind": "send",
                "payload": {"target": "beta", "body": "single root"},
            },
        ) as resp:
            intent_result = json.loads(resp.read())
        assert intent_result["target_root_project_id"] == store.project_id()

        body = json.dumps({"body": "single root"}).encode("utf-8")
        request = urllib.request.Request(  # noqa: S310  # nosemgrep
            f"{base}/api/lead-chat",
            method="POST",
            data=body,
            headers={
                "Content-Type": "application/json",
                "X-CSRF-Token": token,
                "Origin": base,
            },
        )
        with _urlopen(request, timeout=5) as resp:
            lead_result = json.loads(resp.read())
        assert lead_result["target_root_project_id"] == store.project_id()
        assert selected_chat_roots == [store.root]
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.usefixtures("small_body_with_headers")
def test_multi_root_bad_csrf_is_rejected_for_each_selected_project(
    tmp_path: Path,
) -> None:
    a, b = _make_same_named_stores(tmp_path)
    srv, _t, base = web.serve_in_thread(
        a,
        extra=[web.RootDescriptor(store=b, label=b.root.name)],
        enable_actions=True,
    )
    try:
        token = _session(base)["csrf_token"]
        for selected in (a, b):
            with pytest.raises(urllib.error.HTTPError) as exc:
                _post_intent(
                    base,
                    token + "-wrong",
                    {
                        "kind": "send",
                        "payload": {"target": "beta", "body": "bad csrf"},
                    },
                    root=selected.project_id(),
                )
            assert exc.value.code == 403
            assert json.loads(exc.value.read())["error"] == "bad_csrf"
    finally:
        srv.shutdown()
        srv.server_close()
    assert a.list_intents() == []
    assert b.list_intents() == []


def test_three_same_name_roots_route_by_id_and_unique_legacy_label(
    tmp_path: Path,
) -> None:
    stores = _make_same_named_store_list(tmp_path, 3)
    for index, store in enumerate(stores):
        store.send(
            sender="alpha",
            recipient="beta",
            body=f"root-{index}",
            meta={"request_id": "rid-three"},
        )
    srv, _t, base = _serve_multi(stores[0], *stores[1:])
    try:
        roots = _state(base)["roots"]
        assert len({root["label"] for root in roots}) == 3
        for index, (store, root) in enumerate(zip(stores, roots, strict=True)):
            assert root["project_id"] == store.project_id()
            for selector in (store.project_id(), root["label"]):
                with _get(
                    f"{base}/api/thread/rid-three?root={urllib.parse.quote(selector)}"
                ) as resp:
                    payload = json.loads(resp.read())
                assert payload["target_root_project_id"] == store.project_id()
                assert [item["body"] for item in payload["messages"]] == [
                    f"root-{index}"
                ]
    finally:
        srv.shutdown()
        srv.server_close()


def test_duplicate_project_id_descriptors_are_rejected(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    roots = [
        web.RootDescriptor(store=store, label="first"),
        web.RootDescriptor(store=store, label="second"),
    ]
    with pytest.raises(ValueError, match="duplicate dashboard project_id"):
        web._make_handler(roots)


@pytest.mark.parametrize(
    "path",
    [
        "/api/intents",
        "/api/preflight",
        "/api/attention",
        "/api/gates",
        "/api/risk-register",
        "/api/ownership",
        "/api/learning",
        "/api/onboarding",
        "/api/lead-chat",
        "/api/threads?state=closed",
        "/api/thread/rid-shared",
    ],
)
def test_explicit_unknown_root_fails_closed_for_console_gets(
    tmp_path: Path, path: str,
) -> None:
    a, b = _make_same_named_stores(tmp_path)
    a.send(
        sender="alpha",
        recipient="beta",
        body="must not leak",
        meta={"request_id": "rid-shared"},
    )
    srv, _t, base = _serve_multi(a, b)
    try:
        separator = "&" if "?" in path else "?"
        with pytest.raises(urllib.error.HTTPError) as exc:
            _get(f"{base}{path}{separator}root=missing-project")
        assert exc.value.code == 400, path
        assert json.loads(exc.value.read())["error"] == "bad_root", path
    finally:
        srv.shutdown()
        srv.server_close()


def test_repeated_root_query_fails_closed_for_console_get(tmp_path: Path) -> None:
    a, b = _make_same_named_stores(tmp_path)
    srv, _t, base = _serve_multi(a, b)
    try:
        with pytest.raises(urllib.error.HTTPError) as exc:
            _get(
                f"{base}/api/intents?root={a.project_id()}&root={a.project_id()}"
            )
        assert exc.value.code == 400
        assert json.loads(exc.value.read())["error"] == "bad_root"
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.usefixtures("small_body_with_headers")
def test_explicit_unknown_root_post_fails_without_mutation(tmp_path: Path) -> None:
    a, b = _make_same_named_stores(tmp_path)
    srv, _t, base = web.serve_in_thread(
        a,
        extra=[web.RootDescriptor(store=b, label=b.root.name)],
        enable_actions=True,
    )
    try:
        with pytest.raises(urllib.error.HTTPError) as exc:
            _session(base, root="missing-project")
        assert exc.value.code == 400
        assert json.loads(exc.value.read())["error"] == "bad_root"

        token = _session(base)["csrf_token"]
        with pytest.raises(urllib.error.HTTPError) as exc:
            _post_intent(
                base,
                token,
                {
                    "kind": "send",
                    "payload": {"target": "beta", "body": "wrong root"},
                },
                root="missing-project",
            )
        assert exc.value.code == 400
        assert json.loads(exc.value.read())["error"] == "bad_root"

        body = json.dumps({"body": "wrong root"}).encode("utf-8")
        request = urllib.request.Request(  # noqa: S310  # nosemgrep
            f"{base}/api/lead-chat?root=missing-project",
            method="POST",
            data=body,
            headers={
                "Content-Type": "application/json",
                "X-CSRF-Token": token,
                "Origin": base,
            },
        )
        with pytest.raises(urllib.error.HTTPError) as exc:
            _urlopen(request, timeout=5)
        assert exc.value.code == 400
        assert json.loads(exc.value.read())["error"] == "bad_root"
    finally:
        srv.shutdown()
        srv.server_close()
    assert a.list_intents() == []
    assert b.list_intents() == []


def test_api_state_corrupt_root_isolated(tmp_path: Path) -> None:
    a, b = _make_two_stores(tmp_path)
    cfg_path = b.dir / "config.json"
    original = cfg_path.read_text(encoding="utf-8")
    cfg_path.write_text("{not json", encoding="utf-8")
    srv, _t, base = _serve_multi(a, b)
    try:
        roots = _state(base)["roots"]  # still HTTP 200 (FR-005)
        assert roots[0]["errors"] == []
        assert roots[0]["agents"]  # healthy root complete
        assert roots[1]["errors"], "corrupt root must surface errors"
        # degraded roots keep errors-as-data: NO partial fields, incl the
        # 0.19.0 additive stats/edges (Codex pre-code note).
        assert "agents" not in roots[1] and "threads" not in roots[1]
        assert "edges" not in roots[1]
        # recovery without a server restart (research D4)
        cfg_path.write_text(original, encoding="utf-8")
        _refresh_envelopes(srv)
        roots = _state(base)["roots"]
        assert roots[1]["errors"] == []
        assert {ag["name"] for ag in roots[1]["agents"]} == {"lead", "dev"}
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_state_does_not_project_far_future_heartbeat_as_fresh(tmp_path: Path) -> None:
    from datetime import datetime, timezone

    s = _make_store(tmp_path)
    future = datetime.fromtimestamp(time.time() + 60.0, timezone.utc)
    (s.state_dir / "alpha.heartbeat").write_text(
        future.isoformat().replace("+00:00", "Z"), encoding="utf-8",
    )

    root = web.build_state([web.RootDescriptor(store=s, label="root")])["roots"][0]
    alpha = next(agent for agent in root["agents"] if agent["name"] == "alpha")

    assert alpha["last_seen"]
    assert "last_seen_age_seconds" not in alpha


def test_api_state_uninitialized_root_is_error_data(tmp_path: Path) -> None:
    a = Store(tmp_path / "good")
    (tmp_path / "good").mkdir()
    a.init(["alpha", "beta"])
    empty = tmp_path / "nothing-here"
    empty.mkdir()
    srv, _t, base = _serve_multi(a, Store(empty))
    try:
        roots = _state(base)["roots"]
        assert roots[0]["errors"] == []
        assert roots[1]["errors"]
        assert roots[1]["path"] == str(empty.resolve())
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_state_has_no_spec_kitty_field_even_with_kitty_specs_dir(
    tmp_path: Path,
) -> None:
    """spec-kitty support is retired: /api/state must never emit a
    `spec_kitty` field, even when a leftover `kitty-specs/` directory is
    still present on disk (e.g. from an install predating the removal)."""
    s = _make_store(tmp_path)
    (tmp_path / "kitty-specs" / "some-mission-01ABC").mkdir(parents=True)
    srv, _t, base = _serve(s)
    try:
        (root,) = _state(base)["roots"]
        assert "spec_kitty" not in root
    finally:
        srv.shutdown()
        srv.server_close()


def test_dashboard_shell_links_console_assets(tmp_path: Path) -> None:
    """0.58.0: /dashboard serves the 3-region console shell that LINKS the
    served console.css/console.js (no inline style/script), under the new
    console CSP. Cross-root message ids remain unresolvable via root[0]."""
    a, b = _make_two_stores(tmp_path)
    b.send(sender="lead", recipient="dev", kind="question",
           subject="b-side", body="y", meta={"request_id": "rid-b"})
    srv, _t, base = _serve_multi(a, b)
    try:
        with _get(f"{base}/dashboard") as resp:
            assert resp.status == 200
            page = resp.read().decode("utf-8")
            assert resp.headers["Content-Security-Policy"] == _DASH_CSP
        # the new shell links the served assets, not an inline blob
        assert "/static/console.css" in page
        assert "/static/console.js" in page
        assert "/static/dashboard.js" not in page  # old asset gone
        # the fixed 3-region skeleton is present, hydrated by console.js
        assert 'id="topbar"' in page
        assert 'id="sidebar"' in page
        assert 'id="main"' in page
        # zero inline style / handlers in the shell (CSP-safe)
        assert "<style" not in page
        assert "onclick=" not in page and "style=" not in page
        # the assets serve with the right content types
        with _get(f"{base}/static/console.js") as resp:
            assert resp.headers["Content-Type"].startswith("application/javascript")
        with _get(f"{base}/static/console.css") as resp:
            assert resp.headers["Content-Type"].startswith("text/css")
        with _get(f"{base}/static/avatars/claude-dev.png") as resp:
            assert resp.headers["Content-Type"].startswith("image/png")
            assert resp.read(8) == b"\x89PNG\r\n\x1a\n"
        with _get(f"{base}/static/avatars/operator.png") as resp:
            assert resp.headers["Content-Type"].startswith("image/png")
            assert resp.read(8) == b"\x89PNG\r\n\x1a\n"
        # the server gives a cross-root client nothing to link to: root[1]'s
        # message ids are NOT resolvable via root[0]'s routes (FR-003).
        mid_b = b._scan_messages()[0][0].id
        with pytest.raises(urllib.error.HTTPError) as exc:
            _urlopen(
                f"{base}/api/messages/{mid_b}", timeout=5)
        assert exc.value.code == 404
        # scope-add v0.59.0: index now serves the console too.
        with _get(f"{base}/") as resp:
            assert "/static/console.js" in resp.read().decode("utf-8")
    finally:
        srv.shutdown()
        srv.server_close()


def test_static_unknown_name_404_and_no_traversal(tmp_path: Path) -> None:
    """The /static/<name> route is an EXACT allowlist lookup — an unknown name
    404s and a traversal attempt cannot escape the two known assets."""
    s = _make_store(tmp_path)
    srv, _t, base = _serve(s)
    try:
        for bad in (
            "nope.js",
            "..%2F..%2Fweb.py",
            "console.css.bak",
            "avatars/nope.png",
            "avatars/..%2Fconsole.js",
            "avatars/operator.png%2F..%2Fconsole.js",
            "avatars/http:%2F%2Fexample.invalid%2Fx.png",
            "..%2Favatars%2Fclaude-dev.png",
            "",
        ):
            with pytest.raises(urllib.error.HTTPError) as exc:
                _urlopen(f"{base}/static/{bad}", timeout=5)
            assert exc.value.code == 404, bad
        # the old dashboard.js name is gone (404), not silently aliased
        with pytest.raises(urllib.error.HTTPError) as exc:
            _urlopen(f"{base}/static/dashboard.js", timeout=5)
        assert exc.value.code == 404
    finally:
        srv.shutdown()
        srv.server_close()


def test_shaped_avatar_assets_are_flat_allowlisted_and_served(tmp_path: Path) -> None:
    paths = avatars.avatar_static_paths()
    assert len(paths) == 71
    assert "avatars/hexagon-architect.png" in paths
    assert "avatars/triangle-security.png" in paths
    assert all(path.startswith("avatars/") for path in paths)
    assert all("/" not in path.removeprefix("avatars/") for path in paths)

    s = _make_store(tmp_path)
    srv, _t, base = _serve(s)
    try:
        with _get(f"{base}/static/avatars/hexagon-architect.png") as resp:
            assert resp.headers["Content-Type"].startswith("image/png")
            assert resp.read(8) == b"\x89PNG\r\n\x1a\n"
        for bad in (
            "avatars/hexagon/architect.png",
            "avatars/..%2Fhexagon-architect.png",
            "avatars/hexagon-architect.png%2F..%2Fconsole.js",
        ):
            with pytest.raises(urllib.error.HTTPError) as exc:
                _urlopen(f"{base}/static/{bad}", timeout=5)
            assert exc.value.code == 404, bad
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_state_avatar_records_and_operator_descriptor(tmp_path: Path) -> None:
    s = Store(tmp_path)
    s.init(["claude-dev", "codex-dev", "plain"])
    s.set_role("claude-dev", "developer")
    s.set_role("codex-dev", "developer")
    s.set_avatar("codex-dev", "claude-rev")
    s.set_avatar("plain", "codex-rev")
    srv, _t, base = _serve(s)
    try:
        (root,) = _state(base)["roots"]
    finally:
        srv.shutdown()
        srv.server_close()

    by_name = {a["name"]: a for a in root["agents"]}
    assert by_name["claude-dev"]["avatar"] == {
        "id": "claude-dev",
        "file": "claude-dev.png",
        "source": "role_default",
        "shape": "",
    }
    assert by_name["plain"]["avatar"] == {
        "id": "codex-rev",
        "file": "codex-rev.png",
        "source": "chosen",
        "shape": "",
    }
    assert by_name["codex-dev"]["avatar"] == {
        "id": "claude-rev",
        "file": "claude-rev.png",
        "source": "chosen",
        "shape": "",
    }
    assert root["operator"] == {
        "principal": avatars.OPERATOR_PRINCIPAL,
        "label": "you",
        "role_label": "operator",
        "avatar": {
            "id": "operator",
            "file": "operator.png",
            "source": "operator_default",
            "shape": "",
        },
    }
    for agent in root["agents"]:
        assert "name" in agent and "health" in agent and "unread" in agent


def test_shaped_avatar_choice_flows_shape_and_originals_stay_circular(
    tmp_path: Path,
) -> None:
    s = Store(tmp_path)
    s.init(["alpha", "claude-dev"])
    s.set_role("claude-dev", "developer")
    s.set_avatar("alpha", "hexagon-architect")
    srv, _t, base = _serve(s)
    try:
        (root,) = _state(base)["roots"]
    finally:
        srv.shutdown()
        srv.server_close()

    by_name = {a["name"]: a for a in root["agents"]}
    assert by_name["alpha"]["avatar"] == {
        "id": "hexagon-architect",
        "file": "hexagon-architect.png",
        "source": "chosen",
        "shape": "hexagon",
    }
    assert by_name["claude-dev"]["avatar"] == {
        "id": "claude-dev",
        "file": "claude-dev.png",
        "source": "role_default",
        "shape": "",
    }
    assert root["operator"]["avatar"]["id"] == "operator"
    assert root["operator"]["avatar"]["shape"] == ""

    original_ids = set(avatars.AVATAR_ASSETS) - set(avatars.AVATAR_SHAPES)
    assert {
        "claude-arch", "claude-dev", "claude-docs", "claude-lead",
        "claude-rev", "codex-dev", "codex-infra", "codex-rev",
        "codex-scout", "codex-test", "operator",
    } <= original_ids
    assert "operator" not in avatars.AVATAR_SHAPES
    assert "claude-dev" not in avatars.AVATAR_SHAPES


def test_shaped_avatar_cross_family_ids_are_distinct() -> None:
    ids = {
        "hexagon-architect",
        "oval-muted-architect",
        "rounded-square-architect",
        "oval-muted-security",
        "oval-vivid-security",
        "triangle-security",
    }
    assert ids <= set(avatars.AVATAR_ASSETS)
    files = {avatars.AVATAR_ASSETS[avatar_id] for avatar_id in ids}
    assert len(files) == len(ids)
    assert {avatars.AVATAR_SHAPES[avatar_id] for avatar_id in ids} == {
        "hexagon", "oval-muted", "rounded-square", "oval-vivid", "triangle",
    }


@pytest.mark.parametrize("bad_value", [
    "../console.js",
    "avatars/claude-dev.png",
    "hexagon/architect.png",
    "claude-dev.png",
    "http://example.invalid/avatar.png",
    "unknown",
])
def test_api_state_bad_stored_avatar_choice_degrades_without_broken_path(
    tmp_path: Path,
    bad_value: str,
) -> None:
    s = Store(tmp_path)
    s.init(["claude-dev", "plain"])
    s.set_role("claude-dev", "developer")
    cfg = s.load_config()
    cfg["avatars"] = {
        "claude-dev": bad_value,
        "plain": bad_value,
        avatars.OPERATOR_PRINCIPAL: bad_value,
    }
    s._write_config(cfg)

    srv, _t, base = _serve(s)
    try:
        (root,) = _state(base)["roots"]
    finally:
        srv.shutdown()
        srv.server_close()

    assert root["errors"] == []
    by_name = {a["name"]: a for a in root["agents"]}
    assert by_name["claude-dev"]["avatar"] == {
        "id": "claude-dev",
        "file": "claude-dev.png",
        "source": "role_default",
        "shape": "",
    }
    assert "avatar" not in by_name["plain"]
    assert root["operator"]["avatar"] == {
        "id": "operator",
        "file": "operator.png",
        "source": "operator_default",
        "shape": "",
    }


def test_csp_split_per_route(tmp_path: Path) -> None:
    """The hostile-body routes AND every JSON feed keep the pre-0.17.0 CSP
    byte-identical; only the console document (/dashboard) gets the
    script+style-capable policy (research D1 / §1). 0.58.0: the console CSP
    drops 'unsafe-inline' for style in favor of 'self'; /api/attention and
    /api/thread/<rid> stay on the strict legacy policy."""
    s = _make_store(tmp_path)
    s.send(sender="alpha", recipient="beta", body="<script>x</script>",
           meta={"request_id": "rid-c"})
    mid = s._scan_messages()[0][0].id
    srv, _t, base = _serve(s)
    try:
        for path in (f"/messages/{mid}", "/api/status", "/api/state",
                     "/api/attention", "/api/gates", "/api/risk-register",
                     "/api/ownership", "/api/learning", "/api/onboarding",
                     "/api/thread/rid-c"):
            with _get(f"{base}{path}") as resp:
                assert resp.headers["Content-Security-Policy"] == _LEGACY_CSP, path
        for path in ("/", "/dashboard"):
            with _get(f"{base}{path}") as resp:
                assert resp.headers["Content-Security-Policy"] == _DASH_CSP
        # the served assets are not documents; they carry the default policy too
        for path in ("/static/console.js", "/static/console.css",
                     "/static/avatars/claude-dev.png"):
            with _get(f"{base}{path}") as resp:
                assert resp.headers["Content-Security-Policy"] == _LEGACY_CSP, path
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.usefixtures("small_body_with_headers")
def test_new_routes_reject_write_methods(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    s.send(sender="alpha", recipient="beta", body="x",
           meta={"request_id": "rid-w"})
    srv, _t, base = _serve(s)
    try:
        for path in ("/api/state", "/api/threads", "/dashboard", "/api/attention",
                     "/api/gates", "/api/risk-register", "/api/ownership",
                     "/api/learning", "/api/onboarding", "/api/thread/rid-w", "/static/console.js",
                     "/static/console.css", "/static/avatars/claude-dev.png"):
            req = urllib.request.Request(  # noqa: S310  # nosemgrep
                f"{base}{path}", method="POST", data=b"x")
            with pytest.raises(urllib.error.HTTPError) as exc:
                _urlopen(req, timeout=5)
            assert exc.value.code == 405, path
            assert exc.value.headers.get("Allow") == "GET, HEAD"
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.usefixtures("small_body_with_headers")
def test_actions_off_has_no_session_and_post_stays_405(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    srv, _t, base = _serve(s)
    try:
        with pytest.raises(urllib.error.HTTPError) as exc:
            _get(f"{base}/api/session")
        assert exc.value.code == 404
        req = urllib.request.Request(  # noqa: S310  # nosemgrep
            f"{base}/api/intent", method="POST", data=b'{"kind":"send"}',
            headers={"Content-Type": "application/json", "Origin": base,
                     "X-CSRF-Token": "looks-valid"})
        with pytest.raises(urllib.error.HTTPError) as exc:
            _urlopen(req, timeout=5)
        assert exc.value.code == 405
        assert exc.value.headers.get("Allow") == "GET, HEAD"
        assert not s.intents_active_dir.exists()
    finally:
        srv.shutdown()
        srv.server_close()


def test_valid_action_post_appends_exactly_one_intent_file(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    # Keep one-time persistent lock setup outside the endpoint mutation window.
    with s._config_lock():
        pass
    before = _tree_hashes(s.root)
    srv, _t, base = _serve(s, enable_actions=True)
    try:
        token = _session(base)["csrf_token"]
        with _post_intent(base, token, {
            "kind": "send",
            "payload": {"target": "beta", "body": "hello", "message_kind": "message"},
        }) as resp:
            assert resp.status == 202
            accepted = json.loads(resp.read())
        after = _tree_hashes(s.root)
        added = sorted(set(after) - set(before))
        assert len(added) == 1
        added_path = added[0].replace("\\", "/")
        assert added_path.startswith("state/intents/active/")
        assert added_path.endswith(".json")
        rec = s.read_intent(accepted["intent_id"])
        assert rec is not None and rec["state"] == Store.INTENT_QUEUED
    finally:
        srv.shutdown()
        srv.server_close()


def test_valid_answer_escalation_post_appends_payload_only(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    s.set_operator_facing("beta")
    question = s.send(sender="alpha", recipient="beta", kind="question",
           subject="operator input needed", body="body",
           meta={"request_id": "esc-help", "needs_operator": "true"})
    srv, _t, base = _serve(s, enable_actions=True)
    try:
        token = _session(base)["csrf_token"]
        with pytest.raises(urllib.error.HTTPError) as exc:
            _post_intent(base, token, {"kind": "answer_escalation",
                                      "payload": {"to_request": "esc-help", "body": "old card"}})
        assert exc.value.code == 400
        assert not s.list_intents()
        with _post_intent(base, token, {
            "kind": "answer_escalation",
            "payload": {"to_request": "esc-help", "question_id": question.id, "body": "use option A"},
        }) as resp:
            assert resp.status == 202
            accepted = json.loads(resp.read())
        rec = s.read_intent(accepted["intent_id"])
        assert rec["kind"] == "answer_escalation"
        assert rec["payload"] == {"to_request": "esc-help", "question_id": question.id, "body": "use option A"}
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.usefixtures("small_body_with_headers")
def test_rejected_action_post_mutates_nothing(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    before = _tree_hashes(s.root)
    srv, _t, base = _serve(s, enable_actions=True)
    try:
        req = urllib.request.Request(  # noqa: S310  # nosemgrep
            f"{base}/api/intent", method="POST",
            data=json.dumps({"kind": "send"}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Origin": base})
        with pytest.raises(urllib.error.HTTPError) as exc:
            _urlopen(req, timeout=5)
        assert exc.value.code == 403
        problem = json.loads(exc.value.read())
        assert problem["error"] == "bad_csrf"
    finally:
        srv.shutdown()
        srv.server_close()
    assert _tree_hashes(s.root) == before


@pytest.mark.usefixtures("small_body_with_headers")
def test_wrong_present_csrf_token_returns_403_without_file(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    before = _tree_hashes(s.root)
    srv, _t, base = _serve(s, enable_actions=True)
    try:
        token = _session(base)["csrf_token"]
        with pytest.raises(urllib.error.HTTPError) as exc:
            _post_intent(base, token + "-wrong", {
                "kind": "send",
                "payload": {"target": "beta", "body": "hello"},
            })
        assert exc.value.code == 403
        problem = json.loads(exc.value.read())
        assert problem["error"] == "bad_csrf"
        assert not s.intents_active_dir.exists()
    finally:
        srv.shutdown()
        srv.server_close()
    assert _tree_hashes(s.root) == before


@pytest.mark.usefixtures("small_body_with_headers")
def test_non_ascii_csrf_returns_403_without_rate_or_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(web, "_ACTION_RATE_BURST", 1)
    monkeypatch.setattr(web, "_ACTION_RATE_PER_MINUTE", 0)
    s = _make_store(tmp_path)
    before = _tree_hashes(s.root)
    srv, _t, base = _serve(s, enable_actions=True)
    try:
        token = _session(base)["csrf_token"]
        with pytest.raises(urllib.error.HTTPError) as exc:
            _post_intent(base, "é", {
                "kind": "send",
                "payload": {"target": "beta", "body": "bad token"},
            })
        assert exc.value.code == 403
        problem = json.loads(exc.value.read())
        assert problem["error"] == "bad_csrf"
        assert not s.intents_active_dir.exists()
        assert _tree_hashes(s.root) == before

        with _post_intent(base, token, {
            "kind": "send",
            "payload": {"target": "beta", "body": "valid token"},
        }) as resp:
            assert resp.status == 202
    finally:
        srv.shutdown()
        srv.server_close()

    assert len(s.list_intents()) == 1


def test_action_rate_bucket_rmw_is_locked() -> None:
    src = inspect.getsource(web._make_handler)
    assert "rate_lock = threading.Lock()" in src
    assert "with rate_lock:" in src
    assert src.index("with rate_lock:") < src.index("rate[\"tokens\"] = float(rate[\"tokens\"]) - 1.0")


def test_concurrent_valid_posts_respect_rate_burst(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(web, "_ACTION_RATE_BURST", 2)
    monkeypatch.setattr(web, "_ACTION_RATE_PER_MINUTE", 0)
    s = _make_store(tmp_path)
    srv, _t, base = _serve(s, enable_actions=True)
    try:
        token = _session(base)["csrf_token"]
        barrier = threading.Barrier(8)

        def attempt(i: int) -> int:
            barrier.wait(timeout=5)
            try:
                with _post_intent(base, token, {
                    "kind": "send",
                    "payload": {"target": "beta", "body": f"hello {i}"},
                }) as resp:
                    return resp.status
            except urllib.error.HTTPError as exc:
                return exc.code

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            statuses = list(pool.map(attempt, range(8)))
    finally:
        srv.shutdown()
        srv.server_close()

    assert statuses.count(202) == 2
    assert statuses.count(429) == 6
    assert len(s.list_intents()) == 2


@pytest.mark.usefixtures("small_body_with_headers")
def test_origin_mismatch_returns_403_without_file(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    before = _tree_hashes(s.root)
    srv, _t, base = _serve(s, enable_actions=True)
    try:
        token = _session(base)["csrf_token"]
        with pytest.raises(urllib.error.HTTPError) as exc:
            _post_intent(base, token, {
                "kind": "send",
                "payload": {"target": "beta", "body": "hello"},
            }, origin="http://127.0.0.1:1")
        assert exc.value.code == 403
        problem = json.loads(exc.value.read())
        assert problem["error"] == "bad_origin"
        assert not s.intents_active_dir.exists()
    finally:
        srv.shutdown()
        srv.server_close()
    assert _tree_hashes(s.root) == before


def test_action_post_rate_limited_without_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(web, "_ACTION_RATE_BURST", 0)
    monkeypatch.setattr(web, "_ACTION_RATE_PER_MINUTE", 0)
    s = _make_store(tmp_path)
    before = _tree_hashes(s.root)
    srv, _t, base = _serve(s, enable_actions=True)
    try:
        token = _session(base)["csrf_token"]
        with pytest.raises(urllib.error.HTTPError) as exc:
            _post_intent(base, token, {
                "kind": "send",
                "payload": {"target": "beta", "body": "hello"},
            })
        assert exc.value.code == 429
        problem = json.loads(exc.value.read())
        assert problem["error"] == "rate_limited"
        assert not s.intents_active_dir.exists()
    finally:
        srv.shutdown()
        srv.server_close()
    assert _tree_hashes(s.root) == before


@pytest.mark.usefixtures("small_body_with_headers")
def test_action_post_body_too_large_without_file(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    before = _tree_hashes(s.root)
    srv, _t, base = _serve(s, enable_actions=True)
    try:
        token = _session(base)["csrf_token"]
        req = urllib.request.Request(  # noqa: S310  # nosemgrep
            f"{base}/api/intent", method="POST",
            data=b"x" * (web._ACTION_BODY_LIMIT + 1),  # noqa: SLF001
            headers={
                "Content-Type": "application/json",
                "Origin": base,
                "X-CSRF-Token": token,
            })
        with pytest.raises(urllib.error.HTTPError) as exc:
            _urlopen(req, timeout=5)
        assert exc.value.code == 413
        problem = json.loads(exc.value.read())
        assert problem["error"] == "body_too_large"
        assert not s.intents_active_dir.exists()
    finally:
        srv.shutdown()
        srv.server_close()
    assert _tree_hashes(s.root) == before


def test_action_post_intent_cap_without_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Store, "INTENT_MAX_ACTIVE", 0)
    s = _make_store(tmp_path)
    before = _tree_hashes(s.root)
    srv, _t, base = _serve(s, enable_actions=True)
    try:
        token = _session(base)["csrf_token"]
        with pytest.raises(urllib.error.HTTPError) as exc:
            _post_intent(base, token, {
                "kind": "send",
                "payload": {"target": "beta", "body": "hello"},
            })
        assert exc.value.code == 429
        problem = json.loads(exc.value.read())
        assert problem["error"] == "intent_cap"
        assert not s.intents_active_dir.exists()
    finally:
        srv.shutdown()
        srv.server_close()
    assert _tree_hashes(s.root) == before


def test_action_post_ignores_top_level_from_and_drain_uses_web_actor(
    tmp_path: Path,
) -> None:
    s = _make_store(tmp_path)
    s.set_role("alpha", "lead")
    srv, _t, base = _serve(s, enable_actions=True)
    try:
        token = _session(base)["csrf_token"]
        with _post_intent(base, token, {
            "from": "beta",
            "kind": "send",
            "payload": {"target": "beta", "body": "hello"},
        }) as resp:
            assert resp.status == 202
            accepted = json.loads(resp.read())
    finally:
        srv.shutdown()
        srv.server_close()

    summary = intents.drain_intents(s, pid=123, max_per_tick=1)

    assert summary["applied"] == 1
    assert s.read_intent(accepted["intent_id"])["state"] == Store.INTENT_APPLIED
    messages = s.messages_for("beta")
    assert len(messages) == 1
    assert messages[0].sender == "alpha"


def test_reserved_action_payload_returns_400_without_file(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    before = _tree_hashes(s.root)
    srv, _t, base = _serve(s, enable_actions=True)
    try:
        token = _session(base)["csrf_token"]
        with pytest.raises(urllib.error.HTTPError) as exc:
            _post_intent(base, token, {
                "kind": "send",
                "payload": {"target": "beta", "body": "hello", "meta": {"request_id": "q-x"}},
            })
        assert exc.value.code == 400
        problem = json.loads(exc.value.read())
        assert problem["error"] == "invalid_intent"
    finally:
        srv.shutdown()
        srv.server_close()
    assert _tree_hashes(s.root) == before


@pytest.mark.usefixtures("small_body_with_headers")
def test_kill_switch_blocks_valid_action_post_423(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    (s.dir / "supervisor.kill").write_text("stop", encoding="utf-8")
    srv, _t, base = _serve(s, enable_actions=True)
    try:
        token = _session(base)["csrf_token"]
        with pytest.raises(urllib.error.HTTPError) as exc:
            _post_intent(base, token, {
                "kind": "send",
                "payload": {"target": "beta", "body": "hello"},
            })
        assert exc.value.code == 423
        assert not s.intents_active_dir.exists()
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.usefixtures("small_body_with_headers")
def test_kill_switch_unreadable_fails_closed_423(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    s = _make_store(tmp_path)
    monkeypatch.setattr(s, "supervisor_kill_switch", lambda: None)
    srv, _t, base = _serve(s, enable_actions=True)
    try:
        token = _session(base)["csrf_token"]
        with pytest.raises(urllib.error.HTTPError) as exc:
            _post_intent(base, token, {
                "kind": "send",
                "payload": {"target": "beta", "body": "hello"},
            })
        assert exc.value.code == 423
        problem = json.loads(exc.value.read())
        assert problem["error"] == "executor_state_unreadable"
        assert not s.intents_active_dir.exists()
    finally:
        srv.shutdown()
        srv.server_close()


def test_action_post_absolute_form_accepts_loopback_alias_same_port(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    srv, _t, base = _serve(s, enable_actions=True)
    try:
        token = _session(base)["csrf_token"]
        port = srv.server_address[1]
        host = f"localhost:{port}"
        status, _headers, _body = _raw_post(
            base,
            f"http://localhost:{port}/api/intent",
            host=host,
            origin=f"http://{host}",
            token=token,
            payload={
                "kind": "send",
                "payload": {"target": "beta", "body": "hello"},
            },
        )
        assert status == 202
        assert len(s.list_intents()) == 1
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.usefixtures("small_body_with_headers")
def test_action_post_absolute_form_rejects_wrong_port_without_file(tmp_path: Path) -> None:
    # #226: the early 403 closes the connection, so the small body goes out with its headers
    s = _make_store(tmp_path)
    srv, _t, base = _serve(s, enable_actions=True)
    try:
        token = _session(base)["csrf_token"]
        port = srv.server_address[1]
        wrong_port = port + 1 if port < 65000 else port - 1
        host = f"localhost:{port}"
        status, _headers, body = _raw_post(
            base,
            f"http://localhost:{wrong_port}/api/intent",
            host=host,
            origin=f"http://{host}",
            token=token,
            payload={
                "kind": "send",
                "payload": {"target": "beta", "body": "hello"},
            },
        )
        # #379: the Host gate now refuses a wrong-port absolute target before the action handler runs, with its own
        # plain-text 403 instead of the handler's JSON "bad_host". Still a 403, and still nothing written.
        assert status == 403
        assert b"loopback" in body
        assert not s.intents_active_dir.exists()
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_intents_and_preflight_are_read_only_body_free(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    rec = s.write_intent("send", {"target": "beta", "body": "SECRET", "subject": "S"})
    s.mark_intent_terminal(
        rec["intent_id"], state=Store.INTENT_DENIED,
        code="plan_revalidation_failed",
        error="broadcast/reply semantics drifted; requeue")
    before = _tree_hashes(s.root)
    srv, _t, base = _serve(s, enable_actions=True)
    try:
        with _get(f"{base}/api/intents") as resp:
            payload = json.loads(resp.read())
        assert payload["target_root_index"] == 0
        assert payload["items"][0]["kind"] == "send"
        assert payload["items"][0]["code"] == "plan_revalidation_failed"
        assert "SECRET" not in json.dumps(payload)
        with _get(f"{base}/api/preflight") as resp:
            preflight = json.loads(resp.read())
        assert preflight["target_root_index"] == 0
        assert {c["key"] for c in preflight["checks"]} >= {
            "store_initialized", "operator_actor", "supervisor_scaffolded",
            "supervisor_running", "actions_enabled",
        }
    finally:
        srv.shutdown()
        srv.server_close()
    assert _tree_hashes(s.root) == before


@pytest.mark.usefixtures("small_body_with_headers")
def test_actions_on_intent_route_allows_only_post(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    srv, _t, base = _serve(s, enable_actions=True)
    try:
        req = urllib.request.Request(  # noqa: S310  # nosemgrep
            f"{base}/api/intent", method="PUT", data=b"{}")
        with pytest.raises(urllib.error.HTTPError) as exc:
            _urlopen(req, timeout=5)
        assert exc.value.code == 405
        assert exc.value.headers.get("Allow") == "POST"
    finally:
        srv.shutdown()
        srv.server_close()


def _tree_hashes(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    base = root / ".agenttalk"
    for p in sorted(base.rglob("*")):
        if p.is_file() and p.name != "config.lock":
            out[str(p.relative_to(base))] = hashlib.sha256(
                p.read_bytes()).hexdigest()
    return out


@pytest.mark.usefixtures("small_body_with_headers")
def test_no_mutation_full_tree_hash(tmp_path: Path) -> None:
    """NFR-001 / research D9: the dashboard is read-only BY REGRESSION,
    not just by code review. Content hashes, never mtimes (Windows)."""
    a, b = _make_two_stores(tmp_path)
    # rich state: messages, cursors, thread closure, composing, heartbeat
    a.send(sender="alpha", recipient="beta", kind="review-request",
           subject="s", body="b", meta={"request_id": "r1"})
    a.send(sender="beta", recipient="alpha", kind="review-result",
           subject="re", body="ok", meta={"request_id": "r1"})
    mid = a._scan_messages()[0][0].id
    a.set_cursor("alpha", mid)
    a.close_thread("alpha", "r1", reason="done")
    a.write_composing_intent("beta", "r2", "alpha")
    a.write_heartbeat("alpha")
    b.send(sender="lead", recipient="dev", body="hi")

    before_a, before_b = _tree_hashes(a.root), _tree_hashes(b.root)
    srv, _t, base = _serve_multi(a, b)
    try:
        # Poll several times so the in-memory health-timeline ring is exercised
        # (§5): it must record samples WITHOUT ever touching disk.
        for _ in range(3):
            _state(base)
        for path in ("/dashboard", "/static/console.js", "/static/console.css",
                     "/", f"/messages/{mid}", "/api/attention", "/api/gates",
                     "/api/risk-register", "/api/ownership", "/api/learning",
                     "/api/onboarding", "/api/thread/r1"):
            with _get(f"{base}{path}") as resp:
                resp.read()
        for bad in (f"{base}/messages/zzz-does-not-exist", f"{base}/nope",
                    f"{base}/api/thread/no-such-thread"):
            with pytest.raises(urllib.error.HTTPError):
                _urlopen(bad, timeout=5)
        req = urllib.request.Request(  # noqa: S310  # nosemgrep
            f"{base}/api/state", method="POST", data=b"x")
        with pytest.raises(urllib.error.HTTPError):
            _urlopen(req, timeout=5)
    finally:
        srv.shutdown()
        srv.server_close()
    assert _tree_hashes(a.root) == before_a
    assert _tree_hashes(b.root) == before_b


def test_api_state_perf_smoke(tmp_path: Path) -> None:
    """NFR-003: one build_state() pass over 1,000 validated messages in
    under 2 s (CI hardware is the reference bound — don't tighten).

    The bound is dominated by the store's one-file-per-message scan
    (identical cost to `status`/`recv` at the same size — profiled:
    derivation is ~5 ms, the rest is file opens). An environment whose
    raw IO floor alone exceeds the budget (e.g. aggressive AV scanning
    tmp dirs at ~8 ms/open) cannot meet the reference assumption for
    ANY command, so the test calibrates and skips there rather than
    failing on machine weather. build_state itself is pinned to a
    single scan per root (research D8) — regression on THAT shows up
    on CI as a >2× jump over the floor."""
    s = _make_store(tmp_path)
    for i in range(500):
        s.send(sender="alpha", recipient="beta", body=f"m{i}",
               meta={"request_id": f"rid-{i % 50}"})
        s.send(sender="beta", recipient="alpha", body=f"r{i}",
               meta={"request_id": f"rid-{i % 50}"})
    # IO floor: one raw pass over the same files (what ANY scan costs)
    msg_dir = s.root / ".agenttalk" / "messages"
    start = time.perf_counter()
    for p in msg_dir.iterdir():
        if p.suffix == ".json":
            p.read_bytes()
    floor = time.perf_counter() - start

    roots = [web.RootDescriptor(store=s, label="perf")]
    start = time.perf_counter()
    state = web.build_state(roots)
    elapsed = time.perf_counter() - start
    assert state["roots"][0]["counts"]["messages"] == 1000
    if floor > 1.0:
        pytest.skip(
            f"raw 1k-file scan alone takes {floor:.2f}s here — this "
            f"environment cannot meet the NFR-003 reference bound for any "
            f"command (build_state measured {elapsed:.2f}s)")
    assert elapsed < 2.0, f"build_state took {elapsed:.2f}s at 1k messages"


# ============================================ #239: serve-growth regression
#
# NOTE on test target (#246 review): these tests drive `web._all_messages`
# and `web._validated_for_state` DIRECTLY with real concurrent threads,
# rather than through the full `/api/attention` HTTP route. `/api/attention`
# also aggregates `coordination_stall.build_snapshot()` and
# `supervisor.build_report()`, which independently call `store.valid_messages()`
# on their own, uncoalesced, entirely OUTSIDE the scope of this fix (pre-
# existing, tracked separately per #184) - driving the burst through that
# route conflates their calls with the ones actually being coalesced here,
# making the "how many times did the scan run" assertion unreliable. Calling
# the two coalesced entry points directly is precise and still exercises
# real concurrent HTTP-request-shaped calls (each still runs on its own
# thread, same as a real `ThreadingHTTPServer` handler thread would).


def _pausable_enumeration(store: Store):
    """Patch ``store.messages_dir`` so the scan's FIRST directory listing
    freezes and pauses immediately after being captured (matching the real
    scan's own eager ``sorted(self.messages_dir.iterdir())``) - lets a test
    hold one call's scan open across a concurrent publish or context change,
    deterministically (event-synchronized, not a sleep-and-hope race).
    Returns ``(entered, proceed)``. Only the FIRST call pauses; later calls
    return immediately - the #246 recast never shares a scan, so there is
    no "follower" to gate, only independent callers."""
    class _PausableDirProxy:
        def __init__(self, real_dir):
            self._real_dir = real_dir
            self._first = True

        def iterdir(self):
            listing = list(self._real_dir.iterdir())
            if self._first:
                self._first = False
                entered.set()
                assert proceed.wait(timeout=5), "test never released the paused enumeration"
            return iter(listing)

        def __getattr__(self, name):
            return getattr(self._real_dir, name)

    entered = threading.Event()
    proceed = threading.Event()
    store.messages_dir = _PausableDirProxy(store.messages_dir)
    return entered, proceed


def _pausable_trust(monkeypatch: pytest.MonkeyPatch):
    """Patch ``envelope_snapshot._trust`` to block, ONCE, right after
    computing its (roster-config-digest, required, project, key) tuple.
    Unlike ``_pausable_enumeration`` (which only freezes the file LIST),
    trust is read LIVE, AFTER the scan resolves, by every caller - so
    pausing the scan does NOT freeze a held call's signing verdict; a
    signing-transition test needs trust itself held open across the
    transition. Returns ``(entered, proceed)``."""
    real_trust = web._snapshots._trust
    entered = threading.Event()
    proceed = threading.Event()
    first = [True]

    def paused_trust(store, cfg):
        result = real_trust(store, cfg)
        if first[0]:
            first[0] = False
            entered.set()
            assert proceed.wait(timeout=5), "test never released the paused trust"
        return result

    monkeypatch.setattr(web._snapshots, "_trust", paused_trust)
    return entered, proceed


def test_concurrent_attention_and_lead_chat_requests_bound_scan_concurrency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#246 recast: N concurrent GET /api/attention and /api/lead-chat
    against a REAL in-process server (not called directly - the recast's
    OWN final delta read caught exactly this gap: an earlier regression
    test moved off HTTP and so never exercised the real `/api/attention`
    route, which still ran an independent, unbounded second scan via
    `coordination_stall.build_snapshot(store)` omitting its own
    `valid_messages` argument - `coordination_stall.py` then called
    `store.valid_messages()` itself, bypassing whatever the web-layer
    protected). This instruments BOTH `store._scan_messages_with_paths`
    (what `_all_messages`/`_validated_for_state` funnel through) AND
    `store.valid_messages` (what `coordination_stall.build_snapshot` used to
    call on its own) with a slowed wrapper tracking PEAK CONCURRENT
    invocations - not total count: the recast deliberately gives every
    caller its own fresh scan (no sharing, so freshness holds by
    construction), so total count equals request count by design; bounded
    CONCURRENCY is the property that actually has to hold.

    RED against the real, unmodified `origin/master` `web.py` (confirmed
    directly: no bound of any kind exists there, so N concurrent requests
    produce peak concurrency == N); GREEN with `_scan_semaphore`'s bound in
    place.

    This test measures ONLY the concurrency bound - it asserts zero request
    failures, which is a DIFFERENT contract from the later bounded-wait
    tests (`test_scan_saturation_returns_503_busy_and_thread_count_recovers`
    et al.), which deliberately exceed the wait and expect some requests to
    get a busy 503. On a slow CI runner (observed: macOS CI, both 3.11 and
    3.13), 12 requests queued 6-deep behind a bound of 2 can legitimately
    take longer than `_SCAN_WAIT_TIMEOUT_SECONDS` (3s) to each get a turn,
    which made this test intermittently red for a reason that has nothing
    to do with what it checks. Patch the wait timeout high so this test
    isolates the concurrency bound from the separately-tested wait bound.
    """
    monkeypatch.setattr(web, "_SCAN_WAIT_TIMEOUT_SECONDS", 120.0)
    store = _make_store(tmp_path)
    store.set_role("alpha", "lead")
    for i in range(10):
        store.send(sender="alpha", recipient="beta", body=f"m{i}")

    peak_lock = threading.Lock()
    active: dict[str, int] = {"scan": 0, "valid_messages": 0}
    peak: dict[str, int] = {"scan": 0, "valid_messages": 0}

    def make_slow(kind, real_fn):
        def slow(*args, **kwargs):
            with peak_lock:
                active[kind] += 1
                peak[kind] = max(peak[kind], active[kind])
            time.sleep(0.15)
            try:
                return real_fn(*args, **kwargs)
            finally:
                with peak_lock:
                    active[kind] -= 1
        return slow

    monkeypatch.setattr(store, "_scan_messages_with_paths",
                        make_slow("scan", store._scan_messages_with_paths))
    monkeypatch.setattr(store, "valid_messages",
                        make_slow("valid_messages", store.valid_messages))

    server, thread, base = _serve(store)
    try:
        concurrency = 12
        errors: list[BaseException] = []
        errors_lock = threading.Lock()

        def fire(path: str) -> None:
            try:
                with _urlopen(f"{base}{path}", timeout=15) as resp:
                    resp.read()
            except Exception as exc:  # noqa: BLE001
                with errors_lock:
                    errors.append(exc)

        targets = (["/api/attention"] * (concurrency // 2)
                   + ["/api/lead-chat"] * (concurrency - concurrency // 2))
        with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
            list(pool.map(fire, targets))

        assert not errors, f"requests failed: {errors!r}"
        limit = web._SCAN_CONCURRENCY_LIMIT
        assert peak["scan"] <= limit, (
            f"peak concurrent full-store scans {peak['scan']} exceeded the "
            f"bound {limit}")
        assert peak["valid_messages"] <= limit, (
            f"peak concurrent valid_messages() scans {peak['valid_messages']} "
            f"exceeded the bound {limit} - /api/attention is still running "
            f"an unbounded scan of its own")
    finally:
        server.shutdown()
        server.server_close()


def test_scan_saturation_returns_503_busy_and_thread_count_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#246 recast completion: bounding CONCURRENCY alone left the WAIT
    unbounded - a real browser's arrivals outpacing the bound piled up as
    blocked-but-unfinished handler threads with no plateau (measured: 218
    -> 775 handles, 12 -> 122 threads over 10 minutes, while memory itself
    stayed flat). This closes that: with the scan slowed well past
    `_SCAN_WAIT_TIMEOUT_SECONDS`, firing more concurrent requests than
    `_SCAN_CONCURRENCY_LIMIT` must not let the excess block indefinitely -
    each gets HTTP 503 "busy" within about the timeout (with `Retry-After`
    and the existing unconditional `Cache-Control: no-store`), and ITS OWN
    HANDLER THREAD THEREFORE FINISHES. The others (up to the bound)
    succeed normally. Afterwards, thread count returns to baseline - the
    actual fix for the growth this round's own re-verification found.
    """
    store = _make_store(tmp_path)
    store.send(sender="alpha", recipient="beta", body="m0")
    real_scan = store._scan_messages_with_paths

    # Long relative to the timeout (not just barely longer): concurrent
    # requests do not all reach the semaphore at the exact same instant
    # (connection/accept staggering), so a margin too close to the timeout
    # makes an excess request's ACTUAL wait borderline and racy. A scan
    # several times longer than the timeout keeps every excess request's
    # wait reliably well past it regardless of arrival staggering.
    slow_seconds = web._SCAN_WAIT_TIMEOUT_SECONDS * 3

    def slow_scan(*args, **kwargs):
        time.sleep(slow_seconds)
        return real_scan(*args, **kwargs)

    monkeypatch.setattr(store, "_scan_messages_with_paths", slow_scan)

    server, thread, base = _serve(store)
    try:
        baseline_threads = threading.active_count()
        concurrency = web._SCAN_CONCURRENCY_LIMIT + 2
        results: list[tuple] = []
        results_lock = threading.Lock()

        def fire(_i: int) -> None:
            start = time.time()
            req = urllib.request.Request(f"{base}/api/attention")  # noqa: S310  # nosemgrep
            try:
                with _urlopen(req, timeout=slow_seconds + 15) as resp:
                    status, headers = resp.status, resp.headers
            except urllib.error.HTTPError as exc:
                status, headers = exc.code, exc.headers
            elapsed = time.time() - start
            with results_lock:
                results.append((status, headers, elapsed))

        with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
            list(pool.map(fire, range(concurrency)))

        busy = [r for r in results if r[0] == 503]
        ok = [r for r in results if r[0] == 200]
        assert len(ok) == web._SCAN_CONCURRENCY_LIMIT, (
            f"expected exactly {web._SCAN_CONCURRENCY_LIMIT} requests to succeed, got {len(ok)}")
        assert len(busy) == concurrency - web._SCAN_CONCURRENCY_LIMIT, (
            f"expected the remaining {concurrency - web._SCAN_CONCURRENCY_LIMIT} requests "
            f"to get 503 busy, got {len(busy)}")
        for _status, headers, elapsed in busy:
            assert headers.get("Retry-After") is not None, "503 busy must carry Retry-After"
            assert headers.get("Cache-Control") == "no-store"
            assert elapsed < web._SCAN_WAIT_TIMEOUT_SECONDS + 5, (
                f"a busy response took {elapsed:.1f}s - the handler thread was not "
                f"released promptly")

        # Thread count must return to baseline once the slow "ok" scans finish too.
        deadline = time.time() + slow_seconds + 15
        while threading.active_count() > baseline_threads and time.time() < deadline:
            time.sleep(0.05)
        assert threading.active_count() <= baseline_threads + 1, (
            f"thread count did not return to baseline: {threading.active_count()} "
            f"vs baseline {baseline_threads}")
    finally:
        server.shutdown()
        server.server_close()


def test_validation_stays_inside_the_scan_concurrency_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#246 final round (finding 1): the raw scan and its validation used to
    run as two SEPARATE steps, only the first (``store._scan_messages_with_
    paths``) inside the permit - a confirmation read's probe slowed
    validation instead of the scan and admitted 8 concurrent validators
    against a concurrency bound of 2, because validation ran AFTER the slot
    was released. ``_scan_and_validate_bounded`` now holds ONE permit across
    both steps; slow ``validate_scanned_rows`` directly (not the scan) and
    confirm peak concurrent validator calls never exceeds the bound.

    Like `test_concurrent_attention_and_lead_chat_requests_bound_scan_
    concurrency`, this measures ONLY the concurrency bound and asserts zero
    request failures - a queued request waiting its turn behind the bound
    on a sufficiently slow CI runner could otherwise legitimately exceed
    `_SCAN_WAIT_TIMEOUT_SECONDS` (3s) and get a busy 503, which would be
    a false failure here, not a real one (macOS CI red on the sibling test,
    2026-09-30). Patch the wait timeout high for the same reason.
    """
    monkeypatch.setattr(web, "_SCAN_WAIT_TIMEOUT_SECONDS", 120.0)
    store = _make_store(tmp_path)
    for i in range(5):
        store.send(sender="alpha", recipient="beta", body=f"m{i}")

    peak_lock = threading.Lock()
    active = {"n": 0}
    peak = {"n": 0}
    real_validate = web._snapshots.validate_scanned_rows

    def slow_validate(*args, **kwargs):
        with peak_lock:
            active["n"] += 1
            peak["n"] = max(peak["n"], active["n"])
        time.sleep(0.15)
        try:
            return real_validate(*args, **kwargs)
        finally:
            with peak_lock:
                active["n"] -= 1

    monkeypatch.setattr(web._snapshots, "validate_scanned_rows", slow_validate)

    server, thread, base = _serve(store)
    try:
        concurrency = web._SCAN_CONCURRENCY_LIMIT + 4
        errors: list[BaseException] = []
        errors_lock = threading.Lock()

        def fire(_i: int) -> None:
            try:
                with _urlopen(f"{base}/api/messages", timeout=15) as resp:
                    resp.read()
            except Exception as exc:  # noqa: BLE001
                with errors_lock:
                    errors.append(exc)

        with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
            list(pool.map(fire, range(concurrency)))

        assert not errors, f"requests failed: {errors!r}"
        limit = web._SCAN_CONCURRENCY_LIMIT
        assert peak["n"] <= limit, (
            f"peak concurrent validators {peak['n']} exceeded the bound "
            f"{limit} - validation is escaping the scan's permit scope")
    finally:
        server.shutdown()
        server.server_close()


def _slow_scan(store: Store, *, factor: float = 3.0):
    """Patch ``store._scan_messages_with_paths`` to sleep ``factor *
    _SCAN_WAIT_TIMEOUT_SECONDS`` before running for real. Long relative to
    the timeout (not just barely longer): concurrent requests do not all
    reach the semaphore at the exact same instant (connection/accept
    staggering), so a margin too close to the timeout makes an excess
    request's ACTUAL wait borderline and racy (#246 recast completion's own
    tuning note). Returns the sleep duration in seconds."""
    real_scan = store._scan_messages_with_paths
    slow_seconds = web._SCAN_WAIT_TIMEOUT_SECONDS * factor

    def slow_scan(*args, **kwargs):
        time.sleep(slow_seconds)
        return real_scan(*args, **kwargs)

    store._scan_messages_with_paths = slow_scan
    return slow_seconds


def test_attention_saturation_returns_503_even_on_the_stuck_agent_path(
    tmp_path: Path,
) -> None:
    """#246 final round (finding 2): ``build_attention``'s STUCK-agent
    enrichment (``if agents is None: try: ... except Exception: agents =
    []``) used to catch ``ScanBusy`` too - a saturated scan bound degraded
    SILENTLY into a 200 with an EMPTY items list (no stuck item, no partial
    indicator), instead of the 503 every other saturated source now gets.
    Set up a genuinely stuck agent (so a non-busy response would show a
    STUCK item) and confirm a saturated scan still answers 503 for the
    excess requests, and that every 200 that DOES come back carries the
    stuck item - never a quietly-incomplete success.
    """
    store = _make_store(tmp_path)
    store.write_heartbeat("alpha")
    _write_health(store, "alpha", _hm.STATE_STUCK_SUSPECTED, cli="claude", mode="wrapper-loop")
    slow_seconds = _slow_scan(store)

    server, thread, base = _serve(store)
    try:
        concurrency = web._SCAN_CONCURRENCY_LIMIT + 2
        results: list[tuple] = []
        results_lock = threading.Lock()

        def fire(_i: int) -> None:
            req = urllib.request.Request(f"{base}/api/attention")  # noqa: S310  # nosemgrep
            try:
                with _urlopen(req, timeout=slow_seconds + 25) as resp:
                    status, headers, payload = (
                        resp.status, resp.headers, json.loads(resp.read()))
            except urllib.error.HTTPError as exc:
                status, headers, payload = exc.code, exc.headers, json.loads(exc.read())
            with results_lock:
                results.append((status, headers, payload))

        with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
            list(pool.map(fire, range(concurrency)))

        busy = [r for r in results if r[0] == 503]
        ok = [r for r in results if r[0] == 200]
        assert busy, "saturation never produced a single 503 - test is not exercising the bound"
        for _status, headers, _payload in busy:
            assert headers.get("Retry-After") is not None
            assert headers.get("Cache-Control") == "no-store"
        for _status, _headers, payload in ok:
            assert any(it.get("source") == "stuck" for it in payload.get("items", [])), (
                "a 200 response is missing the stuck item - ScanBusy was silently "
                "swallowed into an empty agents list instead of answering 503")
    finally:
        server.shutdown()
        server.server_close()


def test_threads_saturation_returns_503_busy_never_degraded(tmp_path: Path) -> None:
    """#246 final round (finding 4): ``build_threads_index``'s fail-safe
    catch used to swallow ``ScanBusy`` into a 200 body with ``error:
    "threads_unavailable"`` and no ``Retry-After`` - indistinguishable from a
    genuine ledger corruption, and not retryable the way every other
    saturated source now is. A saturated scan bound must answer 503 instead.
    """
    store = _make_store(tmp_path)
    store.send(sender="alpha", recipient="beta", body="m0")
    slow_seconds = _slow_scan(store)

    server, thread, base = _serve(store)
    try:
        concurrency = web._SCAN_CONCURRENCY_LIMIT + 2
        results: list[tuple] = []
        results_lock = threading.Lock()

        def fire(_i: int) -> None:
            req = urllib.request.Request(f"{base}/api/threads")  # noqa: S310  # nosemgrep
            try:
                with _urlopen(req, timeout=slow_seconds + 20) as resp:
                    status, headers, payload = (
                        resp.status, resp.headers, json.loads(resp.read()))
            except urllib.error.HTTPError as exc:
                status, headers, payload = exc.code, exc.headers, json.loads(exc.read())
            with results_lock:
                results.append((status, headers, payload))

        with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
            list(pool.map(fire, range(concurrency)))

        busy = [r for r in results if r[0] == 503]
        ok = [r for r in results if r[0] == 200]
        assert busy, "saturation never produced a single 503 - test is not exercising the bound"
        for _status, headers, _payload in busy:
            assert headers.get("Retry-After") is not None
            assert headers.get("Cache-Control") == "no-store"
        for _status, _headers, payload in ok:
            assert "error" not in payload, (
                f"a 200 response degraded instead of answering 503: {payload!r}")
    finally:
        server.shutdown()
        server.server_close()


def test_risk_register_saturation_returns_503_busy_never_degraded(tmp_path: Path) -> None:
    """#246 final round (finding 4): ``build_risk_register``'s inner
    (stuck-agent) AND outer (whole-route) fail-safe catches used to swallow
    ``ScanBusy`` into a 200 body with ``partial: true`` / ``errors`` instead
    of the retryable 503 every other saturated source now gets."""
    store = _make_store(tmp_path)
    store.send(sender="alpha", recipient="beta", body="m0")
    slow_seconds = _slow_scan(store)

    server, thread, base = _serve(store)
    try:
        concurrency = web._SCAN_CONCURRENCY_LIMIT + 2
        results: list[tuple] = []
        results_lock = threading.Lock()

        def fire(_i: int) -> None:
            req = urllib.request.Request(f"{base}/api/risk-register")  # noqa: S310  # nosemgrep
            try:
                with _urlopen(req, timeout=slow_seconds + 25) as resp:
                    status, headers, payload = (
                        resp.status, resp.headers, json.loads(resp.read()))
            except urllib.error.HTTPError as exc:
                status, headers, payload = exc.code, exc.headers, json.loads(exc.read())
            with results_lock:
                results.append((status, headers, payload))

        with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
            list(pool.map(fire, range(concurrency)))

        busy = [r for r in results if r[0] == 503]
        ok = [r for r in results if r[0] == 200]
        assert busy, "saturation never produced a single 503 - test is not exercising the bound"
        for _status, headers, _payload in busy:
            assert headers.get("Retry-After") is not None
            assert headers.get("Cache-Control") == "no-store"
        for _status, _headers, payload in ok:
            assert payload.get("partial") is False and "errors" not in payload, (
                f"a 200 response degraded instead of answering 503: {payload!r}")
    finally:
        server.shutdown()
        server.server_close()


def test_lead_chat_get_saturation_returns_503_busy_never_degraded(
    tmp_path: Path,
) -> None:
    """#246 final round: ``build_lead_chat``'s fail-safe catch already
    re-raised ``ScanBusy`` (round 2); this pins it stays that way through an
    HTTP-level saturation run, alongside the newly-fixed sibling routes."""
    store = _make_store(tmp_path)
    store.set_role("alpha", "lead")
    store.write_heartbeat("alpha")
    slow_seconds = _slow_scan(store)

    server, thread, base = _serve(store)
    try:
        concurrency = web._SCAN_CONCURRENCY_LIMIT + 2
        results: list[tuple] = []
        results_lock = threading.Lock()

        def fire(_i: int) -> None:
            req = urllib.request.Request(f"{base}/api/lead-chat")  # noqa: S310  # nosemgrep
            try:
                with _urlopen(req, timeout=slow_seconds + 25) as resp:
                    status, headers, payload = (
                        resp.status, resp.headers, json.loads(resp.read()))
            except urllib.error.HTTPError as exc:
                status, headers, payload = exc.code, exc.headers, json.loads(exc.read())
            with results_lock:
                results.append((status, headers, payload))

        with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
            list(pool.map(fire, range(concurrency)))

        busy = [r for r in results if r[0] == 503]
        ok = [r for r in results if r[0] == 200]
        assert busy, "saturation never produced a single 503 - test is not exercising the bound"
        for _status, headers, _payload in busy:
            assert headers.get("Retry-After") is not None
            assert headers.get("Cache-Control") == "no-store"
        for _status, _headers, payload in ok:
            assert "error" not in payload, (
                f"a 200 response degraded instead of answering 503: {payload!r}")
    finally:
        server.shutdown()
        server.server_close()


def test_lead_chat_answer_post_maps_scan_busy_to_503_not_disconnect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#246 final round (finding 3): only ``do_GET`` mapped ``ScanBusy`` to
    503 - the escalation-answer POST (``_handle_lead_chat_post`` ->
    ``build_lead_chat``) had NO ``ScanBusy`` handling at all, so a saturated
    scan bound on this path used to escape ``do_POST`` as an unhandled
    exception (a bare disconnect client-side) instead of the same retryable
    503 every GET route answers with.

    A genuine real-concurrency race here would need this POST's TWO
    sequential scan-bounded stages inside ``build_lead_chat`` (messages +
    pending_decisions) to line up against the bound at the exact right
    moment - slow and inherently racy. Force the EXACT failure directly
    instead (``build_lead_chat`` raising ``ScanBusy``, precisely what a
    saturated bound raises): deterministic, and still exercises the real
    ``do_POST`` dispatch end to end, proven by the same style already used
    elsewhere in this file (``monkeypatch.setattr(web,
    "_send_authenticated_lead_chat", ...)``) for patching a module-level
    function a request-handler closure calls by bare name.
    """
    store = _make_store(tmp_path)
    store.set_role("alpha", "lead")

    def busy_build_lead_chat(*args, **kwargs):
        raise web.ScanBusy()

    monkeypatch.setattr(web, "build_lead_chat", busy_build_lead_chat)

    server, thread, base = _serve(store, enable_actions=True)
    try:
        token = _session(base)["csrf_token"]
        data = json.dumps({"to_request": "esc-choice", "question_id": "question-id", "body": "ship"}).encode("utf-8")
        req = urllib.request.Request(  # noqa: S310  # nosemgrep
            f"{base}/api/lead-chat", method="POST", data=data,
            headers={
                "Content-Type": "application/json",
                "X-CSRF-Token": token,
                "Origin": base,
            })
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            _urlopen(req, timeout=10)
        exc = exc_info.value
        assert exc.code == 503
        assert exc.headers.get("Retry-After") is not None
        assert exc.headers.get("Cache-Control") == "no-store"
        assert json.loads(exc.read()) == {
            "error": "busy",
            "retry_after": web._SCAN_BUSY_RETRY_AFTER_SECONDS,
        }
    finally:
        server.shutdown()
        server.server_close()


def test_read_after_publication_is_never_missed(tmp_path: Path) -> None:
    """#246 (both the round-1 generation-check and the recast that replaced
    it address this): a request that starts AFTER a message was
    successfully published must see it. Since the recast stops sharing
    scan results entirely - every caller always runs its own fresh scan -
    this holds unconditionally, by construction, with no publication
    signal needed at all. Regression-pins it anyway: pause one call's
    enumeration open (event-synchronized, not a sleep-and-hope race),
    publish a second message via an INDEPENDENT ``Store`` handle (mirroring
    a separate request/connection) while it is held open, then run a
    plain, unblocked SECOND call and confirm it sees both messages -
    exactly the shape a request that starts after the publish has.
    """
    store = _make_store(tmp_path)
    store.send(sender="alpha", recipient="beta", body="first-message")
    cfg = store.load_config()

    entered, proceed = _pausable_enumeration(store)

    held_result = {}
    held = threading.Thread(
        target=lambda: held_result.update(bodies={m.body for m in web._all_messages(store, cfg=cfg)}))
    held.start()
    assert entered.wait(timeout=5), "held call never finished its enumeration"

    independent_store = Store(store.root)
    independent_store.send(sender="alpha", recipient="beta", body="second-message")

    # A plain request starting NOW (after the publish) must see both
    # messages - it runs its own fresh scan, unaffected by the held one.
    msgs, _rejects = web._validated_for_state(store, cfg)
    assert {m.body for m in msgs} == {"first-message", "second-message"}, (
        "a request started after a successful publish did not see it")

    proceed.set()
    held.join(timeout=5)
    assert not held.is_alive()
    # The held call legitimately keeps seeing only what existed when its
    # enumeration ran - it started before the publish.
    assert held_result["bodies"] == {"first-message"}


def test_signing_enforcement_change_is_always_applied_fresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#246 (originally F1, now holds by construction under the recast):
    two concurrent calls, one whose own trust decision predates signing
    enforcement turning on and one whose own trust decision postdates it,
    must each reflect THEIR OWN context - never share a verdict. Since
    nothing is shared anymore, this is a directness check rather than a
    race: it still runs the two calls genuinely concurrently (one held open
    right at its own trust decision while enforcement turns on, the other
    started only after) to pin that a future change cannot reintroduce
    sharing without breaking this test. Uses ``_pausable_trust`` (not
    ``_pausable_enumeration``): trust is read LIVE, AFTER the scan, by
    every caller, so pausing only the scan would not freeze the held
    call's signing verdict at all.
    """
    monkeypatch.setenv("AGENTTALK_HMAC_KEY_FILE", str(tmp_path / "k.key"))
    store = _make_store(tmp_path)
    store.send(sender="alpha", recipient="beta", body="unsigned-body")
    cfg = store.load_config()
    assert store.signing_enforced() is False

    entered, proceed = _pausable_trust(monkeypatch)

    before_result = {}
    before = threading.Thread(
        target=lambda: before_result.update(bodies={m.body for m in web._all_messages(store, cfg=cfg)}))
    before.start()
    assert entered.wait(timeout=5), "the held call never reached its trust decision"

    signing.init_key(store.project_id())
    assert store.signing_enforced() is True

    # A call starting NOW (after enforcement turned on) must reject the
    # unsigned message - its own, independent trust decision.
    msgs, _rejects = web._validated_for_state(store, cfg)
    assert "unsigned-body" not in {m.body for m in msgs}, (
        "a call started after signing enforcement turned on still rendered "
        "an unsigned message")

    proceed.set()
    before.join(timeout=5)
    assert not before.is_alive()
    # The held call legitimately keeps its own (pre-enforcement) verdict.
    assert "unsigned-body" in before_result["bodies"]


def test_roster_change_is_always_applied_fresh(tmp_path: Path) -> None:
    """#246 (originally F1, now holds by construction under the recast):
    same shape as the signing test, for a roster/config change - a call
    starting after an agent is added to the roster must see a message from
    that agent; a call already in flight before the change legitimately
    keeps using the roster it loaded."""
    store = _make_store(tmp_path)
    store.send(sender="alpha", recipient="beta", body="known-agent-body")
    _hand_write_message(store, {
        "id": "20990101-000000-000000-GAMA", "ts": "2099-01-01T00:00:00Z",
        "from": "gamma", "to": "alpha", "kind": "message",
        "subject": "", "body": "new-agent-body", "meta": {},
    })

    entered, proceed = _pausable_enumeration(store)

    before_cfg = store.load_config()
    before_result = {}
    before = threading.Thread(
        target=lambda: before_result.update(
            bodies={m.body for m in web._all_messages(store, cfg=before_cfg)}))
    before.start()
    assert entered.wait(timeout=5), "the held call never finished its enumeration"

    store.add_agent("gamma")

    # A call starting NOW, with a freshly-reloaded cfg, must see gamma's
    # message.
    after_cfg = store.load_config()
    msgs, _rejects = web._validated_for_state(store, after_cfg)
    assert "new-agent-body" in {m.body for m in msgs}, (
        "a call started after the roster change did not see the new agent's message")

    proceed.set()
    before.join(timeout=5)
    assert not before.is_alive()
    # The held call legitimately keeps using the roster it loaded before
    # the change.
    assert "new-agent-body" not in before_result["bodies"]


# ===================================== 0.18.0 (WP02): retired history parity

def test_retired_history_renders_on_message_routes(tmp_path: Path) -> None:
    """FR-004: a retired identity's historical messages must render on the
    dashboard message routes (known roster), matching the thread panel —
    not vanish, and not be flagged invalid."""
    s = Store(tmp_path)
    s.init(["lead", "beta"])
    s.send(sender="beta", recipient="lead", body="HISTORY_FROM_BETA")
    s.send(sender="lead", recipient="beta", body="reply-to-beta")
    s.retire_agent("beta")
    # _all_messages (powers /api/messages, /messages/<id>, index) now sees them
    bodies = {m.body for m in web._all_messages(s)}
    assert "HISTORY_FROM_BETA" in bodies and "reply-to-beta" in bodies
    # and they are NOT reported invalid
    assert s.list_invalid_messages() == []
    # served over HTTP too
    srv, _t, base = _serve(s)
    try:
        with _get(f"{base}/api/messages") as resp:
            payload = json.loads(resp.read())
        served = {m["body"] for m in payload["messages"]}
        assert "HISTORY_FROM_BETA" in served
    finally:
        srv.shutdown()
        srv.server_close()


# ===================================== 0.19.0 (WP01): dashboard polish

def test_api_state_sent_received(tmp_path: Path) -> None:
    """FR-001: additive per-agent sent/received from the same scan."""
    s = Store(tmp_path)
    s.init(["lead", "dev"])
    s.send(sender="lead", recipient="dev", body="a")
    s.send(sender="lead", recipient="dev", body="b")
    s.send(sender="dev", recipient="lead", body="c")
    srv, _t, base = _serve(s)
    try:
        (root,) = _state(base)["roots"]
        by = {a["name"]: a for a in root["agents"]}
        assert by["lead"]["sent"] == 2 and by["lead"]["received"] == 1
        assert by["dev"]["sent"] == 1 and by["dev"]["received"] == 2
        # always-present integers (0 is data, not absent)
        (tmp_path / "x").mkdir()
        s2 = Store(tmp_path / "x")
        s2.init(["solo"])
        srv2, _t2, base2 = _serve(s2)
        try:
            (r2,) = _state(base2)["roots"]
            assert r2["agents"][0]["sent"] == 0
            assert r2["agents"][0]["received"] == 0
        finally:
            srv2.shutdown()
            srv2.server_close()
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_state_edges_basic(tmp_path: Path) -> None:
    """FR-002: edges are directed pair counts, self-excluded, sorted desc."""
    s = Store(tmp_path)
    s.init(["lead", "dev"])
    s.send(sender="lead", recipient="dev", body="a")
    s.send(sender="lead", recipient="dev", body="b")
    s.send(sender="dev", recipient="lead", body="c")
    # a self-addressed barrier message must NOT appear as an edge
    s.send(sender="lead", recipient="lead", kind="message", subject="bump",
           body="x", meta={"barrier": {"version": 1, "scope": "global",
                                       "type": "epoch-bump"}})
    srv, _t, base = _serve(s)
    try:
        (root,) = _state(base)["roots"]
        assert root["edges"] == [
            {"from": "lead", "to": "dev", "count": 2},
            {"from": "dev", "to": "lead", "count": 1},
        ]
        assert "edges_truncated" not in root  # only a few pairs
        # self-pair excluded
        assert all(not (e["from"] == e["to"]) for e in root["edges"])
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_state_edges_include_broadcast_fanout(tmp_path: Path) -> None:
    """FR-002: broadcast fan-out copies count as traffic (one edge per copy)."""
    s = Store(tmp_path)
    s.init(["lead", "a", "b"])
    bid = "bc-1"
    for member in ("a", "b"):
        s.send(sender="lead", recipient=member, kind="question", subject="q",
               body="q", meta={"request_id": bid, "broadcast_id": bid,
                               "audience": ["a", "b"]})
    srv, _t, base = _serve(s)
    try:
        (root,) = _state(base)["roots"]
        edges = {(e["from"], e["to"]): e["count"] for e in root["edges"]}
        assert edges[("lead", "a")] == 1
        assert edges[("lead", "b")] == 1
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_state_edges_truncation(tmp_path: Path) -> None:
    """FR-003: >50 distinct pairs -> capped + truncation signal."""
    s = Store(tmp_path)
    names = ["hub"] + [f"a{i:02d}" for i in range(60)]
    s.init(names)
    for i in range(60):
        s.send(sender="hub", recipient=f"a{i:02d}", body="x")  # 60 distinct pairs
    srv, _t, base = _serve(s)
    try:
        (root,) = _state(base)["roots"]
        assert len(root["edges"]) == 50
        assert root["edges_truncated"] is True
        assert root["edge_limit"] == 50
        # sorted desc then (from,to) — all counts equal here, so stable order
        assert root["edges"] == sorted(
            root["edges"], key=lambda e: (-e["count"], e["from"], e["to"]))
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_state_additive_keys_no_removal(tmp_path: Path) -> None:
    """NFR-001: schema_version stays 1; no existing key removed/renamed; the
    new keys are additive; no body anywhere."""
    s = _make_store(tmp_path)
    s.send(sender="alpha", recipient="beta", kind="review-request",
           subject="r", body="x", meta={"request_id": "q1"})
    srv, _t, base = _serve(s)
    try:
        state = _state(base)
        assert state["schema_version"] == 1
        (root,) = state["roots"]
        # every pre-0.19.0 root key still present
        for k in ("label", "path", "project_id", "errors", "signing_enforced",
                  "epoch", "counts", "agents", "retired", "threads",
                  "broadcasts", "recent"):
            assert k in root, k
        # additive
        assert "edges" in root
        for a in root["agents"]:
            assert "sent" in a and "received" in a
            assert "name" in a and "unread" in a  # prior keys intact
        _assert_no_body_keys(state)
    finally:
        srv.shutdown()
        srv.server_close()


def test_console_renderer_safety(tmp_path: Path) -> None:
    """0.58.0 / invariant §0.8: the served console.js builds DOM via
    createElement/textContent and NEVER via innerHTML — message bodies and all
    bus-derived strings are untrusted, and textContent under script-src 'self'
    is safe. Read the ASSET AS SERVED (not a code constant), so the security
    property is checked on the exact bytes the browser receives."""
    s = _make_store(tmp_path)
    srv, _t, base = _serve(s)
    try:
        with _get(f"{base}/static/console.js") as resp:
            assert resp.headers["Content-Type"].startswith("application/javascript")
            js = resp.read().decode("utf-8")
    finally:
        srv.shutdown()
        srv.server_close()
    assert "textContent" in js
    assert "addEventListener" in js
    assert "/api/session" in js
    assert "/api/intent" in js
    assert "X-CSRF-Token" in js
    assert "tc-avatar-shaped" in js
    assert "avatarShape(agent)" in js
    assert "file.indexOf('/') !== -1" in js
    assert "file.indexOf('\\\\') !== -1" in js
    assert "innerHTML" not in js
    assert "location.reload" not in js
    assert "eval(" not in js
    assert "csrf_token" not in js.split("localStorage", 1)[0]
    assert "sessionStorage" not in js


def test_console_ages_and_staleness_use_server_time_anchor(tmp_path: Path) -> None:
    """#207: wall-clock skew on the browser cannot make a server-timestamped
    event newer/older or keep a failed poll labelled current."""
    if shutil.which("node") is None:
        pytest.skip("node is required for console timestamp test")

    console_js = Path(web.__file__).with_name("web_static") / "console.js"
    src = console_js.read_text(encoding="utf-8")
    marker = "  // ------------------------------------------------------------ loops\n"
    assert marker in src
    src = src.replace(
        marker,
        "  globalThis.__agenttalkConsoleTestHooks = {\n"
        "    acceptState: function (payload) {\n"
        "      stampStatePayload(payload);\n"
        "      lastState = payload;\n"
        "      return payload;\n"
        "    },\n"
        "    liveAge: liveAge,\n"
        "    serverClockText: serverClockText,\n"
        "    pollingStatus: pollingStatus,\n"
        "    keepLastGoodRoots: keepLastGoodRoots,\n"
        "    resetText: resetText\n"
        "  };\n\n" + marker,
        1,
    )
    instrumented = tmp_path / "console-time.instrumented.js"
    instrumented.write_text(src, encoding="utf-8")
    runner = tmp_path / "console-time.js"
    runner.write_text(r"""
const fs = require('node:fs');
const vm = require('node:vm');

let monotonic = 1000;
const ctx = {
  console,
  document: { readyState: 'loading', addEventListener() {} },
  localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
  performance: { now() { return monotonic; } },
  setInterval() {},
  clearInterval() {},
  fetch() { throw new Error('fetch should not run'); },
  __agenttalkConsoleTestHooks: null,
};
ctx.globalThis = ctx;
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), ctx);
vm.runInContext('Date.now = () => Date.parse("2100-01-01T00:00:00Z")', ctx);

const hooks = ctx.__agenttalkConsoleTestHooks;
const payload = {
  generated_at: '2026-08-25T20:00:00Z',
  roots: [],
  sample: { ts: '2026-08-25T19:59:50Z', age_seconds: 10 },
};
hooks.acceptState(payload);
monotonic = 6000;
if (hooks.liveAge(payload.sample) !== 15) {
  throw new Error(`server-relative age mixed in client clock: ${hooks.liveAge(payload.sample)}`);
}
if (hooks.serverClockText() !== '20:00:05 UTC') {
  throw new Error(`server clock was not rendered in UTC: ${hooks.serverClockText()}`);
}
const resetAt = Date.parse('2026-08-25T20:30:00Z') / 1000;
if (hooks.resetText({ resets_at: resetAt }) !== 'resets at 20:30 UTC') {
  throw new Error(`server reset timestamp was not rendered in UTC: ${hooks.resetText({ resets_at: resetAt })}`);
}
if (hooks.pollingStatus().label !== 'Current') {
  throw new Error(`fresh server snapshot was not labelled current: ${hooks.pollingStatus().label}`);
}
monotonic = 60000;   // 59 s after receipt: past 4 * POLL_MS (40 s) with the 10 s poll
if (hooks.pollingStatus().label !== 'Stale') {
  throw new Error(`aged server snapshot was not labelled stale: ${hooks.pollingStatus().label}`);
}
// #1365: a fresh answer that carries old data is not "Current"; the header follows the banner.
const answer = (at, root) => hooks.acceptState(hooks.keepLastGoodRoots({ generated_at: at, roots: [root] }));
const header = () => `${hooks.pollingStatus().label}/${hooks.pollingStatus().tone}`;
const broken = { project_id: 'p', errors: ['config.json cannot be read'] };
answer('2026-08-25T20:01:00Z', { project_id: 'p', agents: [] });
if (header() !== 'Current/current') throw new Error(`healthy root: ${header()}`);
answer('2026-08-25T20:01:10Z', broken);
if (header() !== 'Last known/waiting') throw new Error(`recent kept data: ${header()}`);
answer('2026-08-25T20:02:10Z', broken);
if (header() !== 'Stale/stale') throw new Error(`old kept data: ${header()}`);
answer('2026-08-25T20:02:20Z', { project_id: 'p', agents: [] });
if (header() !== 'Current/current') throw new Error(`repaired root: ${header()}`);
""", encoding="utf-8")
    subprocess.run(["node", str(runner), str(instrumented)], check=True,
                   capture_output=True, text=True)


def test_console_defaults_agent_grid_to_active_run(tmp_path: Path) -> None:
    """#207: stale unwrapped roster history is opt-in via All; supervised
    recovery targets and live unwrapped agents remain in the default scope."""
    if shutil.which("node") is None:
        pytest.skip("node is required for console active-run test")

    console_js = Path(web.__file__).with_name("web_static") / "console.js"
    src = console_js.read_text(encoding="utf-8")
    marker = "  // ------------------------------------------------------------ loops\n"
    assert marker in src
    src = src.replace(
        marker,
        "  globalThis.__agenttalkConsoleTestHooks = {\n"
        "    defaultFilter: state.filter,\n"
        "    filterAgents: filterAgents\n"
        "  };\n\n" + marker,
        1,
    )
    instrumented = tmp_path / "console-active-run.instrumented.js"
    instrumented.write_text(src, encoding="utf-8")
    runner = tmp_path / "console-active-run.js"
    runner.write_text(r"""
const fs = require('node:fs');
const vm = require('node:vm');
const ctx = {
  console,
  document: { readyState: 'loading', addEventListener() {} },
  localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
  performance: { now() { return 0; } },
  setInterval() {},
  clearInterval() {},
  fetch() { throw new Error('fetch should not run'); },
  __agenttalkConsoleTestHooks: null,
};
ctx.globalThis = ctx;
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), ctx);
const hooks = ctx.__agenttalkConsoleTestHooks;
if (hooks.defaultFilter !== 'active') {
  throw new Error(`default filter is ${hooks.defaultFilter}, not active run`);
}
const root = { agents: [
  { name: 'supervised-idle', wrapped: true, health: { state: 'idle_waiting' } },
  { name: 'supervised-exited', wrapped: true, health: { state: 'crashed_or_exited' } },
  { name: 'live-unwrapped', wrapped: false, last_seen_age_seconds: 5,
    health: { state: 'unknown' } },
  { name: 'historical-unwrapped', wrapped: false, last_seen_age_seconds: 500,
    health: { state: 'unknown' } },
] };
const names = hooks.filterAgents(root).map((item) => item.name);
const expected = ['supervised-idle', 'supervised-exited', 'live-unwrapped'];
if (JSON.stringify(names) !== JSON.stringify(expected)) {
  throw new Error(`active-run scope mismatch: ${JSON.stringify(names)}`);
}
""", encoding="utf-8")
    subprocess.run(["node", str(runner), str(instrumented)], check=True,
                   capture_output=True, text=True)


def test_console_cli_child_verdict_overrides_self_reported_health_color(tmp_path: Path) -> None:
    """#105: agent.health is the wrapper's OWN self-report - it cannot notice
    its own CLI child dying. When agent.cli_child_verdict is present and its
    state does not confirm the child healthy, the client must render THAT
    (never a healthy-looking self-report). round-2 review: a hand list of 3
    "bad" states missed 6 CLI_CHILD_*/terminal siblings that ALSO mean gone,
    plus every other non-healthy/future state - fixed with an allowlist of
    the only 2 confirmed-healthy states, so this test checks the family
    match (not an enumeration) AND the fail-closed default for both a
    known-but-different state and a wholly novel one."""
    if shutil.which("node") is None:
        pytest.skip("node is required for console cli_child_verdict test")

    console_js = Path(web.__file__).with_name("web_static") / "console.js"
    src = console_js.read_text(encoding="utf-8")
    marker = "  // ------------------------------------------------------------ loops\n"
    assert marker in src
    src = src.replace(
        marker,
        "  globalThis.__agenttalkConsoleTestHooks = {\n"
        "    agentStateInfo: agentStateInfo\n"
        "  };\n\n" + marker,
        1,
    )
    instrumented = tmp_path / "console-cli-child-verdict.instrumented.js"
    instrumented.write_text(src, encoding="utf-8")
    runner = tmp_path / "console-cli-child-verdict.js"
    runner.write_text(r"""
const fs = require('node:fs');
const vm = require('node:vm');
const ctx = {
  console,
  document: { readyState: 'loading', addEventListener() {} },
  localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
  performance: { now() { return 0; } },
  setInterval() {},
  clearInterval() {},
  fetch() { throw new Error('fetch should not run'); },
  __agenttalkConsoleTestHooks: null,
};
ctx.globalThis = ctx;
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), ctx);
const hooks = ctx.__agenttalkConsoleTestHooks;

var HEALTHY_COLORS = { ok: 1, info: 1, warn: 1, teal: 1 };

// A dead CLI child under an otherwise healthy-looking wrapper: the verdict
// must win, and it must not render like a healthy agent.
var dead = hooks.agentStateInfo({
  health: { state: 'idle_waiting' },
  cli_child_verdict: { state: 'STUCK_OR_DEAD', action: 'warn_only' },
});
if (HEALTHY_COLORS[dead.color]) {
  throw new Error(`confirmed-dead CLI child rendered as healthy: color=${dead.color}`);
}
if (dead.rawHealthState !== 'idle_waiting') {
  throw new Error(`raw self-report was dropped, not demoted: ${JSON.stringify(dead)}`);
}

// round-2 review blocker: a hand list of 3 "bad" states missed the rest of
// the CLI_CHILD_* family. CLI_CHILD_UNKNOWN must be classified the SAME as
// STUCK_OR_DEAD (both "gone", matched by family/prefix, not enumeration).
var missedSibling = hooks.agentStateInfo({
  health: { state: 'working_turn' },
  cli_child_verdict: { state: 'CLI_CHILD_UNKNOWN' },
});
if (HEALTHY_COLORS[missedSibling.color]) {
  throw new Error(`CLI_CHILD_UNKNOWN rendered as healthy: color=${missedSibling.color}`);
}
if (missedSibling.key !== dead.key) {
  throw new Error(
    `CLI_CHILD_UNKNOWN must classify as "gone" the same as STUCK_OR_DEAD (family match, ` +
    `not a hand list): ${JSON.stringify(missedSibling)}`);
}

// A not-gone, not-healthy operational state (an ordinary hold, not the
// CLI_CHILD_* family) must be visibly distinct from BOTH healthy AND
// confirmed-gone - the "class-closing" not-confirmed-healthy tier.
var held = hooks.agentStateInfo({
  health: { state: 'working_turn' },
  cli_child_verdict: { state: 'CONFIG_BLOCKED' },
});
if (HEALTHY_COLORS[held.color]) {
  throw new Error(`CONFIG_BLOCKED rendered as healthy: color=${held.color}`);
}
if (held.key === dead.key) {
  throw new Error('a not-gone hold state must not collapse into "confirmed gone"');
}

// FAIL-CLOSED: a state this client has never heard of (the planner's 23rd
// state) must ALSO default to not-confirmed-healthy, never fall through to
// the self-report just because it matched nothing recognized.
var novel = hooks.agentStateInfo({
  health: { state: 'working_turn' },
  cli_child_verdict: { state: 'SOME_FUTURE_STATE_THIS_CLIENT_HAS_NEVER_SEEN' },
});
if (HEALTHY_COLORS[novel.color]) {
  throw new Error(`an unrecognized future verdict state rendered as healthy: color=${novel.color}`);
}

// No verdict at all (unmanaged agent) -> unchanged raw-health rendering.
var unmanaged = hooks.agentStateInfo({ health: { state: 'working_turn' } });
if (unmanaged.color !== 'ok' || unmanaged.key !== 'working_turn') {
  throw new Error(`unmanaged agent rendering regressed: ${JSON.stringify(unmanaged)}`);
}

// A HEALTHY verdict must not be forced into the unhealthy path.
var healthy = hooks.agentStateInfo({
  health: { state: 'idle_waiting' },
  cli_child_verdict: { state: 'HEALTHY_IDLE', action: 'none' },
});
if (healthy.key !== 'idle_waiting') {
  throw new Error(`a HEALTHY_IDLE verdict should defer to raw health rendering: ${JSON.stringify(healthy)}`);
}
var healthyWorking = hooks.agentStateInfo({
  health: { state: 'working_turn' },
  cli_child_verdict: { state: 'HEALTHY_WORKING', action: 'none' },
});
if (healthyWorking.key !== 'working_turn') {
  throw new Error(`a HEALTHY_WORKING verdict should defer to raw health rendering: ${JSON.stringify(healthyWorking)}`);
}
""", encoding="utf-8")
    subprocess.run(["node", str(runner), str(instrumented)], check=True,
                   capture_output=True, text=True)


def _all_planner_states() -> list[str]:
    """Every literal state string `supervisor._plan_one` can emit, extracted
    directly from the LIVE source (never hand-copied into this test) - see
    the identical helper + rationale in test_doctor.py. Duplicated rather
    than shared: this repo's test modules are self-contained by convention.

    round-3 review minor: assert the healthy allowlist is a SUBSET of the
    extraction rather than a bare length floor - a floor tolerates coverage
    silently shrinking; a subset check fails positively if a rename drops an
    allowlisted state out of the extraction."""
    from agenttalk import supervisor as supervisor_mod

    src = inspect.getsource(supervisor_mod._plan_one)
    states = set(re.findall(r'state\s*=\s*"([A-Z][A-Z0-9_]+)"', src))
    states.update(re.findall(r'_healthy\(\s*"([A-Z][A-Z0-9_]+)"', src))
    assert supervisor_mod.CLI_CHILD_HEALTHY_STATES <= states, (
        f"extraction missed a known-healthy state: "
        f"{supervisor_mod.CLI_CHILD_HEALTHY_STATES - states} not found in {sorted(states)}")
    return sorted(states)


def test_console_cli_child_verdict_never_confirms_health_for_a_non_healthy_state(
    tmp_path: Path,
) -> None:
    """#105 round-2/3/4: drive EVERY planner-emittable state through
    agentStateInfo() with a healthy-looking self-report. Only the two states
    that confirm the child healthy (supervisor.CLI_CHILD_HEALTHY_STATES) may
    defer to that self-report - every other state, known to this client or
    not, must render as not confirmed healthy. One node process loops over
    the full extracted state list so a new planner state is exercised here
    automatically, never a hand-copied enumeration. Also covers: no state's
    label is the overclaiming 'Dead' (round 3), the JS/Python healthy-
    allowlist parity check (round 3 minor 4), and CLI_CHILD_STARTING
    matching LAUNCHING's display severity (round 4)."""
    if shutil.which("node") is None:
        pytest.skip("node is required for console cli_child_verdict test")
    from agenttalk import supervisor as supervisor_mod

    states = _all_planner_states()
    healthy_states = sorted(supervisor_mod.CLI_CHILD_HEALTHY_STATES)
    assert set(healthy_states) <= set(states)  # sanity: extraction saw them too

    console_js = Path(web.__file__).with_name("web_static") / "console.js"
    src = console_js.read_text(encoding="utf-8")
    marker = "  // ------------------------------------------------------------ loops\n"
    assert marker in src
    src = src.replace(
        marker,
        "  globalThis.__agenttalkConsoleTestHooks = {\n"
        "    agentStateInfo: agentStateInfo,\n"
        "    CLI_CHILD_HEALTHY_STATES: CLI_CHILD_HEALTHY_STATES\n"
        "  };\n\n" + marker,
        1,
    )
    instrumented = tmp_path / "console-all-states.instrumented.js"
    instrumented.write_text(src, encoding="utf-8")
    runner = tmp_path / "console-all-states.js"
    runner.write_text(
        "const fs = require('node:fs');\n"
        "const vm = require('node:vm');\n"
        "const ctx = {\n"
        "  console,\n"
        "  document: { readyState: 'loading', addEventListener() {} },\n"
        "  localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },\n"
        "  performance: { now() { return 0; } },\n"
        "  setInterval() {},\n"
        "  clearInterval() {},\n"
        "  fetch() { throw new Error('fetch should not run'); },\n"
        "  __agenttalkConsoleTestHooks: null,\n"
        "};\n"
        "ctx.globalThis = ctx;\n"
        "ctx.window = ctx;\n"
        "vm.createContext(ctx);\n"
        "vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), ctx);\n"
        "const hooks = ctx.__agenttalkConsoleTestHooks;\n"
        "const HEALTHY_COLORS = { ok: 1, info: 1, warn: 1, teal: 1 };\n"
        f"const STATES = {json.dumps(states)};\n"
        f"const HEALTHY_STATES = {json.dumps(healthy_states)};\n"
        "\n"
        "// round-3 review minor (4): JS parity check - console.js hardcodes its\n"
        "// own 2-literal healthy allowlist rather than importing Python's; nothing\n"
        "// stops the two from drifting apart. Assert they match exactly.\n"
        "const jsHealthy = Object.keys(hooks.CLI_CHILD_HEALTHY_STATES).sort();\n"
        "if (JSON.stringify(jsHealthy) !== JSON.stringify(HEALTHY_STATES)) {\n"
        "  throw new Error(`console.js CLI_CHILD_HEALTHY_STATES ${JSON.stringify(jsHealthy)} "
        "does not match supervisor.CLI_CHILD_HEALTHY_STATES ${JSON.stringify(HEALTHY_STATES)}`);\n"
        "}\n"
        "\n"
        "for (const state of STATES) {\n"
        "  const info = hooks.agentStateInfo({\n"
        "    health: { state: 'working_turn' },\n"
        "    cli_child_verdict: { state, action: 'none' },\n"
        "  });\n"
        "  if (HEALTHY_STATES.includes(state)) continue;\n"
        "  if (HEALTHY_COLORS[info.color]) {\n"
        "    throw new Error(`verdict state ${state} is not confirmed healthy but "
        "rendered with a healthy color: ${info.color}`);\n"
        "  }\n"
        "  // round-3 review MAJOR: the gone tier is matched by family, so it\n"
        "  // necessarily includes non-dead states (CLI_CHILD_STARTING, etc.) - the\n"
        "  // chip must never overclaim with the literal word 'Dead' for ANY state.\n"
        "  if (info.label === 'Dead') {\n"
        "    throw new Error(`verdict state ${state} rendered the overclaiming 'Dead' label`);\n"
        "  }\n"
        "}\n"
        "\n"
        "// round-4 review: doctor.py downgrades CLI_CHILD_STARTING to the same\n"
        "// severity as LAUNCHING (\"warn\") via cli_child_verdict_is_launching() -\n"
        "// this surface must match (color 'attn', not 'danger'), even though the\n"
        "// label stays 'Not confirmed alive' (unchanged from round 3).\n"
        "const starting = hooks.agentStateInfo({\n"
        "  health: { state: 'working_turn' },\n"
        "  cli_child_verdict: { state: 'CLI_CHILD_STARTING', action: 'none' },\n"
        "});\n"
        "if (starting.color !== 'attn') {\n"
        "  throw new Error(`CLI_CHILD_STARTING should render at the same severity as "
        "LAUNCHING (attn), got: ${starting.color}`);\n"
        "}\n"
        "if (starting.label !== 'Not confirmed alive') {\n"
        "  throw new Error(`CLI_CHILD_STARTING label regressed: ${starting.label}`);\n"
        "}\n"
        "// round-5 review: the tooltip must agree with colour/key, not just the\n"
        "// label - a mild-severity chip asserting the child is GONE in its hover\n"
        "// is the same overclaim the label fix removed, one layer down.\n"
        "if (starting.desc.indexOf('is gone') !== -1) {\n"
        "  throw new Error(`CLI_CHILD_STARTING tooltip still asserts 'gone': ${starting.desc}`);\n"
        "}\n"
        "if (starting.desc.indexOf('not confirmed healthy') === -1) {\n"
        "  throw new Error(`CLI_CHILD_STARTING tooltip should read 'not confirmed healthy': ${starting.desc}`);\n"
        "}\n"
        "// A genuinely dead sibling must still be the strongest signal (danger),\n"
        "// with a tooltip that agrees - the gone-family control for the above.\n"
        "const stillDead = hooks.agentStateInfo({\n"
        "  health: { state: 'working_turn' },\n"
        "  cli_child_verdict: { state: 'STUCK_OR_DEAD', action: 'warn_only' },\n"
        "});\n"
        "if (stillDead.color !== 'danger') {\n"
        "  throw new Error(`STUCK_OR_DEAD must stay danger-colored, got: ${stillDead.color}`);\n"
        "}\n"
        "if (stillDead.desc.indexOf('is gone') === -1) {\n"
        "  throw new Error(`STUCK_OR_DEAD tooltip should still assert 'gone': ${stillDead.desc}`);\n"
        "}\n",
        encoding="utf-8",
    )
    subprocess.run(["node", str(runner), str(instrumented)], check=True,
                   capture_output=True, text=True)


def test_console_poll_waits_for_slow_endpoint_before_rescheduling(tmp_path: Path) -> None:
    """#207: each endpoint gets one in-flight request and its next cadence starts
    after settlement, so a response slower than POLL_MS cannot stack requests."""
    if shutil.which("node") is None:
        pytest.skip("node is required for console polling test")

    console_js = Path(web.__file__).with_name("web_static") / "console.js"
    src = console_js.read_text(encoding="utf-8")
    marker = "  // ------------------------------------------------------------ boot\n"
    assert marker in src
    src = src.replace(
        marker,
        "  globalThis.__agenttalkConsoleTestHooks = {\n"
        "    startEndpointPoll: startEndpointPoll\n"
        "  };\n\n" + marker,
        1,
    )
    instrumented = tmp_path / "console-poll.instrumented.js"
    instrumented.write_text(src, encoding="utf-8")
    runner = tmp_path / "console-poll.js"
    runner.write_text(r"""
const fs = require('node:fs');
const vm = require('node:vm');

const timers = [];
const ctx = {
  console,
  document: { readyState: 'loading', addEventListener() {} },
  localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
  performance: { now() { return 0; } },
  setTimeout(fn, delay) { timers.push({ fn, delay }); },
  clearTimeout() {},
  setInterval() { throw new Error('data polling must not use setInterval'); },
  clearInterval() {},
  fetch() { throw new Error('fetch should not run'); },
  __agenttalkConsoleTestHooks: null,
};
ctx.globalThis = ctx;
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), ctx);

let calls = 0;
const resolvers = [];
function slowEndpoint() {
  calls += 1;
  return new Promise((resolve) => resolvers.push(resolve));
}
async function flush() {
  for (let i = 0; i < 8; i += 1) await Promise.resolve();
}
(async () => {
  ctx.__agenttalkConsoleTestHooks.startEndpointPoll(slowEndpoint);
  if (calls !== 1 || timers.length !== 0) {
    throw new Error(`poll stacked before settlement: calls=${calls}, timers=${timers.length}`);
  }
  await flush();
  if (calls !== 1 || timers.length !== 0) {
    throw new Error(`pending endpoint was rescheduled: calls=${calls}, timers=${timers.length}`);
  }
  resolvers.shift()();
  await flush();
  if (timers.length !== 1 || timers[0].delay !== 10000) {
    throw new Error(`next poll was not delayed after settlement: ${JSON.stringify(timers)}`);
  }
  const next = timers.shift();
  next.fn();
  if (calls !== 2 || timers.length !== 0) {
    throw new Error(`second slow request stacked: calls=${calls}, timers=${timers.length}`);
  }
})().catch((error) => { console.error(error); process.exitCode = 1; });
""", encoding="utf-8")
    subprocess.run(["node", str(runner), str(instrumented)], check=True,
                   capture_output=True, text=True)


_REFRESH_CLICK_JS = r"""
const fs = require('node:fs');
const vm = require('node:vm');

let timers = [];
let nextTimer = 0;
const open = [];          // requests still waiting for an answer
const asked = [];         // every address asked for
const doubled = [];       // asked for while the same address was still waiting
const ctx = {
  console,
  document: { readyState: 'loading', addEventListener() {}, getElementById() { return null; },
              querySelector() { return null; }, querySelectorAll() { return []; } },
  localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
  performance: { now() { return 0; } },
  setTimeout(fn, delay) { nextTimer += 1; timers.push({ id: nextTimer, fn, delay }); return nextTimer; },
  clearTimeout(id) { timers = timers.filter((t) => t.id !== id); },
  setInterval() {}, clearInterval() {},
  fetch(url) {
    asked.push(String(url));
    if (open.some((r) => r.url === String(url))) doubled.push(String(url));
    return new Promise((resolve, reject) => open.push({ url: String(url), resolve, reject }));
  },
  __agenttalkConsoleTestHooks: null,
};
ctx.globalThis = ctx;
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), ctx);
const hooks = ctx.__agenttalkConsoleTestHooks;

async function flush() { for (let i = 0; i < 12; i += 1) await Promise.resolve(); }
function assert(cond, what) {
  if (!cond) throw new Error(`${what}; asked=${JSON.stringify(asked)} timers=${JSON.stringify(timers)}`);
}
const count = (prefix) => asked.filter((u) => u.startsWith(prefix)).length;
async function answer(prefix, body) {
  const i = open.findIndex((r) => r.url.startsWith(prefix));
  assert(i >= 0, `no open request for ${prefix}`);
  open.splice(i, 1)[0].resolve({ ok: !!body, json: () => Promise.resolve(body) });
  await flush();
}
async function fail(prefix) {
  const i = open.findIndex((r) => r.url.startsWith(prefix));
  assert(i >= 0, `no open request for ${prefix}`);
  open.splice(i, 1)[0].reject(new Error('gone'));
  await flush();
}
const state = (n) => ({ generated_at: `2026-01-01T00:00:0${n}Z`, roots: [] });
const onlyWait = () => timers.length === 1 && timers[0].delay === 10000;

const scenarios = {
  async 'clicks during a request give one more'() {
    hooks.startEndpointPoll(hooks.fetchState);
    hooks.refreshNow(); hooks.refreshNow(); hooks.refreshNow();
    assert(count('/api/state') === 1, 'a second request beside the running one');
    await answer('/api/state', state(1));
    assert(count('/api/state') === 2 && timers.length === 0, 'the follow-up did not start at once');
    await answer('/api/state', state(2));
    assert(count('/api/state') === 2 && onlyWait(), 'not exactly one follow-up and then the full wait');
    assert(hooks.lastState().generated_at.endsWith('02Z'), 'the newer answer is not the one shown');
  },
  async 'a click during the follow-up gives a further one'() {
    hooks.startEndpointPoll(hooks.fetchState);
    hooks.refreshNow();
    await answer('/api/state', state(1));
    hooks.refreshNow();
    await answer('/api/state', state(2));
    assert(count('/api/state') === 3, 'the click during the follow-up was lost');
    await answer('/api/state', state(3));
    assert(count('/api/state') === 3 && onlyWait(), 'more than one further request');
  },
  async 'a click while waiting starts now'() {
    hooks.startEndpointPoll(hooks.fetchState);
    await answer('/api/state', state(1));
    hooks.refreshNow();
    assert(count('/api/state') === 2, 'the click waited for the next regular update');
    await answer('/api/state', state(2));
    assert(onlyWait(), 'not exactly one wait');
    timers.shift().fn();
    assert(count('/api/state') === 3, 'the regular update stopped');
  },
  async 'a failed request still gives one follow-up and no retry'() {
    hooks.startEndpointPoll(hooks.fetchState);
    hooks.refreshNow();
    await fail('/api/state');
    assert(count('/api/state') === 2, 'no follow-up after a failure');
    await fail('/api/state');
    assert(count('/api/state') === 2 && onlyWait(), 'a failed request was retried at once');
  },
  async 'the open view has its own follow-up'() {
    hooks.state.view = 'gates';
    hooks.startEndpointPoll(hooks.fetchGates);
    hooks.refreshNow(); hooks.refreshNow();
    await answer('/api/gates', null);
    assert(count('/api/gates') === 2, 'the view on screen got no follow-up');
    await answer('/api/gates', null);
    assert(count('/api/gates') === 2, 'more than one follow-up for the view');
  },
  async 'a project switch during a slow request does not stop updates'() {
    hooks.state.selectedRootId = 'old';
    hooks.startEndpointPoll(hooks.fetchAttention);
    hooks.state.selectedRootId = 'new';
    hooks.refreshNow();
    await answer('/api/attention?root=old', null);
    await answer('/api/attention?root=new', null);
    if (timers.length) { timers.shift().fn(); }
    assert(asked[asked.length - 1].includes('root=new') && count('/api/attention?root=old') === 1,
      'the new project is not asked for');
  },
  async 'a click during a directly started request gives one more'() {
    hooks.state.view = 'gates';
    hooks.startEndpointPoll(hooks.fetchGates);
    await answer('/api/gates', null);
    hooks.fetchGates();
    clickThrice();
    assert(count('/api/gates') === 2, 'a second request beside the running one');
    await answer('/api/gates', null);
    assert(count('/api/gates') === 3, 'the click was dropped');
    await answer('/api/gates', null);
    assert(count('/api/gates') === 3 && onlyWait(), 'not exactly one follow-up and then the full wait');
  },
  async 'after a switch the old request ends first'() {
    await switchProject();
    clickThrice();
    await answer('/api/attention?root=old', null);
    assert(count('/api/attention?root=new') === 1 && count('/api/attention?root=old') === 1,
      'the old end started something');
    await answer('/api/attention?root=new', null);
    assert(count('/api/attention?root=new') === 2, 'no follow-up for the project on screen');
    await answer('/api/attention?root=new', null);
    assert(count('/api/attention?root=new') === 2, 'more than one follow-up');
  },
  async 'after a switch the old request ends last'() {
    await switchProject();
    clickThrice();
    await answer('/api/attention?root=new', null);
    assert(count('/api/attention?root=new') === 2, 'the click waited behind the old project');
    await answer('/api/attention?root=new', null);
    assert(timers.length === 2, 'the regular updates still wait for the old project');
    const before = asked.length;
    await answer('/api/attention?root=old', null);
    assert(asked.length === before && count('/api/attention?root=new') === 2, 'the old end started something');
  },
  async 'a click before a switch counts for nothing'() {
    await firstProject();
    clickThrice();
    hooks.selectProject('new');
    await answer('/api/attention?root=old', null);
    await answer('/api/attention?root=new', null);
    assert(count('/api/attention?root=old') === 1 && count('/api/attention?root=new') === 1,
      'a click for the old project started a request');
  },
  async 'a failed direct request still gives one follow-up and no retry'() {
    hooks.state.view = 'risk-register';
    hooks.startEndpointPoll(hooks.fetchRiskRegister);
    await answer('/api/risk-register', null);
    hooks.fetchRiskRegister();
    clickThrice();
    await fail('/api/risk-register');
    assert(count('/api/risk-register') === 3, 'no follow-up after a failure');
    await fail('/api/risk-register');
    assert(count('/api/risk-register') === 3 && onlyWait(), 'a failed request was retried at once');
  },
  async 'a view without regular updates gets its follow-up too'() {
    hooks.state.view = 'ownership';
    clickThrice();
    await answer('/api/ownership', null);
    await answer('/api/ownership', null);
    assert(count('/api/ownership') === 2 && timers.length === 0, 'not exactly one follow-up');
  },
};
function clickThrice() { hooks.refreshNow(); hooks.refreshNow(); hooks.refreshNow(); }
async function firstProject() {
  hooks.startEndpointPoll(hooks.fetchState);
  hooks.startEndpointPoll(hooks.fetchAttention);
  await answer('/api/attention', null);
  await answer('/api/state', { ...state(1), roots: [{ project_id: 'old' }, { project_id: 'new' }] });
  assert(hooks.state.selectedRootId === 'old' && count('/api/attention?root=old') === 1, 'setup');
}
async function switchProject() {
  await firstProject();
  hooks.selectProject('new');
  assert(count('/api/attention?root=new') === 1, 'the switch did not ask for the new project');
}
scenarios[process.argv[3]]().then(() => assert(doubled.length === 0, `asked twice at once ${doubled}`))
  .catch((error) => { console.error(error); process.exitCode = 1; });
"""


@pytest.mark.parametrize("scenario", [
    "clicks during a request give one more",
    "a click during the follow-up gives a further one",
    "a click while waiting starts now",
    "a failed request still gives one follow-up and no retry",
    "the open view has its own follow-up",
    "a project switch during a slow request does not stop updates",
    "a click during a directly started request gives one more",
    "after a switch the old request ends first",
    "after a switch the old request ends last",
    "a click before a switch counts for nothing",
    "a failed direct request still gives one follow-up and no retry",
    "a view without regular updates gets its follow-up too",
])
def test_console_refresh_click_is_not_lost(tmp_path: Path, scenario: str) -> None:
    """#370: a click on "Refresh live data" while a request runs gives exactly one more request when it ends; a click
    while the page waits starts one at once. A request that a project switch replaced is not waited for."""
    if shutil.which("node") is None:
        pytest.skip("node is required for console refresh test")

    src = Path(web.__file__).with_name("web_static").joinpath("console.js").read_text(encoding="utf-8")
    marker = "  // ------------------------------------------------------------ boot\n"
    assert marker in src
    hooks = ("startEndpointPoll: startEndpointPoll, refreshNow: refreshNow, state: state, fetchState: fetchState, "
             "fetchGates: fetchGates, fetchAttention: fetchAttention, fetchRiskRegister: fetchRiskRegister, "
             "selectProject: selectProject, lastState: function () { return lastState; }")
    instrumented = tmp_path / "console-refresh.instrumented.js"
    exposed = f"  globalThis.__agenttalkConsoleTestHooks = {{ {hooks} }};\n\n{marker}"
    instrumented.write_text(src.replace(marker, exposed, 1), encoding="utf-8")
    runner = tmp_path / "console-refresh.js"
    runner.write_text(_REFRESH_CLICK_JS, encoding="utf-8")
    done = subprocess.run(["node", str(runner), str(instrumented), scenario], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_console_narrow_layout_collapses_secondary_panels(tmp_path: Path) -> None:
    """#207: secondary material is a closed native details panel at narrow
    widths, while the same panel stays open on desktop and primary panels sort
    ahead of it."""
    if shutil.which("node") is None:
        pytest.skip("node is required for console narrow-layout test")

    static_dir = Path(web.__file__).with_name("web_static")
    src = (static_dir / "console.js").read_text(encoding="utf-8")
    css = (static_dir / "console.css").read_text(encoding="utf-8")
    marker = "  // ------------------------------------------------------------ loops\n"
    assert marker in src
    src = src.replace(
        marker,
        "  globalThis.__agenttalkConsoleTestHooks = {\n"
        "    responsiveSecondary: responsiveSecondary\n"
        "  };\n\n" + marker,
        1,
    )
    instrumented = tmp_path / "console-narrow.instrumented.js"
    instrumented.write_text(src, encoding="utf-8")
    runner = tmp_path / "console-narrow.js"
    runner.write_text(r"""
const fs = require('node:fs');
const vm = require('node:vm');

function node(tag) {
  const attrs = {};
  return {
    tagName: String(tag).toUpperCase(), className: '', textContent: '', children: [], open: false,
    appendChild(child) { this.children.push(child); return child; },
    setAttribute(name, value) { attrs[name] = String(value); },
    getAttribute(name) {
      return Object.prototype.hasOwnProperty.call(attrs, name) ? attrs[name] : null;
    },
    addEventListener() {},
  };
}
// A live MediaQueryList mock: ONE shared object (like the real
// `window.matchMedia(query)` returning an equivalent list for a repeated
// query), so the module-level listener registered against it (once, at
// script load - review rq-2968d93df2bc) can be fired to simulate a real
// viewport crossing the boundary, and so this test can assert exactly how
// many listeners ever accumulate on it.
const mq = { matches: true, _listeners: [] };
function fireMediaChange(matches) {
  mq.matches = matches;
  for (const cb of mq._listeners) cb({ matches });
}
// A minimal "mounted DOM" root, separate from panels that are merely
// CREATED: round 2 of this review (rq-2968d93df2bc) showed that reacting on
// the next RENDER isn't equivalent to reacting on the live DOM when a poll
// is delayed/failed. The fix walks document.querySelectorAll('.tc-secondary-panel')
// on every real media-query change, so this harness must model "currently
// attached to the page" vs "created but discarded" to prove it only ever
// touches what's actually mounted (never a registry that could leak).
const mountRoot = node('main');
function mount(panel) { mountRoot.children.push(panel); return panel; }
function unmount(panel) {
  const idx = mountRoot.children.indexOf(panel);
  if (idx !== -1) mountRoot.children.splice(idx, 1);
}
function hasClass(n, cls) { return String(n.className || '').split(/\s+/).includes(cls); }
function queryAllByClass(root, cls) {
  const out = [];
  (function walk(n) {
    if (hasClass(n, cls)) out.push(n);
    for (const c of n.children || []) walk(c);
  })(root);
  return out;
}
const document = {
  readyState: 'loading', addEventListener() {},
  createElement: node,
  createElementNS(_ns, tag) { return node(tag); },
  querySelectorAll(selector) {
    return queryAllByClass(mountRoot, selector.replace(/^\./, ''));
  },
};
const ctx = {
  console, document,
  localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
  performance: { now() { return 0; } },
  setInterval() {}, clearInterval() {},
  matchMedia() {
    return {
      get matches() { return mq.matches; },
      addEventListener(type, cb) { if (type === 'change') mq._listeners.push(cb); },
    };
  },
  fetch() { throw new Error('fetch should not run'); },
  __agenttalkConsoleTestHooks: null,
};
ctx.globalThis = ctx;
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), ctx);
const hooks = ctx.__agenttalkConsoleTestHooks;

// review rq-2968d93df2bc: a per-panel change listener leaked (1000 rendered
// panels left 1000 live listeners, each closing over a detached node). The
// fix is ONE shared listener registered at module load, not one per panel -
// assert that up front, before creating anything.
if (mq._listeners.length !== 1) {
  throw new Error(`expected exactly one shared change listener at module load, got ${mq._listeners.length}`);
}

// Created narrow: closed, per the existing contract. Mount it - this is the
// panel a real page would currently be displaying.
const mobileContent = node('div');
const panel = mount(hooks.responsiveSecondary('Recent activity', mobileContent));
if (panel.tagName !== 'DETAILS' || panel.open || panel.children[0].tagName !== 'SUMMARY' ||
    panel.children[1] !== mobileContent) {
  throw new Error(`narrow secondary panel did not collapse safely: ${JSON.stringify(panel)}`);
}

// Direct regression for the reviewer's leak repro: render 1000 panels,
// mount-then-immediately-unmount each (simulating 1000 view rebuilds). The
// listener count must stay at exactly one - nothing accumulates per panel,
// and nothing is retained for a panel that is no longer mounted.
for (let i = 0; i < 1000; i++) {
  unmount(mount(hooks.responsiveSecondary('Recent activity', node('div'))));
}
if (mq._listeners.length !== 1) {
  throw new Error(`1000 rendered panels must not accumulate listeners, got ${mq._listeners.length}`);
}

// review rq-2968d93df2bc round 2: the SAME still-mounted node ("panel" from
// above) must react to a live viewport crossing WITHOUT any render/poll in
// between - fetchState keeps last-good state on a failed poll, so depending
// on the next render is not equivalent to the original live-node contract.
fireMediaChange(false);
if (!panel.open) {
  throw new Error('the SAME mounted panel did not reopen on narrow -> wide with no poll in between');
}
fireMediaChange(true);
if (panel.open) {
  throw new Error('the SAME mounted panel did not re-collapse on wide -> narrow with no poll in between');
}

// A panel that was mounted and then discarded (unmounted, as a real view
// teardown would do) must NOT be touched by a later change - proves the fix
// walks the LIVE DOM (querySelectorAll), not a leak-prone registry of every
// panel ever created.
const discardedContent = node('div');
const discarded = mount(hooks.responsiveSecondary('Recent activity', discardedContent));
unmount(discarded);
const discardedOpenBefore = discarded.open;
fireMediaChange(false);
if (discarded.open !== discardedOpenBefore) {
  throw new Error('an unmounted/discarded panel must not be mutated by a later media-query change');
}

// Still exactly one listener after all of the above.
if (mq._listeners.length !== 1) {
  throw new Error(`expected exactly one shared change listener at the end, got ${mq._listeners.length}`);
}
""", encoding="utf-8")
    subprocess.run(["node", str(runner), str(instrumented)], check=True,
                   capture_output=True, text=True)

    narrow_css = css[css.index("@media (max-width: 560px)"):]
    assert ".tc-priority-primary" in narrow_css and "order: -1" in narrow_css
    assert ".tc-secondary-summary" in narrow_css
    assert "responsiveSecondary('Team totals', tiles)" in src
    assert "responsiveSecondary('Recent activity', activityRail(root))" in src


def test_console_agent_state_info_uses_fresh_unwrapped_heartbeat(tmp_path: Path) -> None:
    if shutil.which("node") is None:
        pytest.skip("node is required for console timestamp test")

    console_js = Path(web.__file__).with_name("web_static") / "console.js"
    src = console_js.read_text(encoding="utf-8")
    marker = "  // ------------------------------------------------------------ loops\n"
    assert marker in src
    src = src.replace(
        marker,
        "  globalThis.__agenttalkConsoleTestHooks = {\n"
        "    stateInfo: stateInfo,\n"
        "    agentStateInfo: agentStateInfo,\n"
        "    freshHeartbeat: freshHeartbeat,\n"
        "    monotonicNow: monotonicNow\n"
        "  };\n\n" + marker,
        1,
    )
    instrumented = tmp_path / "console.instrumented.js"
    instrumented.write_text(src, encoding="utf-8")
    runner = tmp_path / "console-agent-state.js"
    runner.write_text(r"""
const fs = require('node:fs');
const vm = require('node:vm');

const source = fs.readFileSync(process.argv[2], 'utf8');
const ctx = {
  console,
  document: { readyState: 'loading', addEventListener() {} },
  localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
  setInterval() {},
  clearInterval() {},
  fetch() { throw new Error('fetch should not run'); },
  __agenttalkConsoleTestHooks: null,
};
ctx.globalThis = ctx;
ctx.window = ctx;
ctx.__agenttalkConsoleTestHooks = {};
vm.createContext(ctx);
vm.runInContext(source, ctx, { filename: 'console.instrumented.js' });
const hooks = ctx.__agenttalkConsoleTestHooks;

function assert(cond, msg) {
  if (!cond) throw new Error(msg);
}
function check(agent, expected) {
  const got = hooks.agentStateInfo(agent);
  for (const [key, value] of Object.entries(expected)) {
    assert(got[key] === value, `${JSON.stringify(agent)} ${key}: ${got[key]} !== ${value}`);
  }
}

check({ health: { state: 'unknown' }, last_seen_age_seconds: 5 },
  { key: 'unwrapped_live', label: 'Active', color: 'teal', grp: 'work', heartbeatOnly: true });
check({ last_seen_age_seconds: 5 },
  { key: 'unwrapped_live', label: 'Active', color: 'teal', grp: 'work', heartbeatOnly: true });
check({ health: { state: 'unknown' }, last_seen_age_seconds: 5, wrapped: false },
  { key: 'unwrapped_live', label: 'Active', color: 'teal', grp: 'work', heartbeatOnly: true });
check({ health: { state: 'unknown' }, last_seen_age_seconds: 121 },
  { key: 'unknown', label: 'Unknown', color: 'gray', grp: 'unknown' });
check({ health: { state: 'unknown' } },
  { key: 'unknown', label: 'Unknown', color: 'gray', grp: 'unknown' });
check({ health: { state: 'unknown' }, last_seen_age_seconds: 5, wrapped: true },
  { key: 'unknown', label: 'Unknown', color: 'gray', grp: 'unknown' });
check({ health: { state: 'working_turn' }, last_seen_age_seconds: 5, wrapped: true },
  { key: 'working_turn', label: 'Working', color: 'ok', grp: 'work', pulse: true });
check({ health: { state: 'idle_waiting' }, last_seen_age_seconds: 5, wrapped: true },
  { key: 'idle_waiting', label: 'Idle \u00b7 waiting', color: 'warn', grp: 'idle' });
assert(hooks.freshHeartbeat({ last_seen_age_seconds: -1 }) === false, 'negative heartbeat fails');

// #207 residual, finding 3: this ctx has NO `performance` global, so
// monotonicNow() must take its fallback branch. A frozen `0` fallback is
// fail-open (every later delta reads permanently "just now"); the fix must
// fall back to a real, advancing wall clock instead.
const before = Date.now();
const stamp = hooks.monotonicNow();
const after = Date.now();
assert(stamp !== 0, 'monotonicNow() fallback must not freeze at 0 when performance is unavailable');
assert(stamp >= before && stamp <= after,
  `monotonicNow() fallback should track Date.now(): ${stamp} not in [${before}, ${after}]`);
""", encoding="utf-8")
    subprocess.run(["node", str(runner), str(instrumented)], check=True,
                   capture_output=True, text=True)


def test_console_gate_card_expired_waiver_renders_as_blocking(tmp_path: Path) -> None:
    """review rq-a7038d8175f2 finding 2: gates.check_gates keeps
    status='waived' for an EXPIRED blocker waiver but sets blocks=True (reason
    'waiver expired or invalid'). A populated Gates view render must show that
    as blocking (red/expired), not the calm purple 'WAIVED' card a still-valid
    waiver gets - a shape-only JSON test cannot catch a frontend styling bug,
    so this actually renders renderGates()/gateCard() and inspects the DOM."""
    if shutil.which("node") is None:
        pytest.skip("node is required for the gate-card render test")

    console_js = Path(web.__file__).with_name("web_static") / "console.js"
    src = console_js.read_text(encoding="utf-8")
    marker = "  // ------------------------------------------------------------ loops\n"
    assert marker in src
    src = src.replace(
        marker,
        "  globalThis.__agenttalkGatesTestHooks = {\n"
        "    renderActiveView: renderActiveView,\n"
        "    setup: function (root, gates) {\n"
        "      lastState = { roots: [root] };\n"
        "      state.selectedRootId = root.project_id;\n"
        "      gatesData = gates;\n"
        "      state.view = 'gates';\n"
        "    }\n"
        "  };\n\n" + marker,
        1,
    )
    instrumented = tmp_path / "console.instrumented.js"
    instrumented.write_text(src, encoding="utf-8")
    runner = tmp_path / "console-gates.js"
    runner.write_text(r"""
const fs = require('node:fs');
const vm = require('node:vm');

function makeNode(tag) {
  const node = {
    tagName: String(tag).toUpperCase(),
    children: [],
    parentNode: null,
    className: '',
    textContent: '',
    attributes: {},
    style: { setProperty(name, value) { this[name] = String(value); } },
    appendChild(child) { this.children.push(child); child.parentNode = this; return child; },
    setAttribute(name, value) {
      this.attributes[name] = String(value);
      if (name === 'class') this.className = String(value);
    },
    getAttribute(name) {
      return Object.prototype.hasOwnProperty.call(this.attributes, name) ? this.attributes[name] : null;
    },
    addEventListener() {},
    // renderActiveView() unconditionally calls snapshotScroll/restoreScroll,
    // which do root.querySelector(<inner-scroller selector>) - a no-match
    // stub is enough, this test does not exercise scroll preservation.
    querySelector() { return null; },
    querySelectorAll() { return []; },
  };
  return node;
}
function hasClass(node, cls) { return String(node.className || '').split(/\s+/).includes(cls); }
function findAllByClass(node, cls, out) {
  if (hasClass(node, cls)) out.push(node);
  for (const child of node.children || []) findAllByClass(child, cls, out);
  return out;
}
function collectText(node) {
  let out = node.textContent || '';
  for (const child of node.children || []) out += ' ' + collectText(child);
  return out;
}
function assert(cond, msg) { if (!cond) throw new Error(msg); }

const main = makeNode('main');
const document = {
  readyState: 'loading',
  createElement: makeNode,
  createElementNS(_ns, tag) { return makeNode(tag); },
  addEventListener() {},
  getElementById(id) { return id === 'main' ? main : null; },
  querySelector() { return null; },
  querySelectorAll() { return []; },
};
const ctx = {
  console, document,
  localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
  setInterval() {}, clearInterval() {},
  fetch() { throw new Error('fetch should not run'); },
  __agenttalkGatesTestHooks: null,
};
ctx.globalThis = ctx;
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), ctx, { filename: 'console.instrumented.js' });
const hooks = ctx.__agenttalkGatesTestHooks;

hooks.setup(
  { label: 'demo', path: 'D:\\work\\demo', project_id: 'project-demo', agents: [] },
  {
    root: 'demo', verdict: 'HOLD', required_gates: ['security-scan'],
    gates: [{
      name: 'security-scan', status: 'waived', severity: 'blocker', scope: 'release',
      blocks: true, reason: 'waiver expired or invalid',
      updated_at: '2026-01-01T00:00:00Z', updated_by: 'alpha',
      evidence: [],
      waiver: {
        operator: 'alpha', date: '2025-01-01T00:00:00Z',
        reason: 'scanner unavailable', scope: 'release',
        expires: '2025-06-01T00:00:00Z',
      },
    }],
    count: 1,
  },
);
hooks.renderActiveView();

const cards = findAllByClass(main, 'tc-gate-card', []);
assert(cards.length === 1, 'expected exactly one gate card');
const card = cards[0];
assert(hasClass(card, 'gate-waived_expired'),
  `expired blocker waiver must render gate-waived_expired, got class=${card.className}`);
assert(!hasClass(card, 'gate-waived'),
  'expired blocker waiver must NOT carry the calm gate-waived class');
const text = collectText(card);
assert(text.includes('WAIVED (EXPIRED)'),
  `expected the expired-waiver label in the card, got: ${text}`);
assert(text.includes('Waiver expired'),
  `expected the waiver box to say it is expired, got: ${text}`);
""", encoding="utf-8")
    subprocess.run(["node", str(runner), str(instrumented)], check=True,
                   capture_output=True, text=True)


def test_console_gate_wall_says_nothing_checked_instead_of_a_green_go(tmp_path: Path) -> None:
    """#711, the display half (the decision is build_gates.nothing_checked, tested in Python above): a GO that
    assessed nothing shows a neutral NOTHING CHECKED chip, not the green GO; a real GO or a HOLD keeps its verdict
    and shows, as visible text beside it, how many gates were assessed (the server's `count`); a payload from a
    server without the field or with a bad value keeps showing the verdict exactly as before."""
    if shutil.which("node") is None:
        pytest.skip("node is required for the gate wall render test")

    console_js = Path(web.__file__).with_name("web_static") / "console.js"
    src = console_js.read_text(encoding="utf-8")
    marker = "  // ------------------------------------------------------------ loops\n"
    assert marker in src
    src = src.replace(
        marker,
        "  globalThis.__agenttalkGatesTestHooks = {\n"
        "    renderActiveView: renderActiveView,\n"
        "    setup: function (root, gates) {\n"
        "      lastState = { roots: [root] };\n"
        "      state.selectedRootId = root.project_id;\n"
        "      gatesData = gates;\n"
        "      state.view = 'gates';\n"
        "    }\n"
        "  };\n\n" + marker,
        1,
    )
    instrumented = tmp_path / "console.instrumented.js"
    instrumented.write_text(src, encoding="utf-8")
    runner = tmp_path / "console-gate-wall.js"
    runner.write_text(r"""
const fs = require('node:fs');
const vm = require('node:vm');

function makeNode(tag) {
  return {
    tagName: String(tag).toUpperCase(), children: [], parentNode: null, className: '', textContent: '',
    attributes: {}, style: { setProperty(name, value) { this[name] = String(value); } },
    appendChild(child) { this.children.push(child); child.parentNode = this; return child; },
    setAttribute(name, value) {
      this.attributes[name] = String(value);
      if (name === 'class') this.className = String(value);
    },
    getAttribute(name) {
      return Object.prototype.hasOwnProperty.call(this.attributes, name) ? this.attributes[name] : null;
    },
    addEventListener() {}, querySelector() { return null; }, querySelectorAll() { return []; },
  };
}
function hasClass(node, cls) { return String(node.className || '').split(/\s+/).includes(cls); }
function findAllByClass(node, cls, out) {
  if (hasClass(node, cls)) out.push(node);
  for (const child of node.children || []) findAllByClass(child, cls, out);
  return out;
}
function assert(cond, msg) { if (!cond) throw new Error(msg); }

const main = makeNode('main');
const document = {
  readyState: 'loading', createElement: makeNode, createElementNS(_ns, tag) { return makeNode(tag); },
  addEventListener() {}, getElementById(id) { return id === 'main' ? main : null; },
  querySelector() { return null; }, querySelectorAll() { return []; },
};
const ctx = {
  console, document, localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
  setInterval() {}, clearInterval() {}, fetch() { throw new Error('fetch should not run'); },
  __agenttalkGatesTestHooks: null,
};
ctx.globalThis = ctx;
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), ctx, { filename: 'console.instrumented.js' });
const hooks = ctx.__agenttalkGatesTestHooks;
const root = { label: 'demo', path: 'D:\\work\\demo', project_id: 'project-demo', agents: [] };
const green = {
  name: 'tests', status: 'green', severity: 'blocker', scope: 'global', blocks: false, reason: 'ok',
  updated_at: '2026-01-01T00:00:00Z', updated_by: 'alpha', evidence: [], waiver: null,
};

function chipFor(payload) {
  main.children = [];
  hooks.setup(root, payload);
  hooks.renderActiveView();
  const chips = findAllByClass(main, 'tc-gate-verdict', []);
  assert(chips.length === 1, 'expected exactly one verdict chip, got ' + chips.length);
  return chips[0];
}
function countText(payload) {
  chipFor(payload);
  const counts = findAllByClass(main, 'tc-gate-count', []);
  assert(counts.length <= 1, 'expected at most one count text, got ' + counts.length);
  return counts.length ? counts[0].textContent : null;
}

// no gate applies: neutral and worded as #733 words it
let chip = chipFor({ root: 'demo', verdict: 'GO', required_gates: [], gates: [], count: 0, nothing_checked: true });
assert(chip.textContent === 'NOTHING CHECKED', 'expected NOTHING CHECKED, got ' + chip.textContent);
assert(hasClass(chip, 'gate-unknown') && !hasClass(chip, 'gate-green'),
  'must be neutral, not green: ' + chip.className);
assert(hasClass(chip, 'gate-nothing-checked'), 'nothing checked needs its contrast modifier');
assert(String(chip.getAttribute('title')).includes('0 applicable gates'), 'title should say 0 applicable gates');
assert(countText({ root: 'demo', verdict: 'GO', required_gates: [], gates: [], count: 0, nothing_checked: true })
  === null,
  'NOTHING CHECKED already says it: no count beside it');

// the near case: one real green blocker is still a green GO
chip = chipFor({ root: 'demo', verdict: 'GO', required_gates: [], gates: [green], count: 1,
  nothing_checked: false, gate_count_known: true });
assert(chip.textContent === 'GO' && hasClass(chip, 'gate-green'),
  'a real GO stays green: ' + chip.textContent + ' ' + chip.className);
assert(!hasClass(chip, 'gate-nothing-checked'), 'the modifier must not affect a real GO');
assert(countText({ root: 'demo', verdict: 'GO', required_gates: [], gates: [green], count: 1,
  nothing_checked: false, gate_count_known: true })
  === '1 applicable gate', 'one assessed gate: the count shows beside the GO');
// several assessed gates (the count is the server's, not a count of rows)
const three = [green, Object.assign({}, green, { name: 'lint' }), Object.assign({}, green, { name: 'docs' })];
assert(countText({ root: 'demo', verdict: 'GO', required_gates: [], gates: three, count: 3,
  nothing_checked: false, gate_count_known: true })
  === '3 applicable gates', 'three assessed gates: the count shows beside the GO');
assert(countText({ root: 'demo', verdict: 'GO', required_gates: [], gates: three, count: 7,
  nothing_checked: false, gate_count_known: true })
  === '7 applicable gates', 'the shown number is the payload count');

// a HOLD is never nothing checked, whatever the flag says
chip = chipFor({ root: 'demo', verdict: 'HOLD', required_gates: [], gates: [], count: 0, nothing_checked: true });
assert(chip.textContent === 'HOLD' && hasClass(chip, 'gate-red'), 'a HOLD stays red: ' + chip.textContent);
assert(!hasClass(chip, 'gate-nothing-checked'), 'the modifier must not affect a HOLD');
// a HOLD shows its count too
const red = Object.assign({}, green, { name: 'security', status: 'red', blocks: true });
assert(countText({ root: 'demo', verdict: 'HOLD', required_gates: [], gates: [green, red],
  count: 2, gate_count_known: true })
  === '2 applicable gates', 'a HOLD shows how many gates were assessed');
// the gate file could not be read: its one row is a diagnostic, not a gate, so the chip shows (HOLD, red) and
// NO count ("1 applicable gate" would be untrue: the real number is unknown)
const diagnostic = Object.assign({}, red, {
  name: '__gate_state__', status: 'unknown', reason: 'could not read gate state',
});
const unreadable = {
  root: 'demo', verdict: 'HOLD', required_gates: [], gates: [diagnostic], count: 1, nothing_checked: false,
  gate_count_known: false,
};
chip = chipFor(unreadable);
assert(chip.textContent === 'HOLD' && hasClass(chip, 'gate-red'),
  'a read error is still a red HOLD: ' + chip.textContent);
assert(countText(unreadable) === null, 'a gate-state read error must not read as "1 applicable gate"');
// a count is shown only when the server says it is known: false, missing or not a real true shows none
for (const known of [false, undefined, null, 'true', 1, 0]) {
  const payload = { root: 'demo', verdict: 'GO', required_gates: [], gates: [green], count: 1, nothing_checked: false };
  if (known !== undefined) payload.gate_count_known = known;
  assert(countText(payload) === null, 'gate_count_known ' + String(known) + ' must show no count text');
  assert(chipFor(payload).textContent === 'GO', 'gate_count_known ' + String(known) + ' still shows the verdict');
}
// a count that is missing or not a whole number >= 0 is not shown (no number is made up)
// JSON.parse('1e400') is Infinity: a number that is not finite must never read "Infinity applicable gates"
for (const bad of [undefined, null, '3', -1, 1.5, NaN, Infinity, -Infinity, JSON.parse('1e400')]) {
  const payload = {
    root: 'demo', verdict: 'GO', required_gates: [], gates: [green], nothing_checked: false, gate_count_known: true,
  };
  if (bad !== undefined) payload.count = bad;
  assert(countText(payload) === null, 'bad count ' + String(bad) + ' must show no count text');
  assert(chipFor(payload).textContent === 'GO', 'bad count ' + String(bad) + ' still shows the verdict');
}

// a server without the field, or with a value that is not a real true: the verdict as before
for (const flag of [undefined, 'true', 1, null]) {
  const payload = { root: 'demo', verdict: 'GO', required_gates: [], gates: [], count: 0 };
  if (flag !== undefined) payload.nothing_checked = flag;
  chip = chipFor(payload);
  assert(chip.textContent === 'GO' && hasClass(chip, 'gate-green'),
    'flag ' + String(flag) + ' must keep the old GO, got ' + chip.textContent);
}
""", encoding="utf-8")
    subprocess.run(["node", str(runner), str(instrumented)], check=True,
                   capture_output=True, text=True)


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_console_nothing_checked_chip_contrast(theme: str) -> None:
    css = (Path(web.__file__).with_name("web_static") / "console.css").read_text(encoding="utf-8")
    tokens = re.search(rf'#app\[data-theme="{theme}"\]\s*\{{([^}}]*)\}}', css)
    assert tokens is not None
    palette = dict(re.findall(r"(--[\w-]+):\s*(#[0-9A-Fa-f]{6})\s*;", tokens.group(1)))
    neutral = re.search(r"\.tc-chip\.gate-unknown,\s*\.tc-chip\.gate-skipped\s*\{([^}]*)\}", css)
    assert neutral is not None
    modifier = re.search(r"\.tc-chip\.gate-nothing-checked\s*\{([^}]*)\}", css)
    # Start from the inherited neutral style so the base and an old-colour
    # mutation fail on the actual ratio, rather than just a missing selector.
    rules = neutral.group(1) + (modifier.group(1) if modifier else "")
    styles = dict(re.findall(r"(color|background):\s*var\((--[\w-]+)\)", rules))
    foreground, background = (palette[styles[prop]] for prop in ("color", "background"))

    def luminance(colour: str) -> float:
        channels = [int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
        linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        return sum(c * weight for c, weight in zip(linear, (0.2126, 0.7152, 0.0722), strict=True))

    high, low = sorted((luminance(foreground), luminance(background)), reverse=True)
    ratio = (high + 0.05) / (low + 0.05)
    assert ratio >= 4.5, f"{theme}: {foreground} on {background} = {ratio:.4f}:1"


def test_console_gate_count_text_is_readable_in_the_light_theme() -> None:
    """#711: the small count beside the verdict used --ink3 (2.88:1 in the light theme; 4.5:1 is the minimum for
    normal text). It must use --ink2 (5.59:1 light, 9.25:1 dark); no palette value changes."""
    css = (Path(web.__file__).with_name("web_static") / "console.css").read_text(encoding="utf-8")
    rule = re.search(r"\.tc-gate-count\s*\{([^}]*)\}", css)
    assert rule is not None
    assert re.search(r"color:\s*var\(--ink2\)", rule.group(1)), rule.group(1)


def test_console_gate_card_renders_evidence_details_and_nonblocker_waiver_expiry(
    tmp_path: Path,
) -> None:
    """PR #129 connector findings (P2 x2):
    1. gateCard only ever rendered evidence.source/by/at/refs, hiding any
       evidence_details field the API deliberately forwards (coverage_percent,
       pr_url, ...) even though it is present in the response.
    2. gateVisualState used `blocks` as the sole expiry test, but
       gates._gate_verdict only sets blocks=true for an expired waiver when
       severity=blocker - a warn/info gate's expired waiver stayed blocks=false
       and rendered as the calm WAIVED state. The server-derived
       `waiver_expired` field is severity-independent; this renders a WARN
       gate with an expired waiver and blocks=false."""
    if shutil.which("node") is None:
        pytest.skip("node is required for the gate-card render test")

    console_js = Path(web.__file__).with_name("web_static") / "console.js"
    src = console_js.read_text(encoding="utf-8")
    marker = "  // ------------------------------------------------------------ loops\n"
    assert marker in src
    src = src.replace(
        marker,
        "  globalThis.__agenttalkGatesTestHooks = {\n"
        "    renderActiveView: renderActiveView,\n"
        "    setup: function (root, gates) {\n"
        "      lastState = { roots: [root] };\n"
        "      state.selectedRootId = root.project_id;\n"
        "      gatesData = gates;\n"
        "      state.view = 'gates';\n"
        "    }\n"
        "  };\n\n" + marker,
        1,
    )
    instrumented = tmp_path / "console.instrumented.js"
    instrumented.write_text(src, encoding="utf-8")
    runner = tmp_path / "console-gates-2.js"
    runner.write_text(r"""
const fs = require('node:fs');
const vm = require('node:vm');

function makeNode(tag) {
  const node = {
    tagName: String(tag).toUpperCase(),
    children: [],
    parentNode: null,
    className: '',
    textContent: '',
    attributes: {},
    style: { setProperty(name, value) { this[name] = String(value); } },
    appendChild(child) { this.children.push(child); child.parentNode = this; return child; },
    setAttribute(name, value) {
      this.attributes[name] = String(value);
      if (name === 'class') this.className = String(value);
    },
    getAttribute(name) {
      return Object.prototype.hasOwnProperty.call(this.attributes, name) ? this.attributes[name] : null;
    },
    addEventListener() {},
    querySelector() { return null; },
    querySelectorAll() { return []; },
  };
  return node;
}
function hasClass(node, cls) { return String(node.className || '').split(/\s+/).includes(cls); }
function findAllByClass(node, cls, out) {
  if (hasClass(node, cls)) out.push(node);
  for (const child of node.children || []) findAllByClass(child, cls, out);
  return out;
}
function collectText(node) {
  let out = node.textContent || '';
  for (const child of node.children || []) out += ' ' + collectText(child);
  return out;
}
function assert(cond, msg) { if (!cond) throw new Error(msg); }

const main = makeNode('main');
const document = {
  readyState: 'loading',
  createElement: makeNode,
  createElementNS(_ns, tag) { return makeNode(tag); },
  addEventListener() {},
  getElementById(id) { return id === 'main' ? main : null; },
  querySelector() { return null; },
  querySelectorAll() { return []; },
};
const ctx = {
  console, document,
  localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
  setInterval() {}, clearInterval() {},
  fetch() { throw new Error('fetch should not run'); },
  __agenttalkGatesTestHooks: null,
};
ctx.globalThis = ctx;
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), ctx, { filename: 'console.instrumented.js' });
const hooks = ctx.__agenttalkGatesTestHooks;

hooks.setup(
  { label: 'demo', path: 'D:\\work\\demo', project_id: 'project-demo', agents: [] },
  {
    root: 'demo', verdict: 'HOLD', required_gates: [],
    gates: [
      {
        name: 'coverage', status: 'green', severity: 'blocker', scope: 'release',
        blocks: false, reason: '', updated_at: '2026-01-01T00:00:00Z', updated_by: 'alpha',
        evidence: [{
          source: 'automation_ci', by: 'alpha', at: '2026-01-01T00:00:00Z',
          refs: ['ci-run-1'], coverage_percent: 91.5, pr_url: 'https://example.invalid/pr/1',
        }],
        evidence_truncated: 0, waiver: null, waiver_expired: false,
      },
      {
        name: 'docs-freshness', status: 'waived', severity: 'warn', scope: 'release',
        blocks: false, reason: 'waiver expired or invalid',
        updated_at: '2026-01-01T00:00:00Z', updated_by: 'alpha',
        evidence: [], evidence_truncated: 0,
        waiver: {
          operator: 'alpha', date: '2025-01-01T00:00:00Z',
          reason: 'known stale, tracked separately', scope: 'release',
          expires: '2020-01-01T00:00:00Z',
        },
        waiver_expired: true,
      },
      {
        name: 'missing-required', status: 'unknown', severity: 'blocker', scope: 'release',
        blocks: true, reason: 'required gate is missing',
        updated_at: '', updated_by: '',
        evidence: [], evidence_truncated: 0, waiver: null, waiver_expired: false,
      },
      {
        name: 'skipped-blocker', status: 'skipped', severity: 'blocker', scope: 'release',
        blocks: true, reason: 'required evidence not run (skipped); use a waiver for not-applicable',
        updated_at: '2026-01-01T00:00:00Z', updated_by: 'alpha',
        evidence: [], evidence_truncated: 0, waiver: null, waiver_expired: false,
      },
    ],
    count: 4,
  },
);
hooks.renderActiveView();

const cards = findAllByClass(main, 'tc-gate-card', []);
assert(cards.length === 4, `expected four gate cards, got ${cards.length}`);

const coverageText = collectText(cards[0]);
assert(coverageText.includes('coverage_percent: 91.5'),
  `expected the forwarded coverage_percent evidence detail, got: ${coverageText}`);
assert(coverageText.includes('pr_url: https://example.invalid/pr/1'),
  `expected the forwarded pr_url evidence detail, got: ${coverageText}`);

const docsCard = cards[1];
assert(hasClass(docsCard, 'gate-waived_expired'),
  `a WARN-severity gate with an expired (blocks=false) waiver must still render ` +
  `gate-waived_expired, got class=${docsCard.className}`);
assert(!hasClass(docsCard, 'gate-waived'),
  'expired non-blocker waiver must NOT carry the calm gate-waived class');
const docsText = collectText(docsCard);
assert(docsText.includes('WAIVED (EXPIRED)'), `expected the expired label, got: ${docsText}`);
// PR #129 connector round-2 finding (console.js:2336): blocks=false here,
// so the waiver box must NOT claim it is blocking.
assert(!docsText.includes('blocking'),
  `an advisory (non-blocking) expired waiver must not say "blocking", got: ${docsText}`);

// PR #129 connector round-2 finding (P1, console.js:2281): a missing
// required gate (status=unknown, blocks=true) and a skipped blocker
// (status=skipped, blocks=true) must render danger (reuse gate-red), not
// the neutral gray unknown/skipped color - both are real HOLD contributors.
const missingCard = cards[2];
assert(hasClass(missingCard, 'gate-red'),
  `a blocking status=unknown gate must render danger (gate-red), got class=${missingCard.className}`);
assert(!hasClass(missingCard, 'gate-unknown'),
  'a blocking gate must not keep the neutral gray unknown class');

const skippedCard = cards[3];
assert(hasClass(skippedCard, 'gate-red'),
  `a blocking status=skipped gate must render danger (gate-red), got class=${skippedCard.className}`);
assert(!hasClass(skippedCard, 'gate-skipped'),
  'a blocking gate must not keep the neutral gray skipped class');

// PR #129 connector round-5 (reviewer-3 F-3 + connector P2, console.js:2339):
// the forced-red CLASS above is a color-only visual escalation - the chip
// TEXT must still say what the gate's real status is, not "RED" (which
// falsely claims a run actually FAILED rather than never ran / was skipped).
const missingChip = findAllByClass(missingCard, 'tc-chip', [])[0];
assert(missingChip.textContent === 'UNKNOWN',
  `a blocking status=unknown gate must show the UNKNOWN label text, not RED, got: ${missingChip.textContent}`);
const skippedChip = findAllByClass(skippedCard, 'tc-chip', [])[0];
assert(skippedChip.textContent === 'SKIPPED',
  `a blocking status=skipped gate must show the SKIPPED label text, not RED, got: ${skippedChip.textContent}`);
""", encoding="utf-8")
    subprocess.run(["node", str(runner), str(instrumented)], check=True,
                   capture_output=True, text=True)


def test_console_fetch_risk_register_stamps_payload_timing(tmp_path: Path) -> None:
    """PR #129 connector finding (P2, console.js:4321): unlike every other
    payload carrying relative ages, fetchRiskRegister skipped
    stampAuxPayload, so items never received _receivedAt - liveAge()'s
    elapsed-time term (monotonicNow() - item._receivedAt) always fell back
    to 0, so the 1s updateAges loop kept reconstructing the SAME age
    forever. Assert every fetched item now carries a numeric _receivedAt."""
    if shutil.which("node") is None:
        pytest.skip("node is required for the risk-register fetch-stamp test")

    console_js = Path(web.__file__).with_name("web_static") / "console.js"
    src = console_js.read_text(encoding="utf-8")
    marker = "  // ------------------------------------------------------------ loops\n"
    assert marker in src
    src = src.replace(
        marker,
        "  globalThis.__agenttalkRiskRegisterFetchHooks = {\n"
        "    setup: function (root) {\n"
        "      lastState = { roots: [root] };\n"
        "      state.selectedRootId = root.project_id;\n"
        "    },\n"
        "    fetchRiskRegister: fetchRiskRegister,\n"
        "    snapshot: function () { return riskRegisterData; }\n"
        "  };\n\n" + marker,
        1,
    )
    instrumented = tmp_path / "console.instrumented.js"
    instrumented.write_text(src, encoding="utf-8")
    runner = tmp_path / "console-risk-register-fetch.js"
    runner.write_text(r"""
const fs = require('node:fs');
const vm = require('node:vm');

function assert(cond, msg) { if (!cond) throw new Error(msg); }

const ctx = {
  console,
  document: { readyState: 'loading', addEventListener() {} },
  localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
  performance: { now() { return 1000; } },
  setInterval() {}, clearInterval() {},
  fetch(_url) {
    return Promise.resolve({
      ok: true,
      json: () => Promise.resolve({
        root_info: { project_id: 'project-demo' },
        target_root_project_id: 'project-demo',
        items: [{
          id: 'gate:release:ci', category: 'gate', category_label: 'Gate blocker',
          severity: 'high', title: 'ci', owner: null, detail: '',
          age_seconds: 30, human_can_unblock_now: true,
        }],
        count: 1, truncated: 0, partial: false, degraded_sources: [],
      }),
    });
  },
  __agenttalkRiskRegisterFetchHooks: null,
};
ctx.globalThis = ctx;
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), ctx, { filename: 'console.instrumented.js' });
const hooks = ctx.__agenttalkRiskRegisterFetchHooks;

hooks.setup({ label: 'demo', path: 'D:\\work\\demo', project_id: 'project-demo', agents: [] });

(async () => {
  hooks.fetchRiskRegister();
  for (let i = 0; i < 8; i += 1) await Promise.resolve();
  const data = hooks.snapshot();
  assert(data, 'riskRegisterData was never set');
  assert(typeof data._receivedAt === 'number',
    `expected the payload itself to carry _receivedAt, got: ${JSON.stringify(data)}`);
  const item = data.items[0];
  assert(typeof item._receivedAt === 'number',
    `expected each risk item to carry _receivedAt (stampAuxPayload recurses into ` +
    `arrays), got: ${JSON.stringify(item)}`);
})().catch((err) => {
  console.error(err && err.stack ? err.stack : err);
  process.exitCode = 1;
});
""", encoding="utf-8")
    subprocess.run(["node", str(runner), str(instrumented)], check=True,
                   capture_output=True, text=True)


def test_console_risk_register_partial_state_renders_incomplete_banner(
    tmp_path: Path,
) -> None:
    """review rq-093f956dd595 B-1: "surface partial/degraded state in
    payload AND view" - a payload-shape assertion alone cannot catch a
    frontend that silently drops the partial/degraded_sources fields. This
    actually renders renderRiskRegister() and inspects the DOM for the
    incomplete-list banner and the truncated-count note."""
    if shutil.which("node") is None:
        pytest.skip("node is required for the risk-register render test")

    console_js = Path(web.__file__).with_name("web_static") / "console.js"
    src = console_js.read_text(encoding="utf-8")
    marker = "  // ------------------------------------------------------------ loops\n"
    assert marker in src
    src = src.replace(
        marker,
        "  globalThis.__agenttalkRiskRegisterTestHooks = {\n"
        "    renderActiveView: renderActiveView,\n"
        "    setup: function (root, riskRegister) {\n"
        "      lastState = { roots: [root] };\n"
        "      state.selectedRootId = root.project_id;\n"
        "      riskRegisterData = riskRegister;\n"
        "      state.view = 'risk-register';\n"
        "    }\n"
        "  };\n\n" + marker,
        1,
    )
    instrumented = tmp_path / "console.instrumented.js"
    instrumented.write_text(src, encoding="utf-8")
    runner = tmp_path / "console-risk-register.js"
    runner.write_text(r"""
const fs = require('node:fs');
const vm = require('node:vm');

function makeNode(tag) {
  const node = {
    tagName: String(tag).toUpperCase(),
    children: [],
    parentNode: null,
    className: '',
    textContent: '',
    attributes: {},
    style: { setProperty(name, value) { this[name] = String(value); } },
    appendChild(child) { this.children.push(child); child.parentNode = this; return child; },
    setAttribute(name, value) {
      this.attributes[name] = String(value);
      if (name === 'class') this.className = String(value);
    },
    getAttribute(name) {
      return Object.prototype.hasOwnProperty.call(this.attributes, name) ? this.attributes[name] : null;
    },
    addEventListener() {},
    querySelector() { return null; },
    querySelectorAll() { return []; },
  };
  return node;
}
function hasClass(node, cls) { return String(node.className || '').split(/\s+/).includes(cls); }
function collectText(node) {
  let out = node.textContent || '';
  for (const child of node.children || []) out += ' ' + collectText(child);
  return out;
}
function assert(cond, msg) { if (!cond) throw new Error(msg); }

const main = makeNode('main');
const document = {
  readyState: 'loading',
  createElement: makeNode,
  createElementNS(_ns, tag) { return makeNode(tag); },
  addEventListener() {},
  getElementById(id) { return id === 'main' ? main : null; },
  querySelector() { return null; },
  querySelectorAll() { return []; },
};
const ctx = {
  console, document,
  localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
  setInterval() {}, clearInterval() {},
  fetch() { throw new Error('fetch should not run'); },
  __agenttalkRiskRegisterTestHooks: null,
};
ctx.globalThis = ctx;
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), ctx, { filename: 'console.instrumented.js' });
const hooks = ctx.__agenttalkRiskRegisterTestHooks;

hooks.setup(
  { label: 'demo', path: 'D:\\work\\demo', project_id: 'project-demo', agents: [] },
  {
    root: 'demo', root_path: 'D:\\work\\demo',
    root_info: { project_id: 'project-demo', label: 'demo', path: 'D:\\work\\demo' },
    target_root_project_id: 'project-demo',
    items: [{
      id: 'onboarding:run-1:drift:d1', category: 'onboarding_drift',
      category_label: 'Doc/code drift', severity: 'high', title: 'a real open risk',
      owner: 'beta', detail: 'scan run', age_seconds: 30, age_unknown: false,
      human_can_unblock_now: true,
    }],
    count: 1,
    truncated: 2,
    partial: true,
    degraded_sources: ['onboarding_run:corrupt-run-1'],
  },
);
hooks.renderActiveView();

const text = collectText(main);
assert(text.includes('incomplete'),
  `expected the header to flag the count as incomplete, got: ${text}`);
assert(text.includes('INCOMPLETE') || text.includes('could not be read'),
  `expected an incomplete-list banner naming the degraded source, got: ${text}`);
assert(text.includes('corrupt-run-1'),
  `expected the degraded source name in the banner, got: ${text}`);
assert(text.includes('a real open risk'),
  `the item that WAS read must still render alongside the partial banner: ${text}`);
assert(text.includes('2') && text.includes('not shown'),
  `expected the truncated-count note, got: ${text}`);
""", encoding="utf-8")
    subprocess.run(["node", str(runner), str(instrumented)], check=True,
                   capture_output=True, text=True)


def test_console_all_dashboard_views_render_smoke_non_empty_main(tmp_path: Path) -> None:
    if shutil.which("node") is None:
        pytest.skip("node is required for console all-views render smoke test")

    console_js = Path(web.__file__).with_name("web_static") / "console.js"
    src = console_js.read_text(encoding="utf-8")
    marker = "  // ------------------------------------------------------------ loops\n"
    assert marker in src
    src = src.replace(
        marker,
        "  globalThis.__agenttalkConsoleTestHooks = {\n"
        "    state: state,\n"
        "    renderChrome: renderChrome,\n"
        "    renderActiveView: renderActiveView,\n"
        "    setPayloads: function (payloads) {\n"
        "      lastState = payloads.lastState;\n"
        "      attentionData = payloads.attentionData;\n"
        "      leadChatData = payloads.leadChatData;\n"
        "      learningData = payloads.learningData;\n"
        "      onboardingData = payloads.onboardingData;\n"
        "      intentsData = payloads.intentsData;\n"
        "      threadCache = payloads.threadCache;\n"
        "      actionSession.enabled = true;\n"
        "      actionSession.token = 'test-token';\n"
        "      actionSession.pending = false;\n"
        "      actionSession.error = '';\n"
        "    }\n"
        "  };\n\n" + marker,
        1,
    )
    instrumented = tmp_path / "console.instrumented.js"
    instrumented.write_text(src, encoding="utf-8")
    runner = tmp_path / "console-all-views.js"
    runner.write_text(r"""
const fs = require('node:fs');
const vm = require('node:vm');

function makeNode(tag) {
  const node = {
    tagName: String(tag).toUpperCase(),
    children: [],
    parentNode: null,
    firstChild: null,
    attributes: {},
    className: '',
    textContent: '',
    disabled: false,
    id: '',
    value: '',
    rows: 0,
    placeholder: '',
    selectedIndex: -1,
    options: [],
    scrollTop: 0,
    style: {
      setProperty(name, value) { this[name] = String(value); },
    },
    classList: {
      contains(cls) {
        return String(node.className || '').split(/\s+/).includes(cls);
      },
    },
    appendChild(child) {
      this.children.push(child);
      child.parentNode = this;
      this.firstChild = this.children[0] || null;
      if (this.tagName === 'SELECT' && child.tagName === 'OPTION') this.options = this.children;
      return child;
    },
    removeChild(child) {
      const idx = this.children.indexOf(child);
      if (idx !== -1) this.children.splice(idx, 1);
      child.parentNode = null;
      this.firstChild = this.children[0] || null;
      if (this.tagName === 'SELECT') this.options = this.children;
      return child;
    },
    replaceChild(next, prev) {
      const idx = this.children.indexOf(prev);
      if (idx === -1) return this.appendChild(next);
      this.children[idx] = next;
      next.parentNode = this;
      prev.parentNode = null;
      this.firstChild = this.children[0] || null;
      if (this.tagName === 'SELECT') this.options = this.children;
      return prev;
    },
    setAttribute(name, value) {
      this.attributes[name] = String(value);
      if (name === 'class') this.className = String(value);
      if (name === 'id') this.id = String(value);
    },
    getAttribute(name) {
      return Object.prototype.hasOwnProperty.call(this.attributes, name)
        ? this.attributes[name]
        : null;
    },
    addEventListener() {},
    querySelector(selector) {
      if (selector[0] === '.') return findByClass(this, selector.slice(1));
      if (selector[0] === '#') return findById(this, selector.slice(1));
      return null;
    },
    querySelectorAll(selector) {
      const found = [];
      collectMatches(this, selector, found);
      return found;
    },
    closest(selector) {
      let cur = this;
      const classes = selector.split(',').map((s) => s.trim()).filter((s) => s[0] === '.')
        .map((s) => s.slice(1));
      while (cur) {
        if (classes.some((cls) => hasClass(cur, cls))) return cur;
        cur = cur.parentNode;
      }
      return null;
    },
  };
  return node;
}

function hasClass(node, cls) {
  return String(node.className || '').split(/\s+/).includes(cls);
}

function findById(node, id) {
  if (node.id === id || node.attributes.id === id) return node;
  for (const child of node.children || []) {
    const got = findById(child, id);
    if (got) return got;
  }
  return null;
}

function findByClass(node, cls) {
  if (hasClass(node, cls)) return node;
  for (const child of node.children || []) {
    const got = findByClass(child, cls);
    if (got) return got;
  }
  return null;
}

function collectMatches(node, selector, found) {
  if (selector[0] === '.' && hasClass(node, selector.slice(1))) found.push(node);
  if (selector[0] === '#' && (node.id === selector.slice(1) || node.attributes.id === selector.slice(1))) {
    found.push(node);
  }
  for (const child of node.children || []) collectMatches(child, selector, found);
}

function collectText(node) {
  let out = node.textContent || '';
  for (const child of node.children || []) out += collectText(child);
  return out;
}

function assert(cond, msg) {
  if (!cond) throw new Error(msg);
}

const source = fs.readFileSync(process.argv[2], 'utf8');
const app = makeNode('div');
app.setAttribute('id', 'app');
const topbar = makeNode('header');
topbar.setAttribute('id', 'topbar');
const sidebar = makeNode('aside');
sidebar.setAttribute('id', 'sidebar');
const main = makeNode('main');
main.setAttribute('id', 'main');
const document = {
  body: makeNode('body'),
  title: '',
  activeElement: null,
  readyState: 'loading',
  createElement: makeNode,
  createElementNS(_ns, tag) { return makeNode(tag); },
  addEventListener() {},
  getElementById(id) { return findById(this.body, id); },
  querySelector(selector) {
    if (selector === '#topbar .tc-clock') {
      const bar = this.getElementById('topbar');
      return bar ? findByClass(bar, 'tc-clock') : null;
    }
    return this.body.querySelector(selector);
  },
  querySelectorAll(selector) { return this.body.querySelectorAll(selector); },
};
document.body.appendChild(app);
app.appendChild(topbar);
app.appendChild(sidebar);
app.appendChild(main);
const ctx = {
  console,
  document,
  localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
  setInterval() {},
  clearInterval() {},
  fetch() { throw new Error('fetch should not run'); },
  __agenttalkConsoleTestHooks: null,
};
ctx.globalThis = ctx;
ctx.window = ctx;
ctx.__agenttalkConsoleTestHooks = {};
vm.createContext(ctx);
vm.runInContext(source, ctx, { filename: 'console.instrumented.js' });
const hooks = ctx.__agenttalkConsoleTestHooks;

const now = Date.now();
const iso = new Date(now - 30_000).toISOString();
const root = {
  label: 'demo-root',
  path: 'D:\\work\\demo-root',
  project_id: 'project-demo-id',
  operator: { principal: 'operator', label: 'Operator', role_label: 'operator' },
  counts: { closed_threads: 1 },
  agents: [
    {
      name: 'codex-test',
      cli: 'codex',
      role: 'tester',
      groups: ['qa'],
      model: 'sonnet',
      reasoning_effort: 'high',
      task: 'Smoke every dashboard view',
      wrapped: true,
      restartable: true,
      health: { state: 'working_turn' },
      last_seen: iso,
      last_seen_age_seconds: 5,
      sent: 4,
      received: 6,
      rate_used_pct: 22,
      context_used_pct: 41,
      capacity: {
        confidence: 'fresh',
        primary: { label: '5h', used_pct: 22, reset_in_seconds: 1800 },
        secondary: { label: 'weekly', used_pct: 33, reset_in_seconds: 7200 },
        context: { used_pct: 41, tokens: 41000, window_size: 100000 },
      },
      health_timeline: [
        { state: 'working_turn', seconds: 900 },
        { state: 'idle_waiting', seconds: 300 },
      ],
      owned_domains: [{ name: 'dashboard', globs: ['src/agenttalk/web_static/*'] }],
    },
    {
      name: 'claude-lead',
      cli: 'claude',
      role: 'lead',
      task: 'Route QA work',
      wrapped: true,
      health: { state: 'idle_waiting' },
      last_seen: iso,
      last_seen_age_seconds: 12,
      sent: 7,
      received: 5,
      capacity: { confidence: 'unknown', reason: 'not reported' },
    },
    {
      name: 'stuck-agent',
      cli: 'claude',
      role: 'developer',
      task: 'Needs restart',
      wrapped: true,
      restartable: true,
      health: { state: 'stuck_suspected' },
      last_seen: iso,
      last_seen_age_seconds: 900,
      sent: 1,
      received: 2,
      capacity: { confidence: 'stale' },
    },
  ],
  edges: [
    { from: 'claude-lead', to: 'codex-test', count: 4 },
    { from: 'codex-test', to: 'stuck-agent', count: 2 },
  ],
  threads: [{
    request_id: 'rid-qa',
    opener: 'claude-lead',
    opener_peer: 'codex-test',
    opener_kind: 'question',
    subject: 'All views QA task',
    next_owner: 'codex-test',
    active_review: true,
    mission: 'smoke-mission',
    wp_id: 'WP-QA',
    ts: iso,
    age_seconds: 30,
    verdict: 'accepted',
  }],
  recent: [
    {
      id: 'm2', ts: iso, age_seconds: 20,
      from: 'codex-test', to: 'claude-lead', kind: 'message',
      subject: 'PASS evidence',
    },
    {
      id: 'm1', ts: iso, age_seconds: 40,
      from: 'claude-lead', to: 'codex-test', kind: 'question',
      subject: 'All views QA task',
    },
  ],
};

const payloads = {
  lastState: { roots: [root], _fetchedAt: now },
  attentionData: {
    count: 5,
    items: [
      {
        source: 'escalation',
        source_label: 'ESCALATION',
        severity: 'high',
        title: 'Operator decision needed',
        detail: 'Choose release path',
        prompt_excerpt: 'Can I publish v0.72.1 now?',
        agent: 'claude-lead',
        request_id: 'esc-1',
        answerable: true,
        ts: iso,
        age_seconds: 90,
      },
      {
        source: 'stuck',
        source_label: 'STUCK',
        severity: 'med',
        title: 'stuck-agent may need restart',
        detail: 'No progress heartbeat',
        agent: 'stuck-agent',
        ts: iso,
        age_seconds: 900,
      },
      {
        source: 'supervisor',
        source_label: 'SUPERVISOR HOLD',
        severity: 'high',
        title: 'supervisor process-tree HOLD: codex-test',
        detail: 'Automatic teardown is HOLD because the tree is truncated.',
        recommendation: 'no scripted remedy applies in this state.',
        configured_launch: {
          source: 'supervisor.json',
          mode: 'detached',
          argv: ['C:\\Python\\python.exe', '-m', 'agenttalk', 'wrap', '--for', 'codex-test'],
          cwd: 'D:\\work\\demo-root',
        },
        restart_request: {
          request_id: 'rr-progressing',
          state: 'applied_pending_readiness',
          pending_progress: true,
        },
        agent: 'codex-test',
        ts: iso,
        age_seconds: 5,
      },
      {
        source: 'supervisor',
        source_label: 'SUPERVISOR HOLD',
        severity: 'high',
        title: 'supervisor process-tree HOLD: beta',
        detail: 'Automatic teardown is HOLD because the tree is invalid.',
        recommendation: (
          'The identity-accounting warning fills the bounded recommendation. ' + 'x'.repeat(300)
        ).slice(0, 300),
        configured_launch_unavailable: 'the agent has no supervisor.json launch entry',
        restart_request: {
          request_id: null,
          state: 'blocked_by_process_tree_hold',
          pending_progress: false,
          unavailable: true,
        },
        agent: 'beta',
        ts: iso,
        age_seconds: 4,
      },
      {
        source: 'supervisor',
        source_label: 'SUPERVISOR HOLD',
        severity: 'high',
        title: 'supervisor process-tree HOLD: gamma',
        recommendation: (
          'A restart request is blocked by this refusal and is not pending progress.'
        ),
        restart_request: {
          request_id: 'rr-blocked',
          state: 'blocked_by_process_tree_hold',
          pending_progress: false,
        },
        agent: 'gamma',
        ts: iso,
        age_seconds: 3,
      },
    ],
  },
  leadChatData: {
    status: 'live',
    available: true,
    operator: 'operator',
    lead: 'claude-lead',
    request_id: 'lead-chat-rid',
    messages: [
      { from: 'operator', kind: 'message', body: 'please gate after QA', ts: iso, age_seconds: 55 },
      { from: 'claude-lead', kind: 'message', body: 'route received', ts: iso, age_seconds: 45 },
    ],
    pending_decisions: [{
      request_id: 'esc-1',
      sender: 'codex-test',
      decision: 'Need operator choice',
      recommendation: 'hold until QA evidence lands',
      options: ['hold', 'go'],
      priority: 'high',
      ts: iso,
      age_seconds: 75,
    }],
    liveness: { state: 'idle_waiting', reason: 'listening' },
  },
  learningData: {
    root: 'demo-root',
    counts: { total: 1, active: 1, proposed: 0, accepted: 1, retired: 0, review_due: 0, stale: 0, exposures: 2 },
    lessons: [{
      domain_id: 'process',
      key: 'review.final-sha',
      note_id: 'kn-lesson',
      scope: 'review',
      status: 'accepted',
      active: true,
      trigger: 'Review the final SHA',
      body: 'Always review the final candidate, not an earlier draft.',
      author: 'codex-test',
      owner: 'codex-test',
      curator: 'claude-lead',
      evidence_ref: 'rq-final-review',
      applies_to: ['review'],
      exposure: {
        count: 2,
        agents: [{ agent: 'codex-test', count: 2 }],
        last_request_id: 'rid-qa',
        last_context_scope: 'review',
      },
    }],
    recent_exposures: [{
      domain_id: 'process',
      key: 'review.final-sha',
      agent: 'codex-test',
      request_id: 'rid-qa',
      context_scope: 'review',
      evidence_ref: 'rq-final-review',
      exposed_at: iso,
    }],
    problems: { knowledge: [], exposures: [] },
    note: 'Exposure means surfaced to an agent turn, not proven application.',
  },
  onboardingData: {
    root: 'demo-root',
    counts: {
      total: 1,
      showing: 1,
      active: 1,
      blocked: 1,
      segments: 1,
      accepted_segments: 1,
      claims: 1,
      confirmed_claims: 1,
      conflicted_claims: 0,
      needs_human_claims: 0,
      open_drift: 1,
      open_unknowns: 1,
      blocking_unknowns: 1,
      blocking_records: 1,
      human_needed: 1,
      invalid_lines: 0,
      truncated: 0,
    },
    runs: [{
      id: 'ob-api',
      title: 'API onboarding',
      objective: 'Map the API before implementation starts.',
      base_ref: 'main',
      lead: 'claude-lead',
      state: 'scanning',
      active: true,
      blocked: true,
      updated_at: iso,
      counts: {
        segments: 1,
        accepted_segments: 1,
        claims: 1,
        confirmed_claims: 1,
        needs_human_claims: 0,
        open_drift: 1,
        open_unknowns: 1,
        blocking_unknowns: 1,
        blocking_records: 1,
        human_needed: 1,
      },
      records: {
        segment: [{
          kind: 'segment',
          key: 'cli',
          status: 'accepted',
          summary: 'CLI parser and README command reference mapped.',
          actor: 'codex-test',
          owner: 'codex-test',
          paths: ['src/agenttalk/cli.py', 'README.md'],
        }],
        claim: [{
          kind: 'claim',
          key: 'cli.parser.source',
          status: 'confirmed',
          summary: 'Parser is the command surface authority.',
          actor: 'codex-test',
          source: 'code',
          confidence: 'high',
        }],
        drift: [{
          kind: 'drift',
          key: 'docs.cli.reference',
          status: 'open',
          summary: 'README command table may lag parser help.',
          segment: 'cli',
          source: 'docs',
          confidence: 'medium',
        }],
        unknown: [{
          kind: 'unknown',
          key: 'release.owner',
          status: 'open',
          summary: 'Need operator confirmation of the release owner.',
          blocking: true,
        }],
      },
      problems: [],
    }],
    problems: [],
    note: 'Onboarding records pointer evidence.',
  },
  intentsData: {
    target_root_label: 'demo-root',
    items: [{ intent_id: 'intent-1', kind: 'send', state: 'queued', code: 'queued' }],
  },
  threadCache: {
    'project-demo-id|rid-qa': {
      request_id: 'rid-qa',
      subject: 'All views QA task',
      participants: ['claude-lead', 'codex-test'],
      messages: [
        { id: 't1', from: 'claude-lead', kind: 'question', body: 'smoke every view', ts: iso, age_seconds: 30 },
        { id: 't2', from: 'codex-test', kind: 'message', body: 'PASS evidence', ts: iso, age_seconds: 10 },
      ],
    },
  },
};

const cases = [
  { view: 'overview', expected: ['Who', 'Health attention', 'need a human', 'codex-test'] },
  { view: 'flow', expected: ['talking to whom', 'Active threads', 'All views QA task'] },
  {
    view: 'attention',
    expected: [
      'Human attention queue',
      'Operator decision needed',
      'Can I publish v0.72.1 now?',
      'stuck-agent',
      'no scripted remedy applies in this state.',
      'Configured detached launch',
      'C:\\\\Python\\\\python.exe',
      'D:\\work\\demo-root',
      'Configured detached launch unavailable: the agent has no supervisor.json launch entry',
      'A restart request is blocked by this refusal and is not pending progress.',
    ],
  },
  { view: 'lead-chat', expected: ['Lead chat', 'Direct channel', 'route received'] },
  {
    view: 'learning',
    expected: [
      'Learning',
      'Accepted lessons',
      'Always review the final candidate',
      'surfaced, not proven applied',
    ],
  },
  {
    view: 'onboarding',
    expected: [
      'Onboarding',
      'Analysis runs',
      'API onboarding',
      'README command table may lag parser help',
      'Human-needed blockers',
    ],
  },
  { view: 'sessions', sessionRid: 'rid-qa', expected: ['Sessions', 'All views QA task', 'smoke every view'] },
  { view: 'agent', selectedAgent: 'stuck-agent', expected: ['stuck-agent', 'Restart with context', 'Supervisor'] },
  {
    view: 'agent',
    selectedAgent: 'codex-test',
    expected: ['codex-test', 'Supervisor', 'Skill', 'tester', 'sonnet', 'high'],
  },
];

for (const tc of cases) {
  hooks.setPayloads(payloads);
  hooks.state.view = tc.view;
  hooks.state.selectedRootId = root.project_id;
  hooks.state.selectedAgent = tc.selectedAgent || null;
  hooks.state.sessionRid = tc.sessionRid || null;
  hooks.state.filter = 'all';
  main.children = [];
  main.firstChild = null;
  main.textContent = '';
  hooks.renderChrome();
  hooks.renderActiveView();
  const text = collectText(main).replace(/\s+/g, ' ').trim();
  const topbarText = collectText(topbar).replace(/\s+/g, ' ').trim();
  const pathNode = findByClass(topbar, 'tc-project-path');
  assert(main.children.length > 0, `${tc.view} did not append content`);
  assert(text.length > 0, `${tc.view} rendered an empty main pane`);
  assert(topbarText.includes('demo-root'), `${tc.view} missing project label`);
  assert(topbarText.includes('D:\\work\\demo-root'), `${tc.view} missing project path`);
  assert(pathNode && pathNode.getAttribute('title') === 'D:\\work\\demo-root',
    `${tc.view} missing full accessible project path`);
  assert(document.title.includes('demo-root'), `${tc.view} title missing project`);
  assert(document.title.toLowerCase().includes(tc.view === 'lead-chat' ? 'lead chat' : tc.view),
    `${tc.view} title missing view: ${document.title}`);
  for (const expected of tc.expected) {
    assert(text.includes(expected), `${tc.view} missing expected text: ${expected}\nrendered: ${text}`);
  }
  if (tc.view === 'attention') {
    const restartLines = main.querySelectorAll('.tc-attn-restart');
    assert(restartLines.length === 1,
      `attention: expected exactly one blocked restart line, got ${restartLines.length}`);
  }
  if (tc.view === 'overview') {
    // v0.75.1: the runtime-identity line renders ONLY for agents with a model.
    // codex-test has model 'sonnet' + effort 'high'; claude-lead / stuck-agent
    // have neither, so the row is OMITTED for them (absent-not-null, no crash).
    const runtimeLines = main.querySelectorAll('.tc-agent-runtime');
    assert(runtimeLines.length === 1,
      `overview: expected exactly 1 runtime line (only codex-test has a model), got ${runtimeLines.length}`);
    const rtText = collectText(runtimeLines[0]).replace(/\s+/g, ' ').trim();
    assert(rtText.includes('Codex') && rtText.includes('Sonnet'),
      `overview: runtime line missing prettified 'Codex ... Sonnet': ${rtText}`);
    assert(rtText.includes('high'),
      `overview: runtime line missing effort 'high': ${rtText}`);
  }
  if (tc.view === 'agent' && tc.selectedAgent === 'codex-test') {
    // v0.75.1: read-only Skill row (role) alongside the v0.75.0 Model row.
    // supRow builds spans only (no input controls) -> the card stays read-only.
    const keys = main.querySelectorAll('.tc-sup-key').map((n) => collectText(n).trim());
    assert(keys.includes('Skill'),
      `detail: Supervisor missing read-only Skill row (keys: ${keys.join(', ')})`);
    assert(keys.includes('Model'),
      `detail: Supervisor missing Model row (keys: ${keys.join(', ')})`);
  }
}

// v0.76.0 (codex P1, r4): an error-as-data /api/attention 200 (200 body with a non-empty
// errors[] and count=0/items=[]) is a COLLECTION FAILURE, not a confirmed-empty queue. The
// attention view must say so — never "All clear" — and the topbar health verdict must not
// paint a green "Healthy / nothing needs you".
hooks.setPayloads(Object.assign({}, payloads, {
  attentionData: { root: root.project_id, count: 0, items: [], errors: ['attention collection failed'] },
}));
hooks.state.view = 'attention';
hooks.state.selectedRootId = root.project_id;
hooks.state.selectedAgent = null;
hooks.state.sessionRid = null;
hooks.state.filter = 'all';
main.children = [];
main.firstChild = null;
main.textContent = '';
hooks.renderChrome();
hooks.renderActiveView();
{
  const atext = collectText(main).replace(/\s+/g, ' ').trim();
  assert(/Can.?t read the human queue/.test(atext),
    `attention-error: missing collection-failure message: ${atext}`);
  assert(!atext.includes('All clear'),
    `attention-error: must NOT claim "All clear" when the queue failed to build: ${atext}`);
  const tb = collectText(topbar).replace(/\s+/g, ' ').trim();
  assert(!tb.includes('Healthy'), `attention-error: topbar must not read "Healthy": ${tb}`);
  assert(!/nothing needs you/.test(tb), `attention-error: topbar must not read all-clear: ${tb}`);
}

// v0.76.0 (codex P1, r5): a stale (aged-out) zero-agent state must NOT paint a CONFIRMED
// "No agents running yet" in the OVERVIEW GRID — that empty state is a second render path
// the top-bar verdict fix didn't cover. Grid + topbar must both read "Connecting…".
{
  const zeroRoot = Object.assign({}, root, { agents: [], threads: [], recent: [] });
  hooks.setPayloads(Object.assign({}, payloads, {
    lastState: { roots: [zeroRoot], _fetchedAt: 0 },                 // aged-out => stale
    attentionData: { root: zeroRoot.project_id, count: 0, items: [], _fetchedAt: 600000 },  // fresh empty
  }));
  hooks.state.now = 600000;   // 600s >> STATE_STALE_MS (4*POLL_MS) => state feed is stale
  hooks.state.view = 'overview';
  hooks.state.selectedRootId = zeroRoot.project_id;
  hooks.state.selectedAgent = null;
  hooks.state.sessionRid = null;
  hooks.state.filter = 'all';
  main.children = [];
  main.firstChild = null;
  main.textContent = '';
  hooks.renderChrome();
  hooks.renderActiveView();
  const otext = collectText(main).replace(/\s+/g, ' ').trim();
  assert(!otext.includes('No agents running yet'),
    `stale-zero overview: grid must NOT claim "No agents running yet" when state is stale: ${otext}`);
  assert(/Connecting/.test(otext),
    `stale-zero overview: grid should show a connecting/unavailable state: ${otext}`);
  const tb2 = collectText(topbar).replace(/\s+/g, ' ').trim();
  assert(!tb2.includes('Healthy'), `stale-zero overview: topbar must not read "Healthy": ${tb2}`);
  assert(/Connecting/.test(tb2), `stale-zero overview: topbar should read Connecting: ${tb2}`);
}

// v0.76.0 (trust contract): a STALE-but-empty /api/attention payload (no errors, aged-out
// _fetchedAt) must NOT render the green "All clear" — the queue view must say it's out of
// date, mirroring the top-bar staleness gate.
{
  hooks.setPayloads(Object.assign({}, payloads, {
    attentionData: { root: root.project_id, count: 0, items: [], _fetchedAt: 0 },
  }));
  hooks.state.now = 600000;   // aged-out beyond ATTENTION_STALE_MS (4*POLL_MS)
  hooks.state.view = 'attention';
  hooks.state.selectedRootId = root.project_id;
  hooks.state.selectedAgent = null;
  hooks.state.sessionRid = null;
  hooks.state.filter = 'all';
  main.children = [];
  main.firstChild = null;
  main.textContent = '';
  hooks.renderChrome();
  hooks.renderActiveView();
  const stext = collectText(main).replace(/\s+/g, ' ').trim();
  assert(!stext.includes('All clear'),
    `stale-attention: must NOT claim "All clear" from a stale payload: ${stext}`);
  assert(/out of date|stale/i.test(stext),
    `stale-attention: should say the queue status is out of date: ${stext}`);
}

// v0.76.0 (codex r5b P1): a stale NON-EMPTY attention payload preserves its last-known cards
// but must QUALIFY them (banner + "N open · stale"), never present an unqualified current
// "N open" while the topbar says the feed is uncertain.
{
  hooks.setPayloads(Object.assign({}, payloads, {
    attentionData: Object.assign({}, payloads.attentionData, { _fetchedAt: 0 }),  // stale, 2 items, no errors
  }));
  hooks.state.now = 600000;   // aged-out beyond ATTENTION_STALE_MS
  hooks.state.view = 'attention';
  hooks.state.selectedRootId = root.project_id;
  hooks.state.selectedAgent = null;
  hooks.state.sessionRid = null;
  hooks.state.filter = 'all';
  main.children = [];
  main.firstChild = null;
  main.textContent = '';
  hooks.renderChrome();
  hooks.renderActiveView();
  const nstext = collectText(main).replace(/\s+/g, ' ').trim();
  assert(/last-known|out of date|Reconnecting/i.test(nstext),
    `stale-nonempty-attention: must show a stale/last-known banner: ${nstext}`);
  assert(nstext.includes('stale'),
    `stale-nonempty-attention: header must qualify the count as stale (not a bare "N open"): ${nstext}`);
  assert(nstext.includes('Operator decision needed'),
    `stale-nonempty-attention: last-known cards must still be preserved: ${nstext}`);
  const tb3 = collectText(topbar).replace(/\s+/g, ' ').trim();
  assert(!tb3.includes('Healthy') && !/nothing needs you/.test(tb3),
    `stale-nonempty-attention: topbar must not read all-clear: ${tb3}`);
}
""", encoding="utf-8")
    subprocess.run(["node", str(runner), str(instrumented)], check=True,
                   capture_output=True, text=True)


def test_console_project_switch_uses_ids_resets_context_and_drops_stale_data(
    tmp_path: Path,
) -> None:
    if shutil.which("node") is None:
        pytest.skip("node is required for console project-switch test")

    console_js = Path(web.__file__).with_name("web_static") / "console.js"
    src = console_js.read_text(encoding="utf-8")
    marker = "  // ------------------------------------------------------------ loops\n"
    assert marker in src
    src = src.replace(
        marker,
        "  var testQueuedCallbacks = 0;\n"
        "  globalThis.__agenttalkConsoleTestHooks = {\n"
        "    setState: function (payload, projectId) {\n"
        "      lastState = payload;\n"
        "      state.selectedRootId = projectId;\n"
        "    },\n"
        "    setDrillIns: function () {\n"
        "      state.view = 'agent';\n"
        "      state.selectedAgent = 'alpha';\n"
        "      state.sessionRid = 'rid-old';\n"
        "      threadCache = {'project-a|rid-old': {request_id: 'rid-old'}};\n"
        "      attentionData = {root_info: {project_id: 'project-a'}, count: 7};\n"
        "    },\n"
        "    setDrafts: function () {\n"
        "      composerState.mode = 'broadcast';\n"
        "      composerState.target = 'alpha';\n"
        "      composerState.audienceKind = 'group';\n"
        "      composerState.audienceValue = 'project-a-reviewers';\n"
        "      composerState.kind = 'question';\n"
        "      composerState.subject = 'project A subject';\n"
        "      composerState.body = 'project A body';\n"
        "      answerComposerState = {'rid-shared': 'project A answer'};\n"
        "      leadChatComposerState.body = 'project A lead chat';\n"
        "    },\n"
        "    applyProjectSelection: applyProjectSelection,\n"
        "    reconcileProjectSelection: reconcileProjectSelection,\n"
        "    fetchRootPayloads: fetchRootPayloads,\n"
        "    fetchAttention: fetchAttention,\n"
        "    enableActions: function () {\n"
        "      actionSession.enabled = true;\n"
        "      actionSession.token = 'test-token';\n"
        "      actionSession.pending = false;\n"
        "      actionSession.error = '';\n"
        "    },\n"
        "    postTestIntent: function () {\n"
        "      postIntent({kind: 'send', payload: {target: 'beta', body: 'captured A'}},\n"
        "        false, function () { testQueuedCallbacks += 1; });\n"
        "    },\n"
        "    rootUrl: rootUrl,\n"
        "    snapshot: function () {\n"
        "      return {\n"
        "        projectId: state.selectedRootId,\n"
        "        view: state.view,\n"
        "        selectedAgent: state.selectedAgent,\n"
        "        sessionRid: state.sessionRid,\n"
        "        threadKeys: Object.keys(threadCache),\n"
        "        attention: attentionData,\n"
        "        actionPending: actionSession.pending,\n"
        "        actionError: actionSession.error,\n"
        "        queuedCallbacks: testQueuedCallbacks,\n"
        "        composer: {\n"
        "          mode: composerState.mode,\n"
        "          target: composerState.target,\n"
        "          audienceKind: composerState.audienceKind,\n"
        "          audienceValue: composerState.audienceValue,\n"
        "          kind: composerState.kind,\n"
        "          subject: composerState.subject,\n"
        "          body: composerState.body,\n"
        "        },\n"
        "        answerKeys: Object.keys(answerComposerState).sort(),\n"
        "        sharedAnswer: answerComposerState['rid-shared'] || '',\n"
        "        leadChatBody: leadChatComposerState.body,\n"
        "      };\n"
        "    }\n"
        "  };\n\n" + marker,
        1,
    )
    instrumented = tmp_path / "console-project.instrumented.js"
    instrumented.write_text(src, encoding="utf-8")
    runner = tmp_path / "console-project-switch.js"
    runner.write_text(r"""
const fs = require('node:fs');
const vm = require('node:vm');

function assert(cond, msg) {
  if (!cond) throw new Error(msg);
}

const calls = [];
function deferredFetch(url) {
  return new Promise((resolve) => calls.push({ url: String(url), resolve }));
}
function response(ok, data) {
  return { ok, status: ok ? 200 : 404, json() { return Promise.resolve(data || {}); } };
}
async function flush() {
  for (let i = 0; i < 8; i += 1) await Promise.resolve();
}
function assertProjectADrafts(snapshot, context) {
  assert(JSON.stringify(snapshot.composer) === JSON.stringify({
    mode: 'broadcast',
    target: 'alpha',
    audienceKind: 'group',
    audienceValue: 'project-a-reviewers',
    kind: 'question',
    subject: 'project A subject',
    body: 'project A body',
  }), `${context} changed generic draft: ${JSON.stringify(snapshot.composer)}`);
  assert(JSON.stringify(snapshot.answerKeys) === JSON.stringify(['rid-shared']) &&
    snapshot.sharedAnswer === 'project A answer',
    `${context} changed answer draft: ${JSON.stringify(snapshot)}`);
  assert(snapshot.leadChatBody === 'project A lead chat',
    `${context} changed lead-chat draft: ${JSON.stringify(snapshot)}`);
}
function assertDraftsCleared(snapshot, context) {
  assert(JSON.stringify(snapshot.composer) === JSON.stringify({
    mode: 'send',
    target: '',
    audienceKind: 'all',
    audienceValue: '',
    kind: 'message',
    subject: '',
    body: '',
  }), `${context} retained generic draft: ${JSON.stringify(snapshot.composer)}`);
  assert(snapshot.answerKeys.length === 0 && snapshot.sharedAnswer === '',
    `${context} retained answer draft: ${JSON.stringify(snapshot)}`);
  assert(snapshot.leadChatBody === '',
    `${context} retained lead-chat draft: ${JSON.stringify(snapshot)}`);
}

const historyValues = [];
const document = {
  readyState: 'loading',
  title: '',
  addEventListener() {},
  getElementById() { return null; },
  querySelector() { return null; },
  querySelectorAll() { return []; },
  createElement() { return {}; },
  createElementNS() { return {}; },
};
const ctx = {
  console,
  document,
  location: { pathname: '/dashboard', search: '', hash: '' },
  history: { replaceState(_state, _title, value) { historyValues.push(String(value)); } },
  URL,
  URLSearchParams,
  localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
  setInterval() {},
  clearInterval() {},
  fetch: deferredFetch,
  __agenttalkConsoleTestHooks: null,
};
ctx.globalThis = ctx;
ctx.window = ctx;
ctx.__agenttalkConsoleTestHooks = {};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), ctx);
const hooks = ctx.__agenttalkConsoleTestHooks;

(async () => {
  const rootA = {
    label: 'project [aaaa1111]', path: 'D:\\one\\project',
    project_id: 'project-a', agents: [{name: 'alpha'}],
  };
  const rootB = {
    label: 'project [bbbb2222]', path: 'D:\\two\\project',
    project_id: 'project-b', agents: [{name: 'alpha'}],
  };
  hooks.setState({ roots: [rootA, rootB] }, rootA.project_id);
  hooks.setDrillIns();
  hooks.setDrafts();

  hooks.setState({ roots: [rootA, rootB], generated_at: 'same-project-poll' }, rootA.project_id);
  assert(!hooks.reconcileProjectSelection(), 'same-project poll changed the project');
  let snapshot = hooks.snapshot();
  assertProjectADrafts(snapshot, 'same-project poll');

  hooks.enableActions();
  hooks.postTestIntent();
  assert(calls.length === 1 && calls[0].url.startsWith('/api/intent') &&
    calls[0].url.includes('root=project-a'),
    `in-flight POST was not captured for project A: ${JSON.stringify(calls)}`);
  const inFlightPost = calls[0];
  assert(hooks.applyProjectSelection(rootB.project_id), 'POST-time project switch failed');
  snapshot = hooks.snapshot();
  assert(!snapshot.actionPending,
    `project switch retained project A pending state: ${JSON.stringify(snapshot)}`);
  assertDraftsCleared(snapshot, 'A-to-B switch');
  inFlightPost.resolve(response(true, {
    root_info: { project_id: rootA.project_id },
    target_root_project_id: rootA.project_id,
    intent_id: 'intent-a',
    state: 'queued',
  }));
  await flush();
  snapshot = hooks.snapshot();
  assert(snapshot.projectId === rootB.project_id, 'POST response changed the selected project');
  assert(snapshot.queuedCallbacks === 0 && snapshot.actionError === '' && !snapshot.actionPending,
    `stale project-A POST response affected project B: ${JSON.stringify(snapshot)}`);
  assertDraftsCleared(snapshot, 'stale project-A completion');
  assert(calls.length === 1, 'stale POST response triggered current-project refetches');

  assert(hooks.applyProjectSelection(rootA.project_id), 'switch back before attention failed');
  snapshot = hooks.snapshot();
  assertDraftsCleared(snapshot, 'B-to-A switch');
  hooks.fetchAttention();
  assert(calls.length === 2 && calls[1].url.includes('root=project-a'),
    `initial attention was not project scoped: ${JSON.stringify(calls)}`);
  const staleAttention = calls[1];

  assert(hooks.applyProjectSelection(rootB.project_id), 'project switch was rejected');
  snapshot = hooks.snapshot();
  assert(snapshot.projectId === rootB.project_id, 'selected project id did not change');
  assert(snapshot.view === 'overview', 'agent drill-in did not return to overview');
  assert(snapshot.selectedAgent === null && snapshot.sessionRid === null,
    'root-bound drill-ins were not cleared');
  assert(snapshot.threadKeys.length === 0 && snapshot.attention === null,
    'root-bound caches were not cleared');
  assert(historyValues.at(-1).includes('root=project-b'),
    `URL was not persisted by project id: ${historyValues.at(-1)}`);
  assert(document.title.includes(rootB.label) && document.title.toLowerCase().includes('overview'),
    `document title lacks project/view context: ${document.title}`);

  hooks.fetchRootPayloads();
  const selectedCalls = calls.slice(2);
  const expected = ['/api/session', '/api/intents', '/api/attention', '/api/lead-chat',
    '/api/learning', '/api/onboarding'];
  for (const endpoint of expected) {
    const call = selectedCalls.find((item) => item.url.startsWith(endpoint));
    assert(call, `project switch did not refetch ${endpoint}`);
    assert(call.url.includes('root=project-b'), `${endpoint} used the wrong root: ${call.url}`);
  }

  const currentAttention = selectedCalls.find((item) => item.url.startsWith('/api/attention'));
  currentAttention.resolve(response(true, {
    root_info: { project_id: rootB.project_id }, count: 2, items: [],
  }));
  for (const call of selectedCalls) {
    if (call !== currentAttention) call.resolve(response(false, {}));
  }
  await flush();
  snapshot = hooks.snapshot();
  assert(snapshot.attention && snapshot.attention.count === 2,
    `current project response did not commit: ${JSON.stringify(snapshot.attention)}`);

  assert(hooks.applyProjectSelection(rootA.project_id), 'switch back to project A failed');
  hooks.fetchAttention();
  const currentA = calls.at(-1);
  currentA.resolve(response(true, {
    root_info: { project_id: rootA.project_id }, count: 3, items: [],
  }));
  await flush();
  staleAttention.resolve(response(true, {
    root_info: { project_id: rootA.project_id }, count: 99, items: [],
  }));
  await flush();

  snapshot = hooks.snapshot();
  assert(snapshot.attention && snapshot.attention.count === 3,
    `pre-switch response became current after A-B-A: ${JSON.stringify(snapshot.attention)}`);

  hooks.setState({ roots: [rootB, rootA] }, rootA.project_id);
  assert(!hooks.reconcileProjectSelection(), 'root reorder changed the selected project');
  assert(hooks.snapshot().projectId === rootA.project_id,
    'root reorder changed project-id selection');

  hooks.setState({ roots: [rootB] }, rootA.project_id);
  assert(hooks.reconcileProjectSelection(), 'removed project did not select the fallback');
  assert(hooks.snapshot().projectId === rootB.project_id,
    'removed project did not fall back to root 0');
  assert(historyValues.at(-1).includes('root=project-b'),
    'fallback project id was not persisted to the URL');
})().catch((err) => {
  console.error(err && err.stack ? err.stack : err);
  process.exitCode = 1;
});
""", encoding="utf-8")
    subprocess.run(["node", str(runner), str(instrumented)], check=True,
                   capture_output=True, text=True)


def test_console_project_history_back_forward_restores_root_context(
    tmp_path: Path,
) -> None:
    if shutil.which("node") is None:
        pytest.skip("node is required for console project-history test")

    console_js = Path(web.__file__).with_name("web_static") / "console.js"
    src = console_js.read_text(encoding="utf-8")
    marker = "  // ------------------------------------------------------------ loops\n"
    assert marker in src
    src = src.replace(
        marker,
        "  globalThis.__agenttalkHistoryTestHooks = {\n"
        "    setState: function (payload, projectId) {\n"
        "      lastState = payload;\n"
        "      state.selectedRootId = projectId;\n"
        "    },\n"
        "    seedRootContext: function (prefix) {\n"
        "      state.view = 'agent';\n"
        "      state.selectedAgent = 'alpha';\n"
        "      state.sessionRid = 'rid-shared';\n"
        "      threadCache = {};\n"
        "      threadCache[currentRootId() + '|rid-shared'] = {request_id: 'rid-shared'};\n"
        "      attentionData = {root_info: {project_id: currentRootId()}, count: 7};\n"
        "      composerState.body = prefix + ' message';\n"
        "      answerComposerState = {'rid-shared': prefix + ' answer'};\n"
        "      leadChatComposerState.body = prefix + ' lead chat';\n"
        "    },\n"
        "    selectProject: selectProject,\n"
        "    reconcileProjectSelection: reconcileProjectSelection,\n"
        "    snapshot: function () {\n"
        "      return {\n"
        "        projectId: state.selectedRootId,\n"
        "        view: state.view,\n"
        "        selectedAgent: state.selectedAgent,\n"
        "        sessionRid: state.sessionRid,\n"
        "        threadKeys: Object.keys(threadCache),\n"
        "        attention: attentionData,\n"
        "        messageBody: composerState.body,\n"
        "        answerKeys: Object.keys(answerComposerState),\n"
        "        leadChatBody: leadChatComposerState.body,\n"
        "      };\n"
        "    }\n"
        "  };\n\n" + marker,
        1,
    )
    instrumented = tmp_path / "console-history.instrumented.js"
    instrumented.write_text(src, encoding="utf-8")
    runner = tmp_path / "console-history.js"
    runner.write_text(r"""
const fs = require('node:fs');
const vm = require('node:vm');

function assert(cond, msg) {
  if (!cond) throw new Error(msg);
}
function response(ok, data) {
  return { ok, status: ok ? 200 : 404, json() { return Promise.resolve(data || {}); } };
}
async function flush() {
  for (let i = 0; i < 8; i += 1) await Promise.resolve();
}

const calls = [];
function deferredFetch(url) {
  return new Promise((resolve) => calls.push({url: String(url), resolve}));
}
const listeners = {};
const historyWrites = [];
const locationState = {pathname: '/dashboard', search: '', hash: ''};
function applyUrl(value) {
  const parsed = new URL(String(value), 'http://agenttalk.local');
  locationState.pathname = parsed.pathname;
  locationState.search = parsed.search;
  locationState.hash = parsed.hash;
}
const history = {
  entries: [],
  states: [],
  index: -1,
  reset(value, state) {
    this.entries = [String(value)];
    this.states = [state || null];
    this.index = 0;
    applyUrl(value);
  },
  pushState(state, _title, value) {
    this.entries = this.entries.slice(0, this.index + 1);
    this.states = this.states.slice(0, this.index + 1);
    this.entries.push(String(value));
    this.states.push(state || null);
    this.index += 1;
    applyUrl(value);
    historyWrites.push({method: 'push', value: String(value)});
  },
  replaceState(state, _title, value) {
    if (this.index < 0) this.reset(value, state);
    else {
      this.entries[this.index] = String(value);
      this.states[this.index] = state || null;
      applyUrl(value);
    }
    historyWrites.push({method: 'replace', value: String(value)});
  },
  back() {
    if (this.index <= 0) return;
    this.index -= 1;
    applyUrl(this.entries[this.index]);
    if (listeners.popstate) listeners.popstate({state: this.states[this.index]});
  },
  forward() {
    if (this.index + 1 >= this.entries.length) return;
    this.index += 1;
    applyUrl(this.entries[this.index]);
    if (listeners.popstate) listeners.popstate({state: this.states[this.index]});
  },
};
history.reset('/dashboard?root=project-a', {projectId: 'project-a'});

const document = {
  readyState: 'loading',
  title: '',
  addEventListener() {},
  getElementById() { return null; },
  querySelector() { return null; },
  querySelectorAll() { return []; },
  createElement() { return {}; },
  createElementNS() { return {}; },
};
const ctx = {
  console,
  document,
  location: locationState,
  history,
  addEventListener(type, fn) { listeners[type] = fn; },
  URL,
  URLSearchParams,
  localStorage: {getItem() { return null; }, setItem() {}, removeItem() {}},
  setInterval() {},
  clearInterval() {},
  fetch: deferredFetch,
  __agenttalkHistoryTestHooks: null,
};
ctx.globalThis = ctx;
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), ctx);
const hooks = ctx.__agenttalkHistoryTestHooks;

(async () => {
  const rootA = {
    label: 'project [aaaa1111]', path: 'D:\\one\\project',
    project_id: 'project-a', agents: [{name: 'alpha'}],
  };
  const rootB = {
    label: 'project [bbbb2222]', path: 'D:\\two\\project',
    project_id: 'project-b', agents: [{name: 'alpha'}],
  };
  hooks.setState({roots: [rootA, rootB]}, rootA.project_id);
  assert(!hooks.reconcileProjectSelection(), 'initial deep link changed the project');
  assert(history.entries.length === 1 && historyWrites.at(-1).method === 'replace',
    `initial reconciliation did not replace: ${JSON.stringify(historyWrites)}`);

  hooks.selectProject(rootB.project_id);
  assert(history.entries.length === 2 && history.index === 1,
    `user selection did not add history: ${JSON.stringify(history)}`);
  assert(historyWrites.at(-1).method === 'push' &&
    history.entries[1].includes('root=project-b'),
    `user selection was not a project-B push: ${JSON.stringify(historyWrites)}`);
  assert(calls.length === 9 && calls.every((call) => call.url.includes('root=project-b')),
    `project-B selection did not refetch B: ${JSON.stringify(calls)}`);
  const staleB = calls.find((call) => call.url.startsWith('/api/attention'));
  hooks.seedRootContext('project B');

  const writesBeforeBack = historyWrites.length;
  history.back();
  let snapshot = hooks.snapshot();
  assert(snapshot.projectId === rootA.project_id,
    `Back did not restore A: ${JSON.stringify(snapshot)}`);
  assert(snapshot.view === 'overview' && snapshot.selectedAgent === null &&
    snapshot.sessionRid === null && snapshot.threadKeys.length === 0,
    `Back did not clear B drill-ins/cache: ${JSON.stringify(snapshot)}`);
  assert(snapshot.messageBody === '' && snapshot.answerKeys.length === 0 &&
    snapshot.leadChatBody === '',
    `Back did not clear B drafts: ${JSON.stringify(snapshot)}`);
  assert(history.entries.length === 2 && history.index === 0 &&
    historyWrites.length === writesBeforeBack,
    `Back wrote history: ${JSON.stringify(historyWrites)}`);
  const aCalls = calls.slice(9);
  assert(aCalls.length === 9 && aCalls.every((call) => call.url.includes('root=project-a')),
    `Back did not refetch A: ${JSON.stringify(aCalls)}`);

  const currentA = aCalls.find((call) => call.url.startsWith('/api/attention'));
  currentA.resolve(response(true, {
    root_info: {project_id: rootA.project_id}, count: 3, items: [],
  }));
  for (const call of aCalls) if (call !== currentA) call.resolve(response(false, {}));
  for (const call of calls.slice(0, 9)) {
    if (call !== staleB) call.resolve(response(false, {}));
  }
  await flush();
  staleB.resolve(response(true, {
    root_info: {project_id: rootB.project_id}, count: 99, items: [],
  }));
  await flush();
  snapshot = hooks.snapshot();
  assert(snapshot.attention && snapshot.attention.count === 3,
    `stale B data replaced A after Back: ${JSON.stringify(snapshot.attention)}`);

  hooks.seedRootContext('project A');
  const writesBeforeForward = historyWrites.length;
  history.forward();
  snapshot = hooks.snapshot();
  assert(snapshot.projectId === rootB.project_id,
    `Forward did not restore B: ${JSON.stringify(snapshot)}`);
  assert(snapshot.messageBody === '' && snapshot.answerKeys.length === 0 &&
    snapshot.leadChatBody === '' && snapshot.threadKeys.length === 0,
    `Forward did not clear A root context: ${JSON.stringify(snapshot)}`);
  assert(history.entries.length === 2 && history.index === 1 &&
    historyWrites.length === writesBeforeForward,
    `Forward wrote history: ${JSON.stringify(historyWrites)}`);
  const forwardCalls = calls.slice(18);
  assert(forwardCalls.length === 9 &&
    forwardCalls.every((call) => call.url.includes('root=project-b')),
    `Forward did not refetch B: ${JSON.stringify(forwardCalls)}`);
})().catch((err) => {
  console.error(err && err.stack ? err.stack : err);
  process.exitCode = 1;
});
""", encoding="utf-8")
    subprocess.run(["node", str(runner), str(instrumented)], check=True,
                   capture_output=True, text=True)


def _density_vars(css: str, density: str) -> dict[str, str]:
    m = re.search(rf'#app\[data-density="{density}"\]\s*\{{(?P<body>.*?)\}}',
                  css, flags=re.S)
    assert m is not None
    out: dict[str, str] = {}
    for name, value in re.findall(r"(--[A-Za-z0-9_-]+)\s*:\s*([^;]+);", m.group("body")):
        out[name] = value.strip()
    return out


def _px(value: str) -> float:
    assert value.endswith("px")
    return float(value[:-2])


def _grid_columns_at_1280(vars_: dict[str, str]) -> int:
    viewport = 1280.0
    main_pad_x = 60.0
    content_w = viewport - _px(vars_["--sidebar-w"]) - main_pad_x
    card_min = _px(vars_["--agent-card-min"])
    gap = _px(vars_["--card-gap"])
    return int((content_w + gap) // (card_min + gap))


def test_console_compact_density_has_material_size_delta_and_mobile_guards(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    srv, _t, base = _serve(s)
    try:
        with _get(f"{base}/static/console.css") as resp:
            css = resp.read().decode("utf-8")
    finally:
        srv.shutdown()
        srv.server_close()

    comfortable = _density_vars(css, "comfortable")
    compact = _density_vars(css, "compact")
    comfortable_task = _px(comfortable["--task-min-h"])
    compact_task = _px(compact["--task-min-h"])
    assert (comfortable_task - compact_task) / comfortable_task >= 0.15
    assert _grid_columns_at_1280(compact) >= _grid_columns_at_1280(comfortable) + 1
    assert _px(compact["--topbar-h"]) < _px(comfortable["--topbar-h"])
    assert _px(compact["--agent-card-min"]) < _px(comfortable["--agent-card-min"])
    assert "grid-template-columns: minmax(0, 1fr);" in css
    assert "overflow-wrap: anywhere;" in css
    assert ".tc-project-context" in css
    assert ".tc-project-path" in css
    assert "text-overflow: ellipsis;" in css
    assert "max-width: calc(100vw - 24px);" in css


def test_console_mobile_filters_and_lead_subtitle_have_fit_contracts(
    tmp_path: Path,
) -> None:
    s = _make_store(tmp_path)
    srv, _t, base = _serve(s)
    try:
        with _get(f"{base}/static/console.css") as resp:
            css = resp.read().decode("utf-8")
        with _get(f"{base}/static/console.js") as resp:
            js = resp.read().decode("utf-8")
    finally:
        srv.shutdown()
        srv.server_close()

    assert "el('div', 'tc-filters')" in js
    assert "el('p', 'tc-subtitle', leadChatSubtitle(data, root))" in js
    assert re.search(r"\.tc-filters\s*\{[^}]*flex-wrap:\s*wrap", css, re.S)
    assert re.search(r"\.tc-view-head\s*>\s*:first-child\s*\{[^}]*min-width:\s*0", css, re.S)
    assert re.search(r"\.tc-subtitle\s*\{[^}]*overflow-wrap:\s*anywhere", css, re.S)
    assert re.search(
        r"@media \(max-width: 560px\)[\s\S]*?\.tc-filter\s*\{[^}]*flex:\s*1 1",
        css,
    )


def test_shaped_avatar_css_is_scoped_and_preserves_originals(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    srv, _t, base = _serve(s)
    try:
        with _get(f"{base}/static/console.css") as resp:
            css = resp.read().decode("utf-8")
    finally:
        srv.shutdown()
        srv.server_close()

    assert ".tc-avatar img" in css
    assert "object-fit: cover;" in css
    assert ".tc-avatar-shaped" in css
    assert ".tc-avatar-shaped img" in css
    assert "object-fit: contain;" in css
    assert ".tc-agent-avatar.tc-avatar-shaped" in css
    assert "width: 24px;" in css and "height: 32px;" in css
    assert ".tc-node-avatar.tc-avatar-shaped" in css
    assert "width: 30px;" in css and "height: 40px;" in css
    assert ".tc-detail-avatar.tc-avatar-shaped" in css
    assert "width: 52px;" in css and "height: 68px;" in css
    assert ".tc-operator-avatar" in css
    assert "border-radius: 7px;" in css


def test_console_capacity_detail_renders_rich_provider_rows(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    srv, _t, base = _serve(s)
    try:
        with _get(f"{base}/static/console.js") as resp:
            js = resp.read().decode("utf-8")
    finally:
        srv.shutdown()
        srv.server_close()

    for expected in (
        "function capacitySummary",
        "function capacityWindowRow",
        "function resetText",
        "Weekly rate limit",
        "budget unknown",
        "capProviderBadge",
    ):
        assert expected in js


def test_console_js_thread_cache_key_single_source(tmp_path: Path) -> None:
    """Regression (reviewer-1, fold-3): the transcript cache READ (transcriptCard)
    and WRITE (fetchThread) must derive the key identically, or every Sessions
    transcript stays stuck on "Loading…". A NUL byte had crept into threadKey's
    delimiter — rendering the file binary AND mismatching fetchThread's space key,
    so the read always missed. Guard the served bytes: no NUL, and the key is
    derived in exactly one place (threadKey) with no ad-hoc `+ ' ' + rid` site."""
    s = _make_store(tmp_path)
    srv, _t, base = _serve(s)
    try:
        with _get(f"{base}/static/console.js") as resp:
            raw = resp.read()
    finally:
        srv.shutdown()
        srv.server_close()
    assert b"\x00" not in raw, "console.js must not contain a NUL byte"
    js = raw.decode("utf-8")
    assert "function threadKey(" in js
    assert "label + ' ' + rid" not in js, "cache key must go through threadKey(), not an ad-hoc build"


def test_console_marks_launch_environment_guidance_as_unverified() -> None:
    console_js = Path(web.__file__).with_name("web_static") / "console.js"
    source = console_js.read_text(encoding="utf-8")

    assert "Launch environment guidance (child value not verified):" in source


def test_dashboard_shell_no_inline_handlers(tmp_path: Path) -> None:
    """§1 / §6: the /dashboard console shell carries no inline <style>, no
    inline event handlers, and no style= attributes — all of which would
    require 'unsafe-inline' and weaken the CSP. Styling/behavior are linked
    assets only."""
    s = _make_store(tmp_path)
    srv, _t, base = _serve(s)
    try:
        with _get(f"{base}/dashboard") as resp:
            shell = resp.read().decode("utf-8")
            assert resp.headers["Content-Security-Policy"] == _DASH_CSP
        assert "<style" not in shell
        assert "onclick=" not in shell and "onchange=" not in shell
        assert "style=" not in shell
        assert "/static/console.css" in shell and "/static/console.js" in shell
    finally:
        srv.shutdown()
        srv.server_close()


# =============================================== 0.58.0 Team Console fields
#
# Contract under test: docs/DashboardDesign/BUILD-SPEC.md §3 (additive
# /api/state fields), §4a (/api/attention), §4b (/api/thread/<rid>).

import agenttalk.health as _hm  # noqa: E402


def _now_iso() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _write_health(store: Store, agent: str, state: str, *,
                  cli: str | None = None, mode: str | None = None,
                  reason_code: str | None = None) -> None:
    ts = _now_iso()
    store.write_health(agent, _hm.build_snapshot(
        agent=agent, cli=cli, mode=mode, state=state,
        updated_at=ts, since=ts, last_progress_at=ts,
        reason_code=reason_code or state))


def test_api_state_capacity_cli_wrapped_present_when_data_exists(tmp_path: Path) -> None:
    """§3a: per-agent capacity/cli/wrapped/restartable are present when their
    source data exists, and the capacity object carries the frozen wire keys."""
    s = _make_store(tmp_path)
    s.write_heartbeat("alpha")
    _write_health(s, "alpha", _hm.STATE_WORKING_TURN, cli="claude", mode="wrapper-loop")
    observed = _now_iso()
    s.write_capacity("alpha", {
        "schema_version": 1, "source_agent": "alpha", "observed_at": observed,
        "source": "claude_statusline", "primary_used_percent": 42.0,
        "primary_resets_at": 1781005233, "primary_window_minutes": 300,
        "secondary_used_percent": 64.0, "secondary_resets_at": 1781137669,
        "secondary_window_minutes": 10080,
        "context_used_percent": 71.5, "context_tokens": 1234,
        "context_window_size": 4096, "confidence": "observed",
        "plan_type": "max", "limit_id": "claude",
    })
    srv, _t, base = _serve(s)
    try:
        (root,) = _state(base)["roots"]
        alpha = next(a for a in root["agents"] if a["name"] == "alpha")
        assert alpha["cli"] == "claude"
        cap = alpha["capacity"]
        assert {"rate_used_pct", "context_used_pct", "confidence"} <= set(cap)
        assert cap["rate_used_pct"] == 42.0
        assert cap["context_used_pct"] == 71.5
        assert cap["confidence"] == "fresh"
        assert cap["source"] == "claude_statusline"
        assert cap["observed_at"] == observed
        assert cap["plan_type"] == "max"
        assert cap["limit_id"] == "claude"
        assert cap["primary"] == {
            "label": "5h",
            "used_pct": 42.0,
            "resets_at": 1781005233,
            "reset_in_seconds": cap["primary"]["reset_in_seconds"],
            "window_minutes": 300,
        }
        assert cap["secondary"]["label"] == "weekly"
        assert cap["secondary"]["used_pct"] == 64.0
        assert cap["secondary"]["window_minutes"] == 10080
        assert cap["context"] == {"used_pct": 71.5, "tokens": 1234, "window_size": 4096}
        assert alpha["wrapped"] is True
        assert alpha["restartable"] is True
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_state_wrapped_from_managed_lead_loop_when_health_unknown(tmp_path: Path) -> None:
    """§3a (review P2-1): wrapped/restartable arm on the managed-lead-loop set even
    when health mode is unknown (stale/missing snapshot). Health mode alone would
    OMIT the field exactly when a wrapped agent is down — losing the restart signal
    when it matters most."""
    s = _make_store(tmp_path)
    # 'alpha' is in a managed lead-loop but has NO health snapshot -> mode unknown.
    s.set_managed_lead_loop("alpha")
    srv, _t, base = _serve(s)
    try:
        (root,) = _state(base)["roots"]
        alpha = next(a for a in root["agents"] if a["name"] == "alpha")
        # No health snapshot => _is_wrapped(health) is None; the managed set arms it.
        assert alpha.get("wrapped") is True
        assert alpha.get("restartable") is True
        # 'beta' is neither wrapped-by-health nor managed -> field OMITTED.
        beta = next(a for a in root["agents"] if a["name"] == "beta")
        assert "wrapped" not in beta
        assert "restartable" not in beta
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_state_cli_child_verdict_overrides_self_reported_health(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#105: the wrapper's own health file is a SELF-report - it cannot notice
    its own CLI child dying, so it keeps reporting a healthy-looking state
    after the child is gone. When the supervisor's independently-verified
    strict verdict says the child is confirmed dead, the Team Console must
    carry that verdict alongside (never instead of dropping) the still-fine
    self-report, and never scan the OS process tree to get it."""
    from agenttalk import supervisor as supervisor_mod

    s = _make_store(tmp_path)
    s.write_heartbeat("alpha")
    _write_health(s, "alpha", _hm.STATE_IDLE_WAITING, cli="claude", mode="wrapper-loop")

    def fake_observation(store, *, now_epoch, state, supervisor_config,
                         snapshot, event_limit, messages=None):
        assert snapshot is None, "#105: must never scan the OS process tree"
        return {"agents": [
            {"name": "alpha",
             "decision": {"state": "STUCK_OR_DEAD", "action": "warn_only"}},
        ]}

    monkeypatch.setattr(supervisor_mod, "build_supervisor_observation", fake_observation)
    srv, _t, base = _serve(s)
    try:
        (root,) = _state(base)["roots"]
        alpha = next(a for a in root["agents"] if a["name"] == "alpha")
        # Raw self-report is kept, unchanged - demoted, not deleted.
        assert alpha["health"]["state"] == _hm.STATE_IDLE_WAITING
        assert alpha["cli_child_verdict"] == {
            "state": "STUCK_OR_DEAD", "action": "warn_only",
        }
        # 'beta' has no supervisor decision -> field OMITTED (absent-not-null).
        beta = next(a for a in root["agents"] if a["name"] == "beta")
        assert "cli_child_verdict" not in beta
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_state_capacity_null_percent_allowed_inside_object(tmp_path: Path) -> None:
    """§3a: a capacity snapshot with only one signal keeps the OTHER percent as
    null INSIDE the capacity object (the absent-not-null rule is about the
    `capacity` key itself, not the percents within)."""
    s = _make_store(tmp_path)
    s.write_capacity("alpha", {
        "schema_version": 1, "source_agent": "alpha", "observed_at": _now_iso(),
        "source": "codex_rollout", "primary_used_percent": 55.0,
        "context_used_percent": None, "confidence": "observed",
    })
    srv, _t, base = _serve(s)
    try:
        (root,) = _state(base)["roots"]
        alpha = next(a for a in root["agents"] if a["name"] == "alpha")
        assert "capacity" in alpha
        assert alpha["capacity"]["rate_used_pct"] == 55.0
        assert alpha["capacity"]["context_used_pct"] is None
        assert alpha["capacity"]["primary"]["used_pct"] == 55.0
        assert "secondary" not in alpha["capacity"]
        assert "context" not in alpha["capacity"]
        # cli inferred from the snapshot source when no fresh health.cli
        assert alpha["cli"] == "codex"
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_state_capacity_unknown_reason_is_additive(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    s.write_capacity("alpha", {
        "schema_version": 1, "source_agent": "alpha", "observed_at": _now_iso(),
        "source": "unknown", "confidence": "unknown", "reason": "codex_home_missing",
        "primary_used_percent": None, "context_used_percent": None,
    })
    srv, _t, base = _serve(s)
    try:
        (root,) = _state(base)["roots"]
        alpha = next(a for a in root["agents"] if a["name"] == "alpha")
        cap = alpha["capacity"]
        assert cap["confidence"] == "unknown"
        assert cap["reason"] == "codex_home_missing"
        assert cap["rate_used_pct"] is None
        assert "primary" not in cap
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_state_new_agent_fields_absent_when_no_data(tmp_path: Path) -> None:
    """§3a / invariant §0.5: with no capacity/health/domains, the new per-agent
    fields are OMITTED (never null)."""
    s = _make_store(tmp_path)
    srv, _t, base = _serve(s)
    try:
        (root,) = _state(base)["roots"]
        for agent in root["agents"]:
            for absent in ("capacity", "cli", "wrapped", "restartable",
                           "owned_domains", "task", "health_timeline"):
                assert absent not in agent, absent
        _assert_no_body_keys(_state(base))
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_state_owned_domains_grouped_per_agent(tmp_path: Path) -> None:
    """§3a: owned_domains inverts the domain registry via resolve_refset(owners),
    present only for an agent that owns >=1 domain, carrying name + globs."""
    s = _make_store(tmp_path)
    (s.dir / "domains.json").write_text(json.dumps({
        "schema_version": 1,
        "domains": {
            "web": {"title": "Web layer", "owners": {"agents": ["alpha"]},
                    "owned_globs": ["src/agenttalk/web.py", "src/agenttalk/web_static/*"]},
        },
        "shared_paths": [],
    }), encoding="utf-8")
    srv, _t, base = _serve(s)
    try:
        (root,) = _state(base)["roots"]
        by = {a["name"]: a for a in root["agents"]}
        assert by["alpha"]["owned_domains"] == [
            {"name": "Web layer",
             "globs": ["src/agenttalk/web.py", "src/agenttalk/web_static/*"]},
        ]
        # a non-owner has no owned_domains key (absent-not-null)
        assert "owned_domains" not in by["beta"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_state_task_from_owned_thread_subject(tmp_path: Path) -> None:
    """§3a: task is the subject of the agent's newest non-terminal open thread
    where it is next_owner (envelope-derived, textContent-rendered)."""
    s = _make_store(tmp_path)
    s.send(sender="alpha", recipient="beta", kind="review-request",
           subject="review the parser change", body="please",
           meta={"request_id": "q-task"})
    srv, _t, base = _serve(s)
    try:
        (root,) = _state(base)["roots"]
        beta = next(a for a in root["agents"] if a["name"] == "beta")
        # beta is next_owner of q-task -> its task is that thread's subject
        assert beta["task"] == "review the parser change"
        # alpha is not the ball-holder on any thread and isn't composing
        alpha = next(a for a in root["agents"] if a["name"] == "alpha")
        assert "task" not in alpha
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_state_suppresses_canonical_wrapper_notice_threads(tmp_path: Path) -> None:
    """Wrapper dead-letter notice twins should not become dashboard current work."""
    from agenttalk import cli as cli_mod
    from agenttalk.wrapper import recv_api

    s = Store(tmp_path)
    s.init(["beta", "claude"])
    s.set_operator_facing("claude")
    msg = s.send(sender="claude", recipient="beta", body="poison", kind="message", meta={})
    rec = recv_api.next_record(s, "beta")
    s.dead_letter("beta", rec, reason="deterministic",
                  failure_class="poison_eligible", at="2026-07-02T00:00:00Z")
    emit = cli_mod._dead_letter_notifier(s, "beta")
    assert emit({"msg_id": msg.id, "agent": "beta", "from": "claude", "kind": "message",
                 "attempts": 3, "failure_class": "poison_eligible"}, disposed=True) is True

    state = web.build_state([web.RootDescriptor(store=s, label="root")])
    root = state["roots"][0]
    assert not [r for r in root["threads"] if r.get("subject") == "dead-letter notice"]
    beta = next(a for a in root["agents"] if a["name"] == "beta")
    assert beta.get("task") != "dead-letter notice"


def test_api_state_suppresses_canonical_config_blocked_notice_threads(tmp_path: Path) -> None:
    from agenttalk import cli as cli_mod

    s = Store(tmp_path)
    s.init(["beta", "claude"])
    s.set_operator_facing("claude")
    s.write_config_blocked_hold("beta", summary="exec denied")
    emit = cli_mod._dead_letter_notifier(s, "beta")
    assert emit({"msg_id": "x", "agent": "beta", "from": "claude", "kind": "message",
                 "attempts": 1, "failure_class": "config_blocked", "summary": "exec denied"},
                disposed=False) is True

    state = web.build_state([web.RootDescriptor(store=s, label="root")])
    root = state["roots"][0]
    assert not [r for r in root["threads"] if r.get("subject") == "dead-letter notice"]
    beta = next(a for a in root["agents"] if a["name"] == "beta")
    assert beta.get("task") != "dead-letter notice"


def test_api_state_thread_verdict_and_active_review(tmp_path: Path) -> None:
    """§3b: per-thread verdict from the newest review-result meta.status, and
    active_review true for a non-terminal review-request thread (emit-when-true).
    verdict reads ONLY meta.status — never body."""
    s = _make_store(tmp_path)
    s.send(sender="alpha", recipient="beta", kind="review-request",
           subject="rev", body="x", meta={"request_id": "rid-v"})
    srv, _t, base = _serve(s)
    try:
        (root,) = _state(base)["roots"]
        row = next(r for r in root["threads"] if r["request_id"] == "rid-v")
        assert row["active_review"] is True   # open review-request
        assert "verdict" not in row           # no decision yet
        # the review-result lands -> verdict appears (still active until closed)
        s.send(sender="beta", recipient="alpha", kind="review-result",
               subject="done", body="lgtm",
               meta={"request_id": "rid-v", "status": "approved"})
        _refresh_envelopes(srv)
        (root,) = _state(base)["roots"]
        row = next(r for r in root["threads"] if r["request_id"] == "rid-v")
        assert row["verdict"] == "approved"
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_state_active_review_absent_for_plain_thread(tmp_path: Path) -> None:
    """§3b: active_review is emitted only when true; a plain question thread has
    no active_review key."""
    s = _make_store(tmp_path)
    s.send(sender="alpha", recipient="beta", kind="question",
           subject="q", body="x", meta={"request_id": "rid-q"})
    srv, _t, base = _serve(s)
    try:
        (root,) = _state(base)["roots"]
        row = next(r for r in root["threads"] if r["request_id"] == "rid-q")
        assert "active_review" not in row
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_state_health_timeline_builds_over_polls(tmp_path: Path) -> None:
    """§5: the in-memory ring accumulates samples across /api/state polls and
    emits collapsed {state, seconds} segments. It is server-owned, never a file
    (proven by test_no_mutation_full_tree_hash)."""
    s = _make_store(tmp_path)
    s.write_heartbeat("alpha")
    _write_health(s, "alpha", _hm.STATE_WORKING_TURN, cli="claude", mode="wrapper-loop")
    srv, _t, base = _serve(s)
    try:
        seen = None
        for _ in range(3):
            (root,) = _state(base)["roots"]
            alpha = next(a for a in root["agents"] if a["name"] == "alpha")
            seen = alpha.get("health_timeline")
        assert seen  # after several polls the ring has >=1 segment
        assert all(set(seg) == {"state", "seconds"} for seg in seen)
        assert seen[0]["state"] == "working_turn"
    finally:
        srv.shutdown()
        srv.server_close()


def test_build_state_is_pure_without_history(tmp_path: Path) -> None:
    """§5: build_state(roots) with no history omits health_timeline entirely,
    so the perf/unit surface stays deterministic (no ring side effects)."""
    s = _make_store(tmp_path)
    s.write_heartbeat("alpha")
    _write_health(s, "alpha", _hm.STATE_WORKING_TURN, cli="claude", mode="wrapper-loop")
    roots = [web.RootDescriptor(store=s, label="pure")]
    state = web.build_state(roots)  # no history=
    (root,) = state["roots"]
    for a in root["agents"]:
        assert "health_timeline" not in a


def test_health_timeline_ring_window_expiry() -> None:
    """§5 (review P2-6): segments() applies the window cutoff at RENDER time — an
    agent that stopped reporting can't accrue a growing stale segment past the
    window, and a sample older than the window is dropped entirely."""
    ring = web.HealthTimelineRing(window_seconds=1)
    ring.record("root", "alpha", "working_turn", now=1000.0)
    # Within the window: the (open) segment is clamped to the window, never longer.
    segs = ring.segments("root", "alpha", now=1000.5)
    assert segs and segs[0]["state"] == "working_turn"
    assert sum(seg["seconds"] for seg in segs) <= 1.0 + 1e-6
    # >1s later with no new sample: the stale sample falls outside the window.
    assert ring.segments("root", "alpha", now=1002.0) == []


# ---------------------------------------------------------- /api/learning

# The product compares a lesson's review_after / expires_at with ITS notion of "now" (the real clock
# unless a caller passes one; the HTTP route passes none). These tests get that "now" from a clock the
# test controls: an instant after the fixtures' review_after (2026-07-01) and before their expiry
# (2027-07-01 and later), so they give the same answer on any real date, past or future.
LEARNING_NOW = "2026-07-20T00:00:00Z"


@pytest.fixture
def learning_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    real = kn._coerce_now
    monkeypatch.setattr(kn, "_coerce_now", lambda now=None: real(LEARNING_NOW if now is None else now))


def _write_verified_lesson(
        store: Store, *, note_id: str = "kn-review-final",
        key: str = "review.final-sha", scope: str = "review",
        trigger: str = "Review final candidate",
        body: str = "Always review the final candidate, not an earlier draft.",
        evidence_ref: str = "rq-final-review",
        applies_to: list[str] | None = None,
        anchor: dict | None = None) -> dict:
    at = "2026-07-08T00:00:00Z"
    lesson = {
        "scope": scope,
        "trigger": trigger,
        "evidence_ref": evidence_ref,
        "owner": "dev",
        "status": kn.LESSON_STATUS_PROPOSED,
        "review_after": "2026-07-01T00:00:00Z",
        "expires_at": "2027-07-01T00:00:00Z",
        "applies_to": applies_to or [scope],
    }
    pub = kn.new_publish_event(
        note_id=note_id,
        key=key,
        type=kn.TYPE_LESSON,
        domain_id=kn.PROCESS_DOMAIN,
        body=body,
        anchor=anchor,
        verified_against_sha=None,
        domain_registry_hash="registry-hash",
        domain_definition_hash=kn.VIRTUAL_PROCESS_DOMAIN_HASH,
        author="dev",
        resolved_from="active",
        at=at,
        lesson=lesson,
    )
    cur = kn.new_curate_event(
        base=pub,
        action="verify",
        curated_by="lead",
        resolved_from="lead",
        at="2026-07-08T00:01:00Z",
        reason=None,
    )
    with store._config_lock():
        kn.write_event_locked(store, pub)
        kn.write_event_locked(store, cur)
    return cur


def _write_proposed_lesson(store: Store, *, key: str = "review.final-sha") -> dict:
    lesson = {
        "scope": "review",
        "trigger": "Review proposed candidate update",
        "evidence_ref": "rq-proposed-review",
        "owner": "dev",
        "status": kn.LESSON_STATUS_PROPOSED,
        "review_after": "2027-07-01T00:00:00Z",
        "expires_at": "2028-07-01T00:00:00Z",
        "applies_to": ["review"],
    }
    pub = kn.new_publish_event(
        note_id="kn-review-update",
        key=key,
        type=kn.TYPE_LESSON,
        domain_id=kn.PROCESS_DOMAIN,
        body="Proposed update must not show as learned by default.",
        anchor=None,
        verified_against_sha=None,
        domain_registry_hash="registry-hash",
        domain_definition_hash=kn.VIRTUAL_PROCESS_DOMAIN_HASH,
        author="dev",
        resolved_from="active",
        at="2026-07-08T00:04:00Z",
        lesson=lesson,
    )
    with store._config_lock():
        kn.write_event_locked(store, pub)
    return pub


@pytest.mark.usefixtures("learning_clock")
def test_api_learning_surfaces_lessons_and_exposure_without_message_body(
        tmp_path: Path) -> None:
    s = Store(tmp_path)
    s.init(["lead", "dev", "codex"])
    note = _write_verified_lesson(s)
    verdict = kn.compute_lesson_state(note, now="2026-07-08T00:02:00Z")
    selection = lc.LessonSelection(
        rows=[(note, verdict)],
        warnings=[],
        context_scope="review",
        tags={"review"},
    )
    exposure = lc.build_exposure_event(
        agent="codex",
        record={
            "id": "20260708-000200-msg",
            "request_id": "rq-final-review",
            "kind": "review-request",
            "subject": "contains-safe-envelope-only",
            "body": "SECRET RAW BODY MUST NOT LEAK",
        },
        selection=selection,
        turn_id="turn-final-review",
        at="2026-07-08T00:02:00Z",
    )
    assert exposure is not None
    lc.append_exposure_event(s, exposure)

    payload = web.build_learning(web.RootDescriptor(s, "root"))
    assert payload["counts"]["accepted"] == 1
    assert payload["counts"]["active"] == 1
    assert payload["counts"]["review_due"] == 1
    assert payload["counts"]["exposures"] == 1
    lesson = payload["lessons"][0]
    assert lesson["key"] == "review.final-sha"
    assert lesson["body"] == "Always review the final candidate, not an earlier draft."
    assert lesson["author"] == "dev"
    assert lesson["curator"] == "lead"
    assert lesson["exposure"]["count"] == 1
    assert lesson["exposure"]["agents"] == [{"agent": "codex", "count": 1}]
    assert payload["recent_exposures"][0]["request_id"] == "rq-final-review"
    assert payload["recent_exposures"][0]["prompt_block_sha256"]
    assert payload["recent_exposures"][0]["lesson_fingerprint"] == lesson["lesson_fingerprint"]
    assert "SECRET RAW BODY" not in json.dumps(payload)

    srv, _t, base = _serve(s)
    try:
        with _get(f"{base}/api/learning") as resp:
            wire = json.loads(resp.read().decode("utf-8"))
    finally:
        srv.shutdown()
        srv.server_close()
    assert wire["lessons"][0]["key"] == "review.final-sha"


@pytest.mark.parametrize(("field", "forged_value"), [
    ("created_at", "2099-12-31T23:59:59Z"),
    ("curator", "attacker"),
])
@pytest.mark.usefixtures("learning_clock")
def test_api_learning_ignores_causal_curation_with_forged_display_provenance(
        tmp_path: Path, field: str, forged_value: str) -> None:
    store = Store(tmp_path)
    store.init(["lead", "dev"])
    current = _write_verified_lesson(store)
    forged = kn.new_curate_event(
        base=current,
        action="verify",
        curated_by="lead",
        resolved_from="lead",
        at="2026-07-08T00:02:00Z",
        reason=None,
    )
    if field == "curator":
        forged["lesson"] = {**forged["lesson"], "curator": forged_value}
    else:
        forged[field] = forged_value
    assert kn.event_problem(forged) is None
    kn.append_event(store, forged)

    payload = web.build_learning(web.RootDescriptor(store, "root"))

    lesson = payload["lessons"][0]
    assert lesson["created_at"] == "2026-07-08T00:00:00Z"
    assert lesson["curated_by"] == "lead"
    assert lesson["curator"] == "lead"
    assert forged_value not in {lesson["created_at"], lesson["curator"]}


@pytest.mark.usefixtures("learning_clock")
def test_api_learning_anchor_evidence_is_pointer_allowlisted(tmp_path: Path) -> None:
    s = Store(tmp_path)
    s.init(["lead", "dev"])
    _write_verified_lesson(
        s,
        anchor={
            "kind": "request",
            "request_id": "rq-anchor",
            "anchor_evidence": {
                "body": "SECRET ANCHOR BODY MUST NOT LEAK",
                "prompt": "SECRET ANCHOR PROMPT MUST NOT LEAK",
                "prompt_block": "SECRET PROMPT BLOCK MUST NOT LEAK",
                "output": "SECRET OUTPUT MUST NOT LEAK",
                "trace_sha256": "a" * 64,
                "artifact_ref": "quality-run-123",
                "nested_hashes": {"body": "SECRET NESTED BODY MUST NOT LEAK"},
            },
        },
    )

    payload = web.build_learning(web.RootDescriptor(s, "root"))
    dumped = json.dumps(payload)
    assert "SECRET ANCHOR BODY" not in dumped
    assert "SECRET ANCHOR PROMPT" not in dumped
    assert "SECRET PROMPT BLOCK" not in dumped
    assert "SECRET OUTPUT" not in dumped
    assert "SECRET NESTED BODY" not in dumped
    anchor = payload["lessons"][0]["anchor"]
    assert anchor["kind"] == "request"
    assert anchor["request_id"] == "rq-anchor"
    assert anchor["anchor_evidence"] == {
        "trace_sha256": "a" * 64,
        "artifact_ref": "quality-run-123",
    }


@pytest.mark.usefixtures("learning_clock")
def test_api_learning_default_keeps_proposed_updates_separate(tmp_path: Path) -> None:
    s = Store(tmp_path)
    s.init(["lead", "dev"])
    _write_verified_lesson(s)
    _write_proposed_lesson(s)

    active = web.build_learning(web.RootDescriptor(s, "root"))
    assert active["filters"]["status"] == "active"
    assert active["counts"]["active"] == 1
    assert active["counts"]["accepted"] == 1
    assert active["counts"]["proposed"] == 1
    assert [it["body"] for it in active["lessons"]] == [
        "Always review the final candidate, not an earlier draft."
    ]

    proposed = web.build_learning(web.RootDescriptor(s, "root"), status="proposed")
    assert proposed["filters"]["status"] == "proposed"
    assert [it["body"] for it in proposed["lessons"]] == [
        "Proposed update must not show as learned by default."
    ]


@pytest.mark.usefixtures("learning_clock")
def test_api_learning_route_rejects_bad_filters(tmp_path: Path) -> None:
    s = Store(tmp_path)
    s.init(["lead", "dev"])
    srv, _t, base = _serve(s)
    try:
        for suffix, code in (
            ("?status=bogus", "bad_status"),
            ("?limit=nope", "bad_limit"),
            ("?limit=0", "bad_limit"),
            ("?root=no-such-root", "bad_root"),
        ):
            with pytest.raises(urllib.error.HTTPError) as exc:
                _get(f"{base}/api/learning{suffix}")
            assert exc.value.code == 400
            payload = json.loads(exc.value.read().decode("utf-8"))
            assert payload["error"] == code
            assert payload["lessons"] == []
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.usefixtures("learning_clock")
def test_api_learning_empty_state_shape(tmp_path: Path) -> None:
    s = Store(tmp_path)
    s.init(["lead", "dev"])
    payload = web.build_learning(web.RootDescriptor(s, "root"))
    assert payload["schema_version"] == 1
    assert payload["filters"]["status"] == "active"
    assert payload["counts"]["total"] == 0
    assert payload["counts"]["showing"] == 0
    assert payload["items"] == []
    assert payload["lessons"] == []
    assert payload["recent_exposures"] == []
    assert payload["problems"] == {"knowledge": [], "exposures": []}

    srv, _t, base = _serve(s)
    try:
        with _get(f"{base}/api/learning") as resp:
            wire = json.loads(resp.read().decode("utf-8"))
    finally:
        srv.shutdown()
        srv.server_close()
    assert wire["lessons"] == []


@pytest.mark.usefixtures("learning_clock")
def test_api_learning_keeps_real_legacy_process_lessons_visible(tmp_path: Path) -> None:
    store = Store(tmp_path)
    store.init(["lead", "dev"])
    fixture = (
        Path(__file__).parent / "fixtures" / "knowledge"
        / "legacy-process-lessons.jsonl"
    )
    kn.knowledge_dir(store).mkdir(parents=True, exist_ok=True)
    kn.notes_path(store).write_bytes(fixture.read_bytes())

    payload = web.build_learning(web.RootDescriptor(store, "root"))
    assert {row["key"] for row in payload["lessons"]} == {
        "model-effort-selection", "roster-and-context-lifecycle"}
    assert payload["counts"]["active"] == 2
    assert all(
        kn.CAUTION_LEGACY_UNSCOPED in row["caution_flags"]
        for row in payload["lessons"]
    )


@pytest.mark.usefixtures("learning_clock")
def test_api_learning_retired_filter_is_explicit(tmp_path: Path) -> None:
    s = Store(tmp_path)
    s.init(["lead", "dev"])
    note = _write_verified_lesson(s)
    retired = kn.new_curate_event(
        base=note,
        action="retract",
        curated_by="lead",
        resolved_from="lead",
        at="2026-07-08T00:05:00Z",
        reason="obsolete",
    )
    with s._config_lock():
        kn.write_event_locked(s, retired)

    active = web.build_learning(web.RootDescriptor(s, "root"))
    assert active["lessons"] == []
    assert active["counts"]["retired"] == 1

    payload = web.build_learning(web.RootDescriptor(s, "root"), status="retired")
    assert [it["key"] for it in payload["lessons"]] == ["review.final-sha"]
    assert payload["lessons"][0]["status"] == kn.LESSON_STATUS_RETIRED
    assert payload["lessons"][0]["stale_reasons"] == ["retracted"]


@pytest.mark.usefixtures("learning_clock")
def test_api_learning_route_filters_scope_tag_and_root(tmp_path: Path) -> None:
    a, b = _make_two_stores(tmp_path)
    _write_verified_lesson(
        a,
        note_id="kn-review-final",
        key="review.final-sha",
        scope="review",
        applies_to=["review"],
        body="Review lesson from project A.",
    )
    _write_verified_lesson(
        b,
        note_id="kn-docs-final",
        key="docs.final-pass",
        scope="docs",
        applies_to=["docs", "manual"],
        body="Docs lesson from project B.",
    )
    srv, _t, base = _serve_multi(a, b)
    try:
        with _get(f"{base}/api/learning?root={b.root.name}&scope=docs&tag=manual") as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        assert payload["root"] == b.root.name
        assert payload["filters"]["scope"] == "docs"
        assert payload["filters"]["tags"] == ["manual"]
        assert [it["body"] for it in payload["lessons"]] == [
            "Docs lesson from project B."
        ]

        with _get(f"{base}/api/learning?root={b.root.name}&scope=review") as resp:
            empty = json.loads(resp.read().decode("utf-8"))
        assert empty["lessons"] == []
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.usefixtures("learning_clock")
def test_api_learning_degrades_on_corrupt_ledger_lines(tmp_path: Path) -> None:
    s = Store(tmp_path)
    s.init(["lead", "dev"])
    note = _write_verified_lesson(s)
    verdict = kn.compute_lesson_state(note, now="2026-07-08T00:03:00Z")
    exposure = lc.build_exposure_event(
        agent="dev",
        record={"id": "20260708-000300-msg", "request_id": "rq-learning"},
        selection=lc.LessonSelection(
            rows=[(note, verdict)],
            warnings=[],
            context_scope="review",
            tags=set(),
        ),
        turn_id="turn-ok",
        at="2026-07-08T00:03:00Z",
    )
    assert exposure is not None
    lc.append_exposure_event(s, exposure)
    kn.notes_path(s).write_text(
        kn.notes_path(s).read_text(encoding="utf-8") + "{not-json\n",
        encoding="utf-8",
    )
    lc.exposures_path(s).write_text(
        lc.exposures_path(s).read_text(encoding="utf-8") + "{bad\n",
        encoding="utf-8",
    )

    payload = web.build_learning(web.RootDescriptor(s, "root"))
    assert payload["counts"]["total"] == 1
    assert payload["counts"]["exposures"] == 1
    assert payload["problems"]["knowledge"]
    assert payload["problems"]["exposures"]


# ---------------------------------------------------------- /api/onboarding

def _write_onboarding_run(store: Store, *, run_id: str = "ob-existing") -> None:
    with store._config_lock():
        ob.write_event_locked(store, ob.new_create_event(
            run_id=run_id,
            title="Existing codebase analysis",
            objective="Map code/docs drift before implementation starts.",
            base_ref="main",
            lead="alpha",
            state="scanning",
            at="2026-07-09T11:00:00Z",
        ))
        ob.write_event_locked(store, ob.new_record_event(
            run_id=run_id,
            kind=ob.KIND_SEGMENT,
            key="cli",
            status="accepted",
            summary="CLI command surface mapped from parser and README.",
            actor="alpha",
            owner="alpha",
            checkers=["beta"],
            refs=["analysis:cli"],
            paths=["src/agenttalk/cli.py", "README.md"],
            at="2026-07-09T11:01:00Z",
        ))
        ob.write_event_locked(store, ob.new_record_event(
            run_id=run_id,
            kind=ob.KIND_DRIFT,
            key="docs.cli.reference",
            status="open",
            summary="README command reference may lag parser help.",
            actor="beta",
            segment="cli",
            source="docs",
            confidence="medium",
            at="2026-07-09T11:02:00Z",
        ))
        ob.write_event_locked(store, ob.new_record_event(
            run_id=run_id,
            kind=ob.KIND_UNKNOWN,
            key="release.owner",
            status="open",
            summary="Need operator confirmation for release owner.",
            actor="beta",
            blocking=True,
            at="2026-07-09T11:03:00Z",
        ))


def test_api_onboarding_surfaces_runs_without_message_body(tmp_path: Path) -> None:
    s = Store(tmp_path)
    s.init(["alpha", "beta"])
    s.send(sender="alpha", recipient="beta", body="SECRET BUS BODY MUST NOT LEAK")
    _write_onboarding_run(s)

    payload = web.build_onboarding(web.RootDescriptor(s, "root"))

    assert payload["counts"]["total"] == 1
    assert payload["counts"]["active"] == 1
    assert payload["counts"]["accepted_segments"] == 1
    assert payload["counts"]["open_drift"] == 1
    assert payload["counts"]["blocking_unknowns"] == 1
    run = payload["runs"][0]
    assert run["id"] == "ob-existing"
    assert run["records"]["segment"][0]["paths"] == [
        "src/agenttalk/cli.py", "README.md"
    ]
    assert "SECRET BUS BODY" not in json.dumps(payload)

    srv, _t, base = _serve(s)
    try:
        with _get(f"{base}/api/onboarding") as resp:
            wire = json.loads(resp.read().decode("utf-8"))
    finally:
        srv.shutdown()
        srv.server_close()
    assert wire["runs"][0]["id"] == "ob-existing"


def test_api_onboarding_empty_state_shape(tmp_path: Path) -> None:
    s = Store(tmp_path)
    s.init(["alpha", "beta"])

    payload = web.build_onboarding(web.RootDescriptor(s, "root"))

    assert payload["schema_version"] == 1
    assert payload["counts"]["total"] == 0
    assert payload["counts"]["showing"] == 0
    assert payload["runs"] == []
    assert payload["problems"] == []


def test_api_onboarding_needs_human_claim_blocks_run(tmp_path: Path) -> None:
    s = Store(tmp_path)
    s.init(["alpha", "beta"])
    with s._config_lock():
        ob.write_event_locked(s, ob.new_create_event(
            run_id="ob-human",
            title="Human-needed claim",
            objective=None,
            base_ref=None,
            lead="alpha",
            state="scanning",
            at="2026-07-09T12:00:00Z",
        ))
        ob.write_event_locked(s, ob.new_record_event(
            run_id="ob-human",
            kind=ob.KIND_CLAIM,
            key="release.owner",
            status="needs-human",
            summary="Need operator to confirm release owner.",
            actor="beta",
            source="human",
            confidence="medium",
            at="2026-07-09T12:01:00Z",
        ))

    payload = web.build_onboarding(web.RootDescriptor(s, "root"))

    assert payload["counts"]["blocked"] == 1
    assert payload["counts"]["needs_human_claims"] == 1
    assert payload["counts"]["human_needed"] == 1
    run = payload["runs"][0]
    assert run["blocked"] is True
    assert run["counts"]["needs_human_claims"] == 1
    assert run["records"]["claim"][0]["status"] == "needs-human"
    assert run["records"]["unknown"] == []


def test_api_onboarding_route_rejects_bad_filters(tmp_path: Path) -> None:
    s = Store(tmp_path)
    s.init(["alpha", "beta"])
    srv, _t, base = _serve(s)
    try:
        for suffix, code in (
            ("?limit=nope", "bad_limit"),
            ("?limit=0", "bad_limit"),
            ("?root=no-such-root", "bad_root"),
        ):
            with pytest.raises(urllib.error.HTTPError) as exc:
                _get(f"{base}/api/onboarding{suffix}")
            assert exc.value.code == 400
            payload = json.loads(exc.value.read().decode("utf-8"))
            assert payload["error"] == code
            assert payload["runs"] == []
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_onboarding_degrades_on_corrupt_ledger_lines(tmp_path: Path) -> None:
    s = Store(tmp_path)
    s.init(["alpha", "beta"])
    _write_onboarding_run(s)
    path = ob.events_path(s, "ob-existing")
    path.write_text(path.read_text(encoding="utf-8") + "{bad\n", encoding="utf-8")

    payload = web.build_onboarding(web.RootDescriptor(s, "root"))

    assert payload["counts"]["total"] == 1
    assert payload["counts"]["invalid_lines"] == 1
    assert payload["runs"][0]["problems"]


# ---------------------------------------------------------- /api/attention

def _attention(base: str) -> dict:
    with _get(f"{base}/api/attention") as resp:
        assert resp.status == 200
        assert resp.headers["Content-Type"].startswith("application/json")
        return json.loads(resp.read())


def test_api_attention_renders_unlisted_source_generically_instead_of_dropping(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#130: web.py's _ATTENTION_SOURCE_MAP is a private allowlist the CLI
    does not have - an item from a source not yet in that map used to be
    silently dropped by `if mapped is None: continue`, so `agenttalk
    attention` showed it in the terminal while the console showed nothing
    for the exact same store. A NOVEL/unlisted source must render under a
    generic category end-to-end, never vanish."""
    from agenttalk import attention as att

    s = _make_store(tmp_path)
    novel_source = "future_source_not_yet_in_the_console_allowlist"
    novel_item = att._mk_item(
        novel_source, att.item_id(novel_source, "alpha"),
        title="a brand-new kind of attention item",
        ident_content={"agent": "alpha"},
        human_can_unblock_now=False,
        fields={"why_it_matters": "exercises the #130 fallback path"},
    )
    novel_item["dedupe_key"] = att.dedupe_key(novel_source, identity="alpha")

    real_collect = web._collect_web_attention_items

    def collect_plus_novel(*args):
        return [*real_collect(*args), novel_item]

    monkeypatch.setattr(web, "_collect_web_attention_items", collect_plus_novel)
    srv, _t, base = _serve(s)
    try:
        payload = _attention(base)
        matches = [it for it in payload["items"] if it["id"] == novel_item["item_id"]]
        assert matches, (
            f"unlisted source vanished instead of rendering generically: {payload}")
        assert matches[0]["source"] == "other"
        assert matches[0]["source_label"] == "OTHER"
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_attention_surfaces_process_tree_hold_without_liaison(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agenttalk import attention as attention_mod
    from agenttalk import supervisor as supervisor_mod

    s = _make_store(tmp_path)
    assert s.operator_facing() is None
    assert s.sole_lead() is None
    launch_args = [
        "-m", "agenttalk", "--root", "{ROOT}", "wrap", "--for", "alpha",
        "--loop", "--", r"C:\Program Files\Codex\codex.exe",
    ]
    (s.dir / "supervisor.json").write_text(
        json.dumps({
                "agents": {
                    "alpha": {
                        "wrapped": True,
                        "cli": "codex",
                        "cwd": str(tmp_path / "alpha cwd"),
                    "launch": {
                        "windows_file": r"C:\Python\python.exe",
                        "windows_args": launch_args,
                    },
                },
            },
        }),
        encoding="utf-8",
    )
    assert not (tmp_path / "alpha cwd").exists()
    entries = [
        {
            "pid": 100 + index,
            "start": f"linux:{'a' * 32}:{index + 1}",
            "start_filetime": None,
            "role": "wrapper" if index == 0 else "tool_descendant",
            "parent_pid": 0 if index == 0 else 99 + index,
            "discovered_at": "2026-06-01T00:00:00Z",
        }
        for index in range(64)
    ]
    supervisor_mod.save_supervisor_state(
        s.dir / "supervisor-state.json",
        {
            "agents": {
                "alpha": {
                    "launcher_pid": 100,
                    "launcher_start": f"linux:{'a' * 32}:1",
                    "launcher_nonce": "12345678-1234-4234-8234-123456789abc",
                    "runtime_wrapper_generation": "wrapper-1",
                    "owned_process_tree": {
                        "schema_version": 2,
                        "attribution_model": "owned_process_tree_v2",
                        "agent": "alpha",
                        "root_key": str(s.root),
                        "status": "truncated",
                        "reason_code": "process_tree_truncated",
                        "limit": 64,
                        "observed_count": 1_000_065,
                        "recorded_count": 64,
                        "omitted_count": 1_000_001,
                        "rejected_count": 1_000_001,
                        "truncated": True,
                        "refreshed_at": "2026-06-01T00:00:00Z",
                        "wrapper_generation": "wrapper-1",
                        "launch_nonce": "12345678-1234-4234-8234-123456789abc",
                        "entries": entries,
                    }
                },
                "beta": {
                    "owned_process_tree": {
                        "schema_version": 2,
                        "attribution_model": "owned_process_tree_v2",
                        "agent": "beta",
                        "root_key": supervisor_mod._root_key(  # noqa: SLF001
                            str(s.root.resolve())
                        ),
                        "status": "invalid",
                        "reason_code": (
                            "process_tree_invalid_wrapper_state_mismatch"
                        ),
                        "observed_count": 1,
                        "recorded_count": 0,
                        "omitted_count": 1,
                        "limit": 64,
                        "truncated": True,
                        "refreshed_at": "2026-06-01T00:00:00Z",
                        "wrapper_generation": None,
                        "launch_nonce": None,
                        "entries": [],
                    },
                },
            }
        },
    )
    (s.state_dir / "alpha.restart-request").write_text(
        '{"agent": "alpha"}',
        encoding="utf-8",
    )
    (s.state_dir / "beta.restart-request").write_text(
        '{"agent": "beta"}',
        encoding="utf-8",
    )
    monkeypatch.setattr(
        supervisor_mod,
        "evaluate_process_tree_reset_admissions",
        lambda *_args, **_kwargs: {
            "evaluated": True,
            "admissions": {},
            "blocked_admissions": {
                "alpha": {
                    "mode": "configured_reset",
                    "agent": "alpha",
                    "missing_precondition": "supervisor_kill_switch_absent",
                },
            },
        },
    )

    collected = web._collect_web_attention_items(
        s,
        ["alpha", "beta"],
        None,
    )
    internal = next(
        item
        for item in collected
        if item["source"] == attention_mod.SOURCE_PROCESS_TREE_HOLD
    )

    srv, _t, base = _serve(s)
    try:
        payload = _attention(base)
    finally:
        srv.shutdown()
        srv.server_close()

    wire = next(
        item for item in payload["items"]
        if item["id"] == "process_tree_hold:alpha"
    )
    missing_accounting_wire = next(
        item for item in payload["items"]
        if item["id"] == "process_tree_hold:beta"
    )
    assert {
        item["id"]
        for item in payload["items"]
        if item["source_label"] == "SUPERVISOR HOLD"
    } == {"process_tree_hold:alpha", "process_tree_hold:beta"}
    assert wire == {
        "id": internal["item_id"],
        "source": "supervisor",
        "source_label": "SUPERVISOR HOLD",
        "severity": "high",
        "title": internal["title"],
        "agent": "alpha",
        "detail": internal["why_it_matters"],
        "recommendation": web._envelope_str(internal["recommendation"]),
        "configured_launch": internal["configured_launch"],
        "restart_request": internal["restart_request"],
        "age_seconds": 0.0,
        "age_unknown": True,
        "supervisor_state": "Supervisor state unknown",
        "human_can_unblock_now": True,
    }
    assert wire["restart_request"] == {
        "request_id": None,
        "state": "blocked_by_process_tree_hold",
        "pending_progress": False,
        "unavailable": True,
    }
    assert wire["configured_launch"] == {
        "source": "supervisor.json",
        "mode": "detached",
        "argv": [
            r"C:\Python\python.exe",
            "-I",
            *[
                str(tmp_path) if token == "{ROOT}" else token
                for token in launch_args
            ],
            ],
            "cwd": str(tmp_path / "alpha cwd"),
            "environment": {
                "AGENTTALK_ROOT": str(tmp_path),
                "AGENTTALK_PY": r"C:\Python\python.exe",
                "supervisor_json_env_keys": [],
            },
            "environment_note": (
                "No prepared binding exists to compare. Recreate values; recover null "
                "AGENTTALK_PY from the artifact; supervisor may add CODEX_HOME/log "
                "paths. Relative cwd is emitted unchanged: use the supervisor's base "
                "or the agent may start elsewhere. Absolute has no such base hazard; "
                "existence is unchecked."
            ),
    }
    assert "no scripted remedy applies in this state" in wire["recommendation"]
    assert "Operator must confirm" in wire["recommendation"]
    assert "omits >1,000,000 identities" in wire["recommendation"]
    assert "excludes >1,000,000 candidates" in wire["recommendation"]
    assert ".agenttalk/supervisor.kill" in wire["recommendation"]
    assert "Create it while the supervisor remains stopped" in (
        wire["recommendation"]
    )
    assert "UNKNOWN, not zero" in missing_accounting_wire["recommendation"]
    assert "Ownership record carries no rejected-candidate accounting" in (
        missing_accounting_wire["recommendation"]
    )
    assert "Operator must confirm" in missing_accounting_wire["recommendation"]
    assert "configured_launch" not in missing_accounting_wire
    assert missing_accounting_wire["configured_launch_unavailable"] == (
        "the agent has no supervisor.json launch entry"
    )
    assert missing_accounting_wire["restart_request"] == {
        "request_id": None,
        "state": "blocked_by_process_tree_hold",
        "pending_progress": False,
        "unavailable": True,
    }
    assert "operator_command" not in wire

    monkeypatch.setattr(
        supervisor_mod,
        "evaluate_process_tree_reset_admissions",
        lambda *_args, **_kwargs: {
            "evaluated": True,
            "admissions": {
                "alpha": {
                    "mode": "configured_reset",
                    "agent": "alpha",
                    "actor": "lead",
                    "verified_launch_nonce": (
                        "12345678-1234-4234-8234-123456789abc"
                    ),
                    "reason": "all recorded process identities verified stopped",
                },
            },
        },
    )
    admitted_payload = web.build_attention(web.RootDescriptor(s, "root"))
    admitted_wire = next(
        item
        for item in admitted_payload["items"]
        if item["id"] == "process_tree_hold:alpha"
    )
    assert admitted_wire["operator_argv"][:4] == [
        "agenttalk", "--root", str(tmp_path), "supervise",
    ]


def test_api_attention_hides_resolved_dead_letter_and_keeps_unresolved(
    tmp_path: Path,
) -> None:
    from agenttalk import cli as cli_mod
    from agenttalk.wrapper import recv_api

    s = Store(tmp_path)
    s.init(["alpha", "beta"])
    s.set_operator_facing("alpha")

    def dead_letter(body: str) -> str:
        message = s.send(
            sender="alpha", recipient="beta", body=body, kind="message", meta={}
        )
        record = recv_api.next_record(s, "beta")
        assert record["id"] == message.id
        s.dead_letter(
            "beta",
            record,
            reason="turn failed deterministically",
            failure_class="poison_eligible",
            at="2026-07-12T00:00:00Z",
        )
        return message.id

    resolved_id = dead_letter("resolved poison")
    unresolved_id = dead_letter("unresolved poison")
    assert cli_mod.main([
        "--root", str(tmp_path),
        "dead-letter", "resolve",
        "--from", "alpha",
        "--agent", "beta",
        "--id", resolved_id,
        "--reason", "handled out of band",
    ]) == 0

    srv, _t, base = _serve(s)
    try:
        payload = _attention(base)
    finally:
        srv.shutdown()
        srv.server_close()

    dead_letters = {
        item["id"] for item in payload["items"] if item["source"] == "deadletter"
    }
    assert f"dead_letter:beta:{resolved_id}" not in dead_letters
    assert f"dead_letter:beta:{unresolved_id}" in dead_letters


# ------------------------- dead-letter grouping is WEB-DISPLAY-ONLY (#273, fix round 1)
#
# Fix round 1 (cross-vendor review tk-c4edf09aead3): the shared attention.py projector
# and its dedupe_key go back to master (ungrouped) - grouping is a pure, web-only
# post-process over already-serialized wire entries, keyed by an explicit `group`
# object, never a string sharing the item_id/dedupe_key namespace (finding 2: an
# agent can be literally named "group").

def _wire_dl(item_id: str, agent: str, message_id: str, *, age_seconds: float,
             age_unknown: bool = False) -> dict:
    return {
        "id": item_id, "source": "deadletter", "source_label": "DEAD LETTER",
        "severity": "med", "title": f"dead-letter: {agent}/{message_id}", "agent": agent,
        "detail": "a required message could not be delivered",
        "age_seconds": age_seconds, "age_unknown": age_unknown,
        "human_can_unblock_now": True, "_dl_message_id": message_id,
    }


def test_group_dead_letters_lone_qualifying_letter_is_not_annotated() -> None:
    wire = [_wire_dl("dead_letter:beta:m1", "beta", "m1", age_seconds=700000)]
    out = web._group_dead_letters_for_display(wire, root="D:/proj-a")
    assert len(out) == 1
    assert "group" not in out[0]
    assert "_dl_message_id" not in out[0]


def test_group_dead_letters_twenty_from_one_agent_collapse_to_one_group() -> None:
    wire = [
        _wire_dl(f"dead_letter:beta:m{i}", "beta", f"m{i}", age_seconds=700000)
        for i in range(20)
    ]
    out = web._group_dead_letters_for_display(wire, root="D:/proj-a")
    assert len(out) == 1
    group = out[0]["group"]
    assert group["kind"] == "dead_letter_group"
    assert group["agent"] == "beta"
    assert group["member_count"] == 20
    # F5: a bounded preview with FULL ids, distinguishing the attention item_id
    # (for defer) from the raw message id (for dead-letter show/resolve).
    assert len(group["members"]) == web._DEAD_LETTER_GROUP_PREVIEW_CAP
    assert group["more_count"] == 20 - web._DEAD_LETTER_GROUP_PREVIEW_CAP
    for member in group["members"]:
        assert member["item_id"].startswith("dead_letter:beta:")
        assert member["message_id"] in {f"m{i}" for i in range(20)}
    assert "_dl_message_id" not in out[0]


def test_group_dead_letters_recent_missing_future_ages_never_group() -> None:
    wire = [
        _wire_dl("dead_letter:beta:recent", "beta", "recent", age_seconds=3600),
        _wire_dl("dead_letter:beta:unknown", "beta", "unknown", age_seconds=0.0, age_unknown=True),
        _wire_dl("dead_letter:beta:old1", "beta", "old1", age_seconds=700000),
        _wire_dl("dead_letter:beta:old2", "beta", "old2", age_seconds=700000),
    ]
    out = web._group_dead_letters_for_display(wire, root="D:/proj-a")
    by_id = {it["id"]: it for it in out}
    assert "group" not in by_id["dead_letter:beta:recent"]
    assert "group" not in by_id["dead_letter:beta:unknown"]
    assert by_id["dead_letter:beta:old1"]["group"]["member_count"] == 2


def test_group_dead_letters_overflow_row_carries_true_totals_and_full_cli_lines() -> None:
    wire = []
    for a in range(25):
        agent = f"agent{a:02d}"
        wire += [
            _wire_dl(f"dead_letter:{agent}:m1", agent, "m1", age_seconds=700000),
            _wire_dl(f"dead_letter:{agent}:m2", agent, "m2", age_seconds=700000),
        ]
    out = web._group_dead_letters_for_display(wire, root="D:/proj-a")
    groups = [it for it in out if it.get("group", {}).get("kind") == "dead_letter_group"]
    overflow = [it for it in out if it.get("group", {}).get("kind") == "dead_letter_overflow"]
    assert len(groups) == web._DEAD_LETTER_GROUP_DISPLAY_CAP
    assert len(overflow) == 1
    row = overflow[0]
    assert row["group"]["agent_count"] == 25 - web._DEAD_LETTER_GROUP_DISPLAY_CAP
    assert row["group"]["member_count"] == (25 - web._DEAD_LETTER_GROUP_DISPLAY_CAP) * 2
    assert row["human_can_unblock_now"] is True
    assert row["severity"] == "med"
    # F6: complete command lines, never truncated/ellipsized mid-syntax.
    for line in row["group"]["cli_instructions"]:
        assert "…" not in line and len(line) <= web._CLI_LINE_MAX


def test_group_dead_letters_f11_overflow_row_ranks_before_a_lower_severity_item() -> None:
    # F11: the overflow row must land at the first collapsed member's ranked
    # position, not be appended after the whole list - a med-severity
    # overflow row must still outrank a low-severity item that happens to
    # sort after it in the raw source order.
    wire = []
    for a in range(21):
        agent = f"agent{a:02d}"
        wire += [
            _wire_dl(f"dead_letter:{agent}:m1", agent, "m1", age_seconds=700000),
            _wire_dl(f"dead_letter:{agent}:m2", agent, "m2", age_seconds=700000),
        ]
    low_item = {
        "id": "lead_unarmed:gamma", "source": "supervisor", "source_label": "SUPERVISOR",
        "severity": "low", "title": "lead-loop unarmed: gamma", "agent": "gamma",
        "detail": "no lead loop", "age_seconds": 10.0, "age_unknown": False,
        "human_can_unblock_now": True,
    }
    wire.append(low_item)
    out = web._group_dead_letters_for_display(wire, root="D:/proj-a")
    kinds = [it.get("group", {}).get("kind") for it in out]
    overflow_index = kinds.index("dead_letter_overflow")
    low_index = next(i for i, it in enumerate(out) if it["id"] == "lead_unarmed:gamma")
    assert overflow_index < low_index, "the overflow row must rank before the low-severity item"


def test_group_dead_letters_f6_sixty_four_char_agent_name_never_truncates() -> None:
    long_agent = "a" * 64
    wire = [
        _wire_dl(f"dead_letter:{long_agent}:m1", long_agent, "m1", age_seconds=700000),
        _wire_dl(f"dead_letter:{long_agent}:m2", long_agent, "m2", age_seconds=700000),
    ]
    out = web._group_dead_letters_for_display(wire, root="D:/proj-a")
    group = out[0]["group"]
    for line in group["cli_instructions"]:
        assert "…" not in line
        assert len(line) <= web._CLI_LINE_MAX
    assert any(long_agent in line for line in group["cli_instructions"]), (
        "at least the per-agent list/show/resolve commands name the agent")


def test_group_dead_letters_scope_cut_root_is_a_text_line_never_in_a_command() -> None:
    """Fix round 3, scope cut: withdraws fix round 2's F10 approach. A 368-
    character root and a root with an apostrophe and spaces (the exact
    repros that broke --root: a 400-char line bound, and PowerShell
    splitting on POSIX shlex quoting) must leave every generated command
    complete, unaffected, and --root-free; the root is shown only as its own
    plain-text "project folder" line, which MAY ellipsize (it is prose)."""
    # The connector's own repro: a valid 368-character root.
    _prefix, _seg = "D:/Projects/Claude/", "a-long-nested-directory-segment"
    long_root = _prefix + "/".join([_seg] * ((368 - len(_prefix)) // (len(_seg) + 1)))
    long_root += "/" + "x" * (368 - len(long_root) - 1)
    assert len(long_root) == 368
    tricky_root = "D:/Projects/Claude/O'Brien project with spaces"
    for root in (long_root, tricky_root):
        wire = [
            _wire_dl("dead_letter:beta:m1", "beta", "m1", age_seconds=700000),
            _wire_dl("dead_letter:beta:m2", "beta", "m2", age_seconds=700000),
        ]
        out = web._group_dead_letters_for_display(wire, root=root)
        group = out[0]["group"]
        # Structural: no generated command ever contains --root.
        for line in group["cli_instructions"]:
            assert "--root" not in line
            assert "…" not in line
            assert len(line) <= web._CLI_LINE_MAX
        # Every command is complete: check the actual tokens and required
        # options, not just the length.
        tokens = [shlex.split(line) for line in group["cli_instructions"]]
        list_cmd, show_cmd, resolve_cmd, defer_cmd = tokens
        assert list_cmd == ["agenttalk", "dead-letter", "list", "--agent", "beta"]
        assert show_cmd == [
            "agenttalk", "dead-letter", "show", "--agent", "beta", "--id", "<message_id>",
        ]
        assert resolve_cmd[:6] == ["agenttalk", "dead-letter", "resolve", "--agent", "beta", "--id"]
        assert "--reason" in resolve_cmd and "--from" in resolve_cmd
        assert defer_cmd[:3] == ["agenttalk", "attention", "defer"]
        assert "--item" in defer_cmd and "--reason" in defer_cmd and "--until" in defer_cmd
        # The project folder line is present, names the root (or an ellipsized
        # prefix of it), and is its own field, never folded into a command.
        folder_line = group["project_folder_line"]
        assert folder_line.startswith("Run these from the project folder: ")
        assert root[:50] in folder_line or root in folder_line


def test_group_dead_letters_overflow_row_also_gets_a_folder_line_and_no_root_commands() -> None:
    root = "D:/proj-a"
    wire = []
    for a in range(25):
        agent = f"agent{a:02d}"
        wire += [
            _wire_dl(f"dead_letter:{agent}:m1", agent, "m1", age_seconds=700000),
            _wire_dl(f"dead_letter:{agent}:m2", agent, "m2", age_seconds=700000),
        ]
    out = web._group_dead_letters_for_display(wire, root=root)
    overflow_row = next(it for it in out if it.get("group", {}).get("kind") == "dead_letter_overflow")
    group = overflow_row["group"]
    for line in group["cli_instructions"]:
        assert "--root" not in line
    assert group["project_folder_line"] == f"Run these from the project folder: {root}"


def test_group_dead_letters_f1_representative_keeps_its_own_real_item_id() -> None:
    # F1: a representative's own id is a REAL, disposable item_id (a defer
    # against it targets that one letter alone) - never a synthetic string.
    wire = [
        _wire_dl("dead_letter:beta:m1", "beta", "m1", age_seconds=800000),
        _wire_dl("dead_letter:beta:m2", "beta", "m2", age_seconds=700000),
    ]
    out = web._group_dead_letters_for_display(wire, root="D:/proj-a")
    assert len(out) == 1
    assert out[0]["id"] == "dead_letter:beta:m1"  # the older, higher-ranked member


def test_group_dead_letters_agent_literally_named_group_does_not_collide() -> None:
    # Finding 2: the OLD string-prefix dedupe_key scheme could collide when an
    # agent is literally named "group". The typed `group` marker (a separate
    # field, never folded into id/dedupe_key) makes that structurally
    # impossible - this agent groups exactly like any other name would.
    wire = [
        _wire_dl("dead_letter:group:m1", "group", "m1", age_seconds=700000),
        _wire_dl("dead_letter:group:m2", "group", "m2", age_seconds=700000),
    ]
    out = web._group_dead_letters_for_display(wire, root="D:/proj-a")
    assert len(out) == 1
    assert out[0]["group"]["agent"] == "group"
    assert out[0]["group"]["member_count"] == 2


def test_api_attention_groups_old_dead_letters_but_cli_projector_and_risk_register_stay_ungrouped(
    tmp_path: Path,
) -> None:
    """Lead decision (fix round 1): grouping is web-display-only. The same
    underlying dead letters are grouped in /api/attention but fully ungrouped
    in attention.py's own projector (what the CLI uses) and in
    /api/risk-register - this removes findings 3 and 4 structurally."""
    from agenttalk.wrapper import recv_api

    s = _make_store(tmp_path)
    for _ in ("m1", "m2"):
        message = s.send(sender="alpha", recipient="beta", body="poison",
                         kind="message", meta={})
        record = recv_api.next_record(s, "beta")
        assert record["id"] == message.id
        s.dead_letter("beta", record, reason="deterministic",
                      failure_class="poison_eligible", at="2026-01-01T00:00:00Z")
    srv, _t, base = _serve(s)
    try:
        attn_payload = _attention(base)
        risk_payload = _risk_register(base)
    finally:
        srv.shutdown()
        srv.server_close()

    dl_wire = [it for it in attn_payload["items"] if it["source"] == "deadletter"]
    assert len(dl_wire) == 1
    assert dl_wire[0]["group"]["kind"] == "dead_letter_group"
    assert dl_wire[0]["group"]["member_count"] == 2
    assert attn_payload["active_count"] >= 2

    # The CLI's own projector (attention.py, untouched by this feature) stays
    # ungrouped: two distinct dedupe_key-less-shared items.
    from agenttalk import attention as attention_mod
    cli_items = attention_mod.dead_letter_items(s.list_dead_letters())
    assert len({it["dedupe_key"] for it in cli_items}) == 2

    # /api/risk-register is ALSO fully ungrouped - no `group` field anywhere.
    risk_dl = [it for it in risk_payload["items"] if it["category"] == "deadletter"]
    assert len(risk_dl) == 2
    assert all("group" not in it for it in risk_dl)
    assert "active_count" not in risk_payload


def test_api_attention_dead_letter_group_f1_no_defer_affordance_leaks_into_wire(
    tmp_path: Path,
) -> None:
    """F1: a group/overflow card's wire entry never advertises itself as
    answerable/deferrable in a way a client could mistake for a normal,
    single-item disposition target - the `group` marker is the one and only
    signal a console needs to withhold its Later/defer affordance."""
    from agenttalk.wrapper import recv_api

    s = _make_store(tmp_path)
    for _ in range(3):
        s.send(sender="alpha", recipient="beta", body="poison",
               kind="message", meta={})
        record = recv_api.next_record(s, "beta")
        s.dead_letter("beta", record, reason="deterministic",
                      failure_class="poison_eligible", at="2026-01-01T00:00:00Z")
    srv, _t, base = _serve(s)
    try:
        payload = _attention(base)
    finally:
        srv.shutdown()
        srv.server_close()
    dl_wire = [it for it in payload["items"] if it["source"] == "deadletter"]
    assert len(dl_wire) == 1
    assert dl_wire[0].get("answerable") is not True
    assert "options" not in dl_wire[0]


def test_api_attention_shape_and_gate_hold(tmp_path: Path) -> None:
    """§4a: /api/attention returns the ranked envelope, and a gate HOLD surfaces
    with the frozen wire fields. Envelope-only — no raw body leaks."""
    from agenttalk import gates as gmod
    s = _make_store(tmp_path)
    # a required, red blocker gate => a HOLD in check_gates().blockers, which
    # attention.gate_hold_items turns into a gate-source queue item.
    gmod.set_gate(s.root, name="ci", status="red", severity="blocker",
                  scope="release", actor="alpha", evidence_source="automation_ci",
                  reason="pipeline red", required=True)
    srv, _t, base = _serve(s)
    try:
        payload = _attention(base)
        assert set(payload) == {
            "root",
            "root_path",
            "root_info",
            "target_root_project_id",
            "items",
            "count",
            "active_count",
            "summary_line",
        }
        assert payload["target_root_project_id"] == s.project_id()
        assert payload["root_info"] == {
            "project_id": s.project_id(),
            "label": s.root.name,
            "path": str(s.root),
        }
        assert payload["count"] == len(payload["items"])
        assert payload["root"] == s.root.name
        for it in payload["items"]:
            assert set(it) >= {"id", "source", "source_label", "severity",
                               "title", "agent", "detail", "age_seconds",
                               "human_can_unblock_now"}
            assert it["source"] in ("escalation", "gate", "stuck",
                                    "deadletter", "supervisor")
            assert it["severity"] in ("high", "med", "low")
        gate_items = [it for it in payload["items"] if it["source"] == "gate"]
        assert gate_items, "the gate HOLD should surface"
        assert gate_items[0]["severity"] == "high"
        _assert_no_body_keys(payload)
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_attention_actions_off_escalation_shape_is_legacy_fixture(
    tmp_path: Path,
) -> None:
    s = _make_store(tmp_path)
    s.set_operator_facing("beta")
    s.send(sender="alpha", recipient="beta", kind="question",
           subject="operator input needed", body="body must not leak",
           meta={"request_id": "esc-help", "needs_operator": "true",
                 "attention": {"priority": "urgent",
                               "decision": "Choose release path",
                               "recommendation": "ship the narrow fix",
                               "options": ["ship", "hold"]}})
    srv, _t, base = _serve(s)
    try:
        with _get(f"{base}/api/attention") as resp:
            raw = resp.read()
        payload = json.loads(raw)
        item = next(it for it in payload["items"] if it["source"] == "escalation")
        assert set(item) == {
            "id", "source", "source_label", "severity", "title", "agent",
            "detail", "age_seconds", "age_unknown", "human_can_unblock_now",
            "source_refs",
        }
        assert item["source_refs"] == [{"kind": "message", "request_id": "esc-help"}]
        assert item["title"] == "(originally to beta) Choose release path"
        assert item["source_label"] == "ESCALATION"
        assert "body must not leak" not in raw.decode("utf-8")
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_attention_actions_on_adds_answer_annotations_for_liaison_only(
    tmp_path: Path,
) -> None:
    s = _make_store(tmp_path)
    s.set_operator_facing("beta")
    body = "Can I publish v0.72.1 now?\nCI is green but the old sdist was polluted."
    question = s.send(sender="alpha", recipient="beta", kind="question",
           subject="operator input needed", body=body,
           meta={"request_id": "esc-help", "needs_operator": "true",
                 "attention": {"priority": "urgent",
                               "decision": "Choose release path",
                               "recommendation": "ship the narrow fix",
                               "options": ["ship", "hold"]}})
    srv, _t, base = _serve(s, enable_actions=True)
    try:
        payload = _attention(base)
        item = next(it for it in payload["items"] if it["source"] == "escalation")
        assert item["answerable"] is True
        assert item["answer_escalation"] == {
            "to_request": "esc-help",
            "question_id": question.id,
            "requester": "alpha",
        }
        assert item["actions"]["answer_escalation"]["kind"] == "answer_escalation"
        assert item["available_actions"] == [item["actions"]["answer_escalation"]]
        assert item["priority"] == "urgent"
        assert item["recommendation"] == "ship the narrow fix"
        assert item["options"] == ["ship", "hold"]
        assert item["prompt_excerpt"] == body
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_attention_prompt_excerpt_is_action_only_bounded_context(
    tmp_path: Path,
) -> None:
    s = _make_store(tmp_path)
    s.set_operator_facing("beta")
    body = "Question text " + ("x" * 1300)
    s.send(sender="alpha", recipient="beta", kind="question",
           subject="operator input needed", body=body,
           meta={"request_id": "esc-help", "needs_operator": "true"})

    srv, _t, base = _serve(s)
    try:
        item = next(it for it in _attention(base)["items"] if it["source"] == "escalation")
        assert "prompt_excerpt" not in item
    finally:
        srv.shutdown()
        srv.server_close()

    srv2, _t2, base2 = _serve(s, enable_actions=True)
    try:
        item2 = next(it for it in _attention(base2)["items"] if it["source"] == "escalation")
        assert item2["answerable"] is True
        assert item2["prompt_excerpt"].startswith("Question text ")
        assert len(item2["prompt_excerpt"]) == web._ATTENTION_PROMPT_MAX
        assert item2["prompt_excerpt"] == web._attention_prompt_excerpt(body)
    finally:
        srv2.shutdown()
        srv2.server_close()

    s2 = _make_store(tmp_path / "requester-view")
    s2.set_operator_facing("alpha")
    s2.send(sender="alpha", recipient="beta", kind="question",
            subject="operator input needed", body="body",
            meta={"request_id": "esc-help", "needs_operator": "true"})
    srv2, _t2, base2 = _serve(s2, enable_actions=True)
    try:
        payload2 = _attention(base2)
        assert not [it for it in payload2["items"] if it.get("answerable")]
    finally:
        srv2.shutdown()
        srv2.server_close()


def test_api_attention_derived_stuck_item(tmp_path: Path) -> None:
    """§4a: a per-agent STUCK item is derived for any agent whose advisory
    health.state == stuck_suspected (stuck is NOT a build_queue source)."""
    s = _make_store(tmp_path)
    s.write_heartbeat("alpha")
    _write_health(s, "alpha", _hm.STATE_STUCK_SUSPECTED, cli="claude", mode="wrapper-loop")
    srv, _t, base = _serve(s)
    try:
        payload = _attention(base)
        stuck = [it for it in payload["items"] if it["source"] == "stuck"]
        assert len(stuck) == 1
        assert stuck[0]["source_label"] == "STUCK"
        assert stuck[0]["severity"] == "med"
        assert stuck[0]["agent"] == "alpha"
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_risk_register_stuck_item_with_no_heartbeat_is_age_unknown(
    tmp_path: Path,
) -> None:
    """PR #129 connector round-5 (web.py:3166): an agent with no heartbeat at
    all (a genuinely never-seen or long-vanished agent) used to surface as a
    STUCK risk item with age_seconds=0.0 and no age_unknown flag - the same
    "just happened" conflation _age_seconds_from_iso was already fixed for
    everywhere else. It must route through the same age_unknown convention:
    _sort_age = inf, so it sorts as MOST urgent, never least."""
    s = _make_store(tmp_path)
    _write_health(s, "alpha", _hm.STATE_STUCK_SUSPECTED, cli="claude", mode="wrapper-loop")
    srv, _t, base = _serve(s)
    try:
        payload = _risk_register(base)
        stuck = [it for it in payload["items"] if it["category"] == "stuck"]
        assert len(stuck) == 1, payload
        assert stuck[0]["age_seconds"] == 0.0, stuck[0]
        assert stuck[0]["age_unknown"] is True, (
            f"a stuck agent with no heartbeat must be age_unknown, not a bare 0.0: {stuck[0]}")
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_attention_derived_worktree_stall_item(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    s.write_heartbeat("alpha")
    _write_health(
        s,
        "alpha",
        _hm.STATE_ERRORED_AMBIGUOUS,
        cli="codex",
        mode="wrapper-loop",
        reason_code="worktree_branch_already_checked_out",
    )
    srv, _t, base = _serve(s)
    try:
        payload = _attention(base)
        stalled = [it for it in payload["items"] if it["source"] == "stuck"]
        assert len(stalled) == 1
        assert stalled[0]["source_label"] == "STALLED"
        assert stalled[0]["severity"] == "med"
        assert stalled[0]["agent"] == "alpha"
        assert "branch already checked out" in stalled[0]["detail"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_attention_empty_is_all_clear(tmp_path: Path) -> None:
    """§4a: a clean project yields an empty queue (the client shows 'All clear')."""
    s = _make_store(tmp_path)
    srv, _t, base = _serve(s)
    try:
        payload = _attention(base)
        assert payload["items"] == []
        assert payload["count"] == 0
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_attention_degrades_on_corrupt_root(tmp_path: Path) -> None:
    """§4a (review B1): a corrupt/uninitialized root must NOT 500 /api/attention.

    Parity with /api/state's errors-as-data (test_api_state_corrupt_root_isolated):
    the config reads that back the queue — chiefly ``operator_facing()``/
    ``sole_lead()``, which raise ``JSONDecodeError`` on this corrupt config — sit
    behind a fail-safe, so the route returns a well-formed 200 JSON envelope, never
    an HTTP 500 with an HTML traceback. The remaining per-source reads degrade to
    bounded ``source_error`` items (the pre-existing granular fail-safe), so the
    queue is either empty-with-errors or carries only supervisor-severity source
    errors — in every case a valid, body-free envelope."""
    from agenttalk.wrapper import recv_api

    s = _make_store(tmp_path)
    s.send(sender="alpha", recipient="beta", body="poison", kind="message", meta={})
    failed = recv_api.next_record(s, "beta")
    s.dead_letter("beta", failed, reason="deterministic", failure_class="poison_eligible",
                  at="2026-07-02T00:00:00Z")
    cfg_path = s.dir / "config.json"
    cfg_path.write_text("{not json", encoding="utf-8")
    srv, _t, base = _serve(s)
    try:
        # 200, not 500 (the fix: for_agent resolution can no longer escape).
        with _get(f"{base}/api/attention") as resp:
            assert resp.status == 200
            assert resp.headers["Content-Type"].startswith("application/json")
            payload = json.loads(resp.read())
        # Well-formed envelope; count matches; body-free.
        assert set(payload) >= {"root", "items", "count"}
        assert payload["count"] == len(payload["items"])
        _assert_no_body_keys(payload)
        # What does not need the team list is still shown, beside bounded source_error items that say the list is
        # incomplete. No summary line: it would count questions that could not be read.
        shown = [it["id"] for it in payload["items"]]
        lost = f"dead_letter:beta:{failed['id']}"
        assert lost in shown and "source_error:messages" in shown, shown
        assert all(it == lost or it.startswith("source_error:") for it in shown), shown
        assert "errors" not in payload and "summary_line" not in payload
    finally:
        srv.shutdown()
        srv.server_close()


# -------------------------------------------------------- /api/threads closed

def test_api_threads_closed_terminal_only_paginated_envelope(
    tmp_path: Path,
) -> None:
    """v0.61.0: closed history is on-demand, terminal-only, newest-first,
    cursor-paginated, and envelope-only. Active rows remain in /api/state, not
    /api/threads?state=closed."""
    s = _make_store(tmp_path)
    closed_q = _hand_write_message(s, {
        "id": "20990101-000000-000001-CLSO",
        "ts": "2099-01-01T00:00:01Z",
        "from": "alpha",
        "to": "beta",
        "kind": "question",
        "subject": "closed question",
        "body": "CLOSED_OPENER_BODY_TOKEN",
        "meta": {"request_id": "rid-closed"},
    })
    _hand_write_message(s, {
        "id": "20990101-000000-000002-CLSA",
        "ts": "2099-01-01T00:00:02Z",
        "from": "beta",
        "to": "alpha",
        "kind": "message",
        "subject": "closed answer",
        "body": "CLOSED_ANSWER_BODY_TOKEN",
        "meta": {"request_id": "rid-closed"},
    })
    _hand_write_message(s, {
        "id": "20990101-000000-000003-SUPO",
        "ts": "2099-01-01T00:00:03Z",
        "from": "alpha",
        "to": "beta",
        "kind": "question",
        "subject": "superseded question",
        "body": "SUPERSEDED_OPENER_BODY_TOKEN",
        "meta": {"request_id": "rid-sup"},
    })
    superseded_last = _hand_write_message(s, {
        "id": "20990101-000000-000004-SUPR",
        "ts": "2099-01-01T00:00:04Z",
        "from": "alpha",
        "to": "beta",
        "kind": "rescind",
        "subject": "rescinded",
        "body": "SUPERSEDED_RESCIND_BODY_TOKEN",
        "meta": {
            "request_id": "rid-sup",
            "target_msg_id": "20990101-000000-000003-SUPO",
        },
    })
    # Mark the terminal examples consumed; append a newer active opener after
    # the cursor floor so it remains active and must not enter the history page.
    s.set_cursor("alpha", superseded_last)
    s.set_cursor("beta", superseded_last)
    _hand_write_message(s, {
        "id": "20990101-000000-000005-ACTV",
        "ts": "2099-01-01T00:00:05Z",
        "from": "alpha",
        "to": "beta",
        "kind": "question",
        "subject": "still active",
        "body": "ACTIVE_BODY_TOKEN",
        "meta": {"request_id": "rid-active"},
    })

    srv, _t, base = _serve(s)
    try:
        with _get(f"{base}/api/threads?state=closed&limit=1") as resp:
            assert resp.status == 200
            assert resp.headers["Content-Security-Policy"] == _LEGACY_CSP
            first = json.loads(resp.read())
        assert first["root"] == s.root.name
        assert first["state"] == "closed"
        assert first["limit"] == 1
        assert first["total_count"] == 2
        assert first["next_cursor"] == "20990101-000000-000004-SUPR"
        assert [item["request_id"] for item in first["items"]] == ["rid-sup"]
        sup = first["items"][0]
        assert sup["state"] == "closed-superseded"
        assert sup["opener"] == "alpha"
        assert sup["opener_peer"] == "beta"
        assert sup["last_msg_id"] == "20990101-000000-000004-SUPR"
        assert sup["last_ts"] == "2099-01-01T00:00:04Z"

        dumped_first = json.dumps(first)
        assert "body" not in dumped_first
        assert "rescind" not in dumped_first
        assert "SUPERSEDED_RESCIND_BODY_TOKEN" not in dumped_first
        assert "ACTIVE_BODY_TOKEN" not in dumped_first

        with _get(
            f"{base}/api/threads?state=closed&limit=1"
            f"&cursor={first['next_cursor']}"
        ) as resp:
            second = json.loads(resp.read())
        assert second["next_cursor"] is None
        assert [item["request_id"] for item in second["items"]] == ["rid-closed"]
        assert second["items"][0]["state"] == "closed"
        assert second["items"][0]["last_msg_id"] == "20990101-000000-000002-CLSA"
        assert closed_q not in {item["last_msg_id"] for item in second["items"]}

        (root,) = _state(base)["roots"]
        assert root["counts"]["closed_threads"] == 2
        assert [row["request_id"] for row in root["threads"]] == ["rid-active"]
        _assert_no_body_keys(root)

        with _get(f"{base}/api/thread/rid-closed") as resp:
            transcript = json.loads(resp.read())
        assert "CLOSED_ANSWER_BODY_TOKEN" in json.dumps(transcript)
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_threads_query_validation_limit_cap_and_root_scope(
    tmp_path: Path,
) -> None:
    a, b = _make_two_stores(tmp_path)
    label0, label1 = a.root.name, b.root.name
    _hand_write_message(b, {
        "id": "20990101-000000-000001-BOPN",
        "ts": "2099-01-01T00:00:01Z",
        "from": "lead",
        "to": "dev",
        "kind": "question",
        "subject": "root one closed",
        "body": "ROOT1_CLOSED_OPENER_BODY",
        "meta": {"request_id": "rid-root1"},
    })
    last = _hand_write_message(b, {
        "id": "20990101-000000-000002-BANS",
        "ts": "2099-01-01T00:00:02Z",
        "from": "dev",
        "to": "lead",
        "kind": "message",
        "subject": "root one answer",
        "body": "ROOT1_CLOSED_ANSWER_BODY",
        "meta": {"request_id": "rid-root1"},
    })
    b.set_cursor("lead", last)
    b.set_cursor("dev", last)
    srv, _t, base = _serve_multi(a, b)
    try:
        with _get(f"{base}/api/threads?root={label1}&state=closed&limit=1000") as resp:
            payload = json.loads(resp.read())
        assert payload["root"] == label1
        assert payload["limit"] == 100
        assert payload["total_count"] == 1
        assert payload["items"][0]["request_id"] == "rid-root1"
        assert "ROOT1_CLOSED" not in json.dumps(payload)

        with _get(f"{base}/api/threads?root={label0}&state=closed") as resp:
            root0 = json.loads(resp.read())
        assert root0["root"] == label0
        assert root0["items"] == []

        bad_queries = (
            ("bad_state", f"{base}/api/threads?state=open"),
            ("bad_limit", f"{base}/api/threads?state=closed&limit=zero"),
            ("bad_limit", f"{base}/api/threads?state=closed&limit=0"),
            ("bad_cursor", f"{base}/api/threads?state=closed&cursor=..%2Fbad"),
            ("bad_root", f"{base}/api/threads?state=closed&root=missing-root"),
        )
        for code, url in bad_queries:
            with pytest.raises(urllib.error.HTTPError) as exc:
                _urlopen(url, timeout=5)
            assert exc.value.code == 400
            body = json.loads(exc.value.read())
            assert body["error"] == code
            assert body["items"] == []
            assert body["state"] == "closed"
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_threads_failure_is_bounded_and_state_survives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    s = _make_store(tmp_path)
    s.send(sender="alpha", recipient="beta", kind="question",
           subject="active", body="ACTIVE_BODY_TOKEN",
           meta={"request_id": "rid-active"})
    srv, _t, base = _serve(s)
    original = web._validated_for_state

    def fail_validation(*_args, **_kwargs):
        raise RuntimeError("boom " + ("x" * 200))

    try:
        monkeypatch.setattr(web, "_validated_for_state", fail_validation)
        with _get(f"{base}/api/threads?state=closed") as resp:
            assert resp.status == 200
            payload = json.loads(resp.read())
        assert payload["error"] == "threads_unavailable"
        assert payload["items"] == []
        assert payload["total_count"] == 0
        assert len(payload["detail"]) < 260
        assert "ACTIVE_BODY_TOKEN" not in json.dumps(payload)

        monkeypatch.setattr(web, "_validated_for_state", original)
        (root,) = _state(base)["roots"]
        assert [row["request_id"] for row in root["threads"]] == ["rid-active"]
        _assert_no_body_keys(root)
    finally:
        srv.shutdown()
        srv.server_close()


# --------------------------------------------------------- /api/thread/<rid>

def test_api_thread_returns_raw_bodies_and_safe_meta_line(tmp_path: Path) -> None:
    """§4b: /api/thread/<rid> carries RAW (un-escaped) bodies for textContent
    rendering, and a meta_line derived from a whitelist (status/head/base) only —
    never arbitrary meta."""
    s = _make_store(tmp_path)
    s.send(sender="alpha", recipient="beta", kind="review-request",
           subject="please review", body="## Goal\n<b>not escaped</b>",
           meta={"request_id": "rid-t"})
    s.send(sender="beta", recipient="alpha", kind="review-result",
           subject="done", body="looks good",
           meta={"request_id": "rid-t", "status": "approved",
                 "head": "7b2d9c1", "secret_prose": "SHOULD NOT LEAK"})
    srv, _t, base = _serve(s)
    try:
        with _get(f"{base}/api/thread/rid-t") as resp:
            assert resp.status == 200
            assert resp.headers["Content-Security-Policy"] == _LEGACY_CSP
            payload = json.loads(resp.read())
        assert payload["request_id"] == "rid-t"
        assert payload["subject"] == "please review"
        assert payload["kind"] == "review-request"
        assert payload["participants"] == ["alpha", "beta"]
        msgs = payload["messages"]
        assert [m["id"] for m in msgs] == sorted(m["id"] for m in msgs)  # id asc
        # body is RAW — NOT html-escaped (client renders via textContent)
        assert msgs[0]["body"] == "## Goal\n<b>not escaped</b>"
        # cli is inferred from the sender-name PREFIX only; 'alpha' has no
        # claude-/codex- prefix, so it is null (not guessed).
        assert msgs[0]["cli"] is None
        # meta_line: whitelist only; the non-whitelisted key must NOT appear
        ml = msgs[1]["meta_line"]
        assert "status=approved" in ml
        assert "7b2d9c1" in ml
        assert "SHOULD NOT LEAK" not in json.dumps(payload)
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_thread_unknown_rid_404(tmp_path: Path) -> None:
    """§4b: an unknown rid (no messages) 404s with the error envelope."""
    s = _make_store(tmp_path)
    srv, _t, base = _serve(s)
    try:
        with pytest.raises(urllib.error.HTTPError) as exc:
            _urlopen(f"{base}/api/thread/does-not-exist", timeout=5)
        assert exc.value.code == 404
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_thread_rejects_traversal_rid(tmp_path: Path) -> None:
    """§4b: the rid is validated against _MESSAGE_ID_RE BEFORE any disk touch —
    a traversal attempt 404s (parity with /messages/<id>)."""
    s = _make_store(tmp_path)
    srv, _t, base = _serve(s)
    try:
        with pytest.raises(urllib.error.HTTPError) as exc:
            _urlopen(f"{base}/api/thread/..%2F..%2Fetc%2Fpasswd", timeout=5)
        assert exc.value.code == 404
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_thread_excludes_forged_and_out_of_roster(tmp_path: Path) -> None:
    """§4b (P1): /api/thread applies the SAME validation surface as /api/state —
    roster + kind (+ HMAC when enforced). A forged out-of-roster message and an
    unknown-kind message that both carry the thread's request_id must NEVER enter
    the transcript, even though they share the rid."""
    s = _make_store(tmp_path)
    s.send(sender="alpha", recipient="beta", kind="review-request",
           subject="review X", body="LEGIT_THREAD_BODY_TOKEN",
           meta={"request_id": "rid-x"})
    # Forged out-of-roster sender AND unknown kind — both tagged with the rid.
    _hand_write_message(s, {
        "id": "20990101-000000-000001-FRGx", "ts": "2099-01-01T00:00:00Z",
        "from": "mallory", "to": "beta", "kind": "message",
        "subject": "", "body": "FORGED_ROSTER_BODY_TOKEN",
        "meta": {"request_id": "rid-x"},
    })
    _hand_write_message(s, {
        "id": "20990101-000000-000002-UNKx", "ts": "2099-01-01T00:00:00Z",
        "from": "alpha", "to": "beta", "kind": "execute-now",
        "subject": "", "body": "UNKNOWN_KIND_BODY_TOKEN",
        "meta": {"request_id": "rid-x"},
    })
    srv, _t, base = _serve(s)
    try:
        with _get(f"{base}/api/thread/rid-x") as resp:
            assert resp.status == 200
            payload = json.loads(resp.read())
        ids = [m["id"] for m in payload["messages"]]
        assert len(ids) == 1  # only the legit review-request
        assert "20990101-000000-000001-FRGx" not in ids
        assert "20990101-000000-000002-UNKx" not in ids
        dumped = json.dumps(payload)
        assert "LEGIT_THREAD_BODY_TOKEN" in dumped
        assert "FORGED_ROSTER_BODY_TOKEN" not in dumped
        assert "UNKNOWN_KIND_BODY_TOKEN" not in dumped
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_thread_root_scoped(tmp_path: Path) -> None:
    """§4b (review P2-5): /api/thread is root-scoped via ?root=<label>. Two roots
    carrying the SAME request_id but different bodies must NOT bleed across each
    other, and a rid that exists ONLY in root1 is not resolvable without the
    correct ?root (binding root[0] unconditionally would 404 it or leak root[0])."""
    a, b = _make_two_stores(tmp_path)
    label0, label1 = a.root.name, b.root.name
    # Same request_id "rid-shared" in BOTH roots, distinct bodies.
    a.send(sender="alpha", recipient="beta", kind="note",
           subject="root0 subject", body="ROOT0_BODY_TOKEN",
           meta={"request_id": "rid-shared"})
    b.send(sender="lead", recipient="dev", kind="note",
           subject="root1 subject", body="ROOT1_BODY_TOKEN",
           meta={"request_id": "rid-shared"})
    # A rid that exists ONLY in root1.
    b.send(sender="lead", recipient="dev", kind="note",
           subject="only root1", body="ONLY_ROOT1_BODY",
           meta={"request_id": "rid-only1"})
    srv, _t, base = _serve_multi(a, b)
    try:
        # ?root=<label1> resolves root1's copy of the shared rid.
        with _get(f"{base}/api/thread/rid-shared?root={label1}") as resp:
            assert resp.status == 200
            p1 = json.loads(resp.read())
        assert p1["subject"] == "root1 subject"
        assert "ROOT1_BODY_TOKEN" in json.dumps(p1)
        assert "ROOT0_BODY_TOKEN" not in json.dumps(p1)

        # ?root=<label0> (and the no-root default) resolves root0's copy — no bleed.
        with _get(f"{base}/api/thread/rid-shared?root={label0}") as resp:
            assert resp.status == 200
            p0 = json.loads(resp.read())
        assert p0["subject"] == "root0 subject"
        assert "ROOT0_BODY_TOKEN" in json.dumps(p0)
        assert "ROOT1_BODY_TOKEN" not in json.dumps(p0)
        with _get(f"{base}/api/thread/rid-shared") as resp:  # no ?root -> root[0]
            assert resp.status == 200
            pdef = json.loads(resp.read())
        assert pdef["subject"] == "root0 subject"

        # A root1-only rid is NOT resolvable against root[0] (404), but IS with
        # the correct ?root — proves the binding follows the selected root.
        with pytest.raises(urllib.error.HTTPError) as exc:
            _urlopen(f"{base}/api/thread/rid-only1", timeout=5)
        assert exc.value.code == 404
        with _get(f"{base}/api/thread/rid-only1?root={label1}") as resp:
            assert resp.status == 200
            ponly = json.loads(resp.read())
        assert ponly["subject"] == "only root1"
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_thread_excludes_unsigned_when_hmac_enforced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """§4b (P1, HMAC variant): with signing enforced, an unsigned message
    carrying the thread's rid must NOT enter the transcript. Mirrors
    test_invalid_signature_body_not_rendered on the /api/thread surface."""
    monkeypatch.setenv("AGENTTALK_HMAC_KEY_FILE", str(tmp_path / "k.key"))
    s = _make_store(tmp_path)
    signing.init_key(s.project_id())
    s.send(sender="alpha", recipient="beta", kind="review-request",
           subject="review X", body="SIGNED_THREAD_BODY_TOKEN",
           meta={"request_id": "rid-x"})
    _hand_write_message(s, {
        "id": "20990101-000000-000003-UNSx", "ts": "2099-01-01T00:00:00Z",
        "from": "alpha", "to": "beta", "kind": "message",
        "subject": "", "body": "UNSIGNED_THREAD_BODY_TOKEN",
        "meta": {"request_id": "rid-x"},
    })
    srv, _t, base = _serve(s)
    try:
        with _get(f"{base}/api/thread/rid-x") as resp:
            payload = json.loads(resp.read())
        ids = [m["id"] for m in payload["messages"]]
        assert "20990101-000000-000003-UNSx" not in ids
        dumped = json.dumps(payload)
        assert "SIGNED_THREAD_BODY_TOKEN" in dumped
        assert "UNSIGNED_THREAD_BODY_TOKEN" not in dumped
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_state_recent_feed(tmp_path: Path) -> None:
    """0.58.0 (P1): root.recent is the last _RECENT_LIMIT (25) messages,
    ENVELOPE-ONLY (no body), most-recent-first (ids descending)."""
    s = _make_store(tmp_path)
    for i in range(30):
        s.send(sender="alpha", recipient="beta",
               subject=f"subj-{i:02d}", body=f"RECENT_BODY_TOKEN_{i:02d}")
    srv, _t, base = _serve(s)
    try:
        (root,) = _state(base)["roots"]
        recent = root["recent"]
        assert len(recent) == 25
        ids = [r["id"] for r in recent]
        assert ids == sorted(ids, reverse=True)  # most-recent-first
        for r in recent:
            assert set(r) == {"id", "ts", "from", "to", "kind", "subject"}
            assert "body" not in r
        assert "RECENT_BODY_TOKEN" not in json.dumps(recent)
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_state_no_body_content_sentinel(tmp_path: Path) -> None:
    """0.58.0 (review P2-7): the 'no body on /api/state' contract is enforced by
    CONTENT, not just key name. A message whose BODY is a distinctive sentinel
    must not appear ANYWHERE in the serialized /api/state (subject/meta/etc.)."""
    sentinel = "ZZZ_BODY_SENTINEL_QWE"
    s = _make_store(tmp_path)
    s.send(sender="alpha", recipient="beta", kind="review-request",
           subject="ordinary subject", body=sentinel,
           meta={"request_id": "rid-s"})
    srv, _t, base = _serve(s)
    try:
        state = _state(base)
        assert sentinel not in json.dumps(state)
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_state_verdict_latest_wins(tmp_path: Path) -> None:
    """0.58.0 §3b: the thread verdict is the LATEST decision on the rid; a
    malformed legacy proposal-response does not emit a verdict."""
    s = _make_store(tmp_path)
    # Current review-result statuses are validated at Store.send: latest wins.
    s.send(sender="alpha", recipient="beta", kind="review-request",
           subject="r", body="please review", meta={"request_id": "rid-v"})
    s.send(sender="beta", recipient="alpha", kind="review-result",
           subject="v1", body="ok", meta={"request_id": "rid-v", "status": "approved"})
    s.send(sender="beta", recipient="alpha", kind="review-result",
           subject="v2", body="wait", meta={"request_id": "rid-v",
                                            "status": "rejected"})
    # A current accepted response emits a verdict. Seed malformed legacy history
    # directly because the strict Store.send path correctly refuses status=maybe.
    s.send(sender="alpha", recipient="beta", kind="proposal",
           subject="p", body="do X", meta={"request_id": "rid-p"})
    s.send(sender="beta", recipient="alpha", kind="proposal-response",
           subject="pr", body="sure", meta={"request_id": "rid-p", "status": "accepted"})
    s.send(sender="alpha", recipient="beta", kind="proposal",
           subject="p2", body="do Y", meta={"request_id": "rid-q"})
    _hand_write_message(s, {
        "id": "20990101-000000-000000-MAYB",
        "ts": "2099-01-01T00:00:00Z",
        "from": "beta",
        "to": "alpha",
        "kind": "proposal-response",
        "subject": "pr2",
        "body": "hmm",
        "meta": {"request_id": "rid-q", "status": "maybe"},
    })
    srv, _t, base = _serve(s)
    try:
        (root,) = _state(base)["roots"]
        by_rid = {t["request_id"]: t for t in root["threads"]}
        assert by_rid["rid-v"]["verdict"] == "rejected"
        assert by_rid["rid-p"]["verdict"] == "accepted"
        assert "verdict" not in by_rid["rid-q"]  # unknown status -> omitted
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_state_wrapper_one_shot_is_wrapped(tmp_path: Path) -> None:
    """0.58.x (P3): a 'wrapper-one-shot' health mode must count as wrapped
    (and therefore restartable), not fall through to omitted."""
    s = _make_store(tmp_path)
    s.write_heartbeat("alpha")
    _write_health(s, "alpha", _hm.STATE_WORKING_TURN,
                  cli="claude", mode="wrapper-one-shot")
    srv, _t, base = _serve(s)
    try:
        (root,) = _state(base)["roots"]
        alpha = next(a for a in root["agents"] if a["name"] == "alpha")
        assert alpha["wrapped"] is True
        assert alpha["restartable"] is True
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_state_thread_carries_opener(tmp_path: Path) -> None:
    """0.58.x (P1): a thread row carries its two fixed endpoints — opener and
    opener_peer — perspective-independent envelope-safe agent names."""
    s = _make_store(tmp_path)
    s.send(sender="alpha", recipient="beta", kind="review-request",
           subject="review X", body="please review", meta={"request_id": "rid-o"})
    srv, _t, base = _serve(s)
    try:
        (root,) = _state(base)["roots"]
        (row,) = root["threads"]
        assert row["opener"] == "alpha"
        assert row["opener_peer"] == "beta"
    finally:
        srv.shutdown()
        srv.server_close()


# ------------------------------------------------------- /api/gates (§4c)
#
# Gate & Evidence Wall, read side (docs/PROPOSAL-console-client-sellability.md
# #1). Quick-win selection: 20260825-215757-153513-ljQ3.

def _gates(base: str) -> dict:
    with _get(f"{base}/api/gates") as resp:
        assert resp.status == 200
        assert resp.headers["Content-Type"].startswith("application/json")
        return json.loads(resp.read())


def test_api_gates_shape_evidence_and_waiver(tmp_path: Path) -> None:
    """A green blocker gate carries its evidence; a waived gate carries its
    waiver reason/expiry; a missing required gate blocks with a reason. The
    envelope carries the full picture /api/attention only ever summarizes as
    one blocker line."""
    from agenttalk import gates as gmod

    s = _make_store(tmp_path)
    gmod.set_gate(s.root, name="tests", status="green", severity="blocker",
                  scope="release", actor="alpha", evidence_source="automation_ci",
                  evidence=["ci-run-42"], reason="all green", required=True)
    gmod.waive_gate(s.root, name="security-scan", operator="alpha",
                    reason="scanner unavailable", scope="release",
                    expires="2099-01-01T00:00:00Z")
    srv, _t, base = _serve(s)
    try:
        payload = _gates(base)
        assert set(payload) == {
            "root", "root_path", "root_info", "target_root_project_id",
            "verdict", "required_gates", "gates", "count", "warnings", "nothing_checked",
            "gate_count_known",
        }
        assert payload["nothing_checked"] is False and payload["gate_count_known"] is True
        assert payload["warnings"] == []
        assert payload["count"] == len(payload["gates"])
        assert payload["required_gates"] == ["tests"]
        by_name = {g["name"]: g for g in payload["gates"]}

        tests_gate = by_name["tests"]
        assert tests_gate["status"] == "green"
        assert tests_gate["severity"] == "blocker"
        assert tests_gate["scope"] == "release"
        assert tests_gate["blocks"] is False
        assert tests_gate["waiver"] is None
        (evidence_entry,) = tests_gate["evidence"]
        assert evidence_entry["source"] == "automation_ci"
        assert evidence_entry["refs"] == ["ci-run-42"]
        assert evidence_entry["by"] == "alpha"
        assert "at" in evidence_entry

        scan_gate = by_name["security-scan"]
        assert scan_gate["status"] == "waived"
        assert scan_gate["blocks"] is False
        assert scan_gate["waiver"] == {
            "operator": "alpha",
            "date": scan_gate["waiver"]["date"],
            "reason": "scanner unavailable",
            "scope": "release",
            "expires": "2099-01-01T00:00:00Z",
        }

        # every required blocker gate is green -> GO
        assert payload["verdict"] == "GO"
        _assert_no_body_keys(payload)
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_gates_evidence_key_bounding_does_not_collide(tmp_path: Path) -> None:
    """review rq-e05589aa3c80 R-1: a bounded evidence key must not silently
    overwrite an already-populated field (a whitespace-padded "source "
    collapsing onto the canonical "source" once _envelope_str strips it),
    and two distinct long keys that share the same 64-char prefix must not
    silently merge - first write wins, neither overwrites the other."""
    from agenttalk import gates as gmod

    s = _make_store(tmp_path)
    long_prefix = "x" * 64
    gmod.set_gate(
        s.root, name="ci", status="green", severity="blocker", scope="release",
        actor="alpha", evidence_source="automation_ci", evidence=["ref1"],
        evidence_details={
            "source ": "SHADOWED",
            f"{long_prefix}-one": "first",
            f"{long_prefix}-two": "second",
        },
        required=True,
    )
    srv, _t, base = _serve(s)
    try:
        payload = _gates(base)
        (gate,) = payload["gates"]
        (entry,) = gate["evidence"]
        assert entry["source"] == "automation_ci", (
            f"the canonical 'source' field must survive a whitespace-padded "
            f"colliding key: {entry}")
        assert entry.get(long_prefix) == "first", (
            f"two keys sharing a 64-char prefix must not silently merge "
            f"(first write should win): {entry}")
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_gates_missing_required_gate_blocks(tmp_path: Path) -> None:
    from agenttalk import gates as gmod

    s = _make_store(tmp_path)
    state = gmod.load_gate_state(s.root)
    state["required_gates"] = ["never-run"]
    gmod.write_gate_state(s.root, state)
    srv, _t, base = _serve(s)
    try:
        payload = _gates(base)
        assert payload["verdict"] == "HOLD"
        (gate,) = payload["gates"]
        assert gate["name"] == "never-run"
        assert gate["status"] == "unknown"
        assert gate["blocks"] is True
        assert gate["reason"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_gates_degrades_on_corrupt_root(tmp_path: Path) -> None:
    """Parity with /api/attention's errors-as-data (B1): a corrupt gates.json
    must NOT 500 the route. gates.check_gates already fails closed for a
    corrupt state file with a single synthetic ``__gate_state__`` blocker
    (mirrored by attention.gate_hold_items) - build_gates must pass that
    through, not crash trying to read a non-existent evidence list for it."""
    s = _make_store(tmp_path)
    (s.dir / "gates.json").write_text("{not json", encoding="utf-8")
    srv, _t, base = _serve(s)
    try:
        payload = _gates(base)
        assert set(payload) >= {"root", "gates", "count", "verdict"}
        assert payload["count"] == len(payload["gates"])
        assert payload["verdict"] == "HOLD"
        (gate,) = payload["gates"]
        assert gate["name"] == "__gate_state__"
        assert gate["blocks"] is True
        assert gate["evidence"] == []
        # the one row is a read error, not a gate: `count` keeps meaning "rows" (the overview reads it), but the
        # payload says the number of real gates is unknown, so no page may show it as "1 applicable gate" (#711)
        assert payload["count"] == 1 and payload["gate_count_known"] is False
        assert payload["nothing_checked"] is False
        _assert_no_body_keys(payload)
    finally:
        srv.shutdown()
        srv.server_close()


# #711: the Gate wall must not show a plain green GO when no gate applies. The decision lives here, in
# build_gates (a Python-tested place), as `nothing_checked`; console.js only shows it.

def _gates_payload(store: Store) -> dict:
    return web.build_gates(web.RootDescriptor(store=store, label="demo"))


def test_gates_payload_says_nothing_checked_when_no_gate_applies(tmp_path: Path) -> None:
    payload = _gates_payload(_make_store(tmp_path))

    assert payload["nothing_checked"] is True
    # the machine verdict and the existing keys are unchanged: still GO, count 0, an empty list
    assert (payload["verdict"], payload["count"], payload["gates"]) == ("GO", 0, [])


def test_gates_payload_with_one_green_blocker_is_still_a_real_go(tmp_path: Path) -> None:
    """The near case: all-green must not be read as nothing checked."""
    from agenttalk import gates as gmod

    s = _make_store(tmp_path)
    gmod.set_gate(s.root, name="tests", status="green", severity="blocker", scope="global",
                  actor="alpha", evidence_source="automation_ci", evidence=["ci-run-42"],
                  reason="all green")

    payload = _gates_payload(s)

    assert (payload["verdict"], payload["count"]) == ("GO", 1)
    assert payload["nothing_checked"] is False


@pytest.mark.parametrize("status,severity,verdict", [
    ("green", "warn", "GO"),
    ("red", "warn", "GO"),   # a warning gate that failed: GO with a warning, but something was checked
    ("red", "info", "GO"),
    ("red", "blocker", "HOLD"),
])
def test_gates_payload_any_assessed_gate_means_something_was_checked(
    tmp_path: Path, status: str, severity: str, verdict: str,
) -> None:
    from agenttalk import gates as gmod

    s = _make_store(tmp_path)
    gmod.set_gate(s.root, name="one", status=status, severity=severity, scope="global",
                  actor="alpha", evidence_source="automation_ci", evidence=["ref"], reason="r")

    payload = _gates_payload(s)

    assert (payload["verdict"], payload["count"]) == (verdict, 1)
    assert payload["nothing_checked"] is False


def test_gates_payload_knows_its_gate_count_when_the_state_is_readable(tmp_path: Path) -> None:
    from agenttalk import gates as gmod

    s = _make_store(tmp_path)
    assert _gates_payload(s)["gate_count_known"] is True  # nothing recorded: a known zero, shown as nothing checked
    gmod.set_gate(s.root, name="tests", status="green", severity="blocker", scope="global", actor="alpha",
                  evidence_source="automation_ci", evidence=["ref"], reason="ok")

    assert _gates_payload(s)["gate_count_known"] is True


def test_gates_payload_with_a_gate_state_read_error_does_not_know_its_gate_count(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    (s.dir / "gates.json").write_text("{not json", encoding="utf-8")

    payload = _gates_payload(s)

    assert (payload["verdict"], payload["count"]) == ("HOLD", 1)  # `count` is unchanged: the row is the diagnostic
    assert [g["name"] for g in payload["gates"]] == ["__gate_state__"]
    assert payload["gate_count_known"] is False and payload["nothing_checked"] is False


def test_gates_payload_a_real_gate_next_to_a_read_error_is_still_not_a_known_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """check_gates cannot produce both from a file (a state that fails to load has no gates), so this feeds both
    through the loader: with any read error the count of real gates cannot be trusted, so none is claimed."""
    from agenttalk import gates as gmod

    s = _make_store(tmp_path)
    gmod.set_gate(s.root, name="tests", status="green", severity="blocker", scope="global", actor="alpha",
                  evidence_source="automation_ci", evidence=["ref"], reason="ok")
    real_load = gmod.load_gate_state
    monkeypatch.setattr(
        gmod, "load_gate_state", lambda *a, **k: {**real_load(*a, **k), "load_error": "partly unreadable"}
    )

    payload = _gates_payload(s)

    assert {g["name"] for g in payload["gates"]} == {"__gate_state__", "tests"} and payload["count"] == 2
    assert payload["gate_count_known"] is False


def test_gates_payload_error_branch_does_not_know_its_gate_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agenttalk import gates as gmod

    monkeypatch.setattr(gmod, "check_gates", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("cannot read")))

    assert _gates_payload(_make_store(tmp_path))["gate_count_known"] is False


def test_gates_payload_count_is_the_number_of_assessed_gates(tmp_path: Path) -> None:
    """The console writes this number beside the verdict (#711), so it must be exact for several gates."""
    from agenttalk import gates as gmod

    s = _make_store(tmp_path)
    for name in ("tests", "lint", "docs"):
        gmod.set_gate(s.root, name=name, status="green", severity="blocker", scope="global",
                      actor="alpha", evidence_source="automation_ci", evidence=["ref"], reason="ok")

    payload = _gates_payload(s)

    assert (payload["verdict"], payload["count"], len(payload["gates"])) == ("GO", 3, 3)
    assert payload["nothing_checked"] is False


def test_gates_payload_a_waived_gate_means_something_was_checked(tmp_path: Path) -> None:
    from agenttalk import gates as gmod

    s = _make_store(tmp_path)
    gmod.waive_gate(s.root, name="security-scan", operator="alpha", reason="scanner unavailable",
                    scope="global", expires="2099-01-01T00:00:00Z")

    payload = _gates_payload(s)

    assert payload["count"] == 1
    assert payload["nothing_checked"] is False


def test_gates_payload_corrupt_state_is_a_hold_never_nothing_checked(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    (s.dir / "gates.json").write_text("{not json", encoding="utf-8")

    payload = _gates_payload(s)

    assert payload["verdict"] == "HOLD"
    assert payload["nothing_checked"] is False


def test_gates_payload_error_branch_never_says_nothing_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agenttalk import gates as gmod

    def boom(*_args, **_kwargs):
        raise RuntimeError("cannot read")

    monkeypatch.setattr(gmod, "check_gates", boom)

    payload = _gates_payload(_make_store(tmp_path))

    assert payload["errors"] == ["cannot read"]
    assert (payload["verdict"], payload["count"]) == ("HOLD", 0)
    assert payload["nothing_checked"] is False


# --------------------------------------------------- /api/risk-register (§4e)
#
# Risk Register relabel (docs/PROPOSAL-console-client-sellability.md #6).

def _risk_register(base: str) -> dict:
    with _get(f"{base}/api/risk-register") as resp:
        assert resp.status == 200
        assert resp.headers["Content-Type"].startswith("application/json")
        return json.loads(resp.read())


def test_api_risk_register_shape_and_sorted_by_severity_then_age(
    tmp_path: Path,
) -> None:
    from agenttalk import gates as gmod
    from agenttalk.wrapper import recv_api

    s = _make_store(tmp_path)
    # A high-severity gate-hold risk (blocker gate, red).
    gmod.set_gate(s.root, name="ci", status="red", severity="blocker",
                  scope="release", actor="alpha", evidence_source="automation_ci",
                  reason="pipeline red", required=True)
    # A dead letter -> med severity risk with an owning agent.
    message = s.send(sender="alpha", recipient="beta", body="poison",
                     kind="message", meta={})
    record = recv_api.next_record(s, "beta")
    assert record["id"] == message.id
    s.dead_letter("beta", record, reason="deterministic",
                  failure_class="poison_eligible", at="2026-07-02T00:00:00Z")
    srv, _t, base = _serve(s)
    try:
        payload = _risk_register(base)
        assert set(payload) == {
            "root", "root_path", "root_info", "target_root_project_id",
            "items", "count", "truncated", "partial",
            "degraded_sources",
        }
        assert payload["count"] == len(payload["items"])
        assert payload["partial"] is False
        assert payload["degraded_sources"] == []
        assert payload["truncated"] == 0
        for it in payload["items"]:
            assert set(it) == {
                "id", "category", "category_label", "severity", "title",
                "owner", "detail", "age_seconds", "age_unknown",
                "human_can_unblock_now",
            }
            assert it["severity"] in ("high", "med", "low")
            # both gate and dead-letter sources have a real updated_at/
            # deadlettered_at here, so age is known (PR #129 connector
            # round-2 finding, web.py:3088 - age derivation - and
            # reviewer-3 F-2 - flag unknown rather than defaulting to 0.0).
            assert it["age_unknown"] is False
            assert it["age_seconds"] >= 0, (
                f"gate/dead-letter age must reflect a real elapsed time: {it}")
        # severity-desc, then age-desc within a severity band
        order = [("high", 0), ("med", 1), ("low", 2)]
        rank = dict(order)
        ranks = [rank[it["severity"]] for it in payload["items"]]
        assert ranks == sorted(ranks)
        gate_items = [it for it in payload["items"] if it["category"] == "gate"]
        assert gate_items and gate_items[0]["category_label"] == "Gate blocker"
        deadletter_items = [it for it in payload["items"] if it["category"] == "deadletter"]
        assert deadletter_items and deadletter_items[0]["category_label"] == "Delivery failure"
        assert deadletter_items[0]["owner"] == "beta"
        _assert_no_body_keys(payload)
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_risk_register_uses_typed_risk_severity_over_source_default(
    tmp_path: Path,
) -> None:
    """review rq-a7038d8175f2 finding 1: an escalation's OWN typed
    risk_severity must win over the coarse per-source default. The shape test
    above only covers a gate + dead letter, where source and risk happen to
    align (both land on the coarse default because neither source sets a
    typed risk_severity) - this test forces them to DIVERGE."""
    s = _make_store(tmp_path)
    s.set_operator_facing("beta")
    s.send(sender="alpha", recipient="beta", kind="question", body="?",
           subject="operator input needed",
           meta={"request_id": "esc-low-risk", "needs_operator": "true",
                 "attention": {"decision": "Pick a font",
                               "risk_severity": "low", "confidence": "high"}})
    srv, _t, base = _serve(s)
    try:
        payload = _risk_register(base)
        item = next(it for it in payload["items"] if it["category"] == "escalation")
        assert item["severity"] == "low", (
            "typed risk_severity=low must not be overridden by the coarse "
            f"escalation source default (high): {item}")
        # PR #129 connector finding (web.py:3020): a needs_operator item's
        # source_refs carry only {kind, request_id} - no "agent" key - so
        # _attention_agent(it) alone always returns None for escalations.
        # Falls back to the stamped requester (the sender, "alpha" here).
        assert item["owner"] == "alpha", (
            f"escalation owner must fall back to the requester, not be null: {item}")
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_risk_register_includes_open_onboarding_drift_and_unknown(
    tmp_path: Path,
) -> None:
    """review rq-a7038d8175f2 finding 3: docs/PROPOSAL-console-client-sellability.md:105-112
    defines item #6's risk register as covering "stalled agent, dead letter,
    gate blocker, open onboarding drift/unknown" - onboarding findings were
    omitted. A RESOLVED drift/unknown record must NOT surface (only open
    ones are risks)."""
    from agenttalk import onboarding as ob

    s = _make_store(tmp_path)
    run_id = ob.new_run_id()
    ob.create_run(s, ob.new_create_event(
        run_id=run_id, title="repo scan", objective="map the codebase",
        base_ref="main", lead="alpha", state="scanning",
        at="2026-01-01T00:00:00Z"))
    ob.append_event(s, ob.new_record_event(
        run_id=run_id, kind=ob.KIND_DRIFT, key="drift-1", status="open",
        summary="docs say X, code does Y", actor="alpha", owner="beta",
        blocking=True, at="2026-01-01T00:05:00Z"))
    ob.append_event(s, ob.new_record_event(
        run_id=run_id, kind=ob.KIND_UNKNOWN, key="unknown-1", status="open",
        summary="unclear retry policy", actor="alpha", blocking=False,
        at="2026-01-01T00:10:00Z"))
    ob.append_event(s, ob.new_record_event(
        run_id=run_id, kind=ob.KIND_DRIFT, key="drift-resolved", status="resolved",
        summary="already fixed", actor="alpha", blocking=True,
        at="2026-01-01T00:15:00Z"))
    srv, _t, base = _serve(s)
    try:
        payload = _risk_register(base)
        by_category = {}
        for it in payload["items"]:
            by_category.setdefault(it["category"], []).append(it)

        drift_items = by_category.get("onboarding_drift", [])
        assert len(drift_items) == 1, (
            f"expected exactly the OPEN drift record, not the resolved one: {payload['items']}")
        assert drift_items[0]["category_label"] == "Doc/code drift"
        assert drift_items[0]["severity"] == "high"  # blocking=True
        assert drift_items[0]["owner"] == "beta"
        assert drift_items[0]["title"] == "docs say X, code does Y"
        # review rq-093f956dd595 L-1: "human_can_unblock_now" is a triage
        # affordance claim, not a copy of the onboarding "blocking" flag.
        assert drift_items[0]["human_can_unblock_now"] is True
        assert drift_items[0]["age_unknown"] is False

        unknown_items = by_category.get("onboarding_unknown", [])
        assert len(unknown_items) == 1
        assert unknown_items[0]["category_label"] == "Open unknown"
        assert unknown_items[0]["severity"] == "med"  # blocking=False
        assert unknown_items[0]["owner"] == "alpha"  # falls back to actor
        # L-1: still True even though blocking=False here - nothing external
        # gates a human from acting on this finding.
        assert unknown_items[0]["human_can_unblock_now"] is True
        assert unknown_items[0]["age_unknown"] is False
        assert payload["partial"] is False
        _assert_no_body_keys(payload)
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_risk_register_onboarding_not_truncated_by_dashboard_run_limit(
    tmp_path: Path,
) -> None:
    """review rq-4ecf94c4f814 finding 1: build_onboarding's dashboard
    presentation cap (_ONBOARDING_DEFAULT_LIMIT=50 newest-first runs) must
    NOT silently drop an older run's open finding from the risk register -
    "each open item" (proposal §3 #6) has no recency cutoff. Reproduces the
    reviewer's 51-run repro: the OLDEST run carries the one open, blocking
    drift; 50 strictly newer runs carry nothing open, so a naive 50-run cap
    would push the victim run's open finding out of the window."""
    from agenttalk import onboarding as ob

    s = _make_store(tmp_path)
    victim_run_id = ob.new_run_id()
    ob.create_run(s, ob.new_create_event(
        run_id=victim_run_id, title="oldest scan", objective="map it",
        base_ref="main", lead="alpha", state="scanning",
        at="2020-01-01T00:00:00Z"))
    ob.append_event(s, ob.new_record_event(
        run_id=victim_run_id, kind=ob.KIND_DRIFT, key="old-drift", status="open",
        summary="an old unresolved drift", actor="alpha", owner="beta",
        blocking=True, at="2020-01-01T00:05:00Z"))
    for i in range(50):
        run_id = ob.new_run_id()
        ob.create_run(s, ob.new_create_event(
            run_id=run_id, title=f"newer scan {i}", objective="map it",
            base_ref="main", lead="alpha", state="scanning",
            at=f"2026-01-{(i % 28) + 1:02d}T00:00:00Z"))
    srv, _t, base = _serve(s)
    try:
        payload = _risk_register(base)
        drift_items = [it for it in payload["items"] if it["category"] == "onboarding_drift"]
        assert len(drift_items) == 1, (
            "the older run's open drift must not be truncated by the dashboard's "
            f"50-run presentation cap: {payload['items']}")
        assert drift_items[0]["title"] == "an old unresolved drift"
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_risk_register_degrades_on_corrupt_root(tmp_path: Path) -> None:
    """review rq-093f956dd595 B-1/B-3: a corrupt config.json makes
    store.operator_facing() raise, caught by the liaison-resolution
    fallback. This must be VISIBLE (partial=True, a degraded_sources entry)
    - a prior version of this test accepted a silent empty-and-clean 200 as
    passing, which is the exact defect B-1 closes."""
    s = _make_store(tmp_path)
    cfg_path = s.dir / "config.json"
    cfg_path.write_text("{not json", encoding="utf-8")
    srv, _t, base = _serve(s)
    try:
        payload = _risk_register(base)
        assert set(payload) >= {"root", "items", "count", "partial", "degraded_sources"}
        assert payload["count"] == len(payload["items"])
        _assert_no_body_keys(payload)
        assert payload["items"] == [] or all(
            it["category"] in ("escalation", "supervisor", "gate", "deadletter",
                               "coordination_stall", "stuck", "onboarding_drift",
                               "onboarding_unknown")
            for it in payload["items"]
        )
        assert payload["partial"] is True, (
            f"a corrupt config that breaks liaison resolution must be surfaced, "
            f"not silently absorbed into a clean-looking response: {payload}")
        assert payload["degraded_sources"], "must name at least one degraded source"
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_risk_register_surfaces_partial_when_onboarding_read_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """review rq-093f956dd595 B-1: reproduces the reviewer's exact repro -
    one open blocking drift, then onboarding.list_runs raising. Before the
    fix this returned a clean HTTP 200 with count=0 and no errors key,
    indistinguishable from a genuine all-clear. Must now surface partial."""
    from agenttalk import onboarding as ob

    s = _make_store(tmp_path)
    run_id = ob.new_run_id()
    ob.create_run(s, ob.new_create_event(
        run_id=run_id, title="scan", objective="map it", base_ref="main",
        lead="alpha", state="scanning", at="2026-01-01T00:00:00Z"))
    ob.append_event(s, ob.new_record_event(
        run_id=run_id, kind=ob.KIND_DRIFT, key="drift-1", status="open",
        summary="a blocking drift that must not silently vanish", actor="alpha",
        blocking=True, at="2026-01-01T00:05:00Z"))

    srv, _t, base = _serve(s)
    try:
        baseline = _risk_register(base)
        assert baseline["count"] == 1
        assert baseline["partial"] is False

        def boom(*_args, **_kwargs):
            raise OSError("simulated onboarding read failure")
        monkeypatch.setattr(ob, "list_runs", boom)

        payload = _risk_register(base)
        assert payload["items"] == []
        assert payload["count"] == 0
        assert payload["partial"] is True, (
            f"an inner collection failure must not render as a silent all-clear: {payload}")
        assert any("onboarding" in d for d in payload["degraded_sources"]), payload
        _assert_no_body_keys(payload)
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_risk_register_corrupt_onboarding_run_is_flagged_not_dropped(
    tmp_path: Path,
) -> None:
    """review rq-093f956dd595 B-2: onboarding.list_runs SKIPS a run whose
    ledger fails to parse (view=None) and only names it in `problems` - a
    silent drop reachable with NO exception at all. The risk register must
    surface that instead of discarding the `problems` channel."""
    from agenttalk import onboarding as ob

    s = _make_store(tmp_path)
    run_id = ob.new_run_id()
    ob.create_run(s, ob.new_create_event(
        run_id=run_id, title="scan", objective="map it", base_ref="main",
        lead="alpha", state="scanning", at="2026-01-01T00:00:00Z"))
    ob.append_event(s, ob.new_record_event(
        run_id=run_id, kind=ob.KIND_DRIFT, key="drift-1", status="open",
        summary="an open drift in a run that will be corrupted", actor="alpha",
        blocking=True, at="2026-01-01T00:05:00Z"))
    events_file = ob.events_path(s, run_id)
    lines = events_file.read_text(encoding="utf-8").splitlines()
    lines[0] = "{not valid json"  # corrupt the create event -> run_view() is None
    events_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    srv, _t, base = _serve(s)
    try:
        payload = _risk_register(base)
        assert payload["items"] == [], (
            f"the corrupt run's open drift must not silently appear: {payload}")
        assert payload["partial"] is True, (
            f"a corrupt onboarding run must be surfaced, not silently dropped: {payload}")
        assert any("onboarding_run" in d for d in payload["degraded_sources"]), payload
        _assert_no_body_keys(payload)
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_risk_register_caps_items_with_explicit_truncated_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """review rq-093f956dd595 F-1: every neighboring surface in this diff
    bounds itself; the register must too - a high cap, never a silent one.
    The point was never "no bound", only "no SILENT bound"."""
    from agenttalk import gates as gmod

    monkeypatch.setattr(web, "_RISK_REGISTER_ITEM_CAP", 3)
    s = _make_store(tmp_path)
    for i in range(5):
        gmod.set_gate(s.root, name=f"gate-{i}", status="red", severity="blocker",
                      scope="release", actor="alpha", evidence_source="automation_ci",
                      reason="red", required=True)
    srv, _t, base = _serve(s)
    try:
        payload = _risk_register(base)
        assert payload["count"] == 3
        assert len(payload["items"]) == 3
        assert payload["truncated"] == 2
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_risk_register_unknown_age_flagged_and_not_deprioritized(
    tmp_path: Path,
) -> None:
    """review rq-093f956dd595 L-2: an onboarding record whose updated_at
    cannot parse must be flagged age_unknown (never silently read as "0s
    old", which looks freshly-created - the opposite of the truth) and must
    NOT be silently pushed to the bottom of its severity band."""
    from agenttalk import onboarding as ob

    s = _make_store(tmp_path)
    run_id = ob.new_run_id()
    ob.create_run(s, ob.new_create_event(
        run_id=run_id, title="scan", objective="map it", base_ref="main",
        lead="alpha", state="scanning", at="2026-01-01T00:00:00Z"))
    ob.append_event(s, ob.new_record_event(
        run_id=run_id, kind=ob.KIND_DRIFT, key="known-drift", status="open",
        summary="known-age drift", actor="alpha", blocking=True,
        at="2026-01-01T00:05:00Z"))
    # Hand-written record: new_record_event's `at` is never format-validated
    # by onboarding.event_problem (only byte-bounded), so this is a legal
    # on-disk event with an unparseable timestamp - simulates a foreign/
    # legacy writer, not a fabricated test-only shape.
    events_file = ob.events_path(s, run_id)
    bad_event = {
        "schema_version": ob.SCHEMA_VERSION, "event": ob.EVENT_RECORD,
        "run_id": run_id, "kind": ob.KIND_DRIFT, "key": "bad-drift",
        "status": "open", "summary": "unparseable timestamp drift",
        "actor": "alpha", "blocking": True, "updated_at": "not-a-timestamp",
    }
    with events_file.open("a", encoding="utf-8") as f:
        f.write(json.dumps(bad_event) + "\n")

    srv, _t, base = _serve(s)
    try:
        payload = _risk_register(base)
        drift_items = [it for it in payload["items"] if it["category"] == "onboarding_drift"]
        by_key = {it["id"].rsplit(":", 1)[-1]: it for it in drift_items}
        assert by_key["bad-drift"]["age_unknown"] is True
        assert by_key["known-drift"]["age_unknown"] is False
        # both are severity=high (blocking=True) - unknown age must sort
        # FIRST within that band, not last.
        assert drift_items[0]["id"] == by_key["bad-drift"]["id"], (
            f"unknown-age item was deprioritized instead of surfaced: {drift_items}")
    finally:
        srv.shutdown()
        srv.server_close()


# ----------------------------------------------------- /api/ownership (§4d)
#
# Ownership & Accountability Map (docs/PROPOSAL-console-client-sellability.md
# #7).

def _ownership(base: str) -> dict:
    with _get(f"{base}/api/ownership") as resp:
        assert resp.status == 200
        assert resp.headers["Content-Type"].startswith("application/json")
        return json.loads(resp.read())


def test_api_ownership_full_registry_shape(tmp_path: Path) -> None:
    """The full registry - domains with resolved owners/reviewers/curators plus
    shared_paths - not just the thin per-agent slice /api/state carries."""
    s = _make_store(tmp_path)
    (s.dir / "domains.json").write_text(json.dumps({
        "schema_version": 1,
        "domains": {
            "web": {
                "title": "Web layer",
                "owners": {"agents": ["alpha"]},
                "reviewers": {"agents": ["beta"]},
                "owned_globs": ["src/agenttalk/web.py"],
                "description": "the dashboard server",
            },
        },
        "shared_paths": [{
            "glob": "**/pyproject.toml",
            "category": "package-metadata",
            "requires": "lead-approval",
            "default_approvers": {"agents": ["alpha"]},
        }],
    }), encoding="utf-8")
    srv, _t, base = _serve(s)
    try:
        payload = _ownership(base)
        assert set(payload) == {
            "root", "root_path", "root_info", "target_root_project_id",
            "domains", "shared_paths", "count",
        }
        assert payload["count"] == len(payload["domains"])
        (domain,) = payload["domains"]
        assert domain["id"] == "web"
        assert domain["title"] == "Web layer"
        assert domain["owners"] == ["alpha"]
        assert domain["reviewers"] == ["beta"]
        assert domain["curators"] == []
        assert domain["owned_globs"] == ["src/agenttalk/web.py"]
        assert domain["description"] == "the dashboard server"
        (shared,) = payload["shared_paths"]
        assert shared["glob"] == "**/pyproject.toml"
        assert shared["category"] == "package-metadata"
        assert shared["requires"] == "lead-approval"
        assert shared["default_approvers"] == ["alpha"]
        assert shared["default_reviewers"] == []
        _assert_no_body_keys(payload)
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_ownership_missing_registry_is_empty_not_error(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    srv, _t, base = _serve(s)
    try:
        payload = _ownership(base)
        assert payload["domains"] == []
        assert payload["shared_paths"] == []
        assert payload["count"] == 0
        assert "errors" not in payload
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_ownership_degrades_on_malformed_registry(tmp_path: Path) -> None:
    s = _make_store(tmp_path)
    (s.dir / "domains.json").write_text("{not json", encoding="utf-8")
    srv, _t, base = _serve(s)
    try:
        payload = _ownership(base)
        assert payload["domains"] == []
        assert payload["count"] == 0
        assert payload["errors"]
        _assert_no_body_keys(payload)
    finally:
        srv.shutdown()
        srv.server_close()


# --------------------------------------------- PR #129 connector findings

def test_api_gates_evidence_cap_keeps_newest_entries(tmp_path: Path) -> None:
    """PR #129 connector finding (P1, web.py:2881): set_gate APPENDS
    evidence chronologically, so slicing the cap from the START kept the
    OLDEST entries - once a gate passed the cap, the wall could show a
    current green status/updated_at next to evidence that did NOT produce
    it, while the evidence that DID was cut. Keep the NEWEST and expose
    the truncated count."""
    from agenttalk import gates as gmod

    s = _make_store(tmp_path)
    total = 55
    for i in range(total):
        gmod.set_gate(s.root, name="ci", status="green", severity="blocker",
                      scope="release", actor="alpha", evidence_source="automation_ci",
                      evidence=[f"ref-{i}"], reason="ok", required=True)
    srv, _t, base = _serve(s)
    try:
        payload = _gates(base)
        (gate,) = payload["gates"]
        assert gate["evidence_truncated"] == total - 50, gate["evidence_truncated"]
        refs = [e["refs"][0] for e in gate["evidence"]]
        assert refs == [f"ref-{i}" for i in range(total - 50, total)], (
            f"expected the NEWEST 50 refs, oldest-to-newest within that window: {refs}")
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_gates_evidence_rejects_non_finite_floats(tmp_path: Path) -> None:
    """PR #129 connector finding (P2, web.py:2840): json.dumps (and Python's
    loader) accept NaN/Infinity by default, but they are not valid per
    strict JSON - response.json() in a real browser rejects them outright,
    failing the WHOLE Gates view for one bad field instead of degrading
    just that field. Simulates a hand-authored/corrupted gates.json (the
    public set_gate API already rejects non-finite values, so this can only
    be reached by writing the file directly)."""
    from agenttalk import gates as gmod

    s = _make_store(tmp_path)
    gmod.set_gate(s.root, name="ci", status="green", severity="warn",
                  scope="release", actor="alpha", evidence_source="local_command",
                  evidence=["ref"], reason="ok")
    gates_path = gmod.gates_path(s.root)
    raw = json.loads(gates_path.read_text(encoding="utf-8"))
    raw["gates"]["ci"]["evidence"][0]["coverage_percent"] = float("nan")
    raw["gates"]["ci"]["evidence"][0]["weird_metric"] = float("inf")
    gates_path.write_text(json.dumps(raw), encoding="utf-8")

    srv, _t, base = _serve(s)
    try:
        with _get(f"{base}/api/gates") as resp:
            raw_body = resp.read()
        assert b"NaN" not in raw_body, "a non-finite float leaked into the JSON response"
        assert b"Infinity" not in raw_body
        payload = json.loads(raw_body)
        (gate,) = payload["gates"]
        (entry,) = gate["evidence"]
        assert "coverage_percent" not in entry
        assert "weird_metric" not in entry
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_gates_expired_non_blocker_waiver_flagged_expired(tmp_path: Path) -> None:
    """PR #129 connector finding (P2, console.js:2277 - backend half):
    gates._gate_verdict only sets blocks=true for an expired waiver when
    severity=blocker; a warn/info gate's expired waiver leaves blocks=false
    even though reason says "waiver expired or invalid". The server must
    expose a severity-independent signal for the view to key off."""
    from agenttalk import gates as gmod

    s = _make_store(tmp_path)
    gmod.set_gate(s.root, name="docs-freshness", status="red", severity="warn",
                  scope="release", actor="alpha", evidence_source="local_command",
                  reason="stale")
    gmod.waive_gate(s.root, name="docs-freshness", operator="alpha",
                    reason="known stale, tracked separately", scope="release",
                    expires="2020-01-01T00:00:00Z")
    srv, _t, base = _serve(s)
    try:
        payload = _gates(base)
        (gate,) = payload["gates"]
        assert gate["severity"] == "warn"
        assert gate["blocks"] is False, "warn severity never blocks by design"
        assert gate["waiver_expired"] is True, (
            f"an expired waiver on a non-blocker gate must still be flagged: {gate}")
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_risk_register_derives_real_age_for_gate_and_deadletter(
    tmp_path: Path,
) -> None:
    """PR #129 connector finding (P1, web.py:3022): gate_hold_items/
    dead_letter_items left age_seconds at the _mk_item default (0.0) even
    though their source records carry updated_at/deadlettered_at - every
    such risk sorted as newly-created regardless of how long it had been
    open, materially wrong for two of the register's principal categories."""
    from agenttalk import gates as gmod
    from agenttalk.wrapper import recv_api

    s = _make_store(tmp_path)
    old_iso = "2020-01-01T00:00:00Z"
    gmod.set_gate(s.root, name="ci", status="red", severity="blocker",
                  scope="release", actor="alpha", evidence_source="automation_ci",
                  reason="pipeline red", required=True)
    gates_path = gmod.gates_path(s.root)
    raw = json.loads(gates_path.read_text(encoding="utf-8"))
    raw["gates"]["ci"]["updated_at"] = old_iso
    gates_path.write_text(json.dumps(raw), encoding="utf-8")

    message = s.send(sender="alpha", recipient="beta", body="poison",
                     kind="message", meta={})
    record = recv_api.next_record(s, "beta")
    assert record["id"] == message.id
    s.dead_letter("beta", record, reason="deterministic",
                  failure_class="poison_eligible", at=old_iso)

    srv, _t, base = _serve(s)
    try:
        payload = _risk_register(base)
        gate_items = [it for it in payload["items"] if it["category"] == "gate"]
        deadletter_items = [it for it in payload["items"] if it["category"] == "deadletter"]
        six_years = 86400 * 365 * 3
        assert gate_items and gate_items[0]["age_seconds"] > six_years, (
            f"gate blocker age must reflect its real updated_at, not 0: {gate_items}")
        assert deadletter_items and deadletter_items[0]["age_seconds"] > six_years, (
            f"dead letter age must reflect its real deadlettered_at, not 0: {deadletter_items}")
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_risk_register_surfaces_disposition_read_problems_as_partial(
    tmp_path: Path,
) -> None:
    """PR #129 connector finding (P2, web.py:2997): read_dispositions
    already reports malformed/torn/unreadable lines through its second
    return value - the exact silent-partial-read shape already closed for
    onboarding (review rq-093f956dd595 B-2). Apply the same pattern here:
    a damaged defer/resolve record must not leave the register looking
    authoritative (partial=false) despite known corruption."""
    from agenttalk import attention as attn_mod

    s = _make_store(tmp_path)
    disp_path = attn_mod.dispositions_path(s)
    disp_path.parent.mkdir(parents=True, exist_ok=True)
    disp_path.write_text("{not valid json\n", encoding="utf-8")

    srv, _t, base = _serve(s)
    try:
        payload = _risk_register(base)
        assert payload["partial"] is True, (
            f"a corrupt dispositions log must be surfaced, not silently dropped: {payload}")
        assert any("disposition" in d for d in payload["degraded_sources"]), payload
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_ownership_preserves_long_globs_losslessly(tmp_path: Path) -> None:
    """PR #129 connector finding (P2, web.py:3183): _envelope_str's 300-char
    cap silently replaced a long glob's tail with an ellipsis - two DISTINCT
    long globs could then display identically, and neither would match the
    path it was meant to. Globs need (near-)lossless transport, not prose
    truncation."""
    s = _make_store(tmp_path)
    long_glob = "src/" + "generated/nested/" * 20 + "*.py"
    assert len(long_glob) > 300
    (s.dir / "domains.json").write_text(json.dumps({
        "schema_version": 1,
        "domains": {
            "gen": {"title": "Generated code", "owners": {"agents": ["alpha"]},
                    "owned_globs": [long_glob]},
        },
        "shared_paths": [{
            "glob": long_glob, "category": "generated", "requires": "lead-approval",
        }],
    }), encoding="utf-8")
    srv, _t, base = _serve(s)
    try:
        payload = _ownership(base)
        (domain,) = payload["domains"]
        assert domain["owned_globs"] == [long_glob], (
            "a long owned_globs entry must not be silently truncated")
        assert domain["owned_globs_truncated"] == 0
        (shared,) = payload["shared_paths"]
        assert shared["glob"] == long_glob, (
            "a long shared_paths glob must not be silently truncated")
        assert shared["glob_truncated"] is False
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_ownership_flags_globs_still_cut_beyond_the_cap(tmp_path: Path) -> None:
    """PR #129 connector round-2 finding (web.py:2763 / reviewer-3 F-5):
    raising the cap to 4096 just MOVES the same silent-truncation threshold
    - a glob longer than THAT still gets silently altered unless the
    response says so explicitly."""
    s = _make_store(tmp_path)
    huge_glob = "src/" + "x" * 5000 + "/*.py"
    assert len(huge_glob) > 4096
    (s.dir / "domains.json").write_text(json.dumps({
        "schema_version": 1,
        "domains": {
            "gen": {"title": "Generated code", "owners": {"agents": ["alpha"]},
                    "owned_globs": [huge_glob]},
        },
        "shared_paths": [{
            "glob": huge_glob, "category": "generated", "requires": "lead-approval",
        }],
    }), encoding="utf-8")
    srv, _t, base = _serve(s)
    try:
        payload = _ownership(base)
        (domain,) = payload["domains"]
        assert domain["owned_globs"][0] != huge_glob, "sanity: this glob IS still cut"
        assert domain["owned_globs_truncated"] == 1, (
            f"a glob still cut past the 4096 cap must be flagged, not silent: {domain}")
        (shared,) = payload["shared_paths"]
        assert shared["glob_truncated"] is True
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_gates_evidence_refs_truncation_is_flagged(tmp_path: Path) -> None:
    """PR #129 connector round-2 finding (P1, web.py:2832): a green blocker
    gate's validating ref could sit past position 20 in a single evidence
    entry's refs list and be silently cut - the wall could then present the
    gate as green with only empty/non-validating refs. Expose the cut count
    rather than preserving or silently dropping."""
    from agenttalk import gates as gmod

    s = _make_store(tmp_path)
    refs = [f"ref-{i}" for i in range(25)]
    gmod.set_gate(s.root, name="ci", status="green", severity="blocker",
                  scope="release", actor="alpha", evidence_source="automation_ci",
                  evidence=refs, reason="ok", required=True)
    srv, _t, base = _serve(s)
    try:
        payload = _gates(base)
        (gate,) = payload["gates"]
        (entry,) = gate["evidence"]
        assert entry["refs"] == refs[:20]
        assert entry["refs_truncated"] == 5, entry
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_gates_evidence_ref_text_truncation_is_flagged(tmp_path: Path) -> None:
    """PR #129 connector round-5 (web.py:2839): per-reference envelope
    truncation (300 chars) was silent - a long evidence URL could be cut
    into a different, unusable string with no signal it happened. Flag it
    the same way _glob_str flags a truncated glob."""
    from agenttalk import gates as gmod

    s = _make_store(tmp_path)
    long_ref = "https://example.invalid/" + ("x" * 400)
    gmod.set_gate(s.root, name="ci", status="green", severity="warn",
                  scope="release", actor="alpha", evidence_source="automation_ci",
                  evidence=["short-ref", long_ref], reason="ok")
    srv, _t, base = _serve(s)
    try:
        payload = _gates(base)
        (gate,) = payload["gates"]
        (entry,) = gate["evidence"]
        assert entry["refs"][0] == "short-ref"
        assert entry["refs"][1] != long_ref, "a truncated ref must not be presented as complete"
        assert entry["refs"][1].endswith("…")
        assert entry["ref_text_truncated"] == 1, entry
        assert "refs_truncated" not in entry, (
            f"refs_truncated must not fire for a text-only truncation within the window: {entry}")
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_gates_evidence_refs_truncated_counts_non_str_refs_in_window(tmp_path: Path) -> None:
    """PR #129 connector round-5 (reviewer-3 F-2): a non-str ref inside the
    (first 20) window used to be dropped by the `isinstance(r, str)` filter
    without counting toward refs_truncated - the exact counting fix already
    made for unparseable evidence entries (evidence_truncated), applied here
    to refs."""
    from agenttalk import gates as gmod

    s = _make_store(tmp_path)
    gmod.set_gate(s.root, name="ci", status="green", severity="warn",
                  scope="release", actor="alpha", evidence_source="automation_ci",
                  evidence=["ref-a", "ref-b"], reason="ok")
    gates_path = gmod.gates_path(s.root)
    raw = json.loads(gates_path.read_text(encoding="utf-8"))
    # Two of the (now 4) refs are non-str and must be dropped from `refs` -
    # but still counted, same shape as F-3's evidence_truncated fix.
    raw["gates"]["ci"]["evidence"][0]["refs"] = ["ref-a", 42, "ref-b", None]
    gates_path.write_text(json.dumps(raw), encoding="utf-8")

    srv, _t, base = _serve(s)
    try:
        payload = _gates(base)
        (gate,) = payload["gates"]
        (entry,) = gate["evidence"]
        assert entry["refs"] == ["ref-a", "ref-b"]
        assert entry["refs_truncated"] == 2, (
            f"2 non-str refs inside the window must count toward refs_truncated: {entry}")
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_gates_evidence_truncated_counts_unparseable_entries(tmp_path: Path) -> None:
    """PR #129 connector round-2 finding (reviewer-3 F-3): an evidence entry
    that fails to parse (not a JSON object) was silently dropped without
    counting toward evidence_truncated - the wall could show fewer entries
    than the cap implied with no signal that any were lost to a shape
    problem rather than the cap itself. Also: the truncation notice must
    still be reachable in the view even when EVERY entry is lost (covered
    by the console render test)."""
    from agenttalk import gates as gmod

    s = _make_store(tmp_path)
    gmod.set_gate(s.root, name="ci", status="green", severity="warn",
                  scope="release", actor="alpha", evidence_source="local_command",
                  evidence=["ref"], reason="ok")
    gates_path = gmod.gates_path(s.root)
    raw = json.loads(gates_path.read_text(encoding="utf-8"))
    # 5 of the (now 6) entries are not objects and must fail to parse.
    raw["gates"]["ci"]["evidence"] = ["not-a-dict"] * 5 + raw["gates"]["ci"]["evidence"]
    gates_path.write_text(json.dumps(raw), encoding="utf-8")

    srv, _t, base = _serve(s)
    try:
        payload = _gates(base)
        (gate,) = payload["gates"]
        assert len(gate["evidence"]) == 1
        assert gate["evidence_truncated"] == 5, (
            f"5 unparseable entries must count toward evidence_truncated: {gate}")
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_risk_register_surfaces_source_error_items_as_partial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PR #129 connector round-2 finding (P1, web.py:3047): a failure inside
    _collect_web_attention_items becomes a visible, DISPOSITIONABLE
    SOURCE_ERROR queue item, but that alone didn't mark the register
    partial - an operator could disposition the warning item away and lose
    the only signal that a source could not be fully read."""
    s = _make_store(tmp_path)

    def boom(*_args, **_kwargs):
        raise OSError("simulated dead-letter read failure")
    monkeypatch.setattr(s, "list_dead_letters", boom)

    srv, _t, base = _serve(s)
    try:
        payload = _risk_register(base)
        assert payload["partial"] is True, (
            f"a SOURCE_ERROR item must mark the register partial: {payload}")
        assert any("dead_letter" in d for d in payload["degraded_sources"]), payload
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_risk_register_stays_partial_when_source_error_is_deferred(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PR #129 connector round-5 (reviewer-3 F-1 + connector P1, web.py:3103):
    the degraded-source scan used to iterate queue.get("items", []), which is
    POST-disposition - build_queue excludes DEFERRED items by default, and
    defer is the ONLY disposition source_error is allowed to have
    (allowed_action_for_source). So an operator deferring the warning (the
    only action available to them) made partial flip back to False while the
    dead-letter source was still genuinely unreadable. The scan must inspect
    the raw collected items, before dispositions are applied."""
    from agenttalk import attention as att

    s = _make_store(tmp_path)

    error_text = "simulated dead-letter read failure"

    def boom(*_args, **_kwargs):
        raise OSError(error_text)
    monkeypatch.setattr(s, "list_dead_letters", boom)

    item_id = att.item_id(att.SOURCE_ERROR, "dead_letter")
    src_hash = att.source_hash({"source": "dead_letter", "error": error_text[:200]})
    att.append_disposition(s, {
        "schema_version": 1, "event_id": "att-defer-1", "item_id": item_id,
        "source": att.SOURCE_ERROR, "action": att.ACTION_DEFER, "actor": "claude",
        "reason": "operator deferred while investigating", "at": "2026-01-01T00:00:00Z",
        "until": "2099-01-01T00:00:00Z",
        "source_snapshot": {"source_hash": src_hash, "refs": []},
    })

    srv, _t, base = _serve(s)
    try:
        payload = _risk_register(base)
        assert not any(it["id"].startswith("source_error:") for it in payload["items"]), (
            f"the deferred source_error item must NOT still be a visible queue item: {payload}")
        assert payload["partial"] is True, (
            f"a DEFERRED source_error must still mark the register partial - the source "
            f"is still genuinely unreadable even though the warning item is hidden: {payload}")
        assert any("dead_letter" in d for d in payload["degraded_sources"]), payload
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_risk_register_renders_unlisted_source_generically_instead_of_dropping(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#130 companion: the risk register has the SAME private allowlist
    (shared _ATTENTION_SOURCE_MAP) and the same silent-drop bug - a novel
    source must appear under the register's "Other" category, not vanish."""
    from agenttalk import attention as att

    s = _make_store(tmp_path)
    novel_source = "future_source_not_yet_in_the_console_allowlist"
    novel_item = att._mk_item(
        novel_source, att.item_id(novel_source, "alpha"),
        title="a brand-new kind of attention item",
        ident_content={"agent": "alpha"},
        human_can_unblock_now=False,
        fields={"why_it_matters": "exercises the #130 fallback path"},
    )
    novel_item["dedupe_key"] = att.dedupe_key(novel_source, identity="alpha")

    real_collect = web._collect_web_attention_items

    def collect_plus_novel(*args):
        return [*real_collect(*args), novel_item]

    monkeypatch.setattr(web, "_collect_web_attention_items", collect_plus_novel)
    srv, _t, base = _serve(s)
    try:
        payload = _risk_register(base)
        matches = [it for it in payload["items"] if it["id"] == novel_item["item_id"]]
        assert matches, (
            f"unlisted source vanished instead of rendering generically: {payload}")
        assert matches[0]["category"] == "other"
        assert matches[0]["category_label"] == "Other"
    finally:
        srv.shutdown()
        srv.server_close()


def _ten_years_ahead() -> str:
    """A timestamp that is in the future whatever today's date is (it moves with the clock)."""
    return (datetime.now(timezone.utc) + timedelta(days=3650)).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_api_risk_register_treats_future_onboarding_timestamp_as_unknown(
    tmp_path: Path,
) -> None:
    """PR #129 connector round-2 finding (P2, web.py:3156): a bounded but
    parseable FUTURE updated_at (a skewed external writer) produced a
    negative age, which read as "known" - clamped to 0s on the wire and
    sorted to the LEAST urgent end of its severity band, the opposite of
    the fail-safe "unknown is not safe" treatment an unparseable timestamp
    already gets."""
    from agenttalk import onboarding as ob

    s = _make_store(tmp_path)
    run_id = ob.new_run_id()
    ob.create_run(s, ob.new_create_event(
        run_id=run_id, title="scan", objective="map it", base_ref="main",
        lead="alpha", state="scanning", at="2026-01-01T00:00:00Z"))
    ob.append_event(s, ob.new_record_event(
        run_id=run_id, kind=ob.KIND_DRIFT, key="future-drift", status="open",
        summary="from a clock-skewed writer", actor="alpha", blocking=True,
        at=_ten_years_ahead()))
    srv, _t, base = _serve(s)
    try:
        payload = _risk_register(base)
        drift_items = [it for it in payload["items"] if it["category"] == "onboarding_drift"]
        (item,) = drift_items
        assert item["age_unknown"] is True, (
            f"a future timestamp must be treated as unknown, not a negative-then-clamped "
            f"age: {item}")
        assert item["age_seconds"] == 0.0
    finally:
        srv.shutdown()
        srv.server_close()


def test_console_boot_polls_gates_and_risk_register(tmp_path: Path) -> None:
    """PR #129 connector round-2 finding (P1, console.js:4521): Gates and
    Risk Register used to be fetched once (boot/root-entry/navigation) and
    never again while the view stayed open, so an operator watching either
    screen kept seeing a stale all-clear/count indefinitely. boot() must
    wire both through the SAME completion-driven startEndpointPoll loop as
    state/attention/lead-chat/intents - that generic mechanism is already
    behaviorally proven by
    test_console_poll_waits_for_slow_endpoint_before_rescheduling; this
    guards the wiring itself landing (and staying) inside boot()."""
    console_js = Path(web.__file__).with_name("web_static") / "console.js"
    src = console_js.read_text(encoding="utf-8")
    boot_marker = "  function boot() {\n"
    assert boot_marker in src
    boot_start = src.index(boot_marker)
    boot_end = src.index("\n  }\n", boot_start)
    boot_body = src[boot_start:boot_end]
    assert "startEndpointPoll(fetchGates)" in boot_body, boot_body
    assert "startEndpointPoll(fetchRiskRegister)" in boot_body, boot_body


def test_console_fetch_gates_and_risk_register_return_their_promise_to_the_poller(
    tmp_path: Path,
) -> None:
    """PR #129 connector round-5 (console.js:4387): fetchGates and
    fetchRiskRegister built their fetch().then(...) chain but never
    RETURNED it. startEndpointPoll's run() does
    `Promise.resolve(request).then(scheduleNext, scheduleNext)` - with
    `request` left undefined, that resolves immediately, so the next poll
    was scheduled right away instead of after the in-flight request
    settled (the exact stacking bug #207/test_console_poll_waits_for_slow_
    endpoint_before_rescheduling proved the generic mechanism prevents,
    but only if the fetcher cooperates by returning its promise)."""
    if shutil.which("node") is None:
        pytest.skip("node is required for console polling test")

    console_js = Path(web.__file__).with_name("web_static") / "console.js"
    src = console_js.read_text(encoding="utf-8")
    marker = "  // ------------------------------------------------------------ boot\n"
    assert marker in src
    src = src.replace(
        marker,
        "  globalThis.__agenttalkConsoleTestHooks = {\n"
        "    startEndpointPoll: startEndpointPoll,\n"
        "    fetchGates: fetchGates,\n"
        "    fetchRiskRegister: fetchRiskRegister,\n"
        "    setup: function (root) {\n"
        "      lastState = { roots: [root] };\n"
        "      state.selectedRootId = root.project_id;\n"
        "    }\n"
        "  };\n\n" + marker,
        1,
    )
    instrumented = tmp_path / "console-poll-gates-risk.instrumented.js"
    instrumented.write_text(src, encoding="utf-8")
    runner = tmp_path / "console-poll-gates-risk.js"
    runner.write_text(r"""
const fs = require('node:fs');
const vm = require('node:vm');

async function run(fetcherName, urlFragment, jsonBody) {
  const timers = [];
  const resolvers = [];
  let fetchCalls = 0;
  const ctx = {
    console,
    document: { readyState: 'loading', addEventListener() {} },
    localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
    performance: { now() { return 0; } },
    setTimeout(fn, delay) { timers.push({ fn, delay }); },
    setInterval() { throw new Error('data polling must not use setInterval'); },
    clearInterval() {},
    fetch(url) {
      if (!String(url).includes(urlFragment)) {
        throw new Error(`unexpected fetch url for ${fetcherName}: ${url}`);
      }
      fetchCalls += 1;
      return new Promise((resolve) => resolvers.push(resolve));
    },
    __agenttalkConsoleTestHooks: null,
  };
  ctx.globalThis = ctx;
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), ctx);
  const hooks = ctx.__agenttalkConsoleTestHooks;
  hooks.setup({ label: 'demo', path: 'D:\\work\\demo', project_id: 'project-demo', agents: [] });

  async function flush() { for (let i = 0; i < 8; i += 1) await Promise.resolve(); }

  hooks.startEndpointPoll(hooks[fetcherName]);
  if (fetchCalls !== 1 || timers.length !== 0) {
    throw new Error(`${fetcherName}: poll stacked before settlement: calls=${fetchCalls}, timers=${timers.length}`);
  }
  await flush();
  if (fetchCalls !== 1 || timers.length !== 0) {
    throw new Error(`${fetcherName} did not return its fetch promise to startEndpointPoll - the next poll ` +
      `was scheduled before the in-flight request settled: calls=${fetchCalls}, timers=${timers.length}`);
  }
  resolvers.shift()({ ok: true, json: () => Promise.resolve(jsonBody) });
  await flush();
  if (timers.length !== 1 || timers[0].delay !== 10000) {
    throw new Error(`${fetcherName}: next poll was not delayed after settlement: ${JSON.stringify(timers)}`);
  }
}

(async () => {
  await run('fetchGates', '/api/gates',
    { target_root_project_id: 'project-demo', verdict: 'GO', required_gates: [], gates: [], count: 0 });
  await run('fetchRiskRegister', '/api/risk-register',
    { target_root_project_id: 'project-demo', items: [], count: 0, truncated: 0, partial: false,
      degraded_sources: [] });
})().catch((error) => { console.error(error); process.exitCode = 1; });
""", encoding="utf-8")
    subprocess.run(["node", str(runner), str(instrumented)], check=True,
                   capture_output=True, text=True)


def test_console_gates_and_risk_register_show_stale_badge_on_outage(tmp_path: Path) -> None:
    """PR #129 connector round-5 (P1, console.js:4377, judgment call): a
    failing gates/risk-register poll silently keeps rendering the last-good
    payload with nothing on those views themselves signalling that it
    stopped updating (only the global topbar tracks /api/state freshness).
    Bounded fix: reuse stampAuxPayload/_receivedAt (already added to
    fetchGates/fetchRiskRegister this round) plus the same freshness-window
    check attentionKnownFrom uses, surfaced as a STALE chip on each view."""
    if shutil.which("node") is None:
        pytest.skip("node is required for the stale-badge render test")

    console_js = Path(web.__file__).with_name("web_static") / "console.js"
    src = console_js.read_text(encoding="utf-8")
    marker = "  // ------------------------------------------------------------ loops\n"
    assert marker in src
    src = src.replace(
        marker,
        "  globalThis.__agenttalkStaleBadgeHooks = {\n"
        "    renderActiveView: renderActiveView,\n"
        "    setup: function (root, view, gates, riskRegister) {\n"
        "      lastState = { roots: [root] };\n"
        "      state.selectedRootId = root.project_id;\n"
        "      gatesData = gates;\n"
        "      riskRegisterData = riskRegister;\n"
        "      state.view = view;\n"
        "    }\n"
        "  };\n\n" + marker,
        1,
    )
    instrumented = tmp_path / "console.instrumented.js"
    instrumented.write_text(src, encoding="utf-8")
    runner = tmp_path / "console-stale-badge.js"
    runner.write_text(r"""
const fs = require('node:fs');
const vm = require('node:vm');

function makeNode(tag) {
  const node = {
    tagName: String(tag).toUpperCase(), children: [], parentNode: null,
    className: '', textContent: '', attributes: {},
    style: { setProperty(name, value) { this[name] = String(value); } },
    appendChild(child) { this.children.push(child); child.parentNode = this; return child; },
    setAttribute(name, value) {
      this.attributes[name] = String(value);
      if (name === 'class') this.className = String(value);
    },
    getAttribute(name) {
      return Object.prototype.hasOwnProperty.call(this.attributes, name) ? this.attributes[name] : null;
    },
    addEventListener() {},
    querySelector() { return null; },
    querySelectorAll() { return []; },
  };
  return node;
}
function hasClass(node, cls) { return String(node.className || '').split(/\s+/).includes(cls); }
function findAllByClass(node, cls, out) {
  if (hasClass(node, cls)) out.push(node);
  for (const child of node.children || []) findAllByClass(child, cls, out);
  return out;
}
function assert(cond, msg) { if (!cond) throw new Error(msg); }

const main = makeNode('main');
const document = {
  readyState: 'loading', createElement: makeNode,
  createElementNS(_ns, tag) { return makeNode(tag); },
  addEventListener() {}, getElementById(id) { return id === 'main' ? main : null; },
  querySelector() { return null; }, querySelectorAll() { return []; },
};
let clock = 0;
const ctx = {
  console, document,
  localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
  performance: { now() { return clock; } },
  setInterval() {}, clearInterval() {},
  fetch() { throw new Error('fetch should not run'); },
  __agenttalkStaleBadgeHooks: null,
};
ctx.globalThis = ctx;
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), ctx, { filename: 'console.instrumented.js' });
const hooks = ctx.__agenttalkStaleBadgeHooks;

const root = { label: 'demo', path: 'D:\\work\\demo', project_id: 'project-demo', agents: [] };
const gatesFresh = { verdict: 'GO', required_gates: [], gates: [], count: 0, _receivedAt: 0 };
const riskFresh = { items: [], count: 0, truncated: 0, partial: false, degraded_sources: [], _receivedAt: 0 };

// Just-received payload (clock === _receivedAt): no stale badge.
clock = 0;
main.children = [];  // this mock's clear() needs firstChild/removeChild it doesn't implement
hooks.setup(root, 'gates', gatesFresh, riskFresh);
hooks.renderActiveView();
assert(findAllByClass(main, 'is-stale', []).length === 0,
  'a freshly-received gates payload must not render the STALE badge');

// Poll has been failing for well past the freshness window (4 * POLL_MS = 40000ms).
clock = 60000;
main.children = [];
hooks.setup(root, 'gates', gatesFresh, riskFresh);
hooks.renderActiveView();
const gateStale = findAllByClass(main, 'is-stale', []);
assert(gateStale.length === 1, `expected one STALE badge on an outage-aged gates view, got ${gateStale.length}`);
assert(gateStale[0].textContent === 'STALE', `expected the badge text to read STALE, got: ${gateStale[0].textContent}`);

main.children = [];
hooks.setup(root, 'risk-register', gatesFresh, riskFresh);
hooks.renderActiveView();
const riskStale = findAllByClass(main, 'is-stale', []);
assert(riskStale.length === 1,
  `expected exactly one STALE badge on an outage-aged risk register view, got ${riskStale.length}`);
""", encoding="utf-8")
    subprocess.run(["node", str(runner), str(instrumented)], check=True,
                   capture_output=True, text=True)



def test_console_root_error_keeps_last_good_view_under_an_updating_banner(tmp_path: Path) -> None:
    """#359: a root that comes back with errors keeps showing its last good data under a banner
    (calm, then a warning once the kept data is old), never a green verdict; with no earlier
    data it is the Degraded page as before.
    "Refresh live data" asks for every live feed the visible view shows, one transcript request at a time;
    the Sessions archive is not live data and is left as it was."""
    if shutil.which("node") is None:
        pytest.skip("node is required for console kept-view test")

    console_js = Path(web.__file__).with_name("web_static") / "console.js"
    src = console_js.read_text(encoding="utf-8")
    marker = "  // ------------------------------------------------------------ loops\n"
    assert marker in src
    src = src.replace(
        marker,
        "  globalThis.__agenttalkConsoleTestHooks = {\n"
        "    state: state,\n"
        "    fetchState: fetchState,\n"
        "    renderChrome: renderChrome,\n"
        "    renderActiveView: renderActiveView,\n"
        "    actionSession: actionSession,\n"
        "    clockTick: clockTick,\n"
        "    archivedState: archivedState,\n"
        "    threadFor: function (rid) { return threadCache[threadKey(rid)]; },\n"
        "    setAttention: function (data) { attentionData = data; }\n"
        "  };\n\n" + marker,
        1,
    )
    instrumented = tmp_path / "console-kept.instrumented.js"
    instrumented.write_text(src, encoding="utf-8")
    runner = tmp_path / "console-kept.js"
    runner.write_text(r"""
const fs = require('node:fs');
const vm = require('node:vm');

const listeners = [];
function makeNode(tag) {
  const node = {
    tagName: String(tag).toUpperCase(), children: [], parentNode: null, firstChild: null,
    attributes: {}, className: '', textContent: '', id: '', value: '', scrollTop: 0,
    style: { setProperty() {} },
    classList: { contains(cls) { return String(node.className || '').split(/\s+/).includes(cls); } },
    appendChild(child) {
      this.children.push(child); child.parentNode = this; this.firstChild = this.children[0] || null;
      return child;
    },
    removeChild(child) {
      const idx = this.children.indexOf(child);
      if (idx !== -1) this.children.splice(idx, 1);
      child.parentNode = null; this.firstChild = this.children[0] || null;
      return child;
    },
    replaceChild(next, prev) {
      const idx = this.children.indexOf(prev);
      if (idx === -1) return this.appendChild(next);
      this.children[idx] = next; next.parentNode = this; prev.parentNode = null;
      this.firstChild = this.children[0] || null;
      return prev;
    },
    setAttribute(name, value) {
      this.attributes[name] = String(value);
      if (name === 'id') this.id = String(value);
    },
    getAttribute(name) {
      return Object.prototype.hasOwnProperty.call(this.attributes, name) ? this.attributes[name] : null;
    },
    addEventListener(type, fn) { listeners.push({ node, type, fn }); },
    querySelector(selector) { return selector[0] === '.' ? findByClass(this, selector.slice(1)) : null; },
    querySelectorAll() { return []; },
    closest() { return null; },
  };
  return node;
}
function findByClass(node, cls) {
  if (String(node.className || '').split(/\s+/).includes(cls)) return node;
  for (const child of node.children || []) {
    const got = findByClass(child, cls);
    if (got) return got;
  }
  return null;
}
function collectText(node) {
  let out = node.textContent || '';
  for (const child of node.children || []) out += ' ' + collectText(child);
  return out.replace(/\s+/g, ' ').trim();
}
function assert(cond, msg) { if (!cond) throw new Error(msg); }

const topbar = makeNode('header'); topbar.setAttribute('id', 'topbar');
const sidebar = makeNode('aside'); sidebar.setAttribute('id', 'sidebar');
const freshbar = makeNode('div'); freshbar.setAttribute('id', 'freshbar');
const main = makeNode('main'); main.setAttribute('id', 'main');
const body = makeNode('body');
[topbar, freshbar, sidebar, main].forEach((n) => body.appendChild(n));
const document = {
  body, title: '', activeElement: null, readyState: 'loading', createElement: makeNode,
  createElementNS(_ns, tag) { return makeNode(tag); }, addEventListener() {},
  getElementById(id) { return [topbar, freshbar, sidebar, main].find((n) => n.id === id) || null; },
  querySelector() { return null; }, querySelectorAll() { return []; },
};
let mono = 1000;
let stateBody = null;
const fetched = [];
let hang = null;   // when an array, every request stays open and its resolver is kept here
const holdPaths = [];   // requests whose address starts with one of these stay open, in `held`
const held = [];
const bodies = {};      // address prefix -> JSON body to answer with
function answer(prefix, body) {
  const i = held.findIndex((h) => h.url.startsWith(prefix));
  assert(i >= 0, `no open request for ${prefix}; open: ${held.map((h) => h.url)}`);
  held.splice(i, 1)[0].resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
}
const ctx = {
  console, document,
  localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
  performance: { now() { return mono; } },
  setInterval() {}, clearInterval() {}, setTimeout() {},
  fetch(url) {
    const u = String(url);
    fetched.push(u);
    if (hang) return new Promise((resolve) => hang.push(resolve));
    if (holdPaths.some((prefix) => u.startsWith(prefix))) {
      return new Promise((resolve) => held.push({ url: u, resolve }));
    }
    if (u === '/api/state') {
      return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(stateBody) });
    }
    const known = Object.keys(bodies).find((prefix) => u.startsWith(prefix));
    if (known) return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(bodies[known]) });
    return Promise.resolve({ ok: false });
  },
  __agenttalkConsoleTestHooks: {},
};
ctx.globalThis = ctx; ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), ctx);
const hooks = ctx.__agenttalkConsoleTestHooks;
async function flush() { for (let i = 0; i < 12; i += 1) await Promise.resolve(); }

const T0 = Date.parse('2026-10-05T14:52:10Z');
const iso = new Date(T0).toISOString();
const goodRoot = {
  label: 'demo-root', path: 'D:\\work\\demo-root', project_id: 'project-demo-id', errors: [],
  operator: { principal: 'operator', label: 'Operator', role_label: 'operator' },
  counts: { closed_threads: 0 },
  agents: [
    { name: 'dev-one', cli: 'codex', role: 'developer', health: { state: 'working_turn' },
      last_seen: iso, last_seen_age_seconds: 5, sent: 1, received: 1 },
    { name: 'lead-one', cli: 'claude', role: 'lead', health: { state: 'idle_waiting' },
      last_seen: iso, last_seen_age_seconds: 5, sent: 1, received: 1 },
  ],
  threads: [], recent: [], edges: [],
};
const brokenRoot = (errors) => ({
  label: 'demo-root', path: 'D:\\work\\demo-root', project_id: 'project-demo-id', errors,
});
async function poll(roots, secondsAfterT0) {
  stateBody = { generated_at: new Date(T0 + secondsAfterT0 * 1000).toISOString(), roots };
  hooks.setAttention({ root: 'project-demo-id', count: 0, items: [], _receivedAt: mono });
  await hooks.fetchState();
  await flush();
  return { page: collectText(main), bar: collectText(topbar) };
}
hooks.state.view = 'overview';

(async () => {
// Nothing earlier to keep: a root with errors is the Degraded page, as today.
let r = await poll([brokenRoot(['snapshot building'])], 0);
assert(r.page.includes('Degraded: snapshot building'), `first answer with errors: ${r.page}`);

// A good answer: normal view, no banner, green verdict (so the checks below can fail it).
mono += 1000;
r = await poll([goodRoot], 1);
assert(r.page.includes('doing what') && !findByClass(freshbar, 'tc-fresh-banner'), `good view: ${r.page}`);
assert(r.bar.includes('Healthy'), `good topbar should be Healthy: ${r.bar}`);

// The next answer has an error: the same view stays, with a calm banner and the error text.
mono += 10000;
r = await poll([brokenRoot(['snapshot stale'])], 11);
assert(r.page.includes('doing what') && !r.page.includes('Degraded'), `error must keep the view: ${r.page}`);
let banner = findByClass(freshbar, 'tc-fresh-banner');
assert(banner && !String(banner.className).includes('is-warn'), 'recent kept data must stay calm');
assert(/Showing last known data from 14:52:11 UTC.*snapshot stale/.test(collectText(banner))
  && !/Updating|refresh/.test(collectText(banner)),
  `banner text: ${collectText(banner)}`);
assert(!r.bar.includes('Healthy') && !/nothing needs you/.test(r.bar), `kept root looks all-clear: ${r.bar}`);
assert(!r.bar.includes('Status unavailable'), `young kept data should have a neutral label: ${r.bar}`);
assert(String(findByClass(topbar, 'tc-health-pill').className).includes('is-idle'), 'young label is neutral');
hooks.setAttention({ root: 'project-demo-id', count: 1, items: [], _receivedAt: mono });
hooks.renderChrome();
assert(String(findByClass(topbar, 'tc-health-pill').className).includes('is-danger'), 'human attention stays urgent');
assert(findByClass(topbar, 'tc-health-pill').attributes.title.includes('last known status'),
  'urgent young data should say last known status');
hooks.setAttention({ root: 'project-demo-id', count: 0, items: [], _receivedAt: mono });

// Any error keeps the data, whatever it says; the error text is shown, not interpreted.
mono += 10000;
r = await poll([brokenRoot(['scan exploded'])], 21);
assert(r.page.includes('doing what') && collectText(findByClass(freshbar, 'tc-fresh-banner')).includes('scan exploded'),
  `other error: ${r.page}`);

// Errors that go on for over a minute turn the banner into a warning; the data stays.
mono += 50000;
r = await poll([brokenRoot(['scan exploded'])], 71);
banner = findByClass(freshbar, 'tc-fresh-banner');
assert(r.page.includes('doing what'), `old kept data must stay on screen: ${r.page}`);
assert(String(banner.className).includes('is-warn') && /out of date/.test(collectText(banner)),
  `old kept data must warn: ${collectText(banner)}`);
assert(/out of date, showing data from 14:52:11 UTC/.test(collectText(banner)), 'old data needs a pause');
assert(!r.bar.includes('Healthy'), `old kept data looks all-clear: ${r.bar}`);
hooks.setAttention({ root: 'project-demo-id', count: 1, items: [], _receivedAt: mono });
hooks.renderChrome();
assert(findByClass(topbar, 'tc-health-pill').attributes.title.includes('status unavailable'),
  'urgent old data should say status unavailable');

// A good answer again clears the banner.
mono += 1000;
r = await poll([goodRoot], 72);
assert(!findByClass(freshbar, 'tc-fresh-banner') && r.bar.includes('Healthy'), `recovery: ${r.page} | ${r.bar}`);

// Old but healthy data (#361): no error, just freshness - the view stays under the banner, and
// the words follow the facts: activity from `rebuilding`, the warning from the age.
mono += 1000;
const fresh = (age, rebuilding, scanError) => Object.assign({}, goodRoot,
  { freshness: { snapshot_age_s: age, stale: age > 15, rebuilding,
    scan_error: scanError === undefined ? null : scanError } });
r = await poll([fresh(20, true)], 73);
assert(r.page.includes('doing what') && !r.page.includes('Degraded'), `old data keeps the view: ${r.page}`);
banner = findByClass(freshbar, 'tc-fresh-banner');
assert(banner && /Updating.*showing data from 14:53:03 UTC/.test(collectText(banner))
  && !/not refreshing/.test(collectText(banner)),
  `rebuilding + young-old data: ${banner && collectText(banner)}`);
assert(!r.bar.includes('Healthy'), `old data must not look all-clear: ${r.bar}`);
assert(!r.bar.includes('Status unavailable'), `updating should have a neutral label: ${r.bar}`);
mono += 1000;
r = await poll([fresh(20, false)], 74);
let text = collectText(findByClass(freshbar, 'tc-fresh-banner'));
assert(/Showing old data/.test(text) && !/rebuilding|Updating/.test(text),
  `idle old data must not claim work: ${text}`);
assert((text.match(/showing/gi) || []).length === 1, `showing should appear once: ${text}`);
assert(!r.bar.includes('Status unavailable'), `idle young data should have a neutral label: ${r.bar}`);
r = await poll([fresh(60, false, 'scan failed')], 74);
banner = findByClass(freshbar, 'tc-fresh-banner');
assert(!String(banner.className).includes('is-warn') && !r.bar.includes('Status unavailable'),
  `at 60 seconds both should remain calm: ${r.bar} | ${collectText(banner)}`);
assert(/the last scan failed/.test(collectText(banner)), 'the recent scan failure is still named');
r = await poll([fresh(61, false, 'scan failed')], 74);
banner = findByClass(freshbar, 'tc-fresh-banner');
assert(String(banner.className).includes('is-warn') && r.bar.includes('Status unavailable'),
  `after 60 seconds both should warn: ${r.bar} | ${collectText(banner)}`);
assert(String(findByClass(topbar, 'tc-health-pill').className).includes('is-warn'), 'old label warns');
mono += 1000;
r = await poll([fresh(600, true)], 75);
banner = findByClass(freshbar, 'tc-fresh-banner');
text = collectText(banner);
assert(String(banner.className).includes('is-warn') && /out of date/.test(text) && /A refresh is running/.test(text)
  && !/not refreshing/.test(text), `old + rebuilding: ${text}`);
mono += 1000;
r = await poll([fresh(600, false)], 76);
text = collectText(findByClass(freshbar, 'tc-fresh-banner'));
assert(/out of date/.test(text) && /No refresh is running/.test(text), `old + idle: ${text}`);
mono += 1000;
r = await poll([fresh(5, false, 'scan failed')], 77);
text = collectText(findByClass(freshbar, 'tc-fresh-banner'));
assert(/the last scan failed: scan failed/.test(text), `failure words come from scan_error: ${text}`);
assert(!String(findByClass(freshbar, 'tc-fresh-banner').className).includes('is-warn')
  && !r.bar.includes('Status unavailable'), 'a recent scan failure stays calm');
// A failure that has no message (MemoryError, TimeoutError) is still a failure: the banner shows it.
mono += 1000;
r = await poll([fresh(5, false, 'MemoryError')], 77);
text = collectText(findByClass(freshbar, 'tc-fresh-banner'));
assert(/the last scan failed: MemoryError/.test(text), `message-less failure: ${text}`);
mono += 1000;
r = await poll([fresh(5, false, '')], 77);
text = collectText(findByClass(freshbar, 'tc-fresh-banner'));
assert(/the last scan failed/.test(text),
  `an empty failure text is still a failure (presence, not text): ${text}`);
// A later answer with a root error keeps the data AT ITS OWN AGE: 600 s old stays 600 s old.
mono += 1000;
r = await poll([fresh(600, false)], 78);
mono += 1000;
r = await poll([brokenRoot(['scan exploded'])], 79);
banner = findByClass(freshbar, 'tc-fresh-banner');
text = collectText(banner);
assert(String(banner.className).includes('is-warn') && /showing data from 14:43:28 UTC/.test(text),
  `error after old data must not reset the age: ${text}`);

// A good answer again clears it.
mono += 1000;
r = await poll([goodRoot], 74);
assert(!findByClass(freshbar, 'tc-fresh-banner'), 'freshness banner must clear');

// "Refresh live data" is a plain GET of the same state feed.
assert(r.bar.includes('Refresh live data'), `topbar needs a Refresh live data control: ${r.bar}`);
const button = listeners.filter((l) => l.type === 'click' && collectText(l.node) === 'Refresh live data').pop();
assert(button, 'Refresh live data has no click handler');
const refreshHelp = button.node.attributes.title || '';
assert(refreshHelp.includes('does not refresh the Archived list'),
  `refresh tooltip must explain its limit: ${refreshHelp}`);
assert(!/reopen/i.test(refreshHelp), `refresh tooltip must not promise a reload on reopen: ${refreshHelp}`);
fetched.length = 0;
button.fn();
assert(fetched.includes('/api/state') && fetched.every((u) => u.startsWith('/api/')), `refresh fetches: ${fetched}`);

// The banner follows the data even where the view is not redrawn: the lead chat skips state
// redraws and an open answer form suppresses them. A marker child in #main stands for the chat
// transcript or the form's draft; it must stay put, and so must the scroll position.
const composerBox = makeNode('div'); composerBox.className = 'tc-lead-composer';
const draft = makeNode('textarea');
draft.closest = () => composerBox;
let secs = 200;
for (const [view, editing] of [['lead-chat', false], ['overview', true]]) {
  hooks.actionSession.enabled = false;
  document.activeElement = null;
  hooks.state.view = 'overview';
  mono += 1000; secs += 1;
  await poll([goodRoot], secs);
  hooks.state.view = view;
  hooks.actionSession.enabled = editing;
  document.activeElement = editing ? draft : null;
  main.children = []; main.firstChild = null; main.scrollTop = 321;
  const marker = makeNode('div'); marker.textContent = 'DRAFT';
  main.appendChild(marker);
  const kept = () => main.children.length === 1 && main.children[0] === marker && main.scrollTop === 321;
  const where = `${view}${editing ? ' while editing' : ''}`;

  // An error arrives: the banner shows although the view is not redrawn, and nothing in #main moves.
  mono += 10000; secs += 10;
  r = await poll([brokenRoot(['snapshot stale'])], secs);
  banner = findByClass(freshbar, 'tc-fresh-banner');
  assert(banner && /Showing last known data.*snapshot stale/.test(collectText(banner))
    && !/Updating|refresh/.test(collectText(banner)),
    `${where}: banner on error: ${collectText(freshbar)}`);
  assert(banner.getAttribute('role') === 'status', `${where}: calm banner role`);
  assert(kept(), `${where}: error poll touched #main`);
  assert(!r.bar.includes('Healthy'), `${where}: kept view beside a green verdict: ${r.bar}`);

  // No further response arrives; the clock alone turns the banner into a warning, in place.
  const sameNode = banner;
  mono += 45000;   // the state feed ages out (the verdict is re-drawn) but the kept data is not yet a minute old
  hooks.clockTick();
  assert(!String(findByClass(freshbar, 'tc-fresh-banner').className).includes('is-warn'), `${where}: warned too early`);
  assert(collectText(topbar).includes('Reconnecting'), `${where}: stale feed should say reconnecting`);
  assert(!collectText(topbar).includes('Status unavailable'), `${where}: label warned too early`);
  mono += 16000;   // now only the clock can notice: no chrome re-draw is due
  hooks.clockTick();
  banner = findByClass(freshbar, 'tc-fresh-banner');
  assert(banner === sameNode, `${where}: the banner node was replaced`);
  assert(String(banner.className).includes('is-warn') && banner.getAttribute('role') === 'alert'
    && /out of date/.test(collectText(banner)), `${where}: clock escalation: ${collectText(freshbar)}`);
  assert(collectText(topbar).includes('Status unavailable'), `${where}: label did not warn`);
  assert(kept(), `${where}: clock tick touched #main`);

  // Recovery: the banner goes away although the view is still not redrawn.
  mono += 1000; secs += 100;
  r = await poll([goodRoot], secs);
  if (editing) {
    assert(/Connection back.*leave the answer box/.test(collectText(freshbar)), `${where}: recovery notice`);
    assert(r.bar.includes('Stale'), `${where}: old view must stay stale`);
  } else {
    assert(!findByClass(freshbar, 'tc-fresh-banner') && freshbar.children.length === 0,
      `${where}: banner left behind after recovery: ${collectText(freshbar)}`);
    assert(r.bar.includes('Healthy'), `${where}: recovered topbar: ${r.bar}`);
  }
  assert(kept(), `${where}: recovery poll touched #main`);
}
hooks.actionSession.enabled = false;
document.activeElement = null;

// "Refresh live data" also fetches the live feeds of the view on screen: once, and once more when that request
// ends if there was a further click during it, whatever the number of clicks.
hang = [];
const feeds = {
  'lead-chat': ['/api/lead-chat', '/api/intents'], sessions: ['/api/intents'], gates: ['/api/gates'],
  'risk-register': ['/api/risk-register'], ownership: ['/api/ownership'], learning: ['/api/learning'],
  onboarding: ['/api/onboarding'], attention: ['/api/attention'],
};
const refreshButton = () => listeners
  .filter((l) => l.type === 'click' && collectText(l.node) === 'Refresh live data').pop();
for (const [view, endpoints] of Object.entries(feeds)) {
  hooks.state.view = view;
  hooks.renderChrome();
  fetched.length = 0;
  refreshButton().fn();
  refreshButton().fn();
  for (const endpoint of endpoints) {
    assert(fetched.filter((u) => u.startsWith(endpoint)).length === 1,
      `${view}: expected one ${endpoint} request, got ${JSON.stringify(fetched)}`);
  }
  fetched.length = 0;
  hang.splice(0).forEach((resolve) => resolve({ ok: false }));
  await flush();
  for (const endpoint of endpoints) {
    assert(fetched.filter((u) => u.startsWith(endpoint)).length === 1,
      `${view}: expected one ${endpoint} follow-up, got ${JSON.stringify(fetched)}`);
  }
  hang.splice(0).forEach((resolve) => resolve({ ok: false }));
  await flush();
}
// A view that is fed by /api/state alone asks for nothing extra.
hooks.state.view = 'overview';
fetched.length = 0;
refreshButton().fn();
assert(fetched.every((u) => u === '/api/state' || u.startsWith('/api/attention')), `overview refresh: ${fetched}`);
hang.splice(0).forEach((resolve) => resolve({ ok: false }));
await flush();
hang = null;

// The Sessions archive is not live data: it loads when opened. "Refresh live data" never asks for
// /api/threads and leaves an open archive exactly as it was (list, cursor, flag and message).
hang = [];
hooks.state.view = 'sessions';
hooks.archivedState.root = 'project-demo-id';
hooks.archivedState.open = true;
hooks.archivedState.loading = false;
hooks.archivedState.error = 'archived threads unavailable';
hooks.archivedState.nextCursor = 'cursor-1';
hooks.archivedState.items = [{ request_id: 'old-closed', subject: 'old closed thread' }];
fetched.length = 0;
refreshButton().fn();
refreshButton().fn();
assert(!fetched.some((u) => u.startsWith('/api/threads')), `the archive was requested: ${JSON.stringify(fetched)}`);
assert(fetched.some((u) => u.startsWith('/api/intents')), `the live feeds of Sessions were skipped: ${fetched}`);
hang.splice(0).forEach((resolve) => resolve({ ok: false }));
await flush();
hang.splice(0).forEach((resolve) => resolve({ ok: false }));
await flush();
assert(!fetched.some((u) => u.startsWith('/api/threads')), `the archive was requested later: ${fetched}`);
assert(hooks.archivedState.open === true && hooks.archivedState.loading === false
  && hooks.archivedState.error === 'archived threads unavailable' && hooks.archivedState.nextCursor === 'cursor-1'
  && hooks.archivedState.items.length === 1 && hooks.archivedState.items[0].request_id === 'old-closed',
`the archive was changed: ${JSON.stringify(hooks.archivedState)}`);
hooks.archivedState.open = false;
hooks.archivedState.error = '';
hooks.archivedState.nextCursor = null;
hooks.archivedState.items = [];
hang = null;

// The "Queued writes" card follows its feed in Lead chat and in Sessions, in either response
// order, without redrawing the view: a marker in #main (standing for an open form's draft) stays.
const queued = (state) => ({
  target_root_project_id: 'project-demo-id', target_root_label: 'demo-root',
  items: [{ kind: 'message', state, intent_id: 'intent-1' }],
});
const chatBody = { target_root_project_id: 'project-demo-id', pending_decisions: [], messages: [] };
// The chat has been loaded once, so a later identical answer is "unchanged" and redraws nothing.
bodies['/api/lead-chat'] = chatBody;
hooks.state.view = 'lead-chat';
refreshButton().fn();
await flush();
delete bodies['/api/lead-chat'];
for (const [view, first] of [['sessions', 'intents'], ['lead-chat', 'chat'], ['lead-chat', 'intents']]) {
  hooks.state.view = view;
  hooks.renderChrome();
  hooks.renderActiveView();
  const marker = makeNode('div'); marker.textContent = 'DRAFT';
  main.appendChild(marker);
  hooks.actionSession.enabled = true;   // an answer form is open: state redraws are suppressed,
  document.activeElement = draft;       // so only the card itself may change
  const card = findByClass(main, 'tc-intents-card');
  assert(card, `${view}: no Queued writes card is drawn to follow`);
  holdPaths.push('/api/intents', '/api/lead-chat');
  refreshButton().fn();
  await flush();
  const order = view === 'sessions' ? [['/api/intents', queued('queued')]]
    : first === 'chat' ? [['/api/lead-chat', chatBody], ['/api/intents', queued('queued')]]
      : [['/api/intents', queued('queued')], ['/api/lead-chat', chatBody]];
  for (const [prefix, body] of order) {
    if (held.some((h) => h.url.startsWith(prefix))) { answer(prefix, body); await flush(); }
  }
  holdPaths.length = 0;
  let now = findByClass(main, 'tc-intents-card');
  assert(now && /queued/.test(collectText(now)),
    `${view}/${first}: card did not follow the feed: ${collectText(main)}`);
  assert(main.children.includes(marker), `${view}/${first}: the view was redrawn around the editor`);
  // The same card now changes from queued to done.
  holdPaths.push('/api/intents');
  refreshButton().fn();
  await flush();
  answer('/api/intents', queued('done'));
  await flush();
  holdPaths.length = 0;
  now = findByClass(main, 'tc-intents-card');
  assert(/done/.test(collectText(now)) && !/queued/.test(collectText(now)),
    `${view}/${first}: a changed write stayed old: ${collectText(now)}`);
  assert(main.children.includes(marker), `${view}/${first}: second change redrew the view`);
  held.length = 0;
  hooks.actionSession.enabled = false;
  document.activeElement = null;
}

// Transcript: a state answer launches a forced transcript refresh; with a slow transcript, five
// clicks make one request, a forced refresh asks again once when it lands, and the newer answer
// is the one that ends up on screen.
hooks.state.view = 'sessions';
hooks.state.sessionRid = 'rid-1';
const thread = (text) => ({
  target_root_project_id: 'project-demo-id', request_id: 'rid-1', subject: 'thread',
  messages: [{ from: 'dev-one', kind: 'message', body: text }],
});
holdPaths.push('/api/thread/');
fetched.length = 0;
for (let i = 0; i < 5; i += 1) { refreshButton().fn(); await flush(); }
const threadRequests = () => fetched.filter((u) => u.startsWith('/api/thread/')).length;
assert(threadRequests() === 1,
  `five clicks, slow transcript: ${threadRequests()} requests: ${JSON.stringify(fetched)}`);
answer('/api/thread/', thread('first answer'));
await flush();
assert(hooks.threadFor('rid-1') && hooks.threadFor('rid-1').messages[0].body === 'first answer', 'first answer shown');
assert(threadRequests() === 2, `one more refresh was owed after the first answer, got ${threadRequests()}`);
assert(held.length === 1, `exactly one transcript request open, got ${held.length}`);
answer('/api/thread/', thread('second answer'));
await flush();
assert(hooks.threadFor('rid-1').messages[0].body === 'second answer', 'newer answer must end up on screen');
assert(threadRequests() === 2 && held.length === 0, 'nothing more is owed or open');
holdPaths.length = 0;
hooks.state.sessionRid = null;
})().catch((error) => { console.error(error); process.exitCode = 1; });
""", encoding="utf-8")
    result = subprocess.run(["node", str(runner), str(instrumented)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "scenario", ["lost", "views", "recovery", "ages", "kept", "css", "never", "overnight", "overnight-kept",
                 "leadchat", "queue-to-leadchat"]
)
def test_console_1385_stale_page(tmp_path: Path, scenario: str) -> None:
    """Exercise the classic console with its existing fake DOM and no server."""
    if shutil.which("node") is None:
        pytest.skip("node is required for the stale page test")
    if scenario == "css":
        css = (Path(web.__file__).with_name("web_static") / "console.css").read_text(encoding="utf-8")
        assert 'data-tc-stale' in css and '--status-color' in css
        assert all(name in css[css.index('data-tc-stale'):] for name in
                   ['tc-rail-live-dot', 'tc-node-dot', 'tc-stat-dot', 'tc-edge', 'animation', 'tc-meter'])
        assert '@media (prefers-reduced-motion: reduce)' in css
        assert '[data-theme="light"]' in css and '[data-theme="dark"]' in css
        return
    import inspect

    harness = inspect.getsource(test_console_root_error_keeps_last_good_view_under_an_updating_banner)
    harness = harness.split('runner.write_text(r"""', 1)[1].split('(async () => {', 1)[0]
    harness = harness.replace(
        'querySelector() { return null; }, querySelectorAll() { return []; },',
        '''querySelector(s) { return s.startsWith('#topbar .') ? findByClass(topbar, s.slice(9)) : null; },
        querySelectorAll(s) { const out = []; function visit(n) {
          if (s === '[data-tc-age]' && n.getAttribute('data-tc-age') === '1') out.push(n);
          for (const c of n.children || []) visit(c);
        } visit(body); return out; },''',
    )
    harness = harness.replace(
        "if (u === '/api/state') {",
        "if (u === '/api/state') { if (stateBody === false) return Promise.resolve({ok:false});",
    )
    src = (Path(web.__file__).with_name("web_static") / "console.js").read_text(encoding="utf-8")
    marker = "  // ------------------------------------------------------------ loops\n"
    hooks = """  globalThis.__agenttalkConsoleTestHooks = {
      state, fetchState, renderChrome, renderActiveView, actionSession, clockTick,
      setAttention: function (data) { attentionData = data; }
    };\n"""
    instrumented = tmp_path / "stale-console.js"
    instrumented.write_text(src.replace(marker, hooks + marker, 1), encoding="utf-8")
    script = harness + "\nconst scenario = " + json.dumps(scenario) + r""";
(async () => {
  if (scenario === 'never') {
    hooks.clockTick();
    assert(!/as of|showing the team/i.test(collectText(freshbar)), 'no invented data time or team');
    assert(!/as of/i.test(collectText(topbar)), 'no invented clock');
    return;
  }
  hooks.state.filter = 'all';
  await poll([goodRoot], 0);
  const card = () => findByClass(main, 'tc-agent-hb');
  const banner = () => collectText(freshbar);
  if (scenario === 'ages') {
    assert(card().textContent === '5s', 'initial card age');
    mono += 5000; hooks.clockTick();
    assert(card().textContent === '10s', `age did not advance: ${card().textContent}`);
    hooks.state.view = 'agent'; hooks.state.selectedAgent = 'dev-one'; hooks.renderActiveView();
    assert(collectText(main).includes('since 10s') && collectText(main).includes('10s ago'), 'agent ages');
    return;
  }
  if (scenario === 'kept') {
    mono += 61000; await poll([brokenRoot(['stale'])], 61);
    assert(body.getAttribute('data-tc-stale') === '1', 'old kept root marked stale');
    return;
  }
  if (scenario === 'overnight' || scenario === 'overnight-kept') {
    mono += 86465000;
    if (scenario === 'overnight-kept') await poll([brokenRoot(['stale'])], 86465);
    hooks.clockTick();
    assert(card(), 'missing card: ' + collectText(main));
    assert(banner().includes('2026-10-05') && collectText(topbar).includes('2026-10-05')
      && card().textContent.includes('2026-10-05'), 'old data needs date everywhere');
    return;
  }
  mono += 65000; hooks.clockTick();
  if (scenario === 'lost') {
    assert(body.getAttribute('data-tc-stale') === '1', 'lost connection mark');
    assert(banner().includes('Connection lost. Showing the team as of 14:52:10 UTC. Reconnecting'), banner());
    assert(collectText(topbar).includes('as of 14:52:10 UTC'), collectText(topbar));
    assert(card().textContent.includes('as of 14:52 UTC'), card().textContent);
    assert(document.title.startsWith('Stale · '), document.title);
  } else if (scenario === 'views') {
    for (const view of ['flow','agent','sessions','gates','risk-register','ownership',
      'lead-chat','learning','onboarding','attention']) {
      hooks.state.view = view; hooks.renderChrome();
      assert(banner().includes('Connection lost.'), `missing banner in ${view}`);
    }
  } else if (scenario === 'leadchat' || scenario === 'queue-to-leadchat') {
    const form = makeNode('div');
    form.className = scenario === 'leadchat' ? 'tc-lead-composer' : 'tc-attn-answer-form';
    const draft = makeNode('textarea'); draft.closest = () => form;
    hooks.actionSession.enabled = true; document.activeElement = draft;
    if (scenario === 'queue-to-leadchat') {
      hooks.state.view = 'attention';
      mono += 1000; await poll([goodRoot], 66);
      assert(body.getAttribute('data-tc-stale') === '1', 'queue editor holds old view');
    }
    hooks.state.view = 'lead-chat'; form.className = 'tc-lead-composer';
    mono += 1000; await poll([goodRoot], 67);
    assert(body.getAttribute('data-tc-stale') === '0', `lead chat must recover: ${banner()}`);
    assert(!/Connection back|Stale/.test(banner() + collectText(topbar)), 'lead chat must be current');
  } else if (scenario === 'recovery') {
    stateBody = false; await hooks.fetchState(); await flush();
    assert(body.getAttribute('data-tc-stale') === '1', 'failed response must keep stale mark');
    const form = makeNode('div'); form.className = 'tc-action-form';
    const draft = makeNode('textarea'); draft.closest = () => form;
    hooks.actionSession.enabled = true; document.activeElement = draft;
    mono += 1000; await poll([goodRoot], 66);
    assert(body.getAttribute('data-tc-stale') === '1', 'editing must keep stale mark');
    assert(/Connection back.*leave the answer box/.test(banner()), banner());
    assert(collectText(topbar).includes('Stale'), 'mark and top label must agree');
    hooks.actionSession.enabled = false; document.activeElement = null;
    mono += 1000; await poll([goodRoot], 67);
    assert(body.getAttribute('data-tc-stale') === '0' && !banner(), 'recovery clears together');
  }
})().catch(e => { console.error(e); process.exitCode = 1; });
"""
    runner = tmp_path / "stale-test.js"
    runner.write_text(script, encoding="utf-8")
    completed = subprocess.run(["node", str(runner), str(instrumented)], capture_output=True, text=True, timeout=60)
    assert completed.returncode == 0, completed.stdout + completed.stderr
