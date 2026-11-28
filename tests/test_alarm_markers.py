"""M22: the one-line markers CloudWatch metric filters count (infra/ALARMS.md)."""
import asyncio
import logging
import sys
import types
from types import SimpleNamespace

import httpx
import pytest

from app.workers import celery_app as worker


def test_cron_heartbeat_marks_beat_jobs_only(caplog):
    caplog.set_level(logging.INFO)
    worker._cron_ok(sender=SimpleNamespace(name="app.workers.account_tasks.delete_pending_accounts"))
    worker._cron_ok(sender=SimpleNamespace(name="app.workers.notification_tasks.send_push"))
    worker._cron_failed(sender=SimpleNamespace(name="app.workers.feed_tasks.refresh_global_hot_posts"),
                        exception=RuntimeError("x"))
    lines = [r.getMessage() for r in caplog.records]
    assert "CRON_OK job=delete-pending-accounts" in lines
    assert "CRON_FAILED job=refresh-global-hot-posts error=RuntimeError" in lines
    assert not any("send_push" in l for l in lines)


def test_every_beat_job_has_a_heartbeat_name():
    assert set(worker._JOB_BY_TASK.values()) == set(worker.BEAT_JOBS)


def _fake_firebase(monkeypatch, results, raise_exc=None):
    from app.integrations import fcm

    class Unregistered(Exception):
        pass

    messaging = types.SimpleNamespace(
        UnregisteredError=Unregistered,
        MulticastMessage=lambda **kw: kw,
        Notification=lambda **kw: kw,
    )

    def send(message):
        if raise_exc:
            raise raise_exc
        return SimpleNamespace(responses=results(Unregistered))

    messaging.send_each_for_multicast = send
    monkeypatch.setitem(sys.modules, "firebase_admin", types.SimpleNamespace(messaging=messaging))
    monkeypatch.setitem(sys.modules, "firebase_admin.messaging", messaging)
    monkeypatch.setattr(fcm, "_ensure_app", lambda: True)
    return fcm


def test_push_markers(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    ok = SimpleNamespace(success=True, exception=None)
    fcm = _fake_firebase(monkeypatch, lambda U: [ok, SimpleNamespace(success=False, exception=U())])
    assert fcm.send_to_tokens(["a", "b"], "t", "b") == ["b"]
    assert "PUSH_RESULT_OK tokens=2 dead=1" in caplog.text  # a dead token is churn, not failure

    caplog.clear()
    fcm = _fake_firebase(monkeypatch, lambda U: [ok, SimpleNamespace(success=False, exception=RuntimeError("quota"))])
    fcm.send_to_tokens(["a", "b"], "t", "b")
    assert "PUSH_RESULT_FAILED tokens=2 failed=1 dead=0" in caplog.text

    caplog.clear()
    fcm = _fake_firebase(monkeypatch, None, raise_exc=RuntimeError("down"))
    with pytest.raises(RuntimeError):
        fcm.send_to_tokens(["a"], "t", "b")
    assert "PUSH_RESULT_FAILED tokens=1 error=send_call" in caplog.text


def test_email_markers(monkeypatch, caplog):
    from app.core.config import settings
    from app.integrations import email

    caplog.set_level(logging.INFO)
    monkeypatch.setattr(settings, "EMAIL_PROVIDER", "resend")
    monkeypatch.setattr(settings, "RESEND_API_KEY", "k")
    real = httpx.AsyncClient

    def client_with(status):
        return lambda **kw: real(transport=httpx.MockTransport(lambda r: httpx.Response(status, json={})), **kw)

    monkeypatch.setattr(email.httpx, "AsyncClient", client_with(200))
    asyncio.run(email._send("a@example.com", "s", "<p>h</p>", "t"))
    assert "EMAIL_SENT provider=resend" in caplog.text

    monkeypatch.setattr(email.httpx, "AsyncClient", client_with(422))
    with pytest.raises(email.EmailSendError):
        asyncio.run(email._send("a@example.com", "s", "<p>h</p>", "t"))
    assert "EMAIL_SEND_FAILED provider=resend status=422" in caplog.text

    def unreachable(**kw):
        def fail(request):
            raise httpx.ConnectError("no route")
        return real(transport=httpx.MockTransport(fail), **kw)

    monkeypatch.setattr(email.httpx, "AsyncClient", unreachable)
    with pytest.raises(email.EmailSendError):
        asyncio.run(email._send("a@example.com", "s", "<p>h</p>", "t"))
    assert "EMAIL_SEND_FAILED provider=resend status=network" in caplog.text
