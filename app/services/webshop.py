"""Fan web orders: guest checkout, reservations, manual M-Pesa confirmation, ticket and seat issue.

Design rules
  * The public API can only create/look up orders and submit a payment code. Everything that moves stock
    or money (confirm, reject, gate check-in) is a staff action in the desktop app.
  * Prices and totals are computed here from the database; the client never supplies a price.
  * Stock, tickets and seats are RESERVED (not sold) while an order is open. They are sold by
    store.sell()/events.sell_tickets() when staff confirm the M-Pesa payment.
  * Supporter pricing/perks come only from a logged-in supporter passed in by the API, never from request fields.
"""
from __future__ import annotations

import re
import secrets
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from .. import rules
from ..errors import NotFound, StockError, ValidationError
from ..models import (Event, EventTicketing, Item, SeatBooking, Sport, Supporter, SupporterPayment, Ticket, TicketDetail,
                      WebOrder, WebOrderLine)
from . import audit, auth, events, qr, seating, store, supporters
from . import tickets as tix
from .timeutil import iso_z, nairobi_today, to_local, utcnow  # noqa: F401  (re-exported for callers and tests)

HOLD_HOURS = 24                 # unpaid order keeps its reservation this long
PAYMENT_HOLD_HOURS = 48         # after a code is submitted, staff get longer to confirm
MAX_OPEN_ORDERS_PER_PHONE = 3
MAX_ITEM_QTY, MAX_TICKET_QTY, MAX_VIP_QTY, MAX_LINES = 20, 10, 4, 10
ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"   # no 0/O/1/I/L: easy to read out
MPESA_CODE = re.compile(r"^[A-Z0-9]{10}$")
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
OPEN = ("pending", "payment_submitted")


def _token(n: int) -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(n))


def _require_staff(session, user_id):
    return auth.require_staff(session, user_id, "web")


# ------------------------------------------------------------------ availability
def _reserved_items(session, item_id: int, now: datetime) -> int:
    return int(session.scalar(
        select(func.coalesce(func.sum(WebOrderLine.qty), 0)).join(WebOrder, WebOrder.id == WebOrderLine.order_id)
        .where(WebOrderLine.kind == "item", WebOrderLine.item_id == item_id, WebOrder.status.in_(OPEN),
               WebOrder.hold_expires_at > now)))


def _reserved_tickets(session, event_id: int, now: datetime) -> int:
    return int(session.scalar(
        select(func.coalesce(func.sum(WebOrderLine.qty), 0)).join(WebOrder, WebOrder.id == WebOrderLine.order_id)
        .where(WebOrderLine.kind == "ticket", WebOrderLine.event_id == event_id, WebOrder.status.in_(OPEN),
               WebOrder.hold_expires_at > now)))


def available_item_qty(session, item: Item, now: datetime | None = None) -> int:
    return max(item.stock_qty - _reserved_items(session, item.id, now or utcnow()), 0)


def tickets_sold(session, event_id: int) -> int:
    return events.ga_tickets_sold(session, event_id)


def tickets_remaining(session, event_id: int, now: datetime | None = None) -> int:
    tk = session.get(EventTicketing, event_id)
    if tk is None:
        return 0
    return max(tk.capacity - tickets_sold(session, event_id) - _reserved_tickets(session, event_id, now or utcnow()), 0)


def set_ticketing(session, event_id: int, capacity: int, sales_open: bool = True) -> EventTicketing:
    ev = session.get(Event, event_id)
    if ev is None:
        raise NotFound("Event not found")
    if capacity < 0:
        raise ValidationError("Capacity cannot be negative")
    if ev.ticket_price <= 0:
        raise ValidationError("Set a ticket price on the event before opening ticket sales")
    sold = tickets_sold(session, event_id)
    if capacity < sold:
        raise ValidationError(f"{sold} tickets are already sold; capacity cannot be lower")
    tk = session.get(EventTicketing, event_id)
    if tk is None:
        tk = EventTicketing(event_id=event_id, capacity=capacity, sales_open=sales_open)
        session.add(tk)
    else:
        tk.capacity, tk.sales_open = capacity, sales_open
    session.flush()
    return tk


