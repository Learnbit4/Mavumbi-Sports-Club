import io
from datetime import time, timedelta
from decimal import Decimal as D

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select

from app import db
from app.models import Sport, Supporter, Ticket
from app.services import auth, events, seating, supporters, webshop
from app.services.timeutil import nairobi_today, utcnow
from web.main import create_app
from web.settings import WebSettings

PHONE, FRIEND = "0712345678", "0788111222"


def png(size=(600, 600), color=(120, 60, 200)):
    b = io.BytesIO()
    Image.new("RGB", size, color).save(b, "PNG")
    return b.getvalue()


@pytest.fixture
def shop(session):
    """Seeded DB + staff + a match TODAY (kickoff 23:59 Nairobi, so its QR window is open now)."""
    with db.session_scope() as s:
        mgr = auth.create_user(s, "mgr1", "password123", "manager").id
        clerk = auth.create_user(s, "clerk1", "password123", "clerk").id
        fb = s.scalar(select(Sport).where(Sport.name == "Football"))
        ev = events.create_event(s, fb.id, "Derby Day", nairobi_today(), "Mavumbi Grounds", opponent="Nyali FC", ticket_price=300)
        webshop.set_ticketing(s, ev.id, 5)
        seating.set_event_plan(s, ev.id, time(23, 59), 2000, 25, mgr)
        ids = {"mgr": mgr, "clerk": clerk, "event": ev.id}
    return TestClient(create_app(WebSettings())), ids


def register(client, phone=PHONE, name="Amina Wanjiku", **over):
    body = {"name": name, "phone": phone, "password": "s3cretpass", "adult": True}
    body.update(over)
    return client.post("/api/supporters/register", json=body)


def csrf(resp):
    return {"X-CSRF-Token": resp.json()["csrf"]}


def activate(ids, phone="254712345678", amount="1200"):
    with db.session_scope() as s:
        sid = s.scalar(select(Supporter.id).where(Supporter.phone == phone))
        supporters.approve_and_activate(s, sid, D(amount), ids["clerk"])


def journey_to_active(client, ids, phone=PHONE, name="Amina Wanjiku", code="FEECODE001"):
    r = register(client, phone, name)
    h = csrf(r)
    assert client.post("/api/supporters/photo", files={"file": ("me.png", png(), "image/png")}, headers=h).status_code == 200
    assert client.post("/api/supporters/payment", json={"mpesa_code": code}, headers=h).status_code == 200
    activate(ids, rules_phone(phone))
    return h


def rules_phone(p):
    return "254" + p[1:]


# ------------------------------------------------------------ account and session
def test_register_sets_a_locked_down_cookie_and_returns_no_secrets(shop):
    client, _ = shop
    r = register(client)
    assert r.status_code == 201
    cookie = r.headers["set-cookie"].lower()
    assert "mvb_session=" in cookie and "httponly" in cookie and "samesite=strict" in cookie
    body = r.json()
    assert body["supporter"]["status"] == "registered" and body["supporter"]["supporter_no"] is None   # no ID before payment
    assert body["supporter"]["photo"] == "none" and body["supporter"]["payment"] == "pending" and body["supporter"]["fee"] == "1200.00"
    assert not ({"password", "password_hash", "token"} & set(body["supporter"])) and len(body["csrf"]) >= 30
    assert client.get("/api/supporters/me").json()["supporter"]["name"] == "Amina Wanjiku"
    assert TestClient(create_app(WebSettings())).get("/api/supporters/me").status_code == 401           # no cookie, no access


def test_secure_flag_follows_the_deployment_setting(shop):
    secure = TestClient(create_app(WebSettings(cookie_secure=True)), base_url="https://testserver")
    assert "secure" in register(secure).headers["set-cookie"].lower()


@pytest.mark.parametrize("over,code", [(dict(adult=False), 400), (dict(password="short"), 422), (dict(phone="0812345678"), 400),
                                       (dict(name="A"), 422), (dict(email="nope"), 400)])
def test_registration_validation(shop, over, code):
    client, _ = shop
    r = register(client, **over)
    assert r.status_code == code and isinstance(r.json()["detail"], str)
    assert register(client).status_code == 201
    assert register(TestClient(create_app(WebSettings()))).status_code == 400                           # same phone again


