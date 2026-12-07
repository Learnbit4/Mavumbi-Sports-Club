"""Reference data: the 15 games, roles, the store price list, and SAMPLE equipment/merchandise.

Prices for store items come from the case study. Equipment market values and fan-merchandise
prices are SAMPLE values: edit them to real figures before relying on surcharge totals.
"""
from sqlalchemy import select

from .models import Equipment, Item, ItemSport, Role, Seat, Sport, StockMovement

SPORTS = ["Swimming", "Hockey", "Lawn tennis", "Table tennis", "Darts", "Badminton", "Volleyball", "Basketball",
          "Netball", "Football", "Baseball", "Rugby", "Pool", "Chess", "Draft"]
ROLES = ["Member", "Captain", "Patron", "Manager", "Assistant manager", "Store clerk", "Fan", "Sponsor contact"]
# name, price, (min, max) for variable pricing, max stock
MEMBER_ITEMS = [("Blommer", 250, None, 100), ("Games shorts", 750, None, 100), ("Hockey stick", 2000, None, 50),
                ("Socks", 350, None, 150), ("Sports shoes", 1000, (1000, 4000), 80), ("Track suit", 1000, None, 80),
                ("T-shirt", 800, None, 150), ("Wrapper", 450, None, 100)]
FAN_ITEMS = [("Club jersey", 3500, 200), ("Club scarf", 1200, 200), ("Club cap", 900, 150)]  # SAMPLE prices
EQUIPMENT = [("Hockey stick (club)", "Hockey", 2000, 12), ("Football (match)", "Football", 3000, 10),
             ("Volleyball", "Volleyball", 2500, 6), ("Basketball", "Basketball", 3000, 6),
             ("Netball", "Netball", 2500, 6), ("Rugby ball", "Rugby", 3500, 6), ("Badminton racket", "Badminton", 2500, 8),
             ("Table tennis bat", "Table tennis", 1200, 8), ("Chess set", "Chess", 1500, 6), ("Pool cue", "Pool", 2500, 6),
             ("Tennis racket", "Lawn tennis", 5000, 6), ("Swim goggles", "Swimming", 800, 10),
             ("Baseball bat", "Baseball", 4000, 6), ("Dart set", "Darts", 1000, 6), ("Draft board", "Draft", 1200, 6)]


