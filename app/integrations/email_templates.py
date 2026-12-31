"""Branded HTML email templates: table layout + inline styles for client safety.

A shared _shell wraps every message; templates supply the body. Nothing is loaded from the
web: a remote image or font would tell its host the reader's IP address and that they opened
the email. The header image travels inside the message (see email.py) and the text uses the
reader's own system fonts.
"""
from __future__ import annotations

from datetime import datetime, timezone
from html import escape

BRAND_NAME = "MusicRANT"
EMAIL_HEADER_CID = "musicrant-header"   # the inline image attached by email.py

# Palette
_ACCENT = "#58ACC1"          # the code, and behind the header image
_PAGE_BG = "#f4f4f7"
_CARD_BG = "#ffffff"
_TEXT = "#2d2d3a"
_MUTED = "#8a8a9a"
_CODE_BG = "#eaf4f8"         # light tint of the accent

_FONT = "-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"


def _header() -> str:
    # The wordmark is part of the image. If a mail app hides images, the alt text shows in
    # white on the brand color instead.
    return (
        f'<tr><td style="padding:0;background-color:{_ACCENT};">'
        f'<img src="cid:{EMAIL_HEADER_CID}" alt="{BRAND_NAME}" width="600" '
        'style="display:block;width:100%;max-width:600px;height:auto;border:0;'
        f'color:#ffffff;font-family:{_FONT};font-size:28px;font-weight:800;"></td></tr>'
    )


def _shell(body_html: str, preheader: str = "") -> str:
    """Wrap a body fragment in the responsive, client-safe email shell."""
    year = datetime.now(timezone.utc).year
    return f"""\
<!DOCTYPE html>
<html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="x-apple-disable-message-reformatting">
<style>body{{margin:0;padding:0;}}</style>
</head>
<body style="margin:0;padding:0;background:{_PAGE_BG};">
<div style="display:none;max-height:0;overflow:hidden;opacity:0;">{preheader}</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:{_PAGE_BG};padding:24px 0;">
<tr><td align="center">
<table role="presentation" width="600" cellpadding="0" cellspacing="0" style="max-width:600px;width:100%;background:{_CARD_BG};border-radius:12px;overflow:hidden;font-family:{_FONT};">
{_header()}
<tr><td style="padding:32px;color:{_TEXT};font-size:16px;line-height:1.5;font-family:{_FONT};">
{body_html}
</td></tr>
<tr><td style="padding:20px 32px;background:#fafafb;border-top:1px solid #eeeeee;color:{_MUTED};font-size:12px;line-height:1.5;font-family:{_FONT};">
You're receiving this because this address was used on {BRAND_NAME}.<br>
&copy; {year} {BRAND_NAME}.
</td></tr>
</table>
</td></tr></table>
</body></html>"""


def verification_email(code: str, minutes: int) -> tuple[str, str, str]:
    """Return (subject, html, text) for the signup verification code."""
    subject = f"{code} is your {BRAND_NAME} verification code"
    body = f"""\
<h1 style="margin:0 0 12px;font-family:{_FONT};font-size:24px;font-weight:800;color:{_TEXT};">Confirm your email</h1>
<p style="margin:0 0 24px;color:{_MUTED};font-family:{_FONT};">Enter this code in the app to finish creating your account.</p>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>
<td align="center" style="background:{_CODE_BG};border-radius:10px;padding:18px 0;">
<span style="font-family:{_FONT};font-size:40px;font-weight:800;letter-spacing:10px;color:{_ACCENT};">{code}</span>
</td></tr></table>
<p style="margin:24px 0 0;color:{_MUTED};font-size:14px;font-family:{_FONT};">This code expires in {minutes} minutes. Someone entered this address while creating a {BRAND_NAME} account &mdash; if that wasn't you, just ignore this email and nothing else will happen.</p>"""
    text = (
        f"Your {BRAND_NAME} verification code is {code}. It expires in {minutes} minutes. "
        f"Someone entered this address while creating a {BRAND_NAME} account; if that wasn't "
        f"you, ignore this email and nothing else will happen."
    )
    return subject, _shell(body, preheader=f"Your code is {code}"), text


def trial_ending_email(days_left: int) -> tuple[str, str, str]:
    """Return (subject, html, text) for a DEAFENING free-trial expiry reminder."""
    when = "tomorrow" if days_left == 1 else f"in {days_left} days"
    subject = f"Your {BRAND_NAME} free trial ends {when}"
    body = f"""\
<h1 style="margin:0 0 12px;font-family:{_FONT};font-size:24px;font-weight:800;color:{_TEXT};">Your free trial ends {when}</h1>
<p style="margin:0 0 20px;color:{_TEXT};font-family:{_FONT};">Your DEAFENING trial is almost over. Keep your premium features &mdash; detailed category ratings, profile customization, no ads, and your badge &mdash; by staying subscribed.</p>
<p style="margin:0;color:{_MUTED};font-size:14px;font-family:{_FONT};">If you'd rather not continue, you can cancel anytime in your App Store or Google Play subscription settings before the trial ends.</p>"""
    text = (
        f"Your {BRAND_NAME} DEAFENING free trial ends {when}. Stay subscribed to keep your premium "
        f"features, or cancel before then in your App Store / Google Play subscription settings."
    )
    return subject, _shell(body, preheader=f"Your free trial ends {when}"), text


def staff_alert_email(title: str, detail: str) -> tuple[str, str, str]:
    """Return (subject, html, text) for an alert to staff (the app's own notice can be missed)."""
    subject = f"{BRAND_NAME} staff: {title}"
    body = f"""\
<h1 style="margin:0 0 12px;font-family:{_FONT};font-size:24px;font-weight:800;color:{_TEXT};">{escape(title)}</h1>
<p style="margin:0 0 20px;color:{_TEXT};font-family:{_FONT};">{escape(detail)}</p>
<p style="margin:0;color:{_MUTED};font-size:14px;font-family:{_FONT};">Open the app's Admin section, then Contributors, to review it.</p>"""
    text = f"{title}\n\n{detail}\n\nOpen the app's Admin section, then Contributors, to review it."
    return subject, _shell(body, preheader=title), text


def security_alert_email(title: str, detail: str) -> tuple[str, str, str]:
    """Return (subject, html, text) for a security-alert notification."""
    subject = f"{BRAND_NAME} security alert: {title}"
    body = f"""\
<h1 style="margin:0 0 12px;font-family:{_FONT};font-size:24px;font-weight:800;color:{_TEXT};">{escape(title)}</h1>
<p style="margin:0 0 20px;color:{_TEXT};font-family:{_FONT};">{escape(detail)}</p>
<p style="margin:0;color:{_MUTED};font-size:14px;font-family:{_FONT};">If this was you, no action is needed. If it wasn't, reset your password immediately and contact support — your account may be compromised.</p>"""
    text = f"{title}\n\n{detail}\n\nIf this wasn't you, reset your password immediately."
    return subject, _shell(body, preheader=title), text
