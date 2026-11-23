"""One stadium: seats, per-match plan (kickoff, VIP price) and seat availability."""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone

from sqlalchemy import and_, func, or_, select

from .. import rules
from ..errors import NotFound, ValidationError
from ..models import Event, EventPlan, Seat, SeatBooking, SeasonSeat, WebOrder
from . import audit, auth
from .timeutil import TZ

DEFAULT_KICKOFF = time(15, 0)
ROW_LABELS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def seat_label(seat: Seat | None) -> str:
    return "" if seat is None else f"{seat.section}, row {seat.row_label}, seat {seat.number}"


def create_section(session, section: str, tier: str, rows: int, seats_per_row: int, user_id=None) -> int:
    """Add a block of seats: rows A.. x seats 1..N. Returns how many seats were created."""
    auth.require_staff(session, user_id, "finance")
    section = (section or "").strip()
    if not 1 <= len(section) <= 30:
        raise ValidationError("Give the section a name (up to 30 characters)")
    if tier not in ("supporter", "vip"):
        raise ValidationError("Tier must be 'supporter' or 'vip'")
    if not 1 <= rows <= 26 or not 1 <= seats_per_row <= 100:
        raise ValidationError("Use 1-26 rows and 1-100 seats per row")
    if session.scalar(select(Seat.id).where(Seat.section == section).limit(1)):
        raise ValidationError(f"Section '{section}' already exists")
    for r in range(rows):
        for n in range(1, seats_per_row + 1):
            session.add(Seat(section=section, row_label=ROW_LABELS[r], number=n, tier=tier))
    audit.log(session, user_id, "seating_added", f"{section} {tier} {rows}x{seats_per_row}")
    session.flush()
    return rows * seats_per_row


def get_plan(session, event_id: int) -> EventPlan | None:
    return session.get(EventPlan, event_id)


def set_event_plan(session, event_id: int, kickoff: time, vip_price=None, vip_markup_pct: int = rules.DEFAULT_VIP_MARKUP_PCT,
                   user_id=None) -> EventPlan:
    auth.require_staff(session, user_id, "finance")
    if session.get(Event, event_id) is None:
        raise NotFound("Event not found")
    vp = None if vip_price in (None, "", 0) else rules.money(vip_price)
    if vp is not None and vp <= 0:
        raise ValidationError("VIP price must be positive")
    if not 0 <= vip_markup_pct <= 200:
        raise ValidationError("Non-supporter markup must be between 0% and 200%")
    plan = session.get(EventPlan, event_id)
    if plan is None:
        plan = EventPlan(event_id=event_id, kickoff_time=kickoff, vip_price=vp, vip_markup_pct=vip_markup_pct)
        session.add(plan)
    else:
        plan.kickoff_time, plan.vip_price, plan.vip_markup_pct = kickoff, vp, vip_markup_pct
    audit.log(session, user_id, "event_plan", f"event {event_id} kickoff {kickoff} vip {vp} +{vip_markup_pct}%")
    session.flush()
    return plan


def kickoff_utc(event: Event, plan: EventPlan | None = None) -> datetime:
    local = datetime.combine(event.event_date, plan.kickoff_time if plan else DEFAULT_KICKOFF).replace(tzinfo=TZ)
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def qr_window(event: Event, plan: EventPlan | None = None) -> tuple[datetime, datetime]:
    k = kickoff_utc(event, plan)
    return k - timedelta(hours=rules.QR_RELEASE_HOURS), k + timedelta(hours=rules.QR_CLOSE_HOURS_AFTER)


def release_stale_bookings(session, now: datetime, event_id: int | None = None) -> int:
    """Free seats held by orders that were cancelled, expired or whose hold has lapsed."""
    q = (select(SeatBooking).join(WebOrder, WebOrder.id == SeatBooking.order_id)
         .where(SeatBooking.status == "held",
                or_(WebOrder.status.in_(("cancelled", "expired")),
                    and_(WebOrder.status.in_(("pending", "payment_submitted")), WebOrder.hold_expires_at <= now))))
    if event_id is not None:
        q = q.where(SeatBooking.event_id == event_id)
    rows = list(session.scalars(q))
    for b in rows:
        session.delete(b)
    session.flush()
    return len(rows)


def free_vip_seats(session, event_id: int, now: datetime, limit: int | None = None) -> list[Seat]:
    release_stale_bookings(session, now, event_id)
    taken = select(SeatBooking.seat_id).where(SeatBooking.event_id == event_id)
    q = select(Seat).where(Seat.tier == "vip", Seat.id.not_in(taken)).order_by(Seat.section, Seat.row_label, Seat.number)
    return list(session.scalars(q.limit(limit) if limit else q))


def vip_free_count(session, event_id: int, now: datetime) -> int:
    release_stale_bookings(session, now, event_id)
    taken = select(SeatBooking.seat_id).where(SeatBooking.event_id == event_id)
    return int(session.scalar(select(func.count()).select_from(Seat).where(Seat.tier == "vip", Seat.id.not_in(taken))))


def free_supporter_seat(session, season: str) -> Seat | None:
    taken = select(SeasonSeat.seat_id).where(SeasonSeat.season == season)
    return session.scalars(select(Seat).where(Seat.tier == "supporter", Seat.id.not_in(taken))
                           .order_by(Seat.section, Seat.row_label, Seat.number).limit(1)).first()


def seating_summary(session, season: str) -> list[list]:
    taken = {s for s in session.scalars(select(SeasonSeat.seat_id).where(SeasonSeat.season == season))}
    rows = []
    for section, tier, total in session.execute(select(Seat.section, Seat.tier, func.count()).group_by(Seat.section, Seat.tier)
                                                .order_by(Seat.tier, Seat.section)):
        ids = set(session.scalars(select(Seat.id).where(Seat.section == section)))
        rows.append([section, tier, total, len(ids & taken) if tier == "supporter" else "", total - len(ids & taken) if tier == "supporter" else total])
    return rows
