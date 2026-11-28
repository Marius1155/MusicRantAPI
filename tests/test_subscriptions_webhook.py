"""Tests for the RevenueCat webhook: entitlement mapping, status transitions,
founder stamping, comp protection, stale-event handling, and endpoint auth.

The User model's generated tsvector/GIN can't be built on SQLite, so we exercise
the real _apply_event logic against a tiny fake session instead of a live DB.
"""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.subscriptions import (
    _apply_event,
    _is_founder_purchase,
    _ms_to_dt,
    _tier_from_entitlements,
    router,
)
from app.core.config import settings
from app.core.database import get_db
from app.models.user import SubscriptionStatus, SubscriptionTier, User

NOW = datetime.now(timezone.utc)


def _ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def _user(**kw) -> User:
    u = User()
    u.id = kw.get("id", 1)
    u.email = kw.get("email", "u@example.com")
    u.is_active = kw.get("is_active", True)
    u.subscription_tier = kw.get("tier", SubscriptionTier.FREE)
    u.subscription_status = kw.get("status", SubscriptionStatus.NONE)
    u.is_founder = kw.get("is_founder", False)
    u.subscription_expires_at = kw.get("expires_at", None)
    u.comped_by_id = kw.get("comped_by_id", None)
    return u


def _event(etype, *, app_user_id="1", entitlements=None, period="NORMAL",
           expiration_at_ms=None, purchased_at_ms=None) -> dict:
    return {
        "type": etype,
        "app_user_id": app_user_id,
        "entitlement_ids": entitlements if entitlements is not None else [],
        "period_type": period,
        "expiration_at_ms": expiration_at_ms,
        "purchased_at_ms": purchased_at_ms,
    }


class FakeDB:
    def __init__(self, *users):
        self.users = {u.id: u for u in users}
        self.commits = 0

    async def get(self, _model, pk):
        return self.users.get(pk)

    async def commit(self):
        self.commits += 1


def _apply(event, db):
    asyncio.run(_apply_event(event, db))


# --- pure helpers ----------------------------------------------------------

def test_tier_from_entitlements_pro_wins():
    assert _tier_from_entitlements(["deafening"]) is SubscriptionTier.PRO
    assert _tier_from_entitlements(["loud"]) is SubscriptionTier.BASIC
    # both present -> pro takes precedence
    assert _tier_from_entitlements(["loud", "deafening"]) is SubscriptionTier.PRO


def test_tier_from_entitlements_unknown():
    assert _tier_from_entitlements([]) is None
    assert _tier_from_entitlements(None) is None
    assert _tier_from_entitlements(["something_else"]) is None


def test_ms_to_dt():
    assert _ms_to_dt(None) is None
    assert _ms_to_dt(0) is None
    dt = _ms_to_dt(_ms(NOW))
    assert abs((dt - NOW).total_seconds()) < 1


def test_is_founder_purchase(monkeypatch):
    monkeypatch.setattr(settings, "FOUNDER_CUTOFF", "2026-12-31")
    before = _event("INITIAL_PURCHASE", purchased_at_ms=_ms(datetime(2026, 6, 1, tzinfo=timezone.utc)))
    after = _event("INITIAL_PURCHASE", purchased_at_ms=_ms(datetime(2027, 2, 1, tzinfo=timezone.utc)))
    assert _is_founder_purchase(before) is True
    assert _is_founder_purchase(after) is False


def test_is_founder_purchase_disabled(monkeypatch):
    monkeypatch.setattr(settings, "FOUNDER_CUTOFF", "")
    ev = _event("INITIAL_PURCHASE", purchased_at_ms=_ms(NOW))
    assert _is_founder_purchase(ev) is False


# --- grant events ----------------------------------------------------------

def test_initial_purchase_pro_active():
    u = _user()
    db = FakeDB(u)
    exp = NOW + timedelta(days=30)
    _apply(_event("INITIAL_PURCHASE", entitlements=["deafening"], expiration_at_ms=_ms(exp)), db)
    assert u.subscription_tier is SubscriptionTier.PRO
    assert u.subscription_status is SubscriptionStatus.ACTIVE
    assert abs((u.subscription_expires_at - exp).total_seconds()) < 1
    assert db.commits == 1


