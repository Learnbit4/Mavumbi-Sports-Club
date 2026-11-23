import base64
from datetime import date, datetime, time, timedelta
from decimal import Decimal as D

import pytest
from sqlalchemy import select

from app import rules
from app.errors import NotFound, PermissionDenied, StockError, ValidationError
from app.models import Item, SeatBooking, Sport, Ticket, TicketDetail, TicketTransfer, WebOrder
from app.services import events, ledger, qr, reports, seating, store, supporters, tickets, webshop
from app.services.timeutil import to_ts
from tests.test_supporters import T0, active_supporter, img_bytes, new_supporter, staff

DAY = date(2026, 11, 20)
KICKOFF = datetime(2026, 11, 20, 12, 0)          # 15:00 Nairobi
SCAN = datetime(2026, 11, 20, 12, 30)            # on the day, inside the QR window
PHONE = "0733000111"


def match(session, mgr, vip=2000, markup=25, capacity=5, price=300, day=DAY, title="Cup Final", ticketing=True):
    fb = session.scalar(select(Sport).where(Sport.name == "Football"))
    ev = events.create_event(session, fb.id, title, day, "Mavumbi Grounds", opponent="Nyali FC", ticket_price=price)
    if ticketing:
        webshop.set_ticketing(session, ev.id, capacity)
    seating.set_event_plan(session, ev.id, time(15, 0), vip, markup, mgr)
    return ev


def order(session, sup=None, name="Wanjiru", phone=PHONE, items=(), tix=(), vip=(), season=(), now=T0):
    return webshop.create_order(session, name, phone, [{"item_id": i, "qty": q} for i, q in items],
                                [{"event_id": e, "qty": q} for e, q in tix], now=now,
                                vip=[{"event_id": e, "qty": q} for e, q in vip], season_events=list(season), supporter=sup)


def pay(session, o, clerk, code, now=T0):
    webshop.submit_payment(session, o.ref, o.phone, code, now)
    return webshop.confirm_payment(session, o.ref, o.total, clerk, now)


@pytest.fixture
def world(session):
    return type("W", (), {"mgr": staff(session, "manager", "mgr1"), "clerk": staff(session, "clerk", "clerkw")})


# ------------------------------------------------------------ VIP pricing: supporters pay less
def test_vip_is_dearer_without_a_supporter_id(session, world):
    ev, sup = match(session, world.mgr), active_supporter(session)
    guest_view = webshop.list_ticketed_events(session, T0)[0]["vip"]
    sup_view = webshop.list_ticketed_events(session, T0, sup)[0]
    assert (guest_view["supporter_price"], guest_view["public_price"], guest_view["price_for_you"]) == ("2000.00", "2500.00", "2500.00")
    assert sup_view["vip"]["price_for_you"] == "2000.00" and sup_view["season_seat_bookable"]
    assert webshop.list_ticketed_events(session, T0)[0]["season_seat_bookable"] is False
    g = order(session, vip=[(ev.id, 2)])
    s = order(session, sup, vip=[(ev.id, 2)])
    assert (g.total, s.total) == (D("5000.00"), D("4000.00"))
    seats = list(session.scalars(select(SeatBooking).where(SeatBooking.event_id == ev.id)))
    assert len(seats) == 4 and len({b.seat_id for b in seats}) == 4 and {b.tier for b in seats} == {"vip"}
    assert {b.supporter_id for b in seats if b.order_id == g.id} == {None}


@pytest.mark.parametrize("markup,public", [(0, "2000.00"), (25, "2500.00"), (40, "2800.00"), (200, "6000.00")])
def test_non_supporter_markup_is_configurable(session, world, markup, public):
    match(session, world.mgr, markup=markup)
    assert webshop.list_ticketed_events(session, T0)[0]["vip"]["public_price"] == public


def test_supporter_price_needs_membership_for_that_season(session, world):
    ev = match(session, world.mgr, day=date(2027, 8, 1))              # 2027/28 season; the supporter paid for 2026/27
    sup = active_supporter(session)
    assert order(session, sup, vip=[(ev.id, 1)], now=T0).total == D("2500.00")
    with pytest.raises(ValidationError, match="season"):
        order(session, sup, season=[ev.id])


