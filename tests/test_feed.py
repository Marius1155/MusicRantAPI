"""Feed unit tests: the pure ranking/scoring math and the Stage-3 decisions
(dedup-by-effective-original incl. reposts, hard filters, diversity, global-hot trim).

All pure - no DB or Redis - matching the lightweight style of the other suites. The
DB/Redis-bound pipeline (collect_candidates, generate_feed) is left for an integration run.
"""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.core.config import settings
from app.services import feed
from app.services.affinity import affinity_multiplier, decayed_score
from app.services.feed import Candidate
from app.services.popularity import hot_score, review_hot_score, review_term, weighted_interactions
from app.workers.feed_tasks import affinity_score, diversify_by_artist

NOW = datetime(2026, 6, 14, tzinfo=timezone.utc)


# Popularity (Reddit-hot)

def test_weighted_interactions_orders_comment_over_repost_over_like():
    like = weighted_interactions(1, 0, 0)
    repost = weighted_interactions(0, 1, 0)
    comment = weighted_interactions(0, 0, 1)
    assert like < repost < comment
    assert (like, repost, comment) == (1.0, 3.0, 4.0)


def test_hot_score_zero_engagement_is_just_the_time_term():
    assert hot_score(0, NOW) == review_term(NOW)


def test_hot_score_increases_with_engagement():
    assert hot_score(50, NOW) > hot_score(1, NOW)


def test_review_hot_score_reads_counts_and_date():
    r = SimpleNamespace(likes_count=10, reposts_count=2, comments_count=3, date_created=NOW)
    # weighted = 10 + 6 + 12 = 28
    assert review_hot_score(r) == hot_score(28, NOW)


# Discovery artist affinity

def test_affinity_score_handles_zero_catalog():
    # full 5-star coverage of a (floored) 1-item catalog -> the max, no divide-by-zero
    assert affinity_score(5.0, 1, 0, 0) == 1.0


def test_affinity_score_rises_with_rating_and_coverage():
    base = affinity_score(3.0, 2, 10, 0)
    assert affinity_score(5.0, 2, 10, 0) > base       # higher rating
    assert affinity_score(3.0, 6, 10, 0) > base       # more of the catalog reviewed


def test_affinity_score_decays_with_time():
    assert affinity_score(4.0, 3, 10, 365) < affinity_score(4.0, 3, 10, 0)


# User-to-user affinity: additive time-decay + squash

def test_decayed_score_halves_after_one_half_life():
    h = settings.AFFINITY_HALFLIFE_DAYS
    older = NOW - timedelta(days=h)
    assert decayed_score(8.0, older, NOW) == pytest.approx(4.0)


def test_decayed_score_no_decay_for_a_fresh_pair():
    assert decayed_score(4.0, NOW, NOW) == 4.0


def test_decayed_score_keeps_decaying_over_more_time():
    h = settings.AFFINITY_HALFLIFE_DAYS
    one = decayed_score(8.0, NOW - timedelta(days=h), NOW)
    two = decayed_score(8.0, NOW - timedelta(days=2 * h), NOW)
    assert two < one < 8.0


def test_affinity_multiplier_is_bounded_and_monotonic():
    assert affinity_multiplier(0.0) == 1.0
    # bounded in [1, 1+K], rising with the score
    assert affinity_multiplier(4.0) < affinity_multiplier(12.0)
    assert affinity_multiplier(1e9) < 1.0 + settings.AFFINITY_MULT_K + 1e-6
    assert affinity_multiplier(1e9) > 1.0 + settings.AFFINITY_MULT_K - 0.01


def test_affinity_multiplier_burst_beats_single_interaction():
    # 3 quick comments (score 12) lift content more than a single one (score 4)
    assert affinity_multiplier(12.0) > affinity_multiplier(4.0) > 1.0


# Ranking

def test_recency_is_one_at_zero_and_strictly_decreasing():
    assert feed.recency(0) == 1.0
    assert feed.recency(1) > feed.recency(10) > feed.recency(100)


def test_rank_score_is_the_product_of_factors():
    assert feed.rank_score(100.0, 0.5, 1.5, 0.8, 1.2) == 100.0 * 1.5 * 1.5 * 0.8 * 1.2


def test_content_boost_lifts_a_score():
    boosted = feed.rank_score(100.0, 0.0, 1.0, 1.0, settings.FEED_CONTENT_BOOST)
    plain = feed.rank_score(100.0, 0.0, 1.0, 1.0, 1.0)
    assert boosted > plain


# Global-hot diversity trim

def test_diversify_caps_per_artist_but_never_posts():
    rows = [(i, 100.0 - i) for i in range(1, 8)]
    # 1-5 share artist 10, 6 is a plain post (no artist), 7 is artist 20
    arts = {1: [10], 2: [10], 3: [10], 4: [10], 5: [10], 7: [20]}
    kept = [rid for rid, _ in diversify_by_artist(rows, arts, max_per_artist=3, size=10)]
    assert kept == [1, 2, 3, 6, 7]  # 4,5 dropped; the artist-less post survives


