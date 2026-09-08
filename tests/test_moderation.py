"""Pure unit tests for the admin moderation rules: suspension windows and where a user's
premium came from. No DB, matching the other suites' style."""
from datetime import datetime, timedelta, timezone

from app.models.user import SubscriptionStatus, User
from app.services import moderation


def _user(**kwargs) -> User:
    """A detached User with just the fields these rules read."""
    defaults = dict(
        is_suspended=False, suspended_until=None, suspended_at=None,
        suspension_reason=None, suspended_by_id=None,
        subscription_status=SubscriptionStatus.NONE, is_founder=False,
        purchase_offer_code=None,
    )
    return User(**{**defaults, **kwargs})


# Suspension windows

def test_every_offered_duration_is_supported():
    assert set(moderation.SUSPENSION_DURATIONS) == {"24h", "3d", "7d", "30d", "permanent"}


def test_timed_durations_land_in_the_future():
    before = datetime.now(timezone.utc)
    for key in ("24h", "3d", "7d", "30d"):
        assert moderation.suspension_expiry(key) > before


def test_durations_are_ordered():
    day, week = moderation.suspension_expiry("24h"), moderation.suspension_expiry("7d")
    assert day < week < moderation.suspension_expiry("30d")


def test_permanent_has_no_expiry():
    assert moderation.suspension_expiry("permanent") is None


def test_apply_suspension_records_who_and_why():
    user = _user()
    until = moderation.apply_suspension(user, admin_id=9, duration="7d", reason="spam")
    assert user.is_suspended and user.suspended_by_id == 9
    assert user.suspension_reason == "spam"
    assert user.suspended_until == until and until is not None


def test_permanent_suspension_stores_no_until():
    user = _user()
    assert moderation.apply_suspension(user, 9, "permanent", None) is None
    assert user.is_suspended and user.suspended_until is None


def test_clear_suspension_wipes_the_metadata():
    user = _user()
    moderation.apply_suspension(user, 9, "24h", "spam")
    moderation.clear_suspension(user)
    assert not user.is_suspended
    assert user.suspended_until is None and user.suspended_by_id is None
    assert user.suspension_reason is None and user.suspended_at is None


# Expiry

def test_a_past_window_has_expired():
    past = datetime.now(timezone.utc) - timedelta(minutes=1)
    assert moderation.suspension_expired(_user(is_suspended=True, suspended_until=past))


def test_a_future_window_has_not_expired():
    future = datetime.now(timezone.utc) + timedelta(days=1)
    assert not moderation.suspension_expired(_user(is_suspended=True, suspended_until=future))


def test_a_permanent_suspension_never_expires():
    assert not moderation.suspension_expired(_user(is_suspended=True, suspended_until=None))


def test_an_unsuspended_user_never_reads_as_expired():
    past = datetime.now(timezone.utc) - timedelta(days=5)
    assert not moderation.suspension_expired(_user(is_suspended=False, suspended_until=past))


def test_a_naive_stored_timestamp_still_compares():
    """The column is tz-aware, but a naive value must not blow up the comparison."""
    naive_past = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=1)
    assert moderation.suspension_expired(_user(is_suspended=True, suspended_until=naive_past))


# Premium provenance

def test_free_user_has_no_premium_source():
    assert moderation.premium_source(_user()) == "none"


def test_comped_user_reads_as_admin_granted():
    user = _user(subscription_status=SubscriptionStatus.COMPED)
    assert moderation.premium_source(user) == "admin_free"


def test_trialing_user_is_not_counted_as_paying():
    user = _user(subscription_status=SubscriptionStatus.TRIALING)
    assert moderation.premium_source(user) == "trial"


def test_plain_active_subscriber_is_full_price():
    user = _user(subscription_status=SubscriptionStatus.ACTIVE)
    assert moderation.premium_source(user) == "paid_full"


def test_offer_code_marks_a_discounted_subscriber():
    user = _user(subscription_status=SubscriptionStatus.ACTIVE, purchase_offer_code="LAUNCH50")
    assert moderation.premium_source(user) == "paid_discount"


def test_founder_beats_a_plain_discount():
    user = _user(subscription_status=SubscriptionStatus.ACTIVE, is_founder=True,
                 purchase_offer_code="LAUNCH50")
    assert moderation.premium_source(user) == "founder_rate"


def test_a_comp_outranks_a_stale_founder_flag():
    """is_founder is durable, so a comped ex-founder must still read as admin-granted."""
    user = _user(subscription_status=SubscriptionStatus.COMPED, is_founder=True)
    assert moderation.premium_source(user) == "admin_free"


def test_every_source_has_a_label():
    for status in SubscriptionStatus:
        source = moderation.premium_source(_user(subscription_status=status))
        assert source in moderation.PREMIUM_SOURCE_LABELS
