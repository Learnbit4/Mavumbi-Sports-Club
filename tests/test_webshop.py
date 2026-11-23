from datetime import date, datetime, timedelta
from decimal import Decimal as D

import pytest
from sqlalchemy import select

from app import rules
from app.errors import NotFound, PermissionDenied, StockError, ValidationError
from app.models import Item, Sale, Sport, Ticket, WebOrder
from app.services import auth, events, ledger, webshop

NOW = datetime(2026, 11, 10, 9, 0)            # naive UTC = 12:00 in Nairobi
EVENT_DAY = datetime(2026, 11, 20, 9, 0)
PHONE = "0712345678"


def item(session, name):
    return session.scalar(select(Item).where(Item.name == name))


def fan_event(session, price=300, capacity=5, day=date(2026, 11, 20)):
    fb = session.scalar(select(Sport).where(Sport.name == "Football"))
    ev = events.create_event(session, fb.id, "Cup Final", day, "Mavumbi Grounds", opponent="Nyali FC", ticket_price=price)
    webshop.set_ticketing(session, ev.id, capacity)
    return ev


def staff(session, role="clerk", name="staff1"):
    return auth.create_user(session, name, "password123", role)


def order(session, items=(), tickets=(), phone=PHONE, now=NOW, name="Wanjiru"):
    return webshop.create_order(session, name, phone, list(items), list(tickets), now=now)


def paid_order(session, items=(), tickets=(), code="QJK1A2B3C4", phone=PHONE):
    o = order(session, items, tickets, phone)
    webshop.submit_payment(session, o.ref, phone, code, NOW)
    return o


# ------------------------------------------------------------ phone numbers
@pytest.mark.parametrize("raw,ok", [("0712345678", "254712345678"), ("+254 712-345-678", "254712345678"),
                                    ("254112345678", "254112345678"), ("0112345678", "254112345678"),
                                    ("12345", None), ("0812345678", None), ("07123456789", None), ("", None)])
def test_normalize_phone(raw, ok):
    if ok:
        assert rules.normalize_phone(raw) == ok
    else:
        with pytest.raises(ValueError):
            rules.normalize_phone(raw)


# ------------------------------------------------------------ creating orders
def test_totals_are_computed_server_side_with_discount_rule(session):
    jersey, scarf = item(session, "Club jersey"), item(session, "Club scarf")
    a = order(session, [{"item_id": jersey.id, "qty": 1}, {"item_id": scarf.id, "qty": 1}])
    assert (a.total, a.discount, a.status) == (D("4700.00"), D("0.00"), "pending")
    b = order(session, [{"item_id": jersey.id, "qty": 3}], phone="0722000111")       # 10,500 > 10,000
    assert (b.discount, b.total) == (D("525.00"), D("9975.00"))
    assert a.ref.startswith("MVB-") and len(a.ref) == 12 and a.ref != b.ref


def test_mixed_basket_and_merged_duplicate_lines(session):
    jersey, ev = item(session, "Club jersey"), fan_event(session)
    o = order(session, [{"item_id": jersey.id, "qty": 1}, {"item_id": jersey.id, "qty": 1}],
              [{"event_id": ev.id, "qty": 2}])
    assert o.total == D("7600.00") and len(o.lines) == 2     # 2 x 3500 + 2 x 300


@pytest.mark.parametrize("kw", [dict(name="A"), dict(phone="123"), dict(email="not-an-email")])
def test_bad_customer_details_rejected(session, kw):
    jersey = item(session, "Club jersey")
    args = dict(name="Wanjiru", phone=PHONE, items=[{"item_id": jersey.id, "qty": 1}], tickets=[])
    args.update(kw)
    with pytest.raises(ValidationError):
        webshop.create_order(session, args.pop("name"), args.pop("phone"), args.pop("items"), args.pop("tickets"),
                             email=args.pop("email", None), now=NOW)


def test_basket_rules(session):
    jersey, member_item = item(session, "Club jersey"), item(session, "Socks")
    for items in ([], [{"item_id": jersey.id, "qty": 0}], [{"item_id": jersey.id, "qty": 21}]):
        with pytest.raises(ValidationError):
            order(session, items)
    with pytest.raises(NotFound):                                   # member-store items are not for sale to fans
        order(session, [{"item_id": member_item.id, "qty": 1}])
    with pytest.raises(NotFound):
        order(session, [{"item_id": 99999, "qty": 1}])


