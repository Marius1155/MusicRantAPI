import hmac
import logging
from datetime import date, datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import get_current_user, require_staff
from app.core.config import settings
from app.core.database import get_db
from app.models.user import SubscriptionStatus, SubscriptionTier, User, UserRole
from app.schemas.subscription import CompGrantRequest, SubscriptionStateResponse
from app.services import moderation
from app.workers.notification_tasks import enqueue_push

logger = logging.getLogger(__name__)

router = APIRouter(tags=["subscriptions"])


def _clear_comp(user: User) -> None:
    """Drop a comp back to free, including its audit trail fields."""
    user.subscription_tier = SubscriptionTier.FREE
    user.subscription_status = SubscriptionStatus.NONE
    user.subscription_expires_at = None
    user.comped_by_id = None
    user.comped_at = None
    user.comp_reason = None


# statuses that represent a real paid entitlement; never clobber these with a comp
_PAID_STATUSES = (SubscriptionStatus.ACTIVE, SubscriptionStatus.TRIALING)


def _notify(user_id: int | None, title: str, body: str, data: dict) -> None:
    """Best-effort push; never fail the request on a queue/broker hiccup."""
    if not user_id:
        return
    try:
        enqueue_push(user_id, title, body, data)
    except Exception:  # pragma: no cover - fire-and-forget
        logger.warning("comp decision push failed for user %s", user_id)


async def _get_target(user_id: int, db: AsyncSession) -> User:
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")
    return user


@router.post("/admin/users/{user_id}/comp", response_model=SubscriptionStateResponse)
async def grant_comp(
    user_id: int,
    body: CompGrantRequest,
    admin: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
):
    """Grant free premium (admin). lifetime=true = indefinite; else time-boxed by expires_at.
    Refuses to overwrite a real paid sub; re-comping an existing comp just updates it."""
    user = await _get_target(user_id, db)
    if user.subscription_status in _PAID_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="User has an active paid subscription; cannot comp.",
        )

    user.subscription_tier = SubscriptionTier(body.tier)
    user.subscription_status = SubscriptionStatus.COMPED
    user.subscription_expires_at = body.expires_at  # None = lifetime
    user.comped_by_id = admin.id
    user.comped_at = datetime.now(timezone.utc)
    user.comp_reason = body.reason
    moderation.log_action(
        db, admin.id, "comp.grant", "users", user.id,
        f"{body.tier} {'lifetime' if body.lifetime else f'until {body.expires_at:%Y-%m-%d}'}"
        + (f" - {body.reason}" if body.reason else ""),
    )
    await db.commit()
    await db.refresh(user)

    _notify(
        user.id, "Premium unlocked",
        "You've been granted free premium access. Enjoy!",
        {"type": "comp_granted", "tier": user.subscription_tier.value,
         "lifetime": body.lifetime},
    )
    return user


@router.delete("/admin/users/{user_id}/comp", response_model=SubscriptionStateResponse)
async def revoke_comp(
    user_id: int,
    admin: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
):
    """Revoke a comped subscription. Allowed for the granting admin or any superuser."""
    user = await _get_target(user_id, db)
    if user.subscription_status != SubscriptionStatus.COMPED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="User is not on a comped subscription.",
        )
    if admin.role != UserRole.SUPERUSER and user.comped_by_id != admin.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the granting admin or a superuser can revoke this comp.",
        )

    _clear_comp(user)
    moderation.log_action(db, admin.id, "comp.revoke", "users", user.id)
    await db.commit()
    await db.refresh(user)

    _notify(
        user.id, "Premium ended",
        "Your complimentary premium access has ended.",
        {"type": "comp_revoked"},
    )
    return user


@router.get("/users/me/subscription", response_model=SubscriptionStateResponse)
async def my_subscription(current_user: User = Depends(get_current_user)):
    """The server's view of the caller's subscription (tier, status, expiry, founder flag).
    The store/RevenueCat remain the source of truth; this is what the webhook last mirrored."""
    return current_user


# RevenueCat webhook (store-to-server; the source of truth for paid subs)

# Events that grant/refresh an entitlement.
_GRANT_EVENTS = {"INITIAL_PURCHASE", "RENEWAL", "PRODUCT_CHANGE", "UNCANCELLATION", "NON_RENEWING_PURCHASE"}
# Events that end an entitlement. (CANCELLATION = auto-renew off but still entitled until expiry;
# BILLING_ISSUE = grace period; both leave access intact, so they're no-ops here.)
_LAPSE_EVENTS = {"EXPIRATION"}


def _ms_to_dt(ms) -> datetime | None:
    if not ms:
        return None
    return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc)


def _tier_from_entitlements(entitlement_ids) -> SubscriptionTier | None:
    ids = set(entitlement_ids or [])
    if settings.REVENUECAT_ENTITLEMENT_PRO in ids:
        return SubscriptionTier.PRO
    if settings.REVENUECAT_ENTITLEMENT_BASIC in ids:
        return SubscriptionTier.BASIC
    return None


def _is_founder_purchase(event: dict) -> bool:
    """True if the purchase landed on/before the founder cutoff date (durable cheaper rate)."""
    cutoff = settings.FOUNDER_CUTOFF
    purchased = _ms_to_dt(event.get("purchased_at_ms"))
    if not cutoff or purchased is None:
        return False
    return purchased.date() <= date.fromisoformat(cutoff)


