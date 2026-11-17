"""WebSocket handshake token: header first, legacy `?token=` second."""
from types import SimpleNamespace

from app.ws import _handshake_token


def _ws(headers=None, query=None):
    return SimpleNamespace(headers=headers or {}, query_params=query or {})


def test_bearer_header_is_used():
    assert _handshake_token(_ws({"authorization": "Bearer abc.def"})) == "abc.def"


def test_header_wins_over_query():
    assert _handshake_token(_ws({"authorization": "bearer hdr"}, {"token": "qry"})) == "hdr"


def test_legacy_query_still_works():
    assert _handshake_token(_ws(query={"token": "qry"})) == "qry"


def test_non_bearer_or_empty_header_falls_back():
    assert _handshake_token(_ws({"authorization": "Basic xyz"}, {"token": "q"})) == "q"
    assert _handshake_token(_ws({"authorization": "Bearer  "})) is None
    assert _handshake_token(_ws()) is None