def test_reservation_blocks_overselling_without_moving_stock(session):
    jersey = item(session, "Club jersey")
    jersey.stock_qty = 3
    session.flush()
    a = order(session, [{"item_id": jersey.id, "qty": 2}])
    assert jersey.stock_qty == 3 and webshop.available_item_qty(session, jersey, NOW) == 1
    with pytest.raises(StockError, match="Only 1"):
        order(session, [{"item_id": jersey.id, "qty": 2}], phone="0722000111")
    webshop.reject_order(session, a.ref, staff(session).id)
    assert webshop.available_item_qty(session, jersey, NOW) == 3          # released


def test_max_three_open_orders_per_phone(session):
    scarf = item(session, "Club scarf")
    for _ in range(3):
        order(session, [{"item_id": scarf.id, "qty": 1}])
    with pytest.raises(ValidationError, match="unpaid orders"):
        order(session, [{"item_id": scarf.id, "qty": 1}])
    order(session, [{"item_id": scarf.id, "qty": 1}], phone="0722000111")  # a different phone is fine


def test_hold_expiry_releases_stock_and_marks_expired(session):
    jersey = item(session, "Club jersey")
    jersey.stock_qty = 2
    session.flush()
    o = order(session, [{"item_id": jersey.id, "qty": 2}])
    later = NOW + timedelta(hours=25)
    assert webshop.available_item_qty(session, jersey, NOW) == 0 and webshop.available_item_qty(session, jersey, later) == 2
    assert webshop.effective_status(o, later) == "expired"
    assert webshop.expire_holds(session, later) == 1 and o.status == "expired"


# ------------------------------------------------------------ lookup and payment submission
def test_lookup_needs_matching_reference_and_phone(session):
    o = order(session, [{"item_id": item(session, "Club cap").id, "qty": 1}])
    assert webshop.get_order(session, o.ref.lower(), "+254 712 345 678").id == o.id
    for ref, phone in ((o.ref, "0799999999"), ("MVB-NOPE1234", PHONE), (o.ref, "junk")):
        with pytest.raises(NotFound, match="No order matches"):
            webshop.get_order(session, ref, phone)


def test_payment_code_validation_and_one_code_one_order(session):
    cap = item(session, "Club cap")
    a, b = order(session, [{"item_id": cap.id, "qty": 1}]), order(session, [{"item_id": cap.id, "qty": 1}], phone="0722000111")
    for bad in ("short", "QJK1A2B3C4X1", "qjk1a2b3c!"):
        with pytest.raises(ValidationError):
            webshop.submit_payment(session, a.ref, PHONE, bad, NOW)
    webshop.submit_payment(session, a.ref, PHONE, "qjk1a2b3c4", NOW)     # case-insensitive
    assert (a.status, a.mpesa_code) == ("payment_submitted", "QJK1A2B3C4")
    with pytest.raises(ValidationError, match="already have your payment"):
        webshop.submit_payment(session, a.ref, PHONE, "QJK1A2B3C5", NOW)
    with pytest.raises(ValidationError, match="already been used"):
        webshop.submit_payment(session, b.ref, "0722000111", "QJK1A2B3C4", NOW)
    with pytest.raises(NotFound):
        webshop.submit_payment(session, a.ref, "0799999999", "QJK1A2B3C6", NOW)


def test_late_payment_after_expiry_is_still_accepted_for_staff_to_review(session):
    o = order(session, [{"item_id": item(session, "Club cap").id, "qty": 1}])
    webshop.submit_payment(session, o.ref, PHONE, "QJK1A2B3C4", NOW + timedelta(hours=30))
    assert o.status == "payment_submitted"