def test_login_failures_lock_the_account_and_never_reveal_which_part_was_wrong(shop):
    client, _ = shop
    register(client)
    anon = TestClient(create_app(WebSettings()))
    msgs = {anon.post("/api/supporters/login", json={"phone": p, "password": "wrongpass1"}).json()["detail"]
            for p in (PHONE, "0799999999")}
    assert len(msgs) == 1                                                                                # same message either way
    for _ in range(4):
        anon.post("/api/supporters/login", json={"phone": PHONE, "password": "wrongpass1"})
    assert anon.post("/api/supporters/login", json={"phone": PHONE, "password": "s3cretpass"}).status_code == 401   # locked
    with db.session_scope() as s:
        s.scalar(select(Supporter)).locked_until = utcnow() - timedelta(minutes=1)
    ok = anon.post("/api/supporters/login", json={"phone": PHONE, "password": "s3cretpass"})
    assert ok.status_code == 200 and "mvb_session" in ok.headers["set-cookie"]


def test_every_change_needs_the_csrf_token(shop):
    client, _ = shop
    h = csrf(register(client))
    for path, kw in (("/api/supporters/payment", dict(json={"mpesa_code": "QJK1A2B3C4"})),
                     ("/api/supporters/photo", dict(files={"file": ("me.png", png(), "image/png")})),
                     ("/api/supporters/logout", {})):
        assert client.post(path, **kw).status_code == 403
        assert client.post(path, headers={"X-CSRF-Token": "wrong" * 8}, **kw).status_code == 403
    assert client.post("/api/supporters/photo", files={"file": ("me.png", png(), "image/png")}, headers=h).status_code == 200
    assert client.post("/api/supporters/logout", headers=h).status_code == 200
    assert client.get("/api/supporters/me").status_code == 401                                          # cookie is gone


# ------------------------------------------------------------ photo upload
def test_photo_upload_limits_and_private_access(shop):
    client, _ = shop
    h = csrf(register(client))
    assert client.get("/api/supporters/photo").status_code == 404
    up = lambda data, name="me.png", mime="image/png": client.post("/api/supporters/photo", files={"file": (name, data, mime)}, headers=h)
    r = up(png())
    assert r.status_code == 200 and r.json()["supporter"]["photo"] == "pending"
    got = client.get("/api/supporters/photo")
    assert got.headers["content-type"] == "image/jpeg" and "no-store" in got.headers["cache-control"]
    assert Image.open(io.BytesIO(got.content)).size == (480, 480)
    assert TestClient(create_app(WebSettings())).get("/api/supporters/photo").status_code == 401        # photos are private
    assert up(b"<script>alert(1)</script>", "evil.jpg", "image/jpeg").status_code == 400
    assert up(b"%PDF-1.4 not an image", "doc.png", "image/png").json()["detail"].startswith("That file is not a valid photo")
    assert up(png((100, 100))).status_code == 400
    assert up(b"0" * 6_500_000).status_code == 413
    bomb = io.BytesIO()
    Image.new("1", (8000, 8000)).save(bomb, "PNG")
    assert up(bomb.getvalue()).status_code == 400


def test_payment_needs_the_photo_first_and_a_real_code(shop):
    client, _ = shop
    h = csrf(register(client))
    assert client.post("/api/supporters/payment", json={"mpesa_code": "QJK1A2B3C4"}, headers=h).json()["detail"].startswith("Please upload your photo")
    client.post("/api/supporters/photo", files={"file": ("me.png", png(), "image/png")}, headers=h)
    assert client.post("/api/supporters/payment", json={"mpesa_code": "bad!"}, headers=h).status_code in (400, 422)
    assert client.post("/api/supporters/payment", json={"mpesa_code": "QJK1A2B3C4"}, headers=h).json()["supporter"]["payment"] == "submitted"


