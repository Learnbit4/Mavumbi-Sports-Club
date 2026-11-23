from collections import Counter
from decimal import Decimal as D

import pytest
from sqlalchemy import func, select

from app import seed
from app.errors import PermissionDenied, ValidationError
from app.models import AuditLog, Item, ItemSport, Sport, StockMovement
from app.services import auth, ledger, reports, store, webshop

PHONE = "0712345678"


def item(session, name):
    return session.scalar(select(Item).where(Item.name == name))


def users(session):
    return (auth.create_user(session, "mgr1", "password123", "manager").id,
            auth.create_user(session, "clerk1", "password123", "clerk").id)


# ------------------------------------------------------------ the catalogue itself
def test_every_one_of_the_15_games_has_a_proper_range(session):
    assert len(seed.SPORTS) == 15
    smap = store.item_sport_map(session)
    per_game = Counter(g for g, _c in smap.values())
    assert set(per_game) == set(seed.SPORTS) and min(per_game.values()) >= 5
    for game in seed.SPORTS:
        cats = {c for g, c in smap.values() if g == game}
        assert "Equipment" in cats, game                       # each game sells at least its core equipment
    assert {c for _g, c in smap.values()} <= set(store.CATEGORIES)
    assert sum(per_game.values()) >= 100


def test_catalogue_items_are_well_formed(session):
    rows = list(session.execute(select(Item, ItemSport, Sport.name).join(ItemSport, ItemSport.item_id == Item.id)
                                .join(Sport, Sport.id == ItemSport.sport_id)))
    for it, _link, game in rows:
        assert it.name.startswith(f"{game} - ") and it.channel == "fan"
        assert it.unit_price > 0 and it.max_stock > 0 and it.stock_qty == it.max_stock
    assert len({it.name for it, _l, _g in rows}) == len(rows)
    n = session.scalar(select(func.count()).select_from(StockMovement).where(StockMovement.reason == "restock"))
    assert n >= len(rows)                                       # opening stock is on the movement trail


def test_seeding_twice_adds_nothing_and_never_overwrites_your_edits(session):
    before = session.scalar(select(func.count()).select_from(Item))
    ball = item(session, "Football - Match ball (size 5)")
    ball.unit_price, ball.stock_qty = D("4100.00"), 7
    session.flush()
    seed.seed_reference_data(session)
    assert session.scalar(select(func.count()).select_from(Item)) == before
    assert (ball.unit_price, ball.stock_qty) == (D("4100.00"), 7)


# ------------------------------------------------------------ website data
def test_website_listing_carries_game_category_and_clean_names(session):
    merch = webshop.list_merchandise(session)
    ball = next(m for m in merch if m["name"] == "Football - Match ball (size 5)")
    assert (ball["sport"], ball["category"], ball["display_name"], ball["price"]) == ("Football", "Equipment", "Match ball (size 5)", "3500.00")
    jersey = next(m for m in merch if m["name"] == "Club jersey")
    assert jersey["sport"] is None and jersey["display_name"] == "Club jersey"
    assert merch[0]["sport"] is None                            # club-wide merchandise is listed first
    assert {m["sport"] for m in merch if m["sport"]} == set(seed.SPORTS)
    assert "Socks" not in {m["name"] for m in merch}            # member-store kit is not public


# ------------------------------------------------------------ selling sport items
def test_counter_sale_and_web_order_of_a_sport_item(session):
    mgr, clerk = users(session)
    boots = item(session, "Football - Boots (studs)")
    stock = boots.stock_qty
    res = store.sell(session, [{"item_id": boots.id, "qty": 2}], "cash", channel="fan", user_id=clerk)   # walk-in at the counter
    assert (res.sale.subtotal, res.sale.discount, res.sale.total) == (D("11000.00"), D("550.00"), D("10450.00"))   # over 10,000: 5% off
    assert boots.stock_qty == stock - 2
    o = webshop.create_order(session, "Wanjiru", PHONE, [{"item_id": boots.id, "qty": 1}], [])
    webshop.submit_payment(session, o.ref, PHONE, "QJK1A2B3C4")
    webshop.confirm_payment(session, o.ref, D("5500"), clerk)
    assert boots.stock_qty == stock - 3 and ledger.summary(session)["income"]["merchandise"] == D("15950.00")