# ------------------------------------------------------------ staff confirmation
def test_confirm_sells_stock_posts_ledger_and_issues_tickets(session):
    jersey, ev, clerk = item(session, "Club jersey"), fan_event(session), staff(session)
    o = paid_order(session, [{"item_id": jersey.id, "qty": 2}], [{"event_id": ev.id, "qty": 3}])
    assert o.total == D("7900.00")
    before = jersey.stock_qty
    webshop.confirm_payment(session, o.ref, D("7900.00"), clerk.id, NOW)
    assert o.status == "paid" and o.confirmed_by == clerk.id and jersey.stock_qty == before - 2
    sale = session.get(Sale, o.sale_id)
    assert (sale.channel, sale.payment_method, sale.payment_ref, sale.total) == ("fan", "mobile_money", "QJK1A2B3C4", D("7000.00"))
    inc = ledger.summary(session)["income"]
    assert inc["merchandise"] == D("7000.00") and inc["ticket"] == D("900.00")
    tickets = list(session.scalars(select(Ticket).where(Ticket.order_id == o.id)))
    assert len(tickets) == 3 and len({t.code for t in tickets}) == 3 and all(len(t.code) == 10 for t in tickets)
    with pytest.raises(ValidationError, match="already confirmed"):
        webshop.confirm_payment(session, o.ref, D("7900.00"), clerk.id, NOW)


def test_confirm_requires_exact_amount_code_and_web_permission(session):
    jersey, clerk = item(session, "Club jersey"), staff(session)
    patron = staff(session, "patron", "pat1")
    nocode = order(session, [{"item_id": jersey.id, "qty": 1}])
    with pytest.raises(ValidationError, match="not submitted"):
        webshop.confirm_payment(session, nocode.ref, D("3500"), clerk.id, NOW)
    o = webshop.submit_payment(session, nocode.ref, PHONE, "QJK1A2B3C5", NOW)
    stock = jersey.stock_qty
    for amt in (D("3499.99"), D("3500.01"), D("0")):
        with pytest.raises(ValidationError, match="does not match"):
            webshop.confirm_payment(session, o.ref, amt, clerk.id, NOW)
    assert o.status == "payment_submitted" and jersey.stock_qty == stock
    for uid in (patron.id, None, 99999):
        with pytest.raises(PermissionDenied):
            webshop.confirm_payment(session, o.ref, D("3500"), uid, NOW)


def test_price_change_after_ordering_blocks_confirmation_and_rolls_back(session):
    jersey, clerk = item(session, "Club jersey"), staff(session)
    o = paid_order(session, [{"item_id": jersey.id, "qty": 2}])
    stock, income = jersey.stock_qty, ledger.summary(session)["gross_income"]
    jersey.unit_price = D("4000.00")
    session.flush()
    with pytest.raises(ValidationError, match="Prices changed"):
        webshop.confirm_payment(session, o.ref, o.total, clerk.id, NOW)
    session.refresh(jersey)
    assert jersey.stock_qty == stock and o.status == "payment_submitted" and o.sale_id is None
    assert ledger.summary(session)["gross_income"] == income


def test_reject_releases_reservation_and_cannot_touch_paid_orders(session):
    jersey, clerk = item(session, "Club jersey"), staff(session)
    a = order(session, [{"item_id": jersey.id, "qty": 1}])
    webshop.reject_order(session, a.ref, clerk.id, "wrong amount paid")
    assert a.status == "cancelled" and a.notes == "wrong amount paid"
    with pytest.raises(ValidationError):
        webshop.submit_payment(session, a.ref, PHONE, "QJK1A2B3C4", NOW)
    b = paid_order(session, [{"item_id": jersey.id, "qty": 1}], code="QJK1A2B3C9", phone="0722000111")
    webshop.confirm_payment(session, b.ref, b.total, clerk.id, NOW)
    with pytest.raises(ValidationError):
        webshop.reject_order(session, b.ref, clerk.id)