CATEGORIES = ("Equipment", "Apparel", "Protective", "Accessories")
# SAMPLE catalogue: (name, price Ksh, max stock, category). Replace prices and stock counts with real figures
# (Store tab -> Set price / Stock count). Stored as "<Game> - <name>"; sold through the public club shop.
SPORT_ITEMS = {
    "Swimming": [("Swim cap", 500, 60, "Accessories"), ("Goggles", 1200, 50, "Accessories"), ("Swimsuit", 2500, 30, "Apparel"),
                 ("Swim trunks", 1500, 30, "Apparel"), ("Kickboard", 1800, 20, "Equipment"), ("Pull buoy", 1500, 20, "Equipment"),
                 ("Nose clip and ear plugs", 400, 60, "Protective"), ("Microfibre towel", 1200, 40, "Accessories")],
    "Hockey": [("Stick", 3500, 30, "Equipment"), ("Match ball", 800, 40, "Equipment"), ("Shin guards", 1800, 30, "Protective"),
               ("Mouth guard", 700, 40, "Protective"), ("Goalkeeper gloves", 3500, 10, "Protective"),
               ("Goalkeeper helmet", 4500, 6, "Protective"), ("Stick bag", 2000, 20, "Accessories"), ("Grip tape", 300, 60, "Accessories")],
    "Lawn tennis": [("Racket", 6500, 20, "Equipment"), ("Balls (can of 3)", 800, 60, "Equipment"), ("Overgrip (3-pack)", 700, 40, "Accessories"),
                    ("Tennis shoes", 5500, 20, "Apparel"), ("Wristband and headband set", 600, 40, "Apparel"),
                    ("Racket bag", 3500, 15, "Accessories"), ("Racket string set", 1500, 25, "Accessories")],
    "Table tennis": [("Bat", 2200, 30, "Equipment"), ("Balls (pack of 6)", 600, 60, "Equipment"), ("Net and post set", 1800, 15, "Equipment"),
                     ("Table (folding)", 28000, 4, "Equipment"), ("Shoes", 3500, 20, "Apparel"), ("Bat case", 800, 30, "Accessories"),
                     ("Rubber cleaner", 500, 30, "Accessories")],
    "Darts": [("Dart set (steel tip)", 1800, 30, "Equipment"), ("Dartboard (bristle)", 3500, 12, "Equipment"),
              ("Dartboard cabinet", 6500, 6, "Equipment"), ("Flights (set of 12)", 400, 60, "Accessories"),
              ("Shafts (set of 6)", 500, 50, "Accessories"), ("Dart case", 900, 25, "Accessories"), ("Throw mat", 2500, 10, "Accessories")],
    "Badminton": [("Racket", 3200, 30, "Equipment"), ("Shuttlecocks (tube of 6)", 1200, 60, "Equipment"),
                  ("Net and posts", 6500, 8, "Equipment"), ("Overgrip", 500, 50, "Accessories"), ("Court shoes", 4500, 20, "Apparel"),
                  ("Racket bag", 2500, 20, "Accessories"), ("Racket string set", 1200, 30, "Accessories")],
    "Volleyball": [("Match ball", 3200, 25, "Equipment"), ("Net and posts system", 12000, 5, "Equipment"), ("Knee pads", 1500, 30, "Protective"),
                   ("Court shoes", 5500, 20, "Apparel"), ("Ball pump", 700, 30, "Accessories"), ("Playing jersey", 1200, 40, "Apparel"),
                   ("Ankle brace", 1200, 25, "Protective")],
    "Basketball": [("Ball (size 7)", 3500, 25, "Equipment"), ("Wall-mount hoop and backboard", 18000, 4, "Equipment"),
                   ("Jersey and shorts set", 2500, 40, "Apparel"), ("Basketball shoes", 7000, 20, "Apparel"),
                   ("Ball pump and needles", 700, 30, "Accessories"), ("Ankle brace", 1500, 25, "Protective"),
                   ("Mouth guard", 700, 40, "Protective")],
    "Netball": [("Ball (size 5)", 2800, 30, "Equipment"), ("Goal post (set)", 15000, 4, "Equipment"), ("Bibs (set of 7)", 3500, 12, "Apparel"),
                ("Netball shoes", 5000, 20, "Apparel"), ("Knee support", 1500, 30, "Protective"), ("Netball dress", 2200, 30, "Apparel"),
                ("Ball pump", 700, 30, "Accessories")],
    "Football": [("Match ball (size 5)", 3500, 30, "Equipment"), ("Training ball (size 5)", 1800, 40, "Equipment"),
                 ("Boots (studs)", 5500, 30, "Apparel"), ("Shin guards", 1200, 40, "Protective"), ("Goalkeeper gloves", 3200, 12, "Protective"),
                 ("Goal net (pair)", 6500, 6, "Equipment"), ("Corner flags (set of 4)", 1800, 10, "Equipment"),
                 ("Training cones (set of 20)", 900, 20, "Equipment"), ("Team bibs (set of 10)", 2500, 15, "Apparel"),
                 ("Playing socks", 450, 80, "Apparel")],
    "Baseball": [("Bat (aluminium)", 6500, 15, "Equipment"), ("Baseballs (pack of 6)", 1500, 30, "Equipment"),
                 ("Fielder's glove", 5500, 15, "Protective"), ("Batting helmet", 4500, 12, "Protective"),
                 ("Catcher's gear set", 15000, 3, "Protective"), ("Bases (set of 4)", 6000, 5, "Equipment"),
                 ("Batting gloves", 2200, 20, "Protective"), ("Cap", 1200, 40, "Apparel")],
    "Rugby": [("Match ball (size 5)", 3500, 25, "Equipment"), ("Mouth guard", 700, 40, "Protective"), ("Scrum cap", 2200, 20, "Protective"),
              ("Shoulder pads", 2800, 20, "Protective"), ("Boots", 6000, 20, "Apparel"), ("Tackle bag", 9000, 5, "Equipment"),
              ("Kicking tee", 600, 30, "Accessories"), ("Playing jersey", 3000, 30, "Apparel")],
    "Pool": [("Cue (2-piece)", 3500, 15, "Equipment"), ("Ball set (16 balls)", 6500, 8, "Equipment"), ("Triangle rack", 1200, 12, "Equipment"),
             ("Cue chalk (box of 12)", 600, 40, "Accessories"), ("Cue tips (pack of 5)", 700, 30, "Accessories"),
             ("Cue case", 3500, 10, "Accessories"), ("Table cloth", 9500, 4, "Equipment")],
    "Chess": [("Tournament set (weighted pieces)", 3000, 20, "Equipment"), ("Roll-up board", 1200, 30, "Equipment"),
              ("Digital clock", 4500, 12, "Equipment"), ("Wooden board", 3500, 15, "Equipment"),
              ("Scorebook and pencils", 500, 40, "Accessories"), ("Carry bag", 900, 25, "Accessories")],
    "Draft": [("Draughts set (board and pieces)", 1500, 25, "Equipment"), ("Roll-up board", 1000, 25, "Equipment"),
              ("Tournament board (wooden)", 3200, 10, "Equipment"), ("Spare pieces (set of 24)", 600, 30, "Accessories"),
              ("Game clock", 4500, 8, "Equipment")],
}


