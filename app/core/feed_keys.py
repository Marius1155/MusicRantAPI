"""Redis/Valkey key builders for the feed. One place so the workers, the feed service,
and tests never spell a key differently. Phase-2 keys (fan-out/affinity caches) are here
already so the write path and read path agree when that lands."""
from __future__ import annotations

# Global viral set (rebuilt by the Beat job) + its atomic build scratch key.
GLOBAL_HOT = "hot_posts:global"
GLOBAL_HOT_TMP = "hot_posts:global:tmp"


# Phase 1 - per-user feed serving + dedup state

def current_feed(user_id: int) -> str:
    """Ranked review-ids for this refresh, served a page at a time (LIST, short TTL)."""
    return f"user:{user_id}:current_feed"


def feed_version(user_id: int) -> str:
    """Monotonic token bumped each (re)generation, so a stale client cursor is detectable."""
    return f"user:{user_id}:feed_version"


def seen(user_id: int) -> str:
    """Capped sorted set of post-ids the user has already been served (ts-scored)."""
    return f"user:{user_id}:seen"


# Phase 1 - discovery caches

def artist_affinity(user_id: int) -> str:
    """Cache of the user's top artist affinities (ZSET), seeds the discovery bucket."""
    return f"user:{user_id}:artist_affinity"


def artist_hot_reviews(artist_id: int) -> str:
    """Top reviews of an artist's music (ZSET by popularity), the discovery leaf."""
    return f"artist:{artist_id}:hot_reviews"


def artist_hot_reviews_lock(artist_id: int) -> str:
    """Short lock so only one request rebuilds an artist's hot-reviews cache on a miss."""
    return f"lock:artisthot:{artist_id}"


# Phase 2 - fan-out-on-write (placeholders so the write path can target them early)

def primary(user_id: int) -> str:
    return f"feed:{user_id}:primary"


def network_likes(user_id: int) -> str:
    return f"feed:{user_id}:network_likes"


def affinity_scores(user_id: int) -> str:
    return f"user:{user_id}:affinity_scores"


def fans(user_id: int) -> str:
    return f"user:{user_id}:fans"


def active(user_id: int) -> str:
    return f"user:{user_id}:active"
