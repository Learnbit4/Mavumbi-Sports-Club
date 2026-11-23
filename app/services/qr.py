"""Rotating entry codes.

A QR carries  MVQ1.<ticket id>.<30-second window>.<HMAC of both, keyed with the ticket's own secret>.
The server mints a fresh one every ~30 s; the gate accepts one only if its window is within TOLERANCE steps of
'now'. A screenshot therefore dies in about a minute and a half, a forged code needs the ticket's secret, and the
ticket itself can be used once. (A live screen-share inside that window can still be relayed: single use and, for
supporters, the photo check at the gate are the answers to that.)
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import time

import segno

STEP = 30            # seconds per code
TOLERANCE = 2        # windows accepted either side of 'now' (up to ~90 s old)
PREFIX = "MVQ1"
_RX = re.compile(r"^MVQ1\.(\d{1,10})\.(\d{1,10})\.([A-Z2-7]{24})$")


def new_secret() -> str:
    return secrets.token_hex(32)


def _mac(secret: str, ticket_id: int, window: int) -> str:
    digest = hmac.new(secret.encode(), f"{ticket_id}.{window}".encode(), hashlib.sha256).digest()
    return base64.b32encode(digest[:15]).decode()          # 120 bits -> exactly 24 characters


def make_token(ticket_id: int, secret: str, now_ts: float | None = None) -> str:
    window = int((time.time() if now_ts is None else now_ts) // STEP)
    return f"{PREFIX}.{ticket_id}.{window}.{_mac(secret, ticket_id, window)}"


def parse(token: str):
    m = _RX.match((token or "").strip())
    return (int(m.group(1)), int(m.group(2)), m.group(3)) if m else None


def verify(token: str, secret: str, now_ts: float | None = None) -> bool:
    parsed = parse(token)
    if not parsed:
        return False
    ticket_id, window, mac = parsed
    now_window = int((time.time() if now_ts is None else now_ts) // STEP)
    if abs(now_window - window) > TOLERANCE:
        return False
    return hmac.compare_digest(mac, _mac(secret, ticket_id, window))


def seconds_left(now_ts: float | None = None) -> int:
    """Seconds until the window this code belongs to rolls over (when the page should fetch a new one)."""
    t = time.time() if now_ts is None else now_ts
    return int(STEP - (t % STEP))


def png_data_uri(token: str) -> str:
    return segno.make(token, error="m", micro=False).png_data_uri(scale=7, border=3)