def test_vip_not_on_sale_without_a_price_and_limited_per_order(session, world):
    plain = match(session, world.mgr, vip=None, title="No VIP")
    with pytest.raises(NotFound, match="VIP"):
        order(session, vip=[(plain.id, 1)])
    assert webshop.list_ticketed_events(session, T0)[0]["vip"] is None
    ev = match(session, world.mgr, title="With VIP")
    with pytest.raises(ValidationError):
        order(session, vip=[(ev.id, 5)])


def test_vip_seats_run_out_and_are_released_by_reject_or_expiry(session, world):
    ev = match(session, world.mgr)
    total = seating.vip_free_count(session, ev.id, T0)
    assert total == 40
    orders = [order(session, phone=f"07110000{n:02d}", vip=[(ev.id, 4)]) for n in range(10)]
    assert seating.vip_free_count(session, ev.id, T0) == 0
    with pytest.raises(StockError, match="Only 0 VIP"):
        order(session, phone="0799000001", vip=[(ev.id, 1)])
    first_seats = {b.seat_id for b in session.scalars(select(SeatBooking).where(SeatBooking.order_id == orders[0].id))}
    webshop.reject_order(session, orders[0].ref, world.clerk, "changed mind", now=T0)
    assert seating.vip_free_count(session, ev.id, T0) == 4
    again = order(session, phone="0799000001", vip=[(ev.id, 4)])
    assert {b.seat_id for b in session.scalars(select(SeatBooking).where(SeatBooking.order_id == again.id))} == first_seats
    assert webshop.expire_holds(session, T0 + timedelta(hours=25)) == 10          # lapsed holds are marked expired...
    assert seating.vip_free_count(session, ev.id, T0 + timedelta(hours=25)) == 40  # ...and free every seat they held


# ------------------------------------------------------------ season seats
def test_season_seat_is_exclusive_to_supporters_and_booked_once_per_match(session, world):
    ev, sup = match(session, world.mgr), active_supporter(session)
    with pytest.raises(ValidationError, match="Log in"):
        order(session, season=[ev.id])
    o = order(session, sup, season=[ev.id])
    b = session.scalar(select(SeatBooking).where(SeatBooking.order_id == o.id))
    assert o.total == D("300.00") and b.seat_id == supporters.season_seat(session, sup).id and b.tier == "season"
    assert o.customer_name == sup.full_name and o.phone == sup.phone               # orders as themselves
    with pytest.raises(ValidationError, match="already booked"):
        order(session, sup, season=[ev.id])
    webshop.reject_order(session, o.ref, world.clerk, now=T0)
    assert order(session, sup, season=[ev.id]).total == D("300.00")                # released, can rebook
    other = active_supporter(session, "0722000111", "Other Fan", "OTHERCODE1")
    ob = order(session, other, season=[ev.id])
    assert session.scalar(select(SeatBooking.seat_id).where(SeatBooking.order_id == ob.id)) != b.seat_id


def test_suspended_supporters_lose_the_perks(session, world):
    ev, sup = match(session, world.mgr), active_supporter(session)
    supporters.set_suspended(session, sup.id, True, world.mgr)
    with pytest.raises(ValidationError):
        order(session, sup, season=[ev.id])
    assert order(session, sup, vip=[(ev.id, 1)]).total == D("2500.00")             # public price


def test_confirming_issues_seat_tickets_and_leaves_general_admission_capacity_alone(session, world):
    ev, sup = match(session, world.mgr, capacity=2), active_supporter(session)
    o = order(session, sup, season=[ev.id], vip=[(ev.id, 1)])
    assert o.total == D("2300.00")
    pay(session, o, world.clerk, "QJK1A2B3C4")
    ts = list(session.scalars(select(Ticket).where(Ticket.order_id == o.id).order_by(Ticket.id)))
    dets = [session.get(TicketDetail, t.id) for t in ts]
    assert sorted(d.tier for d in dets) == ["season", "vip"] and all(d.seat_id and len(d.qr_secret) == 64 for d in dets)
    assert {d.holder_phone for d in dets} == {sup.phone} and {d.holder_name for d in dets} == {sup.full_name}
    assert {b.status for b in session.scalars(select(SeatBooking).where(SeatBooking.order_id == o.id))} == {"paid"}
    assert ledger.summary(session)["income"]["ticket"] == D("2300.00")
    assert events.ga_tickets_sold(session, ev.id) == 0                              # seats did not use GA capacity
    g = order(session, phone="0744000222", tix=[(ev.id, 2)])
    pay(session, g, world.clerk, "GENERAL001")
    assert events.ga_tickets_sold(session, ev.id) == 2
    with pytest.raises(StockError):
        order(session, phone="0755000333", tix=[(ev.id, 1)])
    summary = webshop.order_summary(session, o, T0)
    assert {t["tier"] for t in summary["tickets"]} == {"season", "vip"} and all(t["seat"] for t in summary["tickets"])
    assert any(line["name"].startswith("Season seat") for line in summary["lines"])
    assert not ({"qr_secret", "phone", "mpesa_code"} & set(summary["tickets"][0]))