# ------------------------------------------------------------ the whole journey
def test_supporter_journey_from_registration_to_a_transferred_ticket(shop):
    client, ids = shop
    h = csrf(register(client))
    client.post("/api/supporters/photo", files={"file": ("me.png", png(), "image/png")}, headers=h)
    client.post("/api/supporters/payment", json={"mpesa_code": "FEECODE001"}, headers=h)
    me = client.get("/api/supporters/me").json()["supporter"]
    assert (me["status"], me["payment"], me["supporter_no"], me["id_card_ready"]) == ("registered", "submitted", None, False)
    assert client.get("/api/supporters/id-card.png").status_code == 400                                 # no ID until staff confirm
    activate(ids)
    me = client.get("/api/supporters/me").json()["supporter"]
    assert me["status"] == "active" and me["supporter_no"].startswith("SUP-") and me["seat"] and me["id_card_ready"]
    card = client.get("/api/supporters/id-card.png")
    assert card.headers["content-type"] == "image/png" and Image.open(io.BytesIO(card.content)).size == (1011, 638)

    ev = client.get("/api/events").json()[0]
    assert ev["season_seat_bookable"] and ev["vip"]["price_for_you"] == "2000.00" and ev["vip"]["public_price"] == "2500.00"
    guest_ev = TestClient(create_app(WebSettings())).get("/api/events").json()[0]
    assert not guest_ev["season_seat_bookable"] and guest_ev["vip"]["price_for_you"] == "2500.00"

    o = client.post("/api/orders", json={"season_events": [ids["event"]], "vip": [{"event_id": ids["event"], "qty": 1}]}, headers=h)
    assert o.status_code == 201 and o.json()["total"] == "2300.00"                                      # name/phone come from the account
    assert {l["name"].split(":")[0] for l in o.json()["lines"]} == {"Season seat", "VIP seat"}
    ref = o.json()["ref"]
    assert client.post(f"/api/orders/{ref}/payment", json={"phone": PHONE, "mpesa_code": "SEATCODE01"}).status_code == 200
    with db.session_scope() as s:
        webshop.confirm_payment(s, ref, D("2300"), ids["clerk"])

    mine = client.get("/api/supporters/tickets").json()
    assert len(mine) == 2 and all(t["can_transfer"] and t["qr_state"] == "open" for t in mine)
    code = next(t["code"] for t in mine if t["tier"] == "season")
    live = client.post("/api/tickets/qr", json={"code": code, "phone": PHONE})
    assert live.status_code == 200 and live.json()["image"].startswith("data:image/png;base64,") and live.json()["step"] == 30

    tr = client.post("/api/supporters/transfers", json={"code": code, "to_name": "Brian Friend", "to_phone": FRIEND}, headers=h)
    assert tr.status_code == 201 and len(tr.json()["transfer_code"]) == 8
    friend = TestClient(create_app(WebSettings()))                                                       # a different person, no account
    assert friend.post("/api/tickets/claim", json={"transfer_code": tr.json()["transfer_code"], "phone": "0799999999"}).status_code == 404
    got = friend.post("/api/tickets/claim", json={"transfer_code": tr.json()["transfer_code"], "phone": FRIEND})
    assert got.status_code == 200 and got.json()["holder"] == "Brian Friend" and got.json()["tier"] == "season"
    assert client.post("/api/tickets/qr", json={"code": code, "phone": PHONE}).status_code == 404       # old holder is locked out
    assert friend.post("/api/tickets/qr", json={"code": code, "phone": FRIEND}).status_code == 200
    assert [t["tier"] for t in client.get("/api/supporters/tickets").json()] == ["vip"]
    assert len(client.get("/api/supporters/orders").json()) == 1


def test_transfer_endpoints_need_login_csrf_and_a_valid_supporter(shop):
    client, ids = shop
    h = journey_to_active(client, ids)
    o = client.post("/api/orders", json={"season_events": [ids["event"]]}, headers=h).json()
    client.post(f"/api/orders/{o['ref']}/payment", json={"phone": PHONE, "mpesa_code": "SEATCODE01"})
    with db.session_scope() as s:
        webshop.confirm_payment(s, o["ref"], D("300"), ids["clerk"])
    code = client.get("/api/supporters/tickets").json()[0]["code"]
    body = {"code": code, "to_name": "Brian Friend", "to_phone": FRIEND}
    assert TestClient(create_app(WebSettings())).post("/api/supporters/transfers", json=body).status_code == 401
    assert client.post("/api/supporters/transfers", json=body).status_code == 403
    assert client.post("/api/supporters/transfers", json=dict(body, to_phone=PHONE), headers=h).status_code == 400
    tr = client.post("/api/supporters/transfers", json=body, headers=h).json()
    other = TestClient(create_app(WebSettings()))
    oh = csrf(register(other, "0722000111", "Other Fan"))
    assert other.post(f"/api/supporters/transfers/{tr['transfer_id']}/cancel", headers=oh).status_code == 404   # not theirs
    assert client.post(f"/api/supporters/transfers/{tr['transfer_id']}/cancel", headers=h).status_code == 200


