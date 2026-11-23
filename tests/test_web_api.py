from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import db
from app.models import Item, Sport, Ticket
from app.services import auth, events, webshop
from web.main import create_app
from web.settings import WebSettings

PHONE = "0712345678"


@pytest.fixture
def shop(session):
    """Seeded DB (via the `session` fixture) + a staff user and an on-sale event, all committed."""
    with db.session_scope() as s:
        fb = s.scalar(select(Sport).where(Sport.name == "Football"))
        ev = events.create_event(s, fb.id, "Cup Final", date(2099, 1, 1), "Mavumbi Grounds", opponent="Nyali FC", ticket_price=300)
        webshop.set_ticketing(s, ev.id, 5)
        clerk = auth.create_user(s, "clerk1", "password123", "clerk")
        ids = {"event": ev.id, "clerk": clerk.id,
               "jersey": s.scalar(select(Item.id).where(Item.name == "Club jersey")),
               "member_item": s.scalar(select(Item.id).where(Item.name == "Socks"))}
    return TestClient(create_app(WebSettings())), ids


def place(client, ids, **over):
    body = {"name": "Wanjiru", "phone": PHONE, "items": [{"item_id": ids["jersey"], "qty": 1}], "tickets": []}
    body.update(over)
    return client.post("/api/orders", json=body)


def test_page_assets_and_security_headers(shop):
    client, _ = shop
    r = client.get("/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "DENY"
    assert client.get("/static/app.js").status_code == 200 and client.get("/static/style.css").status_code == 200
    assert client.get("/docs").status_code == 404          # API docs are off by default
    assert client.get("/api/health").json() == {"ok": True}
    assert client.get("/api/merchandise").headers["cache-control"] == "no-store"


def test_catalogue(shop):
    client, ids = shop
    merch = {m["name"]: m for m in client.get("/api/merchandise").json()}
    assert merch["Club jersey"]["price"] == "3500.00" and merch["Club jersey"]["in_stock"]
    assert "Socks" not in merch                                         # member-store items are not public
    ball = merch["Football - Match ball (size 5)"]
    assert (ball["sport"], ball["category"], ball["display_name"]) == ("Football", "Equipment", "Match ball (size 5)")
    assert len({m["sport"] for m in merch.values() if m["sport"]}) == 15   # all 15 games are on the website
    ev = client.get("/api/events").json()[0]
    assert (ev["title"], ev["price"], ev["remaining"]) == ("Cup Final", "300.00", 5)
    assert "club_name" in client.get("/api/config").json()


def test_full_guest_lifecycle(shop):
    client, ids = shop
    r = place(client, ids, items=[{"item_id": ids["jersey"], "qty": 2}], tickets=[{"event_id": ids["event"], "qty": 2}])
    assert r.status_code == 201
    o = r.json()
    assert o["total"] == "7600.00" and o["status"] == "pending" and o["tickets"] == []
    ref = o["ref"]
    assert client.post("/api/orders/lookup", json={"ref": ref, "phone": "+254 712 345 678"}).json()["status"] == "pending"
    bad = client.post("/api/orders/lookup", json={"ref": ref, "phone": "0799999999"})
    assert bad.status_code == 404 and bad.json()["detail"] == "No order matches that reference and phone number"
    pay = client.post(f"/api/orders/{ref}/payment", json={"phone": PHONE, "mpesa_code": "QJK1A2B3C4"})
    assert pay.status_code == 200 and pay.json()["status"] == "payment_submitted" and pay.json()["tickets"] == []
    assert client.post(f"/api/orders/{ref}/payment", json={"phone": PHONE, "mpesa_code": "QJK1A2B3C5"}).status_code == 400
    with db.session_scope() as s:                                       # staff confirm in the desktop app
        webshop.confirm_payment(s, ref, "7600.00", ids["clerk"])
    done = client.post("/api/orders/lookup", json={"ref": ref, "phone": PHONE}).json()
    assert done["status"] == "paid" and len(done["tickets"]) == 2
    assert not ({"phone", "mpesa_code", "email"} & set(done))
    with db.session_scope() as s:
        assert s.scalar(select(Ticket.id).where(Ticket.code == done["tickets"][0]["code"])) is not None


def test_server_ignores_client_prices(shop):
    client, ids = shop
    r = client.post("/api/orders", json={"name": "Wanjiru", "phone": PHONE, "price": 1, "total": "1.00",
                                         "items": [{"item_id": ids["jersey"], "qty": 1, "price": 1, "unit_price": "0.01"}]})
    assert r.status_code == 201 and r.json()["total"] == "3500.00"


@pytest.mark.parametrize("body,code", [
    ({"phone": "123"}, 422),                                    # too short for the schema
    ({"phone": "0812345678"}, 400),                             # not a Kenyan mobile
    ({"items": []}, 400),                                       # empty basket
    ({"items": [{"item_id": 1, "qty": 0}]}, 422),
    ({"items": [{"item_id": 99999, "qty": 1}]}, 404),
    ({"name": "x"}, 422),
    ({"email": "nope"}, 400),
])
def test_bad_requests_get_clean_errors(shop, body, code):
    client, ids = shop
    r = place(client, ids, **body)
    assert r.status_code == code and isinstance(r.json()["detail"], str)


def test_stock_conflict_and_member_items_not_orderable(shop):
    client, ids = shop
    with db.session_scope() as s:
        s.get(Item, ids["jersey"]).stock_qty = 1
    assert place(client, ids, items=[{"item_id": ids["jersey"], "qty": 2}]).status_code == 409
    assert place(client, ids, items=[{"item_id": ids["member_item"], "qty": 1}]).status_code == 404
    assert place(client, ids, items=[], tickets=[{"event_id": ids["event"], "qty": 9}]).status_code == 409


def test_oversized_body_and_rate_limit(shop):
    client, ids = shop
    big = client.post("/api/orders", content=b"x" * 30_000, headers={"content-type": "application/json"})
    assert big.status_code == 413
    codes = [client.post("/api/orders", json={"name": "Wanjiru", "phone": PHONE, "items": [], "tickets": []}).status_code
             for _ in range(11)]
    assert codes[:10] == [400] * 10 and codes[10] == 429        # 10 orders/hour/IP, then blocked
    assert client.get("/api/merchandise").status_code == 200     # read endpoints are not limited