def test_seat_price_change_after_ordering_blocks_confirmation(session, world):
    ev, sup = match(session, world.mgr), active_supporter(session)
    o = order(session, sup, vip=[(ev.id, 1)])
    webshop.submit_payment(session, o.ref, o.phone, "QJK1A2B3C4", T0)
    seating.set_event_plan(session, ev.id, time(15, 0), 2600, 25, world.mgr)
    income = ledger.summary(session)["gross_income"]
    with pytest.raises(ValidationError, match="seat price changed"):
        webshop.confirm_payment(session, o.ref, o.total, world.clerk, T0)
    assert o.status == "payment_submitted" and ledger.summary(session)["gross_income"] == income
    assert session.scalar(select(Ticket.id).where(Ticket.order_id == o.id)) is None


def test_event_plan_rules(session, world):
    ev = match(session, world.mgr)
    assert seating.kickoff_utc(ev, seating.get_plan(session, ev.id)) == KICKOFF
    opens, closes = seating.qr_window(ev, seating.get_plan(session, ev.id))
    assert (opens, closes) == (datetime(2026, 11, 17, 12, 0), datetime(2026, 11, 20, 16, 0))
    for kw in (dict(vip_price=-5), dict(vip_markup_pct=201), dict(vip_markup_pct=-1)):
        args = dict(vip_price=1000, vip_markup_pct=25)
        args.update(kw)
        with pytest.raises(ValidationError):
            seating.set_event_plan(session, ev.id, time(15, 0), user_id=world.mgr, **args)
    with pytest.raises(PermissionDenied):
        seating.set_event_plan(session, ev.id, time(15, 0), 1000, 25, world.clerk)


# ------------------------------------------------------------ hide from website
def test_hidden_items_leave_the_website_but_stay_on_sale_at_the_counter(session, world):
    jersey = session.scalar(select(Item).where(Item.name == "Club jersey"))
    store.set_web_visible(session, jersey.id, False, world.mgr)
    assert "Club jersey" not in {m["name"] for m in webshop.list_merchandise(session)}
    with pytest.raises(NotFound):
        order(session, items=[(jersey.id, 1)])
    assert store.sell(session, [{"item_id": jersey.id, "qty": 1}], "cash", channel="fan", user_id=world.clerk).sale.total == D("3500.00")
    row = next(r for r in reports.stock_levels(session).rows if r[1] == "Club jersey")
    assert row[-1] == "Hidden" and next(r for r in reports.stock_levels(session).rows if r[1] == "Socks")[-1] == "n/a"
    with pytest.raises(PermissionDenied):
        store.set_web_visible(session, jersey.id, True, world.clerk)
    store.set_web_visible(session, jersey.id, True, world.mgr)
    assert "Club jersey" in {m["name"] for m in webshop.list_merchandise(session)}
    store.set_web_visible(session, jersey.id, True, world.mgr)                     # idempotent
    with pytest.raises(NotFound):
        store.set_web_visible(session, 99999, False, world.mgr)


