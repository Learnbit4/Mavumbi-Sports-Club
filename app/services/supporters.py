"""Club supporter accounts: register -> photo -> pay Ksh 1,200 -> staff confirm -> ID + a season seat.

Web-facing functions take a supporter; staff functions take a signed-in staff user id and check permission here.
Functions that must record a failure (login) return a result instead of raising, so the failure is committed.
"""
from __future__ import annotations

import hashlib
import re
import secrets
from datetime import date, datetime, timedelta

import bcrypt
from sqlalchemy import select

from .. import rules
from ..errors import NotFound, ValidationError
from ..models import (Seat, SeasonSeat, Supporter, SupporterPayment, SupporterPhoto, SupporterSession, WebOrder)
from . import audit, auth, imaging, ledger, seating
from .timeutil import iso_z, nairobi_today, to_local, utcnow

SESSION_DAYS = 14
MAX_FAILS = 5
LOCK_MINUTES = 15
MPESA_CODE = re.compile(r"^[A-Z0-9]{10}$")
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_DUMMY_HASH = bcrypt.hashpw(b"not-a-real-password", bcrypt.gensalt(rounds=4)).decode()


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def perk_active(supporter: Supporter | None, event_date: date) -> bool:
    """Supporter perks (season seat, supporter VIP price, transfers) apply to matches in the paid season."""
    return bool(supporter and supporter.status == "active" and supporter.season == rules.season_for(event_date))


def season_seat(session, supporter: Supporter) -> Seat | None:
    if supporter.season is None:
        return None
    return session.scalars(select(Seat).join(SeasonSeat, SeasonSeat.seat_id == Seat.id)
                           .where(SeasonSeat.supporter_id == supporter.id, SeasonSeat.season == supporter.season)).first()


def latest_payment(session, supporter_id: int) -> SupporterPayment | None:
    return session.scalars(select(SupporterPayment).where(SupporterPayment.supporter_id == supporter_id)
                           .order_by(SupporterPayment.id.desc()).limit(1)).first()


# ------------------------------------------------------------------ account
def register(session, name: str, phone: str, password: str, email: str | None = None, adult: bool = False,
             now: datetime | None = None) -> Supporter:
    now = now or utcnow()
    name = (name or "").strip()
    if not 2 <= len(name) <= 80:
        raise ValidationError("Please enter your full name")
    try:
        canon = rules.normalize_phone(phone)
    except ValueError as e:
        raise ValidationError(str(e)) from None
    email = (email or "").strip() or None
    if email and (len(email) > 120 or not EMAIL.match(email)):
        raise ValidationError("That email address does not look right")
    if not adult:
        raise ValidationError("Supporter accounts are for people aged 18 or over. "
                              "Please ask a parent or guardian to register")
    if len(password or "") > 72:
        raise ValidationError("Password is too long (maximum 72 characters)")
    pw_hash = auth.hash_password(password or "")          # also enforces the 8-character minimum
    if session.scalar(select(Supporter.id).where(Supporter.phone == canon)):
        raise ValidationError("An account already exists for that phone number. Please log in")
    s = Supporter(full_name=name, phone=canon, email=email, password_hash=pw_hash, status="registered",
                  adult_confirmed_at=now, created_at=now)
    session.add(s)
    session.flush()
    session.add(SupporterPayment(supporter_id=s.id, season=rules.season_for(nairobi_today(now)),
                                 amount=rules.SUPPORTER_FEE, status="pending", created_at=now))
    audit.log(session, None, "supporter_registered", f"#{s.id}")
    session.flush()
    return s