# ------------------------------------------------------------------ public catalogue
def list_merchandise(session, now: datetime | None = None) -> list[dict]:
    now = now or utcnow()
    smap, hidden = store.item_sport_map(session), store.hidden_item_ids(session)
    out = []
    for it in store.list_items(session, "fan"):
        if it.id in hidden:
            continue
        avail = available_item_qty(session, it, now)
        sport, cat = smap.get(it.id, (None, None))
        shown = it.name[len(sport) + 3:] if sport and it.name.startswith(f"{sport} - ") else it.name
        out.append({"id": it.id, "name": it.name, "display_name": shown, "sport": sport, "category": cat,
                    "price": str(it.unit_price), "in_stock": avail > 0, "max_per_order": min(avail, MAX_ITEM_QTY)})
    out.sort(key=lambda m: (m["sport"] is not None, m["sport"] or "", m["category"] or "", m["display_name"]))
    return out


def list_ticketed_events(session, now: datetime | None = None, supporter: Supporter | None = None) -> list[dict]:
    now = now or utcnow()
    q = (select(Event, Sport.name, EventTicketing).join(Sport, Sport.id == Event.sport_id)
         .join(EventTicketing, EventTicketing.event_id == Event.id)
         .where(EventTicketing.sales_open.is_(True), Event.ticket_price > 0, Event.event_date >= nairobi_today(now))
         .order_by(Event.event_date))
    out = []
    for ev, sport, _tk in session.execute(q):
        rem = tickets_remaining(session, ev.id, now)
        plan = seating.get_plan(session, ev.id)
        is_sup = supporters.perk_active(supporter, ev.event_date)
        vip = None
        if plan is not None and plan.vip_price is not None:
            sup_price, pub_price = rules.vip_prices(plan.vip_price, plan.vip_markup_pct)
            n = seating.vip_free_count(session, ev.id, now)
            vip = {"supporter_price": str(sup_price), "public_price": str(pub_price),
                   "price_for_you": str(sup_price if is_sup else pub_price), "remaining": n, "sold_out": n == 0,
                   "max_per_order": min(n, MAX_VIP_QTY)}
        out.append({"id": ev.id, "title": ev.title, "game": sport, "date": ev.event_date.isoformat(),
                    "kickoff": to_local(seating.kickoff_utc(ev, plan)), "venue": ev.venue, "opponent": ev.opponent,
                    "price": str(ev.ticket_price), "remaining": rem, "sold_out": rem == 0,
                    "max_per_order": min(rem, MAX_TICKET_QTY), "vip": vip, "season_seat_bookable": is_sup})
    return out


# ------------------------------------------------------------------ guest and supporter orders
def _new_ref(session) -> str:
    while True:
        ref = "MVB-" + _token(8)
        if session.scalar(select(WebOrder.id).where(WebOrder.ref == ref)) is None:
            return ref


def _event_on_sale(session, eid: int, now: datetime):
    ev = session.get(Event, eid)
    tk = session.get(EventTicketing, eid, with_for_update=True)
    if ev is None or tk is None or not tk.sales_open or ev.ticket_price <= 0 or ev.event_date < nairobi_today(now):
        raise NotFound("Tickets for that event are not on sale")
    return ev, tk