def test_sport_items_are_not_sold_through_the_member_channel(session, make_member):
    m = make_member()
    with pytest.raises(ValidationError, match="not sold through"):
        store.sell(session, [{"item_id": item(session, "Chess - Roll-up board").id, "qty": 1}], "cash",
                   channel="member", person_id=m.person_id)


# ------------------------------------------------------------ managing the catalogue (admin/manager only)
def test_add_item_rules_and_permissions(session):
    mgr, clerk = users(session)
    fb = session.scalar(select(Sport).where(Sport.name == "Football"))
    it = store.add_item(session, "Football - Referee whistle", 650, 30, "fan", 12, sport_id=fb.id, category="Accessories", user_id=mgr)
    assert store.item_sport_map(session)[it.id] == ("Football", "Accessories") and it.stock_qty == 12
    with pytest.raises(PermissionDenied):
        store.add_item(session, "x", 100, 5, "fan", sport_id=None, category=None, user_id=clerk)
    for kw in (dict(name="Football - Referee whistle"), dict(unit_price=0), dict(category=None), dict(category="Toys"),
               dict(sport_id=None), dict(name=" ")):
        args = dict(name="Football - Flag", unit_price=300, max_stock=10, channel="fan", stock_qty=0,
                    sport_id=fb.id, category="Accessories", user_id=mgr)
        args.update(kw)
        with pytest.raises(ValidationError):
            store.add_item(session, args.pop("name"), args.pop("unit_price"), args.pop("max_stock"), **args)
    club = store.add_item(session, "Club keyring", 250, 50, "fan", 50, user_id=mgr)          # no game: club-wide
    assert club.id not in store.item_sport_map(session)


def test_set_price_is_audited_restricted_and_blocked_by_open_orders(session):
    mgr, clerk = users(session)
    ball = item(session, "Football - Match ball (size 5)")
    store.set_price(session, ball.id, 3900, mgr)
    assert ball.unit_price == D("3900.00")
    log = session.scalar(select(AuditLog).where(AuditLog.action == "price_changed"))
    assert "3500.00 -> 3900.00" in log.detail
    with pytest.raises(PermissionDenied):
        store.set_price(session, ball.id, 100, clerk)
    with pytest.raises(PermissionDenied):
        store.set_price(session, ball.id, 100, None)
    with pytest.raises(ValidationError):
        store.set_price(session, ball.id, 0, mgr)
    o = webshop.create_order(session, "Wanjiru", PHONE, [{"item_id": ball.id, "qty": 1}], [])
    with pytest.raises(ValidationError, match="open web order"):
        store.set_price(session, ball.id, 4000, mgr)
    webshop.reject_order(session, o.ref, clerk)
    store.set_price(session, ball.id, 4000, mgr)
    assert ball.unit_price == D("4000.00")


def test_stock_count_adjusts_and_is_logged(session):
    mgr, clerk = users(session)
    ball = item(session, "Football - Training ball (size 5)")     # max 40
    store.adjust_stock(session, ball.id, 12, mgr)
    last = session.scalars(select(StockMovement).where(StockMovement.item_id == ball.id).order_by(StockMovement.id.desc())).first()
    assert (ball.stock_qty, last.reason, last.change, last.resulting_qty) == (12, "adjustment", -28, 12)
    n = session.scalar(select(func.count()).select_from(StockMovement).where(StockMovement.item_id == ball.id))
    store.adjust_stock(session, ball.id, 12, mgr)                  # same count: nothing to record
    assert session.scalar(select(func.count()).select_from(StockMovement).where(StockMovement.item_id == ball.id)) == n
    for bad in (-1, 41):
        with pytest.raises(ValidationError):
            store.adjust_stock(session, ball.id, bad, mgr)
    with pytest.raises(PermissionDenied):
        store.adjust_stock(session, ball.id, 5, clerk)


def test_stock_report_shows_game_category_and_price(session):
    rep = reports.stock_levels(session)
    assert rep.headers[:4] == ["ID", "Item", "Game", "Category"] and "Price" in rep.headers
    row = next(r for r in rep.rows if r[1] == "Rugby - Tackle bag")
    assert row[2:4] == ["Rugby", "Equipment"] and row[5] == D("9000.00")
    assert next(r for r in rep.rows if r[1] == "Socks")[2] == "General"
    assert all(len(r) == len(rep.headers) for r in rep.rows)