# ------------------------------------------------------------ rotating QR
def test_qr_tokens_expire_quickly_and_cannot_be_forged():
    t0, secret = 30000.0, "a" * 64
    tok = qr.make_token(7, secret, t0)
    assert tok.startswith("MVQ1.7.1000.") and len(tok.split(".")[3]) == 24
    assert qr.verify(tok, secret, t0) and qr.verify(tok, secret, t0 + 59) and qr.verify(tok, secret, t0 + 89)
    assert not qr.verify(tok, secret, t0 + 90) and not qr.verify(tok, secret, t0 + 300)              # a screenshot goes stale
    assert not qr.verify(tok, secret, t0 - 91) and qr.verify(tok, secret, t0 - 60)
    assert not qr.verify(tok, "b" * 64, t0)                                                          # wrong ticket secret
    assert not qr.verify(tok.replace(".7.", ".8."), secret, t0)                                      # edited ticket id
    mac = tok.split(".")[3]
    assert not qr.verify(tok[:-1] + ("A" if mac[-1] != "A" else "B"), secret, t0)                    # edited signature
    for junk in ("", "MVQ1", "MVQ1.1.2", "hello", tok.lower(), tok + "x", None):
        assert not qr.verify(junk, secret, t0)
    assert qr.make_token(7, secret, t0) != qr.make_token(7, secret, t0 + 30) != qr.make_token(8, secret, t0 + 30)
    assert 1 <= qr.seconds_left(t0 + 12) <= 30 and qr.seconds_left(t0) == 30


def test_entry_qr_unlocks_72_hours_before_kickoff_and_only_for_the_holder(session, world):
    ev = match(session, world.mgr)
    o = order(session, tix=[(ev.id, 1)])
    pay(session, o, world.clerk, "QJK1A2B3C4")
    code = session.scalar(select(Ticket.code).where(Ticket.order_id == o.id))
    with pytest.raises(ValidationError, match="unlocks at 2026-11-17 15:00"):                          # 12:00 UTC = 15:00 local
        tickets.qr_for_ticket(session, code, PHONE, datetime(2026, 11, 17, 11, 59))
    got = tickets.qr_for_ticket(session, code.lower(), "+254 733 000 111", datetime(2026, 11, 17, 12, 0))
    assert got["image"].startswith("data:image/png;base64,") and 1 <= got["refresh_in"] <= 30 and got["step"] == 30
    assert base64.b64decode(got["image"].split(",", 1)[1])[:8] == b"\x89PNG\r\n\x1a\n"
    assert got["ticket"]["kickoff"] == "2026-11-20 15:00" and got["ticket"]["qr_state"] == "open"
    with pytest.raises(ValidationError, match="closed"):
        tickets.qr_for_ticket(session, code, PHONE, datetime(2026, 11, 20, 16, 1))
    for c, p in ((code, "0799999999"), ("NOPENOPE12", PHONE), (code, "junk")):
        with pytest.raises(NotFound, match="No ticket matches"):
            tickets.qr_for_ticket(session, c, p, SCAN)
    assert "locked" == tickets.ticket_view(session, code, PHONE, datetime(2026, 11, 1))["qr_state"]


def token_for(session, ticket_code, when):
    t = session.scalar(select(Ticket).where(Ticket.code == ticket_code))
    return qr.make_token(t.id, session.get(TicketDetail, t.id).qr_secret, to_ts(when)), t


# ------------------------------------------------------------ the turnstile
def test_turnstile_scan_is_single_use_shows_the_supporter_photo_and_rejects_screenshots(session, world):
    ev, sup = match(session, world.mgr), active_supporter(session)
    o = order(session, sup, season=[ev.id])
    pay(session, o, world.clerk, "QJK1A2B3C4")
    code = session.scalar(select(Ticket.code).where(Ticket.order_id == o.id))
    shot, _ = token_for(session, code, SCAN)                                                           # the 'screenshot'
    live, _ = token_for(session, code, SCAN + timedelta(minutes=5))
    with pytest.raises(ValidationError, match="invalid or out of date"):
        tickets.check_in(session, shot, world.clerk, SCAN + timedelta(minutes=5))                      # 5 minutes later: dead
    r = tickets.check_in(session, live, world.clerk, SCAN + timedelta(minutes=5))
    assert (r["holder"], r["tier"], r["supporter_no"], r["method"]) == (sup.full_name, "season", sup.supporter_no, "qr")
    assert r["photo"][:2] == b"\xff\xd8" and r["seat"] == seating.seat_label(supporters.season_seat(session, sup))
    with pytest.raises(ValidationError, match="ALREADY USED"):
        tickets.check_in(session, live, world.clerk, SCAN + timedelta(minutes=5, seconds=10))         # replay of the same QR
    with pytest.raises(ValidationError, match="ALREADY USED"):
        tickets.check_in(session, code, staff(session, "manager", "mgr2"), SCAN + timedelta(minutes=6))  # and by typed code