def create_order(session, name: str, phone: str, items: list[dict], tickets: list[dict], email: str | None = None,
                 now: datetime | None = None, vip: list[dict] | None = None, season_events: list[int] | None = None,
                 supporter: Supporter | None = None) -> WebOrder:
    now = now or utcnow()
    vip, season_events = vip or [], season_events or []
    if supporter is not None:                       # a logged-in supporter orders as themselves
        name, phone, email = supporter.full_name, supporter.phone, supporter.email
    name = (name or "").strip()
    if not 2 <= len(name) <= 80:
        raise ValidationError("Please enter your name")
    try:
        canon = rules.normalize_phone(phone)
    except ValueError as e:
        raise ValidationError(str(e)) from None
    email = (email or "").strip() or None
    if email and (len(email) > 120 or not EMAIL.match(email)):
        raise ValidationError("That email address does not look right")
    if not (items or tickets or vip or season_events):
        raise ValidationError("Your basket is empty")
    if len(items) + len(tickets) + len(vip) + len(season_events) > MAX_LINES:
        raise ValidationError("Too many different products in one order")
    open_orders = session.scalar(select(func.count()).select_from(WebOrder).where(
        WebOrder.phone == canon, WebOrder.status.in_(OPEN), WebOrder.hold_expires_at > now))
    if open_orders >= MAX_OPEN_ORDERS_PER_PHONE:
        raise ValidationError("You already have unpaid orders. Please pay for them or wait for them to expire")

    def merge(rows, key, cap, label):
        out: dict[int, int] = {}
        for r in rows:
            q = int(r["qty"])
            if not 1 <= q <= cap:
                raise ValidationError(f"Quantity for {label} must be between 1 and {cap}")
            out[int(r[key])] = out.get(int(r[key]), 0) + q
        if any(q > cap for q in out.values()):
            raise ValidationError(f"You can order at most {cap} of one {label}")
        return out

    want_items = merge(items, "item_id", MAX_ITEM_QTY, "product")
    want_tix = merge(tickets, "event_id", MAX_TICKET_QTY, "event ticket")
    want_vip = merge(vip, "event_id", MAX_VIP_QTY, "VIP seat")
    lines: list[WebOrderLine] = []
    pairs: list[tuple[int, Decimal]] = []
    hidden = store.hidden_item_ids(session)
    for iid, qty in sorted(want_items.items()):
        it = session.get(Item, iid, with_for_update=True)
        if it is None or not it.active or it.channel != "fan" or it.id in hidden:
            raise NotFound("That product is not available")
        avail = available_item_qty(session, it, now)
        if qty > avail:
            raise StockError(f"Only {avail} of '{it.name}' left")
        lines.append(WebOrderLine(kind="item", item_id=iid, qty=qty, unit_price=it.unit_price,
                                  line_total=rules.money(it.unit_price * qty)))
        pairs.append((qty, it.unit_price))
    zero = rules.money(0)
    _sub, discount, merch_total = rules.purchase_totals(pairs) if pairs else (zero, zero, zero)
    ticket_total = zero
    for eid, qty in sorted(want_tix.items()):
        ev, _tk = _event_on_sale(session, eid, now)
        rem = tickets_remaining(session, eid, now)
        if qty > rem:
            raise StockError(f"Only {rem} ticket(s) left for {ev.title}")
        lt = rules.money(ev.ticket_price * qty)
        lines.append(WebOrderLine(kind="ticket", event_id=eid, qty=qty, unit_price=ev.ticket_price, line_total=lt))
        ticket_total += lt

    seat_specs: list[dict] = []
    if season_events:
        if supporter is None:
            raise ValidationError("Log in as a club supporter to book your season seat")
        my_seat = supporters.season_seat(session, supporter)
        for eid in dict.fromkeys(season_events):
            ev, _tk = _event_on_sale(session, eid, now)
            if not supporters.perk_active(supporter, ev.event_date):
                raise ValidationError("Your supporter membership does not cover that match's season")
            if my_seat is None:
                raise ValidationError("You do not have a season seat yet")
            seating.release_stale_bookings(session, now, eid)
            if session.scalar(select(SeatBooking.id).where(SeatBooking.event_id == eid, SeatBooking.seat_id == my_seat.id)):
                raise ValidationError(f"You have already booked your seat for {ev.title}")
            seat_specs.append({"event": ev, "seat": my_seat, "tier": "season", "price": rules.money(ev.ticket_price),
                               "supporter_id": supporter.id})
    for eid, qty in sorted(want_vip.items()):
        ev, _tk = _event_on_sale(session, eid, now)
        plan = seating.get_plan(session, eid)
        if plan is None or plan.vip_price is None:
            raise NotFound("VIP seats are not on sale for that match")
        free = seating.free_vip_seats(session, eid, now, limit=qty)
        if len(free) < qty:
            raise StockError(f"Only {len(free)} VIP seat(s) left for {ev.title}")
        sup_price, pub_price = rules.vip_prices(plan.vip_price, plan.vip_markup_pct)
        is_sup = supporters.perk_active(supporter, ev.event_date)
        for seat in free:
            seat_specs.append({"event": ev, "seat": seat, "tier": "vip", "price": sup_price if is_sup else pub_price,
                               "supporter_id": supporter.id if is_sup else None})
    seat_total = rules.money(sum((s["price"] for s in seat_specs), Decimal(0)))

    order = WebOrder(ref=_new_ref(session), customer_name=name, phone=canon, email=email, status="pending",
                     discount=discount, total=rules.money(merch_total + ticket_total + seat_total), created_at=now,
                     hold_expires_at=now + timedelta(hours=HOLD_HOURS))
    session.add(order)
    session.flush()
    for ln in lines:
        ln.order_id = order.id
        session.add(ln)
    for s in seat_specs:
        session.add(SeatBooking(event_id=s["event"].id, seat_id=s["seat"].id, tier=s["tier"], supporter_id=s["supporter_id"],
                                order_id=order.id, unit_price=s["price"], status="held"))
    try:
        session.flush()
    except IntegrityError:
        raise StockError("A seat you chose was just taken. Please try again") from None
    session.refresh(order)
    return order


