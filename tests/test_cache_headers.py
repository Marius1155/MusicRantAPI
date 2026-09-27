"""Responses that don't set their own caching are no-store (iOS would otherwise keep them)."""
from fastapi.testclient import TestClient


def test_endpoints_without_their_own_policy_are_no_store():
    from main import app
    client = TestClient(app)  # no context manager: the lifespan (Redis, WS) isn't started
    res = client.get("/health")
    assert res.headers["cache-control"] == "private, no-store"


def test_an_endpoint_that_sets_its_policy_keeps_it():
    from fastapi import Depends, FastAPI
    from app.core.cache import cache_public
    import main

    probe = FastAPI()
    probe.middleware("http")(main.default_no_store)

    @probe.get("/p", dependencies=[Depends(cache_public(max_age=5, s_maxage=9))])
    async def p():
        return {}

    assert TestClient(probe).get("/p").headers["cache-control"] == "public, max-age=5, s-maxage=9"