def test_initial_purchase_trial_status():
    u = _user()
    db = FakeDB(u)
    _apply(_event("INITIAL_PURCHASE", entitlements=["deafening"], period="TRIAL",
                  expiration_at_ms=_ms(NOW + timedelta(days=7))), db)
    assert u.subscription_status is SubscriptionStatus.TRIALING
    assert u.subscription_tier is SubscriptionTier.PRO


def test_loud_tier_mapping():
    u = _user()
    db = FakeDB(u)
    _apply(_event("INITIAL_PURCHASE", entitlements=["loud"],
                  expiration_at_ms=_ms(NOW + timedelta(days=30))), db)
    assert u.subscription_tier is SubscriptionTier.BASIC


def test_renewal_extends_expiry():
    old = NOW + timedelta(days=2)
    u = _user(tier=SubscriptionTier.PRO, status=SubscriptionStatus.ACTIVE, expires_at=old)
    db = FakeDB(u)
    new = NOW + timedelta(days=32)
    _apply(_event("RENEWAL", entitlements=["deafening"], expiration_at_ms=_ms(new)), db)
    assert u.subscription_status is SubscriptionStatus.ACTIVE
    assert u.subscription_expires_at > old


def test_initial_purchase_sets_founder(monkeypatch):
    monkeypatch.setattr(settings, "FOUNDER_CUTOFF", "2030-01-01")
    u = _user()
    db = FakeDB(u)
    _apply(_event("INITIAL_PURCHASE", entitlements=["deafening"],
                  expiration_at_ms=_ms(NOW + timedelta(days=30)), purchased_at_ms=_ms(NOW)), db)
    assert u.is_founder is True


def test_renewal_does_not_set_founder(monkeypatch):
    monkeypatch.setattr(settings, "FOUNDER_CUTOFF", "2030-01-01")
    u = _user(tier=SubscriptionTier.PRO, status=SubscriptionStatus.ACTIVE)
    db = FakeDB(u)
    _apply(_event("RENEWAL", entitlements=["deafening"],
                  expiration_at_ms=_ms(NOW + timedelta(days=30)), purchased_at_ms=_ms(NOW)), db)
    assert u.is_founder is False


def test_purchase_supersedes_comp():
    u = _user(tier=SubscriptionTier.PRO, status=SubscriptionStatus.COMPED, comped_by_id=99)
    db = FakeDB(u)
    _apply(_event("INITIAL_PURCHASE", entitlements=["deafening"],
                  expiration_at_ms=_ms(NOW + timedelta(days=30))), db)
    assert u.subscription_status is SubscriptionStatus.ACTIVE
    assert u.comped_by_id is None


def test_unknown_entitlement_no_change():
    u = _user()
    db = FakeDB(u)
    _apply(_event("INITIAL_PURCHASE", entitlements=["mystery"],
                  expiration_at_ms=_ms(NOW + timedelta(days=30))), db)
    assert u.subscription_tier is SubscriptionTier.FREE
    assert u.subscription_status is SubscriptionStatus.NONE
    assert db.commits == 0


# --- lapse / no-op events --------------------------------------------------

def test_expiration_downgrades():
    # Real EXPIRATION carries the same expiry ms as what we stored (same period).
    exp_ms = _ms(NOW - timedelta(minutes=1))
    u = _user(tier=SubscriptionTier.PRO, status=SubscriptionStatus.ACTIVE,
              expires_at=_ms_to_dt(exp_ms))
    db = FakeDB(u)
    _apply(_event("EXPIRATION", entitlements=["deafening"], expiration_at_ms=exp_ms), db)
    assert u.subscription_tier is SubscriptionTier.FREE
    assert u.subscription_status is SubscriptionStatus.NONE
    assert u.subscription_expires_at is None


def test_expiration_keeps_founder_flag():
    u = _user(tier=SubscriptionTier.PRO, status=SubscriptionStatus.ACTIVE, is_founder=True,
              expires_at=NOW - timedelta(minutes=1))
    db = FakeDB(u)
    _apply(_event("EXPIRATION", expiration_at_ms=_ms(NOW - timedelta(minutes=1))), db)
    assert u.is_founder is True  # durable across lapse


