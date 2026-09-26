"""Public web surface for sharing: Universal/App Link association files + Open-Graph
landing pages. Installed apps intercept musicrant.app/posts/{id} directly; everyone else
gets a rich unfurl + a redirect to the store. No separate web app needed."""
from __future__ import annotations

import html
import json

from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.models.social import Review

router = APIRouter(tags=["links"], include_in_schema=False)


# Every shareable link path; the app parses the same set (core/links/ShareLinks.kt).
LINK_PATHS = (
    "posts", "projects", "songs", "music-videos", "performances", "covers",
    "events", "event-series", "artists",
)


def apple_app_site_association_doc() -> dict:
    details = []
    if settings.IOS_APP_ID:
        details.append({
            # iOS 13+ reads appIDs/components; older versions read appID/paths.
            "appIDs": [settings.IOS_APP_ID],
            "components": [{"/": f"/{p}/*"} for p in LINK_PATHS],
            "appID": settings.IOS_APP_ID,
            "paths": [f"/{p}/*" for p in LINK_PATHS],
        })
    return {"applinks": {"apps": [], "details": details}}


@router.get("/.well-known/apple-app-site-association")
async def apple_app_site_association():
    return JSONResponse(apple_app_site_association_doc())


@router.get("/.well-known/assetlinks.json")
async def android_assetlinks():
    if not settings.ANDROID_PACKAGE_NAME:
        return JSONResponse([])
    fingerprints = [f.strip() for f in settings.ANDROID_CERT_FINGERPRINTS.split(",") if f.strip()]
    return JSONResponse([{
        "relation": ["delegate_permission/common.handle_all_urls"],
        "target": {
            "namespace": "android_app",
            "package_name": settings.ANDROID_PACKAGE_NAME,
            "sha256_cert_fingerprints": fingerprints,
        },
    }])


def _landing_html(title: str, description: str, url: str) -> str:
    t, d = html.escape(title), html.escape(description)
    og_image = (f'<meta property="og:image" content="{html.escape(settings.OG_SHARE_IMAGE_URL)}">'
                if settings.OG_SHARE_IMAGE_URL else "")
    smart_banner = (f'<meta name="apple-itunes-app" content="app-id={settings.IOS_APP_STORE_ID}">'
                    if settings.IOS_APP_STORE_ID else "")
    ios_url = json.dumps(settings.APP_STORE_URL)
    android_url = json.dumps(settings.PLAY_STORE_URL)
    return f"""<!doctype html><html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{t}</title>
<meta property="og:title" content="{t}">
<meta property="og:description" content="{d}">
<meta property="og:url" content="{html.escape(url)}">
<meta property="og:type" content="website">
<meta property="og:site_name" content="{html.escape(settings.OG_SITE_NAME)}">
{og_image}
<meta name="twitter:card" content="summary_large_image">
{smart_banner}
<script>
(function(){{
  var ua = navigator.userAgent || "";
  var store = /iPhone|iPad|iPod/i.test(ua) ? {ios_url}
            : /Android/i.test(ua) ? {android_url} : null;
  if (store) setTimeout(function(){{ location.href = store; }}, 50);
}})();
</script>
</head><body style="font-family:system-ui,sans-serif;text-align:center;padding:48px 20px;">
<h1>{html.escape(settings.OG_SITE_NAME)}</h1>
<p>{d}</p>
<p>
  <a href="{html.escape(settings.APP_STORE_URL)}">Download on the App Store</a> &middot;
  <a href="{html.escape(settings.PLAY_STORE_URL)}">Get it on Google Play</a>
</p>
</body></html>"""


@router.get("/posts/{review_id}", response_class=HTMLResponse)
async def post_landing(review_id: int, db: AsyncSession = Depends(get_db)):
    """Browser/scraper landing for a shared post (installed apps intercept this URL first)."""
    review = await db.get(Review, review_id)
    site = settings.OG_SITE_NAME
    if review is None or review.is_deleted:
        title, description = site, f"Join the music conversation on {site}."
    else:
        if review.content_type:
            title = f"A review on {site}"
        elif review.repost_of_id:
            title = f"A repost on {site}"
        else:
            title = f"A post on {site}"
        text = " ".join((review.text or "").split())
        description = (text[:140] + "…") if len(text) > 140 else (text or f"See this on {site}.")
    url = f"{settings.APP_BASE_URL}/posts/{review_id}"
    return HTMLResponse(_landing_html(title, description, url),
                        headers={"Cache-Control": "public, max-age=300"})