def get_order(session, ref: str, phone: str) -> WebOrder:
    """Guests prove ownership with the reference AND the phone number. One generic error for both mismatches."""
    miss = NotFound("No order matches that reference and phone number")
    try:
        canon = rules.normalize_phone(phone)
    except ValueError:
        raise miss from None
    order = session.scalar(select(WebOrder).where(WebOrder.ref == (ref or "").strip().upper()))
    if order is None or order.phone != canon:
        raise miss
    return order


def supporter_orders(session, supporter: Supporter, now: datetime | None = None) -> list[dict]:
    now = now or utcnow()
    rows = session.scalars(select(WebOrder).where(WebOrder.phone == supporter.phone).order_by(WebOrder.id.desc()).limit(30))
    return [order_summary(session, o, now) for o in rows]


def effective_status(order: WebOrder, now: datetime | None = None) -> str:
    if order.status == "pending" and order.hold_expires_at <= (now or utcnow()):
        return "expired"
    return order.status


def submit_payment(session, ref: str, phone: str, mpesa_code: str, now: datetime | None = None) -> WebOrder:
    """Fan reports the M-Pesa confirmation code. This does NOT mark the order paid; staff verify it."""
    now = now or utcnow()
    order = get_order(session, ref, phone)
    st = effective_status(order, now)
    if st == "paid":
        raise ValidationError("This order is already paid")
    if st == "payment_submitted":
        raise ValidationError("We already have your payment code and will confirm it shortly")
    if st == "cancelled":
        raise ValidationError("This order was cancelled. Please place a new order")
    code = (mpesa_code or "").strip().upper()
    if not MPESA_CODE.match(code):
        raise ValidationError("An M-Pesa code is 10 letters and numbers, like QJK1A2B3C4")
    if session.scalar(select(WebOrder.id).where(WebOrder.mpesa_code == code)) or \
            session.scalar(select(SupporterPayment.id).where(SupporterPayment.mpesa_code == code)):
        raise ValidationError("That M-Pesa code has already been used on another order")
    order.mpesa_code, order.status = code, "payment_submitted"
    order.hold_expires_at = now + timedelta(hours=PAYMENT_HOLD_HOURS)
    session.flush()
    return order


