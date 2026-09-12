"""CloudFront cookie signing for DM media."""
import base64
import json

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.core.config import settings
from app.integrations import cf_signing


@pytest.fixture
def signing(monkeypatch):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM,
                            serialization.PrivateFormat.TraditionalOpenSSL,
                            serialization.NoEncryption()).decode()
    monkeypatch.setattr(settings, "MEDIA_SIGNING_PRIVATE_KEY", pem)
    monkeypatch.setattr(settings, "MEDIA_SIGNING_KEY_ID", "KTESTKEYID")
    monkeypatch.setattr(settings, "MEDIA_CDN_DOMAIN", "media.musicrant.app")
    monkeypatch.setattr(cf_signing, "_private_key", None)
    return key.public_key()


def _decode(value: str) -> bytes:
    return base64.b64decode(value.replace("-", "+").replace("_", "=").replace("~", "/"))


def test_cookies_carry_policy_signature_and_key_id(signing):
    cookies = cf_signing.signed_cookies()
    assert set(cookies) == {"CloudFront-Policy", "CloudFront-Signature", "CloudFront-Key-Pair-Id"}
    assert cookies["CloudFront-Key-Pair-Id"] == "KTESTKEYID"


def test_the_policy_covers_every_dm_asset_and_expires(signing):
    cookies = cf_signing.signed_cookies(expires_in=3600)
    policy = json.loads(_decode(cookies["CloudFront-Policy"]))
    statement = policy["Statement"][0]
    # Every DM object, not one conversation: forwarding reuses an asset across conversations.
    assert statement["Resource"] == "https://media.musicrant.app/dm/*"
    assert statement["Condition"]["DateLessThan"]["AWS:EpochTime"] > 0


def test_the_signature_verifies_against_the_public_key(signing):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding

    cookies = cf_signing.signed_cookies()
    policy = _decode(cookies["CloudFront-Policy"])
    signature = _decode(cookies["CloudFront-Signature"])
    signing.verify(signature, policy, padding.PKCS1v15(), hashes.SHA1())  # raises if bad


def test_cookie_values_avoid_characters_that_break_a_cookie(signing):
    cookies = cf_signing.signed_cookies()
    for name, value in cookies.items():
        assert not set("+=/") & set(value), name


def test_unconfigured_signing_refuses_rather_than_minting_garbage(monkeypatch):
    monkeypatch.setattr(settings, "MEDIA_SIGNING_PRIVATE_KEY", "")
    monkeypatch.setattr(settings, "MEDIA_SIGNING_KEY_ID", "")
    assert cf_signing.configured() is False
    with pytest.raises(RuntimeError):
        cf_signing.signed_cookies()
