"""Tickets once issued: who holds them, the rotating entry QR, supporter-to-friend transfers, and the gate scan."""
from __future__ import annotations

import hashlib
import re
import secrets
from datetime import datetime, timedelta

from sqlalchemy import select

from .. import rules
from ..errors import NotFound, ValidationError
from ..models import Event, Seat, Supporter, Ticket, TicketDetail, TicketTransfer, WebOrder
from . import audit, auth, qr, seating, supporters
from .timeutil import iso_z, nairobi_today, to_local, to_ts, utcnow

MAX_TRANSFERS = 2
TRANSFER_HOURS = 48
ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
MISS = "No ticket matches that code and phone number"


def _norm_code(code: str) -> str:
    return re.sub(r"[\s\-]", "", (code or "")).upper()


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def new_code(session, used: set[str] | None = None) -> str:
    used = used if used is not None else set()
    while True:
        code = "".join(secrets.choice(ALPHABET) for _ in range(10))
        if code not in used and session.scalar(select(Ticket.id).where(Ticket.code == code)) is None:
            used.add(code)
            return code


def ensure_detail(session, ticket: Ticket) -> TicketDetail:
    """Tickets issued before supporters existed have no detail row: create one from the order."""
    det = session.get(TicketDetail, ticket.id)
    if det is None:
        order = session.get(WebOrder, ticket.order_id)
        det = TicketDetail(ticket_id=ticket.id, tier="general", holder_name=order.customer_name,
                           holder_phone=order.phone, qr_secret=qr.new_secret())
        session.add(det)
        session.flush()
    return det


def ticket_info(session, t: Ticket, det: TicketDetail, now: datetime) -> dict:
    ev = session.get(Event, t.event_id)
    plan = seating.get_plan(session, ev.id)
    opens, closes = seating.qr_window(ev, plan)
    state = "used" if t.used_at else "locked" if now < opens else "closed" if now > closes else "open"
    seat = session.get(Seat, det.seat_id) if det.seat_id else None
    return {"code": t.code, "event": ev.title, "date": ev.event_date.isoformat(), "venue": ev.venue, "opponent": ev.opponent,
            "kickoff": to_local(seating.kickoff_utc(ev, plan)), "tier": det.tier,
            "seat": seating.seat_label(seat) if seat else None, "holder": det.holder_name, "used": t.used_at is not None,
            "qr_state": state, "qr_opens_at": iso_z(opens), "qr_opens_local": to_local(opens),
            "transfers_used": det.transfers}


def find_ticket(session, code: str, phone: str) -> tuple[Ticket, TicketDetail]:
    """Guests prove they hold a ticket with its code AND their phone number. One generic error for any mismatch."""
    try:
        canon = rules.normalize_phone(phone)
    except ValueError:
        raise NotFound(MISS) from None
    t = session.scalar(select(Ticket).where(Ticket.code == _norm_code(code)))
    if t is None:
        raise NotFound(MISS)
    det = ensure_detail(session, t)
    if det.holder_phone != canon:
        raise NotFound(MISS)
    return t, det


def ticket_view(session, code: str, phone: str, now: datetime | None = None) -> dict:
    now = now or utcnow()
    t, det = find_ticket(session, code, phone)
    return ticket_info(session, t, det, now)


def qr_for_ticket(session, code: str, phone: str, now: datetime | None = None) -> dict:
    """A fresh signed code for the current 30-second window, only inside the QR window, only while unused."""
    now = now or utcnow()
    t, det = find_ticket(session, code, phone)
    info = ticket_info(session, t, det, now)
    if info["qr_state"] == "used":
        raise ValidationError("This ticket has already been used")
    if info["qr_state"] == "locked":
        raise ValidationError(f"Your entry QR unlocks at {info['qr_opens_local']} "
                              f"({rules.QR_RELEASE_HOURS} hours before kickoff)")
    if info["qr_state"] == "closed":
        raise ValidationError("The entry window for this ticket has closed")
    ts = to_ts(now)
    token = qr.make_token(t.id, det.qr_secret, ts)
    return {"image": qr.png_data_uri(token), "refresh_in": qr.seconds_left(ts), "step": qr.STEP,
            "server_time": iso_z(now), "ticket": info}