async def _resolve_user(app_user_id, db: AsyncSession) -> User | None:
    """app_user_id is our User.id (set as the RevenueCat app user id at login)."""
    try:
        uid = int(app_user_id)
    except (TypeError, ValueError):
        return None  # anonymous ($RCAnonymousID:...) or malformed; nothing to attach yet
    return await db.get(User, uid)


def _grant_entitlement(user: User, event: dict, *, set_founder: bool) -> bool:
    """Apply a paid entitlement onto the user. False if the entitlements are unrecognized."""
    tier = _tier_from_entitlements(event.get("entitlement_ids"))
    if tier is None:
        return False
    user.subscription_tier = tier
    user.subscription_status = (
        SubscriptionStatus.TRIALING if event.get("period_type") == "TRIAL"
        else SubscriptionStatus.ACTIVE
    )
    user.subscription_expires_at = _ms_to_dt(event.get("expiration_at_ms"))
    user.comped_by_id = None  # a real purchase supersedes any admin comp
    user.comped_at = None
    user.comp_reason = None
    # what they actually paid; drives the full-price / discounted split in the admin list
    price = event.get("price_in_purchased_currency")
    if price is None:
        price = event.get("price")
    if price is not None:
        user.last_purchase_price = float(price)
        user.last_purchase_currency = event.get("currency")
    user.purchase_offer_code = event.get("offer_code") or None
    if set_founder and not user.is_founder and _is_founder_purchase(event):
        user.is_founder = True  # set once, never unset
    return True


def _strip_entitlement(user: User) -> bool:
    """Drop the user back to free. No-op (False) for a comp, which a store event must not clobber."""
    if user.subscription_status == SubscriptionStatus.COMPED:
        return False
    user.subscription_tier = SubscriptionTier.FREE
    user.subscription_status = SubscriptionStatus.NONE
    user.subscription_expires_at = None
    return True


def _ignored_sandbox(event: dict, user: User) -> bool:
    """A free test purchase (TestFlight, Play license tester) on a non-staff account (D8)."""
    if event.get("environment") != "SANDBOX" or settings.REVENUECAT_ALLOW_SANDBOX:
        return False
    if user.role in (UserRole.ADMIN, UserRole.SUPERUSER):
        return False
    logger.info("revenuecat %s: sandbox event for non-staff user %s ignored", event.get("type"), user.id)
    return True


async def _apply_transfer(event: dict, db: AsyncSession) -> None:
    """A subscription moved between app_user_ids: strip it from the source accounts (so they
    can't keep premium they no longer own) and apply it to the destinations."""
    changed = False
    for app_user_id in event.get("transferred_from") or []:
        user = await _resolve_user(app_user_id, db)
        if user is not None and not _ignored_sandbox(event, user) and _strip_entitlement(user):
            changed = True
    for app_user_id in event.get("transferred_to") or []:
        user = await _resolve_user(app_user_id, db)
        if user is None or _ignored_sandbox(event, user):
            continue
        if _grant_entitlement(user, event, set_founder=False):
            changed = True
        else:
            # Some TRANSFER payloads omit entitlement details; the destination reconciles
            # on its next RENEWAL or a client CustomerInfo refresh.
            logger.info("revenuecat TRANSFER: no entitlements for destination %s", app_user_id)
    if changed:
        await db.commit()


async def _apply_event(event: dict, db: AsyncSession) -> None:
    etype = event.get("type")
    if etype == "TRANSFER":  # carries transferred_from/_to lists, not a single app_user_id
        await _apply_transfer(event, db)
        return

    user = await _resolve_user(event.get("app_user_id"), db)
    if user is None:
        logger.info("revenuecat webhook: no user for app_user_id=%s (type=%s)",
                    event.get("app_user_id"), etype)
        return
    if _ignored_sandbox(event, user):
        return

    if etype in _GRANT_EVENTS:
        if _grant_entitlement(user, event, set_founder=etype == "INITIAL_PURCHASE"):
            await db.commit()
        else:
            logger.warning("revenuecat %s: unrecognized entitlements %s",
                           etype, event.get("entitlement_ids"))

    elif etype in _LAPSE_EVENTS:
        exp = _ms_to_dt(event.get("expiration_at_ms"))
        if exp and user.subscription_expires_at and exp < user.subscription_expires_at:
            return  # stale/out-of-order: a later renewal already pushed expiry forward
        if _strip_entitlement(user):
            await db.commit()
    # SUBSCRIBER_ALIAS, TEST and other event types are intentionally ignored.


@router.post("/webhooks/revenuecat", include_in_schema=False)
async def revenuecat_webhook(request: Request, db: AsyncSession = Depends(get_db)):
    """RevenueCat posts a signed event here; we mirror it onto the user's subscription_* columns.
    Auth = a shared secret in the Authorization header (configured in the RevenueCat dashboard)."""
    expected = settings.REVENUECAT_WEBHOOK_AUTH
    provided = request.headers.get("Authorization", "")
    if not expected or not hmac.compare_digest(provided, expected):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid webhook auth.")

    payload = await request.json()
    await _apply_event(payload.get("event") or {}, db)
    return {"ok": True}
