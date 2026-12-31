"""Emails carry everything they show: a remote image or font leaks the reader's IP address."""
import asyncio
import base64

import pytest

from app.integrations import email as mail
from app.integrations import email_templates as t

MESSAGES = [
    t.verification_email("123456", 10),
    t.trial_ending_email(2),
    t.staff_alert_email("Title", "Detail"),
    t.security_alert_email("Title", "Detail"),
]


@pytest.mark.parametrize("message", MESSAGES, ids=["code", "trial", "staff", "security"])
def test_nothing_is_loaded_from_the_web(message):
    html = message[1].lower()
    assert "http://" not in html and "https://" not in html
    assert "@import" not in html and "url(" not in html
    assert html.count(f'src="cid:{t.EMAIL_HEADER_CID}"') == html.count("src=") == 1


@pytest.mark.parametrize("provider", ["resend", "sendgrid"])
def test_the_header_image_is_attached(monkeypatch, provider):
    sent = {}

    class Client:
        def __init__(self, **_): ...
        async def __aenter__(self): return self
        async def __aexit__(self, *_): ...

        async def post(self, url, json, headers):
            sent.update(json)
            return type("Response", (), {"is_success": True})()

    monkeypatch.setattr(mail.httpx, "AsyncClient", Client)
    monkeypatch.setattr(mail.settings, "EMAIL_PROVIDER", provider)
    monkeypatch.setattr(mail.settings, f"{provider.upper()}_API_KEY", "test")
    asyncio.run(mail.send_verification_email("someone@example.com", "123456"))

    (image,) = sent["attachments"]
    assert image["content_id"] == t.EMAIL_HEADER_CID
    assert base64.b64decode(image["content"]).startswith(b"\xff\xd8")  # a real JPEG