# ------------------------------------------------------------------ supporter views and transfers
def _can_transfer(session, supporter: Supporter, t: Ticket, det: TicketDetail, now: datetime) -> bool:
    ev = session.get(Event, t.event_id)
    cutoff = seating.kickoff_utc(ev, seating.get_plan(session, ev.id)) - timedelta(hours=rules.TRANSFER_CUTOFF_HOURS)
    return (supporters.perk_active(supporter, ev.event_date) and det.holder_phone == supporter.phone
            and t.used_at is None and det.transfers < MAX_TRANSFERS and now < cutoff)


def _pending(session, ticket_id: int, now: datetime) -> TicketTransfer | None:
    tr = session.scalar(select(TicketTransfer).where(TicketTransfer.ticket_id == ticket_id,
                                                     TicketTransfer.status == "pending"))
    if tr is not None and tr.expires_at <= now:
        tr.status = "expired"
        return None
    return tr


def my_tickets(session, supporter: Supporter, now: datetime | None = None) -> list[dict]:
    now = now or utcnow()
    q = (select(Ticket, TicketDetail).join(TicketDetail, TicketDetail.ticket_id == Ticket.id)
         .where(TicketDetail.holder_phone == supporter.phone).order_by(Ticket.id.desc()))
    out = []
    for t, det in session.execute(q):
        info = ticket_info(session, t, det, now)
        tr = _pending(session, t.id, now)
        info["can_transfer"] = tr is None and _can_transfer(session, supporter, t, det, now)
        info["pending_transfer"] = (None if tr is None else {"id": tr.id, "to_name": tr.to_name,
                                                             "to_phone_hint": "…" + tr.to_phone[-3:],
                                                             "expires_at": iso_z(tr.expires_at)})
        out.append(info)
    return out


def create_transfer(session, supporter: Supporter, code: str, to_name: str, to_phone: str,
                    now: datetime | None = None) -> tuple[TicketTransfer, str]:
    """Supporters only. Returns the transfer and the one-time code to hand to the friend."""
    now = now or utcnow()
    t, det = find_ticket(session, code, supporter.phone)
    ev = session.get(Event, t.event_id)
    if not supporters.perk_active(supporter, ev.event_date):
        raise ValidationError("Only active club supporters can transfer tickets")
    if t.used_at:
        raise ValidationError("This ticket has already been used")
    if det.transfers >= MAX_TRANSFERS:
        raise ValidationError(f"A ticket can be transferred at most {MAX_TRANSFERS} times")
    cutoff = seating.kickoff_utc(ev, seating.get_plan(session, ev.id)) - timedelta(hours=rules.TRANSFER_CUTOFF_HOURS)
    if now >= cutoff:
        raise ValidationError(f"Transfers close {rules.TRANSFER_CUTOFF_HOURS} hours before kickoff")
    to_name = (to_name or "").strip()
    if not 2 <= len(to_name) <= 80:
        raise ValidationError("Enter your friend's name")
    try:
        canon = rules.normalize_phone(to_phone)
    except ValueError as e:
        raise ValidationError(str(e)) from None
    if canon == supporter.phone:
        raise ValidationError("You cannot transfer a ticket to yourself")
    old = _pending(session, t.id, now)
    if old is not None:
        old.status = "cancelled"
    plain = "".join(secrets.choice(ALPHABET) for _ in range(8))
    tr = TicketTransfer(ticket_id=t.id, from_supporter_id=supporter.id, to_name=to_name, to_phone=canon,
                        code_hash=_sha(plain), status="pending", created_at=now,
                        expires_at=min(now + timedelta(hours=TRANSFER_HOURS), cutoff))
    session.add(tr)
    audit.log(session, None, "ticket_transfer_created", f"ticket {t.id} by supporter {supporter.id}")
    session.flush()
    return tr, plain