def test_turnstile_guards(session, world):
    ev = match(session, world.mgr)
    o = order(session, tix=[(ev.id, 1)])
    pay(session, o, world.clerk, "QJK1A2B3C4")
    code = session.scalar(select(Ticket.code).where(Ticket.order_id == o.id))
    tok, t = token_for(session, code, datetime(2026, 11, 19, 12, 0))
    with pytest.raises(ValidationError, match="not today"):
        tickets.check_in(session, tok, world.clerk, datetime(2026, 11, 19, 12, 0))
    tok, _ = token_for(session, code, SCAN)
    for bad, exc in (("MVQ1.99999.1.AAAAAAAAAAAAAAAAAAAAAAAA", NotFound), ("MVQ1.garbage", ValidationError)):
        with pytest.raises(exc):
            tickets.check_in(session, bad, world.clerk, SCAN)
    with pytest.raises(PermissionDenied):
        tickets.check_in(session, tok, staff(session, "patron", "pat1"), SCAN)
    with pytest.raises(PermissionDenied):
        tickets.check_in(session, code, world.clerk, SCAN)                                               # typed code: managers only
    r = tickets.check_in(session, tok, world.clerk, SCAN)
    assert r["photo"] is None and r["supporter_no"] is None and r["holder"] == "Wanjiru" and r["tier"] == "general"


# ------------------------------------------------------------ transfers
def seat_ticket(session, world, sup, ev):
    o = order(session, sup, season=[ev.id])
    pay(session, o, world.clerk, f"CODE{o.id:06d}")
    return session.scalar(select(Ticket.code).where(Ticket.order_id == o.id))


def test_supporter_transfers_a_ticket_to_a_friend(session, world):
    ev, sup = match(session, world.mgr), active_supporter(session)
    code = seat_ticket(session, world, sup, ev)
    old_token, _ = token_for(session, code, SCAN)
    mine = tickets.my_tickets(session, sup, T0)
    assert len(mine) == 1 and mine[0]["can_transfer"] and mine[0]["pending_transfer"] is None
    tr, plain = tickets.create_transfer(session, sup, code, "Brian Friend", "0788111222", T0)
    assert len(plain) == 8 and tr.code_hash != plain and tr.expires_at == T0 + timedelta(hours=48)
    pending = tickets.my_tickets(session, sup, T0)[0]
    assert pending["pending_transfer"]["to_phone_hint"] == "…222" and pending["can_transfer"] is False
    for code_try, phone in ((plain, "0799999999"), ("WRONGCODE", "0788111222"), (plain, "junk")):
        with pytest.raises(NotFound, match="not valid for this phone"):
            tickets.claim_transfer(session, code_try, phone, None, T0)
    moved = tickets.claim_transfer(session, plain.lower(), "+254 788 111 222", None, T0)
    assert moved["holder"] == "Brian Friend" and moved["transfers_used"] == 1
    with pytest.raises(NotFound, match="not valid"):
        tickets.claim_transfer(session, plain, "0788111222", None, T0)                                  # a code works once
    with pytest.raises(NotFound, match="No ticket matches"):
        tickets.qr_for_ticket(session, code, sup.phone, SCAN)                                           # old holder is locked out
    assert tickets.my_tickets(session, sup, T0) == []
    with pytest.raises(ValidationError, match="invalid or out of date"):
        tickets.check_in(session, old_token, world.clerk, SCAN)                                         # old QR is dead at once
    assert tickets.qr_for_ticket(session, code, "0788111222", SCAN)["ticket"]["holder"] == "Brian Friend"
    new_token, _ = token_for(session, code, SCAN)
    r = tickets.check_in(session, new_token, world.clerk, SCAN)
    assert r["holder"] == "Brian Friend" and r["photo"] is None and r["supporter_no"] is None and r["tier"] == "season"