def test_diversify_respects_size():
    rows = [(i, 1.0) for i in range(1, 6)]
    assert len(diversify_by_artist(rows, {}, max_per_artist=3, size=2)) == 2


# Stage-3: dedup by effective original (reposts)

def _review(id, user, *, repost_of=None, deleted=False, content_type=None,
            parent_id=None, popularity=1.0, created=NOW, latest=True):
    return SimpleNamespace(
        id=id, user_id=user, repost_of_id=repost_of, is_deleted=deleted, is_latest=latest,
        content_type=content_type, parent_id=parent_id, popularity_score=popularity,
        date_created=created,
    )


def test_dedup_collapses_a_repost_and_the_original_to_one_keeping_first_bucket():
    original = _review(1, user=5)
    repost = _review(2, user=9, repost_of=1)
    rows = {1: original, 2: repost}
    raw = [(2, feed.IN_NETWORK), (1, feed.GLOBAL)]  # repost seen first (higher priority)
    out = feed.dedup_candidates(raw, rows, rows)
    assert len(out) == 1
    c = out[0]
    assert c.source == feed.IN_NETWORK          # the in-network repost won
    assert c.author_id == 9 and c.original_id == 1  # reposter is author; underlying content is the original


def test_dedup_in_network_beats_affinity_authored_for_a_followed_top_affinity_author():
    # someone you follow AND interact with is collected by both buckets; in-network wins
    post = _review(1, user=5)
    raw = [(1, feed.IN_NETWORK), (1, feed.AFFINITY_AUTHORED)]
    out = feed.dedup_candidates(raw, {1: post}, {1: post})
    assert len(out) == 1 and out[0].source == feed.IN_NETWORK


def test_affinity_authored_bucket_has_a_ranking_weight():
    assert feed._BUCKET_WEIGHT[feed.AFFINITY_AUTHORED]() == settings.FEED_BUCKET_WEIGHT_AFFINITY_AUTHORED


def test_dedup_drops_a_repost_whose_target_is_missing():
    repost = _review(2, user=9, repost_of=99)   # target 99 not hydrated
    out = feed.dedup_candidates([(2, feed.IN_NETWORK)], {2: repost}, {2: repost})
    assert out == []


# Stage-3: hard filters

def test_hard_filters_block_mute_seen_self_deleted():
    me = 1
    ok = Candidate(_review(10, user=5), _review(10, user=5), feed.GLOBAL)
    assert feed.passes_hard_filters(ok, set(), set(), set(), me)

    assert not feed.passes_hard_filters(ok, {5}, set(), set(), me)          # author blocked
    assert not feed.passes_hard_filters(ok, set(), {5}, set(), me)          # author muted
    assert feed.passes_hard_filters(ok, set(), set(), {"10"}, me)           # seen posts are no longer filtered
    deleted = Candidate(_review(11, user=5, deleted=True), _review(11, user=5, deleted=True), feed.GLOBAL)
    assert not feed.passes_hard_filters(deleted, set(), set(), set(), me)
    mine = Candidate(_review(12, user=me), _review(12, user=me), feed.GLOBAL)
    assert not feed.passes_hard_filters(mine, set(), set(), set(), me)
    old = _review(13, user=5, content_type="projects", latest=False)
    assert not feed.passes_hard_filters(Candidate(old, old, feed.GLOBAL), set(), set(), set(), me)


def test_hard_filters_block_via_original_author_of_a_repost():
    # a repost by someone fine (9), but the original author (5) is blocked -> hidden
    c = Candidate(_review(2, user=9, repost_of=1), _review(1, user=5), feed.IN_NETWORK)
    assert not feed.passes_hard_filters(c, {5}, set(), set(), 1)


# Stage-3: diversity (author + per-artist, a review counts for all its artists)

def test_select_diverse_caps_author_and_artist():
    # 5 reviews by distinct authors, all of artist 10 -> artist cap (5) lets all 5 through
    ranked = [Candidate(_review(i, user=i, content_type="projects"),
                        _review(i, user=i, content_type="projects"), feed.DISCOVERY)
              for i in range(1, 7)]
    artists = {i: [10] for i in range(1, 7)}
    kept = feed.select_diverse(ranked, artists)
    assert [c.original_id for c in kept] == [1, 2, 3, 4, 5]  # 6th dropped by FEED_MAX_PER_ARTIST=5


def test_select_diverse_caps_per_author():
    # one author posts 5 times (plain posts, no artist) -> capped at FEED_MAX_PER_AUTHOR
    ranked = [Candidate(_review(i, user=7), _review(i, user=7), feed.IN_NETWORK) for i in range(1, 6)]
    kept = feed.select_diverse(ranked, {})
    assert len(kept) == settings.FEED_MAX_PER_AUTHOR