def cancel_transfer(session, supporter: Supporter, transfer_id: int) -> TicketTransfer:
    tr = session.get(TicketTransfer, transfer_id)
    if tr is None or tr.from_supporter_id != supporter.id:
        raise NotFound("Transfer not found")
    if tr.status != "pending":
        raise ValidationError(f"That transfer is already {tr.status}")
    tr.status = "cancelled"
    return tr


def claim_transfer(session, transfer_code: str, phone: str, name: str | None = None, now: datetime | None = None) -> dict:
    """The friend enters the code they were given plus their own phone number. The ticket moves to them and the old
    holder's QR stops working at once (new secret)."""
    now = now or utcnow()
    miss = NotFound("That transfer code is not valid for this phone number")
    try:
        canon = rules.normalize_phone(phone)
    except ValueError:
        raise miss from None
    tr = session.scalar(select(TicketTransfer).where(TicketTransfer.code_hash == _sha(_norm_code(transfer_code)),
                                                     TicketTransfer.status == "pending").with_for_update())
    if tr is None or tr.to_phone != canon:
        raise miss
    if tr.expires_at <= now:
        tr.status = "expired"
        session.flush()
        raise ValidationError("That transfer has expired. Ask your friend to send a new one")
    t = session.scalar(select(Ticket).where(Ticket.id == tr.ticket_id).with_for_update())
    det = ensure_detail(session, t)
    if t.used_at:
        raise ValidationError("This ticket has already been used")
    if det.transfers >= MAX_TRANSFERS:
        raise ValidationError("This ticket has reached its transfer limit")
    nm = (name or tr.to_name).strip()
    if not 2 <= len(nm) <= 80:
        raise ValidationError("Please enter your name")
    det.holder_name, det.holder_phone, det.qr_secret, det.transfers = nm, canon, qr.new_secret(), det.transfers + 1
    tr.status, tr.accepted_at = "accepted", now
    audit.log(session, None, "ticket_transfer_claimed", f"ticket {t.id}")
    session.flush()
    return ticket_info(session, t, det, now)


# ------------------------------------------------------------------ gate
def check_in(session, payload: str, user_id, now: datetime | None = None) -> dict:
    """QR payload (any gate staff) or a typed ticket code (admin/manager override only). Single use, match day only."""
    now = now or utcnow()
    payload = (payload or "").strip()
    if payload.startswith(qr.PREFIX + "."):
        auth.require_staff(session, user_id, "web")
        parsed = qr.parse(payload)
        if parsed is None:
            raise ValidationError("That is not a valid ticket QR code")
        t = session.scalar(select(Ticket).where(Ticket.id == parsed[0]).with_for_update())
        if t is None:
            raise NotFound("Unknown ticket")
        det = ensure_detail(session, t)
        if not qr.verify(payload, det.qr_secret, to_ts(now)):
            raise ValidationError("QR code is invalid or out of date. Ask the fan to open their live ticket "
                                  "(a screenshot will not work)")
        method = "qr"
    else:
        auth.require_staff(session, user_id, "finance")
        t = session.scalar(select(Ticket).where(Ticket.code == _norm_code(payload)).with_for_update())
        if t is None:
            raise NotFound("Unknown ticket code")
        det = ensure_detail(session, t)
        method = "manual override"
    ev = session.get(Event, t.event_id)
    if t.used_at:
        raise ValidationError(f"ALREADY USED at {to_local(t.used_at)}")
    if ev.event_date != nairobi_today(now):
        raise ValidationError(f"This ticket is for {ev.title} on {ev.event_date}, not today")
    t.used_at, t.used_by = now, user_id
    audit.log(session, user_id, "ticket_checkin", f"ticket {t.id} via {method}")
    seat = session.get(Seat, det.seat_id) if det.seat_id else None
    sup = session.get(Supporter, det.supporter_id) if det.supporter_id else None
    own = sup is not None and sup.phone == det.holder_phone        # photo only while the original supporter holds it
    session.flush()
    return {"event": ev.title, "date": ev.event_date, "holder": det.holder_name, "tier": det.tier,
            "seat": seating.seat_label(seat) if seat else None, "ticket": t.code,
            "supporter_no": sup.supporter_no if own else None,
            "photo": supporters.photo_jpeg(session, sup.id) if own else None, "method": method}