# ------------------------------------------------------------ guests, seats and abuse
def test_guests_pay_more_for_vip_and_cannot_book_season_seats(shop):
    client, ids = shop
    g = client.post("/api/orders", json={"name": "Wanjiru", "phone": "0744000222", "vip": [{"event_id": ids["event"], "qty": 2}]})
    assert g.status_code == 201 and g.json()["total"] == "5000.00"
    assert client.post("/api/orders", json={"name": "Wanjiru", "phone": "0744000222", "season_events": [ids["event"]]}).status_code == 401
    assert client.post("/api/orders", json={"name": "W", "phone": "0744000222", "vip": [{"event_id": ids["event"], "qty": 5}]}).status_code == 422


def test_a_logged_in_cookie_without_the_csrf_header_cannot_use_supporter_perks(shop):
    client, ids = shop
    h = journey_to_active(client, ids)
    assert client.post("/api/orders", json={"season_events": [ids["event"]]}).status_code == 403            # cookie but no token
    forged = client.post("/api/orders", json={"name": "Wanjiru", "phone": "0744000333", "vip": [{"event_id": ids["event"], "qty": 1}]})
    assert forged.status_code == 201 and forged.json()["total"] == "2500.00"                                # treated as a guest
    ok = client.post("/api/orders", json={"vip": [{"event_id": ids["event"], "qty": 1}]}, headers=h)
    assert ok.json()["total"] == "2000.00"


def test_ticket_endpoints_do_not_leak_and_locked_tickets_say_when_they_open(shop):
    client, ids = shop
    with db.session_scope() as s:
        fb = s.scalar(select(Sport).where(Sport.name == "Football"))
        far = events.create_event(s, fb.id, "Far away", nairobi_today() + timedelta(days=30), "Mavumbi Grounds", opponent="X FC", ticket_price=100)
        webshop.set_ticketing(s, far.id, 5)
    o = client.post("/api/orders", json={"name": "Wanjiru", "phone": "0744000222", "tickets": [{"event_id": far.id, "qty": 1}]}).json()
    client.post(f"/api/orders/{o['ref']}/payment", json={"phone": "0744000222", "mpesa_code": "FARCODE001"})
    with db.session_scope() as s:
        webshop.confirm_payment(s, o["ref"], D("100"), ids["clerk"])
        code = s.scalar(select(Ticket.code))
    locked = client.post("/api/tickets/qr", json={"code": code, "phone": "0744000222"})
    assert locked.status_code == 400 and "unlocks at" in locked.json()["detail"]
    wrong = client.post("/api/tickets/lookup", json={"code": code, "phone": "0799999999"})
    nope = client.post("/api/tickets/lookup", json={"code": "NOPENOPE12", "phone": "0744000222"})
    assert wrong.status_code == nope.status_code == 404 and wrong.json() == nope.json()
    view = client.post("/api/tickets/lookup", json={"code": code, "phone": "0744000222"}).json()
    assert view["qr_state"] == "locked" and not ({"qr_secret", "holder_phone", "phone"} & set(view))


def test_registration_and_login_are_rate_limited(shop):
    client, _ = shop
    codes = [client.post("/api/supporters/register", json={"name": "A", "phone": "0712345678", "password": "x"}).status_code for _ in range(6)]
    assert codes[:5] == [422] * 5 and codes[5] == 429
    fresh = TestClient(create_app(WebSettings()))
    codes = [fresh.post("/api/supporters/login", json={"phone": "0799999999", "password": "nope"}).status_code for _ in range(11)]
    assert codes[:10] == [401] * 10 and codes[10] == 429
