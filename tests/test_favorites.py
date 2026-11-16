"""Profile favourites: known categories only, ten per category, order is the ranking."""
import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.schemas.common import OrderingObject
from app.services import favorites


def test_unknown_categories_are_refused():
    for bad in ["users", "event_series", "reviews", ""]:
        with pytest.raises(HTTPException) as e:
            favorites.clean_ids(bad, [1])
        assert e.value.status_code == 404


def test_repeats_collapse_and_order_is_kept():
    assert favorites.clean_ids("songs", [5, 3, 5, 9, 3]) == [5, 3, 9]


def test_at_most_ten_per_category():
    assert len(favorites.clean_ids("artists", list(range(10)))) == 10
    with pytest.raises(HTTPException) as e:
        favorites.clean_ids("artists", list(range(11)))
    assert e.value.status_code == 422


def test_categories_come_out_in_display_order_ranked_and_without_dead_objects():
    rows = [
        SimpleNamespace(content_type="songs", object_id=7),
        SimpleNamespace(content_type="songs", object_id=8),  # gone from the catalog
        SimpleNamespace(content_type="songs", object_id=9),
        SimpleNamespace(content_type="artists", object_id=1),
        SimpleNamespace(content_type="events", object_id=4),  # gone, so no events category
    ]
    resolved = {
        ("songs", 7): OrderingObject(title="a"), ("songs", 9): OrderingObject(title="c"),
        ("artists", 1): OrderingObject(title="x"),
    }
    cats = favorites._categories(rows, resolved)
    assert [c.content_type for c in cats] == ["artists", "songs"]
    assert [(i.object_id, i.rank) for i in cats[1].items] == [(7, 1), (9, 2)]


def test_a_missing_object_fails_the_whole_write(monkeypatch):
    async def resolve(_db, rows):
        return {("projects", 1): OrderingObject(title="real")}
    monkeypatch.setattr(favorites, "resolve_orderings", resolve)

    class DB:
        wrote = False
        async def execute(self, *_a, **_k):
            DB.wrote = True
        def add_all(self, _rows):
            DB.wrote = True
        async def commit(self):
            DB.wrote = True

    with pytest.raises(HTTPException) as e:
        asyncio.run(favorites.set_favorites(DB(), 1, "projects", [1, 2]))
    assert e.value.status_code == 404
    assert DB.wrote is False
