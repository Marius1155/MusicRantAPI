import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api.admin import router as admin_router
from app.api.contributors import router as contributors_router
from app.api.app_config import router as app_config_router
from app.api.artists import router as artists_router
from app.api.auth import router as auth_router
from app.api.browse import router as browse_router
from app.api.covers import router as covers_router
from app.api.song_merges import router as song_merges_router
from app.api.events import router as events_router
from app.api.bookmarks import router as bookmarks_router
from app.api.gifs import router as gifs_router
from app.api.video_jobs import router as video_jobs_router
from app.api.feed import router as feed_router
from app.api.media import router as media_router
from app.api.featured import router as featured_router
from app.api.interactions import router as interactions_router
from app.api.links import router as links_router
from app.api.mentions import router as mentions_router
from app.api.messaging import router as messaging_router
from app.api.notifications import router as notifications_router
from app.api.projects import router as projects_router
from app.api.songs import router as songs_router
from app.api.genres import router as genres_router
from app.api.relationships import router as relationships_router
from app.api.reports import router as reports_router
from app.api.reviews import router as reviews_router
from app.api.search import router as search_router
from app.api.subscriptions import router as subscriptions_router
from app.api.users import router as users_router
from app.api.videos import router as videos_router

from app.core.config import settings
from app.core.redis import redis
from app.ws import manager as ws_manager, router as ws_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    await ws_manager.start()  # Redis pub/sub subscriber for realtime delivery
    yield
    await ws_manager.stop()
    await redis.aclose()


# Nothing configured the root logger, so every logger.info in the app was dropped while
# uvicorn's own access log came through - which made an app-level warning look like silence.
logging.basicConfig(
    level=getattr(logging, settings.LOG_LEVEL.upper(), logging.INFO),
    format="%(levelname)s %(name)s: %(message)s",
)

logger = logging.getLogger(__name__)

# Docs off in prod: the schema is a full map of every route, param and payload shape,
# which is free recon for anyone probing. None unregisters the route entirely (real 404).
_docs = settings.ENABLE_DEV_ENDPOINTS
app = FastAPI(
    lifespan=lifespan,
    docs_url="/docs" if _docs else None,
    redoc_url="/redoc" if _docs else None,
    openapi_url="/openapi.json" if _docs else None,
)


# Nothing is uploaded through the API (media goes straight to S3), so no request needs a body
# anywhere near this. Without a cap a few 100MB JSON posts are enough to run a 1GB task out
# of memory. A body sent without Content-Length (chunked) is not covered; Cloudflare
# buffers requests and sets the header.
MAX_BODY_BYTES = 1_000_000


@app.middleware("http")
async def limit_body_size(request: Request, call_next):
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        return JSONResponse(status_code=413, content={"detail": "Request body too large."})
    return await call_next(request)


@app.middleware("http")
async def default_no_store(request: Request, call_next):
    """Anything that didn't choose its own caching (every per-user endpoint) is marked
    no-store. Without a header, iOS' NSURLSession cache was free to keep and replay profile,
    feed and post responses, so a new post or picture could fail to show up."""
    response = await call_next(request)
    response.headers.setdefault("Cache-Control", "private, no-store")
    return response


@app.exception_handler(RequestValidationError)
async def log_validation_errors(request: Request, exc: RequestValidationError):
    """A 422 from schema validation is otherwise invisible: the access log shows the status
    and nothing about which field was wrong. Usually it means a client build predates the
    endpoint it is calling."""
    # Pydantic echoes the rejected value as `input` (and inside `ctx`). On an auth route that
    # is a password or a code, so neither the log nor the response carries it.
    errors = [{k: v for k, v in e.items() if k not in ("input", "ctx", "url")} for e in exc.errors()]
    logger.warning("422 on %s %s: %s", request.method, request.url.path, errors)
    return JSONResponse(status_code=422, content={"detail": jsonable_encoder(errors)})


@app.get("/health", include_in_schema=False)
async def health():
    return {"status": "ok"}


app.include_router(auth_router)
app.include_router(users_router)
app.include_router(covers_router)
app.include_router(song_merges_router)
app.include_router(videos_router)
app.include_router(events_router)
app.include_router(projects_router)
app.include_router(songs_router)
app.include_router(genres_router)
app.include_router(artists_router)
app.include_router(interactions_router)
app.include_router(subscriptions_router)
app.include_router(reviews_router)
app.include_router(notifications_router)
app.include_router(relationships_router)
app.include_router(bookmarks_router)
app.include_router(gifs_router)
app.include_router(video_jobs_router)
app.include_router(reports_router)
app.include_router(admin_router)
app.include_router(contributors_router)
app.include_router(links_router)
app.include_router(feed_router)
app.include_router(media_router)
app.include_router(search_router)
app.include_router(browse_router)
app.include_router(featured_router)
app.include_router(mentions_router)
app.include_router(app_config_router)
app.include_router(messaging_router)
app.include_router(ws_router)

if settings.ENABLE_DEV_ENDPOINTS:
    from app.api.dev import router as dev_router

    app.include_router(dev_router)