def login(session, phone: str, password: str, now: datetime | None = None):
    """Returns (supporter, session token, csrf token) or None. Never raises on a bad password so that the
    failed-attempt counter is committed. Five failures lock the account for 15 minutes."""
    now = now or utcnow()
    try:
        canon = rules.normalize_phone(phone)
    except ValueError:
        bcrypt.checkpw(b"x", _DUMMY_HASH.encode())
        return None
    s = session.scalar(select(Supporter).where(Supporter.phone == canon).with_for_update())
    pw_ok = bcrypt.checkpw((password or "").encode()[:72], (s.password_hash if s else _DUMMY_HASH).encode())
    if s is None or (s.locked_until and s.locked_until > now):
        return None
    if not pw_ok:
        s.failed_logins += 1
        if s.failed_logins >= MAX_FAILS:
            s.locked_until, s.failed_logins = now + timedelta(minutes=LOCK_MINUTES), 0
        audit.log(session, None, "supporter_login_failed", f"#{s.id}")
        session.flush()
        return None
    s.failed_logins, s.locked_until = 0, None
    for old in session.scalars(select(SupporterSession).where(SupporterSession.supporter_id == s.id,
                                                              SupporterSession.expires_at <= now)):
        session.delete(old)
    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
    session.add(SupporterSession(supporter_id=s.id, token_hash=_sha(token), csrf_token=csrf, created_at=now,
                                 expires_at=now + timedelta(days=SESSION_DAYS)))
    session.flush()
    return s, token, csrf


def get_session(session, token: str | None, now: datetime | None = None):
    if not token:
        return None
    now = now or utcnow()
    row = session.scalar(select(SupporterSession).where(SupporterSession.token_hash == _sha(token)))
    if row is None or row.expires_at <= now:
        return None
    s = session.get(Supporter, row.supporter_id)
    return (s, row) if s else None


def logout(session, token: str | None) -> None:
    if token:
        row = session.scalar(select(SupporterSession).where(SupporterSession.token_hash == _sha(token)))
        if row:
            session.delete(row)


# ------------------------------------------------------------------ photo and fee
def upload_photo(session, supporter_id: int, raw: bytes, now: datetime | None = None) -> SupporterPhoto:
    now = now or utcnow()
    s = session.get(Supporter, supporter_id)
    if s is None:
        raise NotFound("Account not found")
    if s.status == "suspended":
        raise ValidationError("This account is suspended. Please contact the club")
    cur = session.get(SupporterPhoto, supporter_id)
    if cur is not None and cur.status == "approved":
        raise ValidationError("Your photo has already been approved. Contact the club if you need to change it")
    jpeg = imaging.process_photo(raw)
    if cur is None:
        cur = SupporterPhoto(supporter_id=supporter_id, jpeg=jpeg, status="pending", uploaded_at=now)
        session.add(cur)
    else:
        cur.jpeg, cur.status, cur.note, cur.uploaded_at, cur.reviewed_by, cur.reviewed_at = jpeg, "pending", None, now, None, None
    session.flush()
    return cur


def photo_jpeg(session, supporter_id: int) -> bytes | None:
    p = session.get(SupporterPhoto, supporter_id)
    return None if p is None else bytes(p.jpeg)


def submit_payment(session, supporter_id: int, mpesa_code: str, now: datetime | None = None) -> SupporterPayment:
    now = now or utcnow()
    s = session.get(Supporter, supporter_id)
    if s is None:
        raise NotFound("Account not found")
    if s.status == "active":
        raise ValidationError("Your supporter membership is already active")
    if s.status == "suspended":
        raise ValidationError("This account is suspended. Please contact the club")
    if session.get(SupporterPhoto, supporter_id) is None:
        raise ValidationError("Please upload your photo first")
    pay = latest_payment(session, supporter_id)
    if pay is None or pay.status == "confirmed":
        raise ValidationError("There is no membership payment to submit")
    if pay.status == "submitted":
        raise ValidationError("We already have your payment code and will confirm it shortly")
    code = (mpesa_code or "").strip().upper()
    if not MPESA_CODE.match(code):
        raise ValidationError("An M-Pesa code is 10 letters and numbers, like QJK1A2B3C4")
    if session.scalar(select(SupporterPayment.id).where(SupporterPayment.mpesa_code == code)) or \
            session.scalar(select(WebOrder.id).where(WebOrder.mpesa_code == code)):
        raise ValidationError("That M-Pesa code has already been used")
    pay.mpesa_code, pay.status, pay.submitted_at = code, "submitted", now
    session.flush()
    return pay


