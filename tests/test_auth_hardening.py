"""Linking a provider login must not leave a stranger's password on the account, and a
slow socket must not be able to buffer without bound."""
import asyncio
from types import SimpleNamespace

from app.api.auth import _link_provider
from app.integrations.social_auth import SocialIdentity
from app.ws import Connection, _OUTBOX_MAX, _authenticate
from app.core.security import create_access_token, create_refresh_token


def _identity():
    return SocialIdentity(provider="google", sub="g-1", email="a@b.co", email_verified=True, name=None)


def test_linking_onto_an_unverified_account_drops_its_password():
    user = SimpleNamespace(is_verified=False, hashed_password="set-by-a-stranger", google_sub=None)
    _link_provider(user, _identity())
    assert user.google_sub == "g-1" and user.is_verified and user.hashed_password is None


def test_linking_onto_a_verified_account_keeps_its_password():
    user = SimpleNamespace(is_verified=True, hashed_password="the-owners", google_sub=None)
    _link_provider(user, _identity())
    assert user.google_sub == "g-1" and user.hashed_password == "the-owners"


def test_a_full_outbox_closes_the_socket_instead_of_growing():
    closed = []

    class WS:
        async def close(self, code=1000):
            closed.append(code)

    async def run():
        conn = Connection(WS())  # writer never started: nothing drains
        assert all(conn.offer({"n": i}) for i in range(_OUTBOX_MAX))
        assert conn.offer({"n": "overflow"}) is False
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    asyncio.run(run())
    assert closed == [1011]


def test_socket_auth_takes_access_tokens_only_and_reports_expiry():
    uid, exp, _ = _authenticate(create_access_token(7))
    assert uid == 7 and exp > 0
    assert _authenticate(create_refresh_token(7)[0]) is None
    assert _authenticate("garbage") is None and _authenticate(None) is None


def test_only_real_provider_hosts_pass_as_a_gif():
    import pytest
    from app.utils.links import require_gif_url

    for good in ("https://media2.giphy.com/media/abc/giphy.gif?cid=1", "https://giphy.com/x.gif",
                 "https://static.klipy.com/ii/ab/14/af/x.webp", "https://static2.klipy.com/ii/x.mp4"):
        assert require_gif_url(good) == good
    for bad in (
        "https://evil.example/x.gif", "http://media.giphy.com/x.gif",
        "https://evil.example?.giphy.com", "https://evil.example#.giphy.com",
        "https://media.giphy.com@evil.example/x.gif", "https://evilgiphy.com/x.gif",
        "https://klipy.com/gifs/x", "https://static.klipy.com.evil.io/x.webp", "https://static.klipy.com:8443/x",
        "http://static.klipy.com/x.webp", "https://static.klipy.com:notaport/x",
        "javascript:alert(1)", "https://evil.example\\@media.giphy.com/x",
    ):
        with pytest.raises(ValueError):
            require_gif_url(bad)


def test_upload_tokens_are_held_to_the_shapes_we_issue():
    import pytest
    from fastapi import HTTPException
    from app.services.media_uploads import check_token

    check_token("AbC_def-1234567890xyz")
    check_token("sha:" + "a" * 64)
    for bad in ("", "../7/x", "a/b", "sha:xyz", "x" * 65, "tok en"):
        with pytest.raises(HTTPException):
            check_token(bad)


def test_a_private_message_image_cannot_be_reused_on_a_public_surface():
    import pytest
    from fastapi import HTTPException
    from app.services import media_uploads

    with pytest.raises(HTTPException) as e:
        asyncio.run(media_uploads.confirm(
            role="post", prefix="posts/1/x", user_id=1, token="sha:" + "a" * 64, current_url=None))
    assert e.value.status_code == 400


def test_a_design_may_only_use_its_owners_uploads(monkeypatch):
    import pytest
    from fastapi import HTTPException
    from app.services import profile_design

    monkeypatch.setattr(profile_design.settings, "MEDIA_CDN_DOMAIN", "media.musicrant.app")
    ok = {"bg": "https://media.musicrant.app/users/5/design/tok/v1/w2048.webp"}
    assert profile_design.validate_design(ok, 5) is ok
    for url in ("https://media.musicrant.app/dm/9/tok/v1/w2048.webp",
                "https://media.musicrant.app/users/6/design/tok/v1/w2048.webp",
                "https://media.musicrant.app/users/5/../6/x.webp"):
        with pytest.raises(HTTPException):
            profile_design.validate_design({"bg": url}, 5)