# ------------------------------------------------------------------ staff actions (desktop app only)
def confirm_payment(session, ref: str, amount_received, user_id, now: datetime | None = None) -> WebOrder:
    """Staff checked the M-Pesa statement. Exact amount required. Sells goods, issues tickets and seats atomically."""
    now = now or utcnow()
    _require_staff(session, user_id)
    order = session.scalar(select(WebOrder).where(WebOrder.ref == (ref or "").strip().upper()).with_for_update())
    if order is None:
        raise NotFound("Order not found")
    if order.status == "paid":
        raise ValidationError("Order already confirmed")
    if order.status == "cancelled":
        raise ValidationError("Order was cancelled")
    if not order.mpesa_code:
        raise ValidationError("The customer has not submitted an M-Pesa code yet")
    if rules.money(amount_received) != order.total:
        raise ValidationError(f"Amount received ({rules.money(amount_received):,.2f}) does not match the order total "
                              f"({order.total:,.2f}). Reject the order or have the customer settle the difference")
    with session.begin_nested():  # all or nothing
        item_lines = [ln for ln in order.lines if ln.kind == "item"]
        if item_lines:
            res = store.sell(session, [{"item_id": ln.item_id, "qty": ln.qty} for ln in item_lines], "mobile_money",
                             channel="fan", payment_ref=order.mpesa_code, user_id=user_id)
            expected = rules.money(sum((ln.line_total for ln in item_lines), Decimal(0)) - order.discount)
            if res.sale.total != expected:
                raise ValidationError("Prices changed since this order was placed. Reject it and refund the customer")
            order.sale_id = res.sale.id
        issued: set[str] = set()
        for ln in (x for x in order.lines if x.kind == "ticket"):
            ev = session.get(Event, ln.event_id)
            if rules.money(ev.ticket_price * ln.qty) != ln.line_total:
                raise ValidationError("A ticket price changed since this order was placed. Reject it and refund")
            ts = events.sell_tickets(session, ln.event_id, ln.qty, user_id=user_id)
            for _ in range(ln.qty):
                tk = Ticket(order_id=order.id, event_id=ln.event_id, ticket_sale_id=ts.id, code=tix.new_code(session, issued))
                session.add(tk)
                session.flush()
                session.add(TicketDetail(ticket_id=tk.id, tier="general", holder_name=order.customer_name,
                                         holder_phone=order.phone, qr_secret=qr.new_secret()))
        for b in session.scalars(select(SeatBooking).where(SeatBooking.order_id == order.id, SeatBooking.status == "held")
                                 .order_by(SeatBooking.id)):
            ev, plan = session.get(Event, b.event_id), seating.get_plan(session, b.event_id)
            sup = session.get(Supporter, b.supporter_id) if b.supporter_id else None
            if b.tier == "season":
                expected_price = rules.money(ev.ticket_price)
                if not supporters.perk_active(sup, ev.event_date):
                    raise ValidationError("This supporter's membership is no longer active. Reject the order")
            else:
                if plan is None or plan.vip_price is None:
                    raise ValidationError("VIP pricing was removed for this match. Reject the order and refund")
                sp_price, pub_price = rules.vip_prices(plan.vip_price, plan.vip_markup_pct)
                expected_price = sp_price if supporters.perk_active(sup, ev.event_date) else pub_price
            if expected_price != b.unit_price:
                raise ValidationError("A seat price changed since this order was placed. Reject it and refund")
            ts = events.sell_tickets(session, b.event_id, 1, user_id=user_id, unit_price=b.unit_price, enforce_capacity=False)
            tk = Ticket(order_id=order.id, event_id=b.event_id, ticket_sale_id=ts.id, code=tix.new_code(session, issued))
            session.add(tk)
            session.flush()
            own = sup is not None
            session.add(TicketDetail(ticket_id=tk.id, tier=b.tier, seat_id=b.seat_id, supporter_id=b.supporter_id,
                                     holder_name=sup.full_name if own else order.customer_name,
                                     holder_phone=sup.phone if own else order.phone, qr_secret=qr.new_secret()))
            b.status, b.ticket_id = "paid", tk.id
        order.status, order.confirmed_by, order.confirmed_at = "paid", user_id, now
    audit.log(session, user_id, "web_order_paid", f"{order.ref} {order.total}")
    session.flush()
    return order