def progress(session, s: Supporter, now: datetime | None = None) -> dict:
    photo, pay = session.get(SupporterPhoto, s.id), latest_payment(session, s.id)
    seat = season_seat(session, s)
    return {"name": s.full_name, "phone": s.phone, "status": s.status, "supporter_no": s.supporter_no, "season": s.season,
            "photo": photo.status if photo else "none", "photo_note": photo.note if photo else None,
            "payment": pay.status if pay else "none", "fee": str(rules.money(rules.SUPPORTER_FEE)),
            "fee_season": pay.season if pay else None, "seat": seating.seat_label(seat) if seat else None,
            "id_card_ready": s.status == "active" and seat is not None}


# ------------------------------------------------------------------ staff
def review_queue(session, view: str = "awaiting") -> list[dict]:
    rows = []
    for s in session.scalars(select(Supporter).order_by(Supporter.created_at.desc())):
        photo, pay, seat = session.get(SupporterPhoto, s.id), latest_payment(session, s.id), season_seat(session, s)
        if view == "awaiting" and not (s.status == "registered" and pay and pay.status == "submitted"):
            continue
        if view == "active" and s.status != "active":
            continue
        rows.append({"id": s.id, "name": s.full_name, "phone": s.phone, "status": s.status, "no": s.supporter_no,
                     "photo": photo.status if photo else "none", "mpesa": pay.mpesa_code if pay else None,
                     "payment": pay.status if pay else "none", "registered": to_local(s.created_at),
                     "seat": seating.seat_label(seat) if seat else ""})
    return rows


def approve_and_activate(session, supporter_id: int, amount_received, user_id, now: datetime | None = None) -> Supporter:
    """Staff verified the M-Pesa payment and the photo. Issues the supporter number and a season seat."""
    now = now or utcnow()
    auth.require_staff(session, user_id, "web")
    s = session.scalar(select(Supporter).where(Supporter.id == supporter_id).with_for_update())
    if s is None:
        raise NotFound("Supporter not found")
    if s.status == "active":
        raise ValidationError("Already active")
    if s.status == "suspended":
        raise ValidationError("Account is suspended")
    photo, pay = session.get(SupporterPhoto, supporter_id), latest_payment(session, supporter_id)
    if photo is None or photo.status == "rejected":
        raise ValidationError("There is no acceptable photo on file. Reject the photo or wait for a new one")
    if pay is None or pay.status != "submitted":
        raise ValidationError("The supporter has not submitted an M-Pesa code yet")
    if rules.money(amount_received) != pay.amount:
        raise ValidationError(f"Amount received ({rules.money(amount_received):,.2f}) does not match the "
                              f"registration fee ({pay.amount:,.2f})")
    seat = seating.free_supporter_seat(session, pay.season)
    if seat is None:
        raise ValidationError(f"No season seats are left for {pay.season}. Add seating, or refund this supporter")
    session.add(SeasonSeat(supporter_id=s.id, seat_id=seat.id, season=pay.season))
    s.status, s.supporter_no, s.season = "active", f"SUP-{s.id:06d}", pay.season
    s.activated_at, s.activated_by = now, user_id
    photo.status, photo.reviewed_by, photo.reviewed_at = "approved", user_id, now
    pay.status, pay.confirmed_by, pay.confirmed_at = "confirmed", user_id, now
    ledger.post(session, "IN", "supporter_fee", pay.amount, f"Supporter fee {s.supporter_no}", "supporter_payment", pay.id,
                entry_date=nairobi_today(now), user_id=user_id)
    audit.log(session, user_id, "supporter_activated", f"{s.supporter_no} seat {seating.seat_label(seat)}")
    session.flush()
    return s