def test_transfer_rules(session, world):
    ev, sup = match(session, world.mgr), active_supporter(session)
    code = seat_ticket(session, world, sup, ev)
    unpaid = new_supporter(session, "0722000111", "No Fee Yet")
    with pytest.raises(NotFound):
        tickets.create_transfer(session, unpaid, code, "Friend", "0788111222", T0)                      # not their ticket
    for name, phone, why in (("F", "0788111222", "name"), ("Friend", "123", "valid Kenyan"), ("Friend", sup.phone, "yourself")):
        with pytest.raises(ValidationError, match=why):
            tickets.create_transfer(session, sup, code, name, phone, T0)
    cutoff = KICKOFF - timedelta(hours=2)
    with pytest.raises(ValidationError, match="close 2 hours"):
        tickets.create_transfer(session, sup, code, "Friend", "0788111222", cutoff)
    tr, plain = tickets.create_transfer(session, sup, code, "Friend", "0788111222", cutoff - timedelta(minutes=1))
    assert tr.expires_at == cutoff                                                                       # never outlives the cutoff
    with pytest.raises(ValidationError, match="expired"):
        tickets.claim_transfer(session, plain, "0788111222", None, cutoff + timedelta(minutes=5))
    assert tr.status == "expired"
    t2, p2 = tickets.create_transfer(session, sup, code, "Friend", "0788111222", T0)
    t3, p3 = tickets.create_transfer(session, sup, code, "Other Friend", "0788333444", T0)               # replaces the pending one
    assert t2.status == "cancelled" and t3.status == "pending"
    with pytest.raises(NotFound):
        tickets.claim_transfer(session, p2, "0788111222", None, T0)
    with pytest.raises(NotFound):
        tickets.cancel_transfer(session, unpaid, t3.id)
    tickets.cancel_transfer(session, sup, t3.id)
    with pytest.raises(NotFound):
        tickets.claim_transfer(session, p3, "0788333444", None, T0)
    with pytest.raises(ValidationError, match="already cancelled"):
        tickets.cancel_transfer(session, sup, t3.id)


def test_transfer_limit_and_used_tickets_and_non_supporters(session, world):
    ev = match(session, world.mgr)
    a, b = active_supporter(session), active_supporter(session, "0722000111", "Bea Two", "BEACODE001")
    code = seat_ticket(session, world, a, ev)
    _, p1 = tickets.create_transfer(session, a, code, "Bea Two", b.phone, T0)
    tickets.claim_transfer(session, p1, b.phone, None, T0)                                               # A -> B (1)
    _, p2 = tickets.create_transfer(session, b, code, "Amina Wanjiku", a.phone, T0)
    tickets.claim_transfer(session, p2, a.phone, None, T0)                                               # B -> A (2)
    with pytest.raises(ValidationError, match="at most 2"):
        tickets.create_transfer(session, a, code, "Bea Two", b.phone, T0)
    ev2 = match(session, world.mgr, day=date(2026, 11, 27), title="Next game")
    code2 = seat_ticket(session, world, a, ev2)
    tok, _ = token_for(session, code2, datetime(2026, 11, 27, 12, 30))
    tickets.check_in(session, tok, world.clerk, datetime(2026, 11, 27, 12, 30))
    with pytest.raises(ValidationError, match="already been used"):
        tickets.create_transfer(session, a, code2, "Friend", "0788111222", datetime(2026, 11, 27, 12, 40))
    guest = order(session, phone="0744000222", tix=[(ev.id, 1)])
    pay(session, guest, world.clerk, "GUESTCODE1")
    gcode = session.scalar(select(Ticket.code).where(Ticket.order_id == guest.id))
    with pytest.raises(NotFound):                                                                        # a guest holds no supporter ID
        tickets.create_transfer(session, a, gcode, "Friend", "0788111222", T0)


# ------------------------------------------------------------ one M-Pesa code, one payment
def test_an_mpesa_code_cannot_pay_both_a_membership_and_an_order(session, world):
    ev = match(session, world.mgr)
    s = new_supporter(session)
    supporters.upload_photo(session, s.id, img_bytes(), T0)
    supporters.submit_payment(session, s.id, "SHARED0001", T0)
    o = order(session, tix=[(ev.id, 1)])
    with pytest.raises(ValidationError, match="already been used"):
        webshop.submit_payment(session, o.ref, o.phone, "SHARED0001", T0)
    webshop.submit_payment(session, o.ref, o.phone, "ORDERCODE1", T0)
    other = new_supporter(session, "0722000111", "Other Fan")
    supporters.upload_photo(session, other.id, img_bytes(), T0)
    with pytest.raises(ValidationError, match="already been used"):
        supporters.submit_payment(session, other.id, "ORDERCODE1", T0)