def seed_sport_items(session) -> None:
    """Idempotent: adds the sample catalogue for all 15 games; never overwrites prices or stock you have set."""
    for sport_name, rows in SPORT_ITEMS.items():
        sid = session.scalar(select(Sport.id).where(Sport.name == sport_name))
        for name, price, mx, cat in rows:
            full = f"{sport_name} - {name}"
            it = session.scalar(select(Item).where(Item.name == full))
            if it is None:
                it = Item(name=full, channel="fan", unit_price=price, max_stock=mx, stock_qty=mx)
                session.add(it)
                session.flush()
                session.add(StockMovement(item_id=it.id, change=mx, reason="restock", resulting_qty=mx))
            if session.get(ItemSport, it.id) is None:
                session.add(ItemSport(item_id=it.id, sport_id=sid, category=cat))
    session.flush()


def seed_seating(session) -> None:
    """SAMPLE stadium, only when no seats exist yet (so it never overrides a plan you made): 200 supporter seats
    and 40 VIP seats. Replace with your real seating plan (Supporters tab -> Seating)."""
    if session.scalar(select(Seat.id).limit(1)) is not None:
        return
    for section, tier, rows, per_row in (("East Stand", "supporter", 10, 20), ("VIP Pavilion", "vip", 4, 10)):
        for r in range(rows):
            for n in range(1, per_row + 1):
                session.add(Seat(section=section, row_label="ABCDEFGHIJKLMNOPQRSTUVWXYZ"[r], number=n, tier=tier))
    session.flush()


def seed_reference_data(session) -> None:
    for n in SPORTS:
        if not session.scalar(select(Sport).where(Sport.name == n)):
            session.add(Sport(name=n))
    for n in ROLES:
        if not session.scalar(select(Role).where(Role.name == n)):
            session.add(Role(name=n))
    session.flush()
    for n, price, rng, mx in MEMBER_ITEMS:
        if not session.scalar(select(Item).where(Item.name == n)):
            it = Item(name=n, channel="member", unit_price=price, max_stock=mx, stock_qty=mx,
                      price_min=rng[0] if rng else None, price_max=rng[1] if rng else None)
            session.add(it)
            session.flush()
            session.add(StockMovement(item_id=it.id, change=mx, reason="restock", resulting_qty=mx))
    for n, price, mx in FAN_ITEMS:
        if not session.scalar(select(Item).where(Item.name == n)):
            it = Item(name=n, channel="fan", unit_price=price, max_stock=mx, stock_qty=mx)
            session.add(it)
            session.flush()
            session.add(StockMovement(item_id=it.id, change=mx, reason="restock", resulting_qty=mx))
    for n, sport, val, qty in EQUIPMENT:
        if not session.scalar(select(Equipment).where(Equipment.name == n)):
            sid = session.scalar(select(Sport.id).where(Sport.name == sport))
            session.add(Equipment(name=n, sport_id=sid, market_value=val, qty_total=qty, qty_available=qty))
    session.flush()
    seed_sport_items(session)
    seed_seating(session)