# ------------------------------------------------------------ tickets, capacity, gate
def test_capacity_is_shared_between_web_reservations_and_door_sales(session):
    ev, clerk = fan_event(session, capacity=5), staff(session)
    a = order(session, tickets=[{"event_id": ev.id, "qty": 4}])
    assert webshop.tickets_remaining(session, ev.id, NOW) == 1
    with pytest.raises(StockError, match="Only 1"):
        order(session, tickets=[{"event_id": ev.id, "qty": 2}], phone="0722000111")
    webshop.submit_payment(session, a.ref, PHONE, "QJK1A2B3C4", NOW)
    webshop.confirm_payment(session, a.ref, a.total, clerk.id, NOW)
    with pytest.raises(ValidationError, match="Only 1 ticket"):                      # door sale respects capacity too
        events.sell_tickets(session, ev.id, 2)
    events.sell_tickets(session, ev.id, 1)
    assert webshop.tickets_remaining(session, ev.id, NOW) == 0
    with pytest.raises(ValidationError, match="already sold"):
        webshop.set_ticketing(session, ev.id, 3)


def test_events_only_listed_when_actually_on_sale(session):
    on = fan_event(session)
    fb = session.scalar(select(Sport).where(Sport.name == "Football"))
    events.create_event(session, fb.id, "No ticketing", date(2026, 11, 25), opponent="A", ticket_price=100)
    past = fan_event(session, day=date(2026, 11, 1))
    closed = fan_event(session, day=date(2026, 12, 1))
    webshop.set_ticketing(session, closed.id, 10, sales_open=False)
    assert [e["id"] for e in webshop.list_ticketed_events(session, NOW)] == [on.id]
    for e in (past, closed):
        with pytest.raises(NotFound):
            order(session, tickets=[{"event_id": e.id, "qty": 1}])


def test_typed_code_check_in_is_a_manager_override_single_use_and_date_bound(session):
    ev, clerk = fan_event(session), staff(session)
    mgr, patron = staff(session, "manager", "mgr1"), staff(session, "patron", "pat1")
    o = paid_order(session, tickets=[{"event_id": ev.id, "qty": 2}])
    webshop.confirm_payment(session, o.ref, o.total, clerk.id, NOW)
    t1, t2 = [t.code for t in session.scalars(select(Ticket).where(Ticket.order_id == o.id))]
    with pytest.raises(PermissionDenied):                                              # a clerk cannot wave people in by code
        webshop.check_in(session, t1, clerk.id, EVENT_DAY)
    with pytest.raises(ValidationError, match="not today"):
        webshop.check_in(session, t1, mgr.id, NOW)
    r = webshop.check_in(session, t1.lower(), mgr.id, EVENT_DAY)                       # case-insensitive
    assert r["event"] == "Cup Final" and r["holder"] == "Wanjiru" and r["method"] == "manual override"
    with pytest.raises(ValidationError, match="ALREADY USED"):
        webshop.check_in(session, f"{t1[:5]}-{t1[5:]}", mgr.id, EVENT_DAY)             # dashes ignored
    webshop.check_in(session, t2, mgr.id, EVENT_DAY)
    with pytest.raises(NotFound):
        webshop.check_in(session, "ZZZZZZZZZZ", mgr.id, EVENT_DAY)
    with pytest.raises(PermissionDenied):
        webshop.check_in(session, t2, patron.id, EVENT_DAY)


# ------------------------------------------------------------ views
def test_staff_views_and_public_summary_do_not_leak(session):
    jersey, ev, clerk = item(session, "Club jersey"), fan_event(session), staff(session)
    unpaid = order(session, [{"item_id": jersey.id, "qty": 1}], phone="0722000111")
    awaiting = webshop.submit_payment(session, order(session, [{"item_id": jersey.id, "qty": 1}]).ref, PHONE, "QJK1A2B3C4", NOW)
    done = paid_order(session, tickets=[{"event_id": ev.id, "qty": 1}], code="QJK1A2B3C7", phone="0733000222")
    webshop.confirm_payment(session, done.ref, done.total, clerk.id, NOW)
    view = lambda v: {r["ref"] for r in webshop.staff_orders(session, v, NOW)}
    assert view("awaiting") == {awaiting.ref} and view("unpaid") == {unpaid.ref} and view("paid") == {done.ref}
    assert view("all") == {unpaid.ref, awaiting.ref, done.ref}
    summary = webshop.order_summary(session, done, NOW)
    assert summary["tickets"] and summary["status"] == "paid"
    assert not ({"phone", "mpesa_code", "email", "confirmed_by"} & set(summary))
    assert webshop.order_summary(session, unpaid, NOW)["tickets"] == []              # no tickets before payment
