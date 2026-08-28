"""Client app configuration (tunable without an app release).

Ads are rendered entirely client-side by the Google AdMob SDK; the server never calls
AdMob and stores no ad content. This endpoint just tells the client whether to show ads
and how often, so cadence/enablement can change server-side. The client still gates ads to
free users (it knows the tier from /users/me) and applies the interval to the main +
following feeds. AdMob ad-unit IDs live in the client.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.core.cache import cache_public
from app.core.config import settings

router = APIRouter(tags=["config"])


class AppConfigResponse(BaseModel):
    ads_enabled: bool
    ad_interval: int  # show a native ad every N feed items (free users only)
    # hCaptcha site key for the signup challenge. Public by design (it ships in the client
    # anyway); served here so it can be rotated or the challenge switched off without an app
    # release. Empty = don't challenge, which is also what the server does when unconfigured.
    captcha_site_key: str


@router.get("/app-config", response_model=AppConfigResponse, dependencies=[Depends(cache_public())])
async def app_config():
    return AppConfigResponse(
        ads_enabled=settings.ADS_ENABLED,
        ad_interval=settings.AD_FEED_INTERVAL,
        # Only advertise the challenge if we can actually verify it.
        captcha_site_key=settings.HCAPTCHA_SITE_KEY if settings.HCAPTCHA_SECRET else "",
    )