def test_expiration_does_not_clobber_comp():
    u = _user(tier=SubscriptionTier.PRO, status=SubscriptionStatus.COMPED, comped_by_id=99)
    db = FakeDB(u)
    _apply(_event("EXPIRATION", expiration_at_ms=_ms(NOW)), db)
    assert u.subscription_status is SubscriptionStatus.COMPED
    assert u.comped_by_id == 99
    assert db.commits == 0


def test_stale_expiration_ignored():
    # A late EXPIRATION for an old period whose end predates the current (renewed) expiry.
    current = NOW + timedelta(days=25)
    u = _user(tier=SubscriptionTier.PRO, status=SubscriptionStatus.ACTIVE, expires_at=current)
    db = FakeDB(u)
    _apply(_event("EXPIRATION", expiration_at_ms=_ms(NOW - timedelta(days=5))), db)
    assert u.subscription_status is SubscriptionStatus.ACTIVE
    assert u.subscription_expires_at == current
    assert db.commits == 0


def test_cancellation_is_noop():
    u = _user(tier=SubscriptionTier.PRO, status=SubscriptionStatus.ACTIVE,
              expires_at=NOW + timedelta(days=10))
    db = FakeDB(u)
    _apply(_event("CANCELLATION", entitlements=["deafening"]), db)
    assert u.subscription_status is SubscriptionStatus.ACTIVE
    assert db.commits == 0


def test_billing_issue_is_noop():
    u = _user(tier=SubscriptionTier.PRO, status=SubscriptionStatus.ACTIVE,
              expires_at=NOW + timedelta(days=10))
    db = FakeDB(u)
    _apply(_event("BILLING_ISSUE", entitlements=["deafening"]), db)
    assert u.subscription_status is SubscriptionStatus.ACTIVE
    assert db.commits == 0


def test_unknown_user_no_error():
    db = FakeDB()  # empty
    _apply(_event("INITIAL_PURCHASE", app_user_id="404", entitlements=["deafening"]), db)
    assert db.commits == 0


def test_anonymous_app_user_id_ignored():
    db = FakeDB(_user())
    _apply(_event("INITIAL_PURCHASE", app_user_id="$RCAnonymousID:abc", entitlements=["deafening"]), db)
    assert db.commits == 0


# --- transfer --------------------------------------------------------------

def _transfer(from_ids, to_ids, *, entitlements=None, expiration_at_ms=None):
    return {
        "type": "TRANSFER",
        "app_user_id": None,  # TRANSFER uses the from/to lists instead
        "transferred_from": from_ids,
        "transferred_to": to_ids,
        "entitlement_ids": entitlements if entitlements is not None else [],
        "period_type": "NORMAL",
        "expiration_at_ms": expiration_at_ms,
    }


def test_transfer_strips_source_and_grants_destination():
    exp_ms = _ms(NOW + timedelta(days=30))
    src = _user(id=1, tier=SubscriptionTier.PRO, status=SubscriptionStatus.ACTIVE,
                expires_at=_ms_to_dt(exp_ms))
    dst = _user(id=2)
    db = FakeDB(src, dst)
    _apply(_transfer(["1"], ["2"], entitlements=["deafening"], expiration_at_ms=exp_ms), db)
    assert src.subscription_tier is SubscriptionTier.FREE
    assert src.subscription_status is SubscriptionStatus.NONE
    assert dst.subscription_tier is SubscriptionTier.PRO
    assert dst.subscription_status is SubscriptionStatus.ACTIVE
    assert db.commits == 1


def test_transfer_does_not_strip_comped_source():
    src = _user(id=1, tier=SubscriptionTier.PRO, status=SubscriptionStatus.COMPED, comped_by_id=9)
    db = FakeDB(src)
    _apply(_transfer(["1"], ["2"], entitlements=["deafening"]), db)
    assert src.subscription_tier is SubscriptionTier.PRO
    assert src.subscription_status is SubscriptionStatus.COMPED


def test_transfer_without_entitlements_leaves_destination_untouched():
    dst = _user(id=2)
    db = FakeDB(dst)
    _apply(_transfer(["1"], ["2"]), db)  # no entitlement_ids in payload
    assert dst.subscription_tier is SubscriptionTier.FREE
    assert db.commits == 0


