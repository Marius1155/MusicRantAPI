"""Unit tests for the artist-similarity math (pure functions, no DB).

Run with:  .venv/bin/pytest        (or just `pytest` with the venv active)

`pair_deltas` turns a night's new (user, artist) review edges into per-pair score
bumps; `jaccard` normalizes a raw co-review count by the two artists' reviewer
degrees so superstars don't look similar to everyone.
"""
from app.workers.similarity_tasks import jaccard, pair_deltas


# --- pair_deltas -----------------------------------------------------------

def test_pair_deltas_worked_example():
    # Ann (1001) newly reviewed Drake(1) + Future(2) today; she already had Taylor(3).
    # Bob (1002) newly reviewed Drake(1) today; he already had Future(2).
    new_by_user = {1001: {1, 2}, 1002: {1}}
    history = {1001: {1, 2, 3}, 1002: {1, 2}}

    deltas = pair_deltas(new_by_user, history)

    # Drake-Future bridged by both Ann and Bob -> 2; the others only by Ann -> 1.
    assert deltas[(1, 2)] == 2
    assert deltas[(1, 3)] == 1
    assert deltas[(2, 3)] == 1


def test_pair_deltas_is_symmetric():
    # Every pair must get the same bump in both stored directions.
    deltas = pair_deltas({1001: {1, 2}, 1002: {1}}, {1001: {1, 2, 3}, 1002: {1, 2}})

    seen = {tuple(sorted(k)) for k in deltas}
    for a, b in seen:
        assert deltas[(a, b)] == deltas[(b, a)]


def test_pair_deltas_no_new_edges_is_empty():
    # A quiet night (or only re-reviews of already-known artists) bumps nothing.
    assert pair_deltas({}, {}) == {}


def test_pair_deltas_counts_a_user_once_per_pair():
    # One user, two brand-new artists, nothing else in their history.
    # The single pair {1,2} must be counted once each direction, not doubled
    # just because both artists are new today.
    deltas = pair_deltas({1: {1, 2}}, {1: {1, 2}})

    assert deltas == {(1, 2): 1, (2, 1): 1}


def test_pair_deltas_bridges_new_artist_with_old_history():
    # Cross-day case: today's new artist (1) bridges with an artist (2) reviewed
    # earlier. Artist 2 is not new, so it creates no bridges on its own.
    deltas = pair_deltas({1: {1}}, {1: {1, 2}})

    assert deltas == {(1, 2): 1, (2, 1): 1}


def test_pair_deltas_skips_new_artist_missing_from_history():
    # Defensive: a "new" artist that somehow isn't in the user's history is ignored
    # rather than bridging against nothing.
    assert pair_deltas({1: {9}}, {1: {1, 2}}) == {}


# --- jaccard ---------------------------------------------------------------

def test_jaccard_value():
    # 8 shared reviewers, degrees 10 and 12 -> 8 / (10 + 12 - 8) = 8/14.
    assert jaccard(8, 10, 12) == 8 / 14


def test_jaccard_is_symmetric():
    assert jaccard(5, 30, 70) == jaccard(5, 70, 30)


def test_jaccard_zero_when_no_overlap():
    # No shared reviewers -> not similar, and never a divide-by-zero.
    assert jaccard(0, 10, 12) == 0.0
    assert jaccard(0, 0, 0) == 0.0


def test_jaccard_demotes_superstars_below_niche_pairs():
    # The whole point of normalizing: a niche pair that shares most of its small
    # audience must rank ABOVE a superstar pair with a far higher raw count.
    superstar = jaccard(count=50, deg_a=10_000, deg_b=8_000)   # huge count, tiny fraction
    niche = jaccard(count=8, deg_a=10, deg_b=12)               # small count, big fraction

    assert superstar < niche


def test_jaccard_ranks_partners_correctly():
    # Rank an artist's candidate partners (as the read query does) and check order.
    # deg_a is the subject artist's degree; each partner has (count, deg).
    deg_a = 12
    partners = {
        "superstar": (10, 50_000),   # everyone reviews them; weak signal
        "twin": (10, 13),            # almost the same crowd; strong signal
        "loose": (3, 40),
    }
    ranked = sorted(partners, key=lambda p: jaccard(partners[p][0], deg_a, partners[p][1]), reverse=True)

    assert ranked == ["twin", "loose", "superstar"]