def reject_photo(session, supporter_id: int, reason: str, user_id, now: datetime | None = None) -> SupporterPhoto:
    now = now or utcnow()
    auth.require_staff(session, user_id, "web")
    photo = session.get(SupporterPhoto, supporter_id)
    if photo is None:
        raise NotFound("No photo on file")
    if photo.status == "approved":
        raise ValidationError("That photo was already approved")
    if not (reason or "").strip():
        raise ValidationError("Give the supporter a reason, e.g. 'Face not clearly visible'")
    photo.status, photo.note, photo.reviewed_by, photo.reviewed_at = "rejected", reason.strip()[:120], user_id, now
    audit.log(session, user_id, "supporter_photo_rejected", f"#{supporter_id} {reason}")
    return photo


def set_suspended(session, supporter_id: int, suspended: bool, user_id) -> Supporter:
    auth.require_staff(session, user_id, "finance")
    s = session.get(Supporter, supporter_id)
    if s is None:
        raise NotFound("Supporter not found")
    if suspended:
        s.status = "suspended"
        for row in session.scalars(select(SupporterSession).where(SupporterSession.supporter_id == s.id)):
            session.delete(row)
    elif s.status == "suspended":
        s.status = "active" if s.supporter_no else "registered"
    audit.log(session, user_id, "supporter_suspended" if suspended else "supporter_reinstated", f"#{supporter_id}")
    return s


def reassign_seat(session, supporter_id: int, seat_id: int, user_id) -> SeasonSeat:
    auth.require_staff(session, user_id, "finance")
    s = session.get(Supporter, supporter_id)
    if s is None or s.status != "active":
        raise ValidationError("Only active supporters have a season seat")
    seat = session.get(Seat, seat_id)
    if seat is None or seat.tier != "supporter":
        raise ValidationError("Choose a seat from the supporters' seating")
    if session.scalar(select(SeasonSeat.id).where(SeasonSeat.seat_id == seat_id, SeasonSeat.season == s.season)):
        raise ValidationError("That seat already belongs to another supporter this season")
    row = session.scalar(select(SeasonSeat).where(SeasonSeat.supporter_id == s.id, SeasonSeat.season == s.season))
    row.seat_id = seat_id
    audit.log(session, user_id, "supporter_seat_changed", f"#{supporter_id} -> {seating.seat_label(seat)}")
    session.flush()
    return row


def admin_reset_password(session, supporter_id: int, user_id) -> str:
    """Returns a temporary password for staff to read out. Ends all of the supporter's sessions."""
    auth.require_staff(session, user_id, "web")
    s = session.get(Supporter, supporter_id)
    if s is None:
        raise NotFound("Supporter not found")
    temp = "".join(secrets.choice("ABCDEFGHJKMNPQRSTUVWXYZ23456789") for _ in range(10))
    s.password_hash, s.failed_logins, s.locked_until = auth.hash_password(temp), 0, None
    for row in session.scalars(select(SupporterSession).where(SupporterSession.supporter_id == s.id)):
        session.delete(row)
    audit.log(session, user_id, "supporter_password_reset", f"#{supporter_id}")
    return temp


def id_card_png(session, supporter_id: int, club_name: str = "Mavumbi Sports Club") -> bytes:
    s = session.get(Supporter, supporter_id)
    if s is None:
        raise NotFound("Supporter not found")
    seat, photo = season_seat(session, s), photo_jpeg(session, supporter_id)
    if s.status != "active" or seat is None or photo is None:
        raise ValidationError("Your ID card is issued once your registration fee is confirmed")
    return imaging.render_id_card(club_name, s.supporter_no, s.full_name, s.season, seating.seat_label(seat), photo,
                                  (s.activated_at or s.created_at).strftime("%B %Y"))