# --- endpoint auth ---------------------------------------------------------

def _client(monkeypatch, fake_db, secret="topsecret"):
    monkeypatch.setattr(settings, "REVENUECAT_WEBHOOK_AUTH", secret)
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = lambda: fake_db
    return TestClient(app)


def test_webhook_rejects_missing_auth(monkeypatch):
    client = _client(monkeypatch, FakeDB(_user()))
    resp = client.post("/webhooks/revenuecat", json={"event": _event("INITIAL_PURCHASE")})
    assert resp.status_code == 401


def test_webhook_rejects_wrong_auth(monkeypatch):
    client = _client(monkeypatch, FakeDB(_user()))
    resp = client.post("/webhooks/revenuecat", json={"event": _event("INITIAL_PURCHASE")},
                       headers={"Authorization": "wrong"})
    assert resp.status_code == 401


def test_webhook_rejects_when_secret_unconfigured(monkeypatch):
    client = _client(monkeypatch, FakeDB(_user()), secret="")
    resp = client.post("/webhooks/revenuecat", json={"event": _event("INITIAL_PURCHASE")},
                       headers={"Authorization": ""})
    assert resp.status_code == 401


def test_webhook_accepts_and_applies(monkeypatch):
    u = _user()
    client = _client(monkeypatch, FakeDB(u))
    resp = client.post(
        "/webhooks/revenuecat",
        json={"event": _event("INITIAL_PURCHASE", entitlements=["deafening"],
                              expiration_at_ms=_ms(NOW + timedelta(days=30)))},
        headers={"Authorization": "topsecret"},
    )
    assert resp.status_code == 200
    assert u.subscription_tier is SubscriptionTier.PRO
    assert u.subscription_status is SubscriptionStatus.ACTIVE


# --- sandbox purchases (D8) ------------------------------------------------

def _sandbox(event):
    return {**event, "environment": "SANDBOX"}


def test_sandbox_purchase_ignored_for_regular_users():
    from app.models.user import UserRole
    u = _user()
    u.role = UserRole.USER
    db = FakeDB(u)
    _apply(_sandbox(_event("INITIAL_PURCHASE", entitlements=["deafening"],
                           expiration_at_ms=_ms(NOW + timedelta(days=30)))), db)
    assert u.subscription_tier is SubscriptionTier.FREE and db.commits == 0


def test_sandbox_expiration_cannot_strip_a_real_subscription():
    from app.models.user import UserRole
    u = _user(tier=SubscriptionTier.PRO, status=SubscriptionStatus.ACTIVE)
    u.role = UserRole.USER
    _apply(_sandbox(_event("EXPIRATION")), FakeDB(u))
    assert u.subscription_tier is SubscriptionTier.PRO


def test_sandbox_purchase_applies_to_staff():
    from app.models.user import UserRole
    u = _user()
    u.role = UserRole.ADMIN
    _apply(_sandbox(_event("INITIAL_PURCHASE", entitlements=["deafening"],
                           expiration_at_ms=_ms(NOW + timedelta(days=30)))), FakeDB(u))
    assert u.subscription_tier is SubscriptionTier.PRO


def test_sandbox_allowed_on_staging(monkeypatch):
    from app.models.user import UserRole
    monkeypatch.setattr(settings, "REVENUECAT_ALLOW_SANDBOX", True)
    u = _user()
    u.role = UserRole.USER
    _apply(_sandbox(_event("INITIAL_PURCHASE", entitlements=["loud"],
                           expiration_at_ms=_ms(NOW + timedelta(days=30)))), FakeDB(u))
    assert u.subscription_tier is SubscriptionTier.BASIC


def test_production_events_unchanged_for_regular_users():
    from app.models.user import UserRole
    u = _user()
    u.role = UserRole.USER
    _apply({**_event("INITIAL_PURCHASE", entitlements=["deafening"],
                     expiration_at_ms=_ms(NOW + timedelta(days=30))), "environment": "PRODUCTION"}, FakeDB(u))
    assert u.subscription_tier is SubscriptionTier.PRO