def reject_order(session, ref: str, user_id, reason: str = "", now: datetime | None = None) -> WebOrder:
    _require_staff(session, user_id)
    order = session.scalar(select(WebOrder).where(WebOrder.ref == (ref or "").strip().upper()).with_for_update())
    if order is None:
        raise NotFound("Order not found")
    if order.status in ("paid", "cancelled"):
        raise ValidationError(f"A {order.status} order cannot be rejected")
    order.status, order.notes = "cancelled", (reason or "")[:255] or None
    audit.log(session, user_id, "web_order_rejected", f"{order.ref} {reason}")
    session.flush()
    seating.release_stale_bookings(session, now or utcnow())
    return order


def expire_holds(session, now: datetime | None = None) -> int:
    """Mark unpaid, lapsed orders as expired and free any seats they held."""
    now = now or utcnow()
    rows = list(session.scalars(select(WebOrder).where(WebOrder.status == "pending", WebOrder.hold_expires_at <= now)))
    for o in rows:
        o.status = "expired"
    session.flush()
    seating.release_stale_bookings(session, now)
    return len(rows)


def check_in(session, payload: str, user_id, now: datetime | None = None) -> dict:
    return tix.check_in(session, payload, user_id, now)


def staff_orders(session, view: str = "awaiting", now: datetime | None = None) -> list[dict]:
    now = now or utcnow()
    q = select(WebOrder).order_by(WebOrder.created_at.desc())
    if view == "awaiting":
        q = q.where(WebOrder.status == "payment_submitted")
    elif view == "unpaid":
        q = q.where(WebOrder.status == "pending", WebOrder.hold_expires_at > now)
    elif view == "paid":
        q = q.where(WebOrder.status == "paid")
    elif view == "closed":
        q = q.where((WebOrder.status.in_(("cancelled", "expired"))) |
                    ((WebOrder.status == "pending") & (WebOrder.hold_expires_at <= now)))
    rows = []
    for o in session.scalars(q):
        parts = [f"{ln.qty} x " + (session.get(Item, ln.item_id).name if ln.kind == "item" else "ticket") for ln in o.lines]
        seats = list(session.scalars(select(SeatBooking).where(SeatBooking.order_id == o.id)))
        if seats:
            parts.append(f"{len(seats)} x {'VIP' if seats[0].tier == 'vip' else 'season'} seat")
        rows.append({"ref": o.ref, "customer": o.customer_name, "phone": o.phone, "status": effective_status(o, now),
                     "total": o.total, "mpesa_code": o.mpesa_code, "placed": to_local(o.created_at), "what": ", ".join(parts)})
    return rows


# ------------------------------------------------------------------ API view
def order_summary(session, order: WebOrder, now: datetime | None = None) -> dict:
    now = now or utcnow()
    st = effective_status(order, now)
    lines = []
    for ln in order.lines:
        if ln.kind == "item":
            name = session.get(Item, ln.item_id).name
        else:
            ev = session.get(Event, ln.event_id)
            name = f"Ticket: {ev.title} ({ev.event_date})"
        lines.append({"name": name, "qty": ln.qty, "unit_price": str(ln.unit_price), "line_total": str(ln.line_total)})
    for b in session.scalars(select(SeatBooking).where(SeatBooking.order_id == order.id).order_by(SeatBooking.id)):
        ev, seat = session.get(Event, b.event_id), session.get(seating.Seat, b.seat_id)
        kind = "Season seat" if b.tier == "season" else "VIP seat"
        lines.append({"name": f"{kind}: {ev.title} ({ev.event_date}), {seating.seat_label(seat)}", "qty": 1,
                      "unit_price": str(b.unit_price), "line_total": str(b.unit_price)})
    out = {"ref": order.ref, "status": st, "customer_name": order.customer_name, "total": str(order.total),
           "discount": str(order.discount), "lines": lines, "payment_code_submitted": bool(order.mpesa_code),
           "hold_expires_at": iso_z(order.hold_expires_at) if st in OPEN else None, "tickets": []}
    if order.status == "paid":
        for t in session.scalars(select(Ticket).where(Ticket.order_id == order.id).order_by(Ticket.id)):
            det = tix.ensure_detail(session, t)
            info = tix.ticket_info(session, t, det, now)
            info["venue"] = session.get(Event, t.event_id).venue
            out["tickets"].append(info)
    return out
