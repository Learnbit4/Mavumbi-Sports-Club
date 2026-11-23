import io
from datetime import datetime, timedelta
from decimal import Decimal as D

import pytest
from PIL import Image
from sqlalchemy import func, select

from app import rules
from app.errors import PermissionDenied, ValidationError
from app.models import (AuditLog, Seat, SeasonSeat, Supporter, SupporterPayment, SupporterPhoto, SupporterSession, WebOrder)
from app.services import auth, imaging, ledger, seating, supporters

T0 = datetime(2026, 11, 18, 9, 0)            # naive UTC
PHONE = "0712345678"


def img_bytes(size=(600, 500), fmt="PNG", color=(200, 120, 60)):
    b = io.BytesIO()
    Image.new("RGB", size, color).save(b, fmt)
    return b.getvalue()


def staff(session, role="clerk", name=None):
    return auth.create_user(session, name or f"{role}1", "password123", role).id


def new_supporter(session, phone=PHONE, name="Amina Wanjiku", password="s3cretpass"):
    return supporters.register(session, name, phone, password, adult=True, now=T0)


def active_supporter(session, phone=PHONE, name="Amina Wanjiku", code="FEECODE001", clerk=None):
    s = new_supporter(session, phone, name)
    supporters.upload_photo(session, s.id, img_bytes(), T0)
    supporters.submit_payment(session, s.id, code, T0)
    supporters.approve_and_activate(session, s.id, D("1200"), clerk or staff(session, "clerk", f"c{phone[-4:]}"), T0)
    return s


# ------------------------------------------------------------ registration and login
def test_registration_rules_and_pending_fee(session):
    for kw in (dict(adult=False), dict(name="A"), dict(phone="12345"), dict(password="short"), dict(email="nope"),
               dict(password="x" * 73)):
        args = dict(name="Amina Wanjiku", phone=PHONE, password="s3cretpass", email=None, adult=True)
        args.update(kw)
        with pytest.raises(ValidationError):
            supporters.register(session, args.pop("name"), args.pop("phone"), args.pop("password"), args.pop("email"), now=T0, **args)
    s = new_supporter(session)
    pay = supporters.latest_payment(session, s.id)
    assert (s.status, s.phone, pay.amount, pay.status, pay.season) == ("registered", "254712345678", D("1200.00"), "pending", "2026/27")
    assert s.password_hash != "s3cretpass" and s.supporter_no is None           # no ID before payment
    with pytest.raises(ValidationError, match="already exists"):
        new_supporter(session, "+254 712 345 678")


def test_login_lockout_sessions_and_logout(session):
    s = new_supporter(session)
    assert supporters.login(session, PHONE, "wrongpass1", T0) is None
    assert supporters.login(session, "0799999999", "whatever1", T0) is None          # unknown account: same None
    for _ in range(4):
        supporters.login(session, PHONE, "wrongpass1", T0)                            # 5th failure in total locks
    assert s.locked_until == T0 + timedelta(minutes=15)
    assert supporters.login(session, PHONE, "s3cretpass", T0 + timedelta(minutes=5)) is None   # right password, still locked
    sup, token, csrf = supporters.login(session, PHONE, "s3cretpass", T0 + timedelta(minutes=16))
    assert sup.id == s.id and s.failed_logins == 0 and s.locked_until is None
    stored = session.scalar(select(SupporterSession.token_hash))
    assert stored != token and len(token) >= 40 and len(csrf) >= 30                  # only a hash of the token is stored
    got = supporters.get_session(session, token, T0 + timedelta(days=1))
    assert got[0].id == s.id and got[1].csrf_token == csrf
    assert supporters.get_session(session, token, T0 + timedelta(days=15)) is None   # expired
    assert supporters.get_session(session, "forged" * 8, T0) is None and supporters.get_session(session, None) is None
    supporters.logout(session, token)
    assert supporters.get_session(session, token, T0 + timedelta(days=1)) is None


# ------------------------------------------------------------ photo upload
def test_photo_is_decoded_cropped_and_stripped_of_metadata():
    img = Image.new("RGB", (900, 600), (10, 20, 30))
    exif = Image.Exif()
    exif[0x010F] = "SecretCamera"
    raw = io.BytesIO()
    img.save(raw, "JPEG", exif=exif)
    assert len(Image.open(io.BytesIO(raw.getvalue())).getexif()) > 0                 # the upload really had metadata
    out = Image.open(io.BytesIO(imaging.process_photo(raw.getvalue())))
    assert out.size == (480, 480) and out.format == "JPEG" and len(out.getexif()) == 0
    assert imaging.process_photo(img_bytes((500, 500), "PNG"))[:2] == b"\xff\xd8"    # PNG in, JPEG out
    rgba = io.BytesIO()
    Image.new("RGBA", (400, 400), (0, 0, 0, 0)).save(rgba, "PNG")
    assert Image.open(io.BytesIO(imaging.process_photo(rgba.getvalue()))).getpixel((5, 5))[0] > 240   # transparent -> white


@pytest.mark.parametrize("raw,why", [(b"", "choose"), (b"not an image at all", "not a valid"), (img_bytes((100, 100)), "too small"),
                                     (img_bytes((600, 600), "GIF"), "JPEG, PNG or WebP"), (b"\xff\xd8\xff" + b"0" * 500, "not a valid"),
                                     (b"GIF89a" + b"0" * 200, "not a valid")])
def test_bad_uploads_are_rejected(raw, why):
    with pytest.raises(ValidationError, match=why):
        imaging.process_photo(raw)


def test_oversize_and_decompression_bomb_are_rejected():
    with pytest.raises(ValidationError, match="too large"):
        imaging.process_photo(b"0" * (imaging.MAX_UPLOAD_BYTES + 1))
    bomb = io.BytesIO()
    Image.new("1", (8000, 8000)).save(bomb, "PNG")                     # 64 million pixels, a few KB on disk
    assert len(bomb.getvalue()) < imaging.MAX_UPLOAD_BYTES
    with pytest.raises(ValidationError):
        imaging.process_photo(bomb.getvalue())


def test_photo_upload_review_cycle(session):
    s, clerk = new_supporter(session), staff(session)
    supporters.upload_photo(session, s.id, img_bytes(), T0)
    assert session.get(SupporterPhoto, s.id).status == "pending"
    with pytest.raises(ValidationError, match="reason"):
        supporters.reject_photo(session, s.id, " ", clerk, T0)
    supporters.reject_photo(session, s.id, "Face not clearly visible", clerk, T0)
    assert supporters.progress(session, s)["photo"] == "rejected"
    assert supporters.progress(session, s)["photo_note"] == "Face not clearly visible"
    supporters.upload_photo(session, s.id, img_bytes(color=(9, 9, 9)), T0)      # re-upload resets to pending
    p = session.get(SupporterPhoto, s.id)
    assert (p.status, p.note) == ("pending", None)


# ------------------------------------------------------------ the Ksh 1,200 fee and activation
def test_payment_needs_photo_and_a_unique_valid_code(session):
    s = new_supporter(session)
    with pytest.raises(ValidationError, match="photo first"):
        supporters.submit_payment(session, s.id, "QJK1A2B3C4", T0)
    supporters.upload_photo(session, s.id, img_bytes(), T0)
    for bad in ("short", "QJK1A2B3C4X1", "qjk1a2b3c!"):
        with pytest.raises(ValidationError):
            supporters.submit_payment(session, s.id, bad, T0)
    other = new_supporter(session, "0722000111", "Other Fan")
    supporters.upload_photo(session, other.id, img_bytes(), T0)
    supporters.submit_payment(session, other.id, "qjk1a2b3c4", T0)             # case-insensitive
    with pytest.raises(ValidationError, match="already been used"):
        supporters.submit_payment(session, s.id, "QJK1A2B3C4", T0)
    supporters.submit_payment(session, s.id, "QJK1A2B3C5", T0)
    with pytest.raises(ValidationError, match="already have"):
        supporters.submit_payment(session, s.id, "QJK1A2B3C6", T0)


def test_id_is_issued_only_after_confirmed_payment(session):
    s, clerk = new_supporter(session), staff(session)
    with pytest.raises(ValidationError, match="ID card is issued"):
        supporters.id_card_png(session, s.id)
    supporters.upload_photo(session, s.id, img_bytes(), T0)
    with pytest.raises(ValidationError, match="not submitted"):
        supporters.approve_and_activate(session, s.id, D("1200"), clerk, T0)
    supporters.submit_payment(session, s.id, "QJK1A2B3C4", T0)
    for amt in (D("1199.99"), D("1500"), D("0")):
        with pytest.raises(ValidationError, match="does not match"):
            supporters.approve_and_activate(session, s.id, amt, clerk, T0)
    assert s.status == "registered" and s.supporter_no is None
    for uid in (None, 99999, staff(session, "patron", "pat1")):
        with pytest.raises(PermissionDenied):
            supporters.approve_and_activate(session, s.id, D("1200"), uid, T0)
    supporters.approve_and_activate(session, s.id, D("1200"), clerk, T0)
    assert (s.status, s.season, s.supporter_no) == ("active", "2026/27", f"SUP-{s.id:06d}")
    seat = supporters.season_seat(session, s)
    assert seat.tier == "supporter"
    assert ledger.summary(session)["income"]["supporter_fee"] == D("1200.00")
    assert session.get(SupporterPhoto, s.id).status == "approved"
    p = supporters.progress(session, s)
    assert p["id_card_ready"] and p["seat"] == seating.seat_label(seat) and p["payment"] == "confirmed"
    with pytest.raises(ValidationError, match="Already active"):
        supporters.approve_and_activate(session, s.id, D("1200"), clerk, T0)


def test_id_card_png_has_the_right_shape(session):
    s = active_supporter(session)
    png = supporters.id_card_png(session, s.id)
    card = Image.open(io.BytesIO(png))
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and card.size == (1011, 638)
    assert len(set(card.convert("RGB").resize((60, 40)).getdata())) > 20        # not a blank image


def test_each_supporter_gets_a_different_season_seat_and_a_full_stand_blocks_activation(session, monkeypatch):
    a, b = active_supporter(session, "0711111111", "Ann One", "AAAAAAAAA1"), active_supporter(session, "0722222222", "Bob Two", "BBBBBBBBB2")
    assert supporters.season_seat(session, a).id != supporters.season_seat(session, b).id
    c = new_supporter(session, "0733333333", "Cy Three")
    supporters.upload_photo(session, c.id, img_bytes(), T0)
    supporters.submit_payment(session, c.id, "CCCCCCCCC3", T0)
    monkeypatch.setattr(seating, "free_supporter_seat", lambda *a, **k: None)
    with pytest.raises(ValidationError, match="No season seats"):
        supporters.approve_and_activate(session, c.id, D("1200"), staff(session), T0)
    assert c.status == "registered" and ledger.summary(session)["income"]["supporter_fee"] == D("2400.00")


# ------------------------------------------------------------ staff tools and permissions
def test_reject_photo_blocks_activation_until_reuploaded(session):
    s, clerk = new_supporter(session), staff(session)
    supporters.upload_photo(session, s.id, img_bytes(), T0)
    supporters.submit_payment(session, s.id, "QJK1A2B3C4", T0)
    supporters.reject_photo(session, s.id, "Sunglasses on", clerk, T0)
    with pytest.raises(ValidationError, match="acceptable photo"):
        supporters.approve_and_activate(session, s.id, D("1200"), clerk, T0)
    supporters.upload_photo(session, s.id, img_bytes(), T0)
    supporters.approve_and_activate(session, s.id, D("1200"), clerk, T0)
    with pytest.raises(ValidationError, match="already been approved"):                 # approved photos are locked
        supporters.upload_photo(session, s.id, img_bytes(), T0)
    with pytest.raises(ValidationError, match="already approved"):
        supporters.reject_photo(session, s.id, "too late", clerk, T0)


def test_suspend_reassign_and_password_reset(session):
    s = active_supporter(session)
    clerk, mgr = staff(session, "clerk", "clerkx"), staff(session, "manager", "mgr1")
    sup, token, _csrf = supporters.login(session, PHONE, "s3cretpass", T0)
    with pytest.raises(PermissionDenied):
        supporters.set_suspended(session, s.id, True, clerk)                            # clerks cannot suspend
    supporters.set_suspended(session, s.id, True, mgr)
    assert s.status == "suspended" and not supporters.perk_active(s, datetime(2026, 12, 1).date())
    assert supporters.get_session(session, token, T0) is None                           # sessions end
    supporters.set_suspended(session, s.id, False, mgr)
    assert s.status == "active" and supporters.perk_active(s, datetime(2026, 12, 1).date())
    other = active_supporter(session, "0722000111", "Other Fan", "ZZZZZZZZZ9")
    taken = supporters.season_seat(session, other)
    with pytest.raises(ValidationError, match="already belongs"):
        supporters.reassign_seat(session, s.id, taken.id, mgr)
    vip_seat = session.scalar(select(Seat).where(Seat.tier == "vip"))
    with pytest.raises(ValidationError, match="supporters' seating"):
        supporters.reassign_seat(session, s.id, vip_seat.id, mgr)
    free = seating.free_supporter_seat(session, "2026/27")
    supporters.reassign_seat(session, s.id, free.id, mgr)
    assert supporters.season_seat(session, s).id == free.id
    with pytest.raises(PermissionDenied):
        supporters.reassign_seat(session, s.id, free.id, clerk)
    temp = supporters.admin_reset_password(session, s.id, clerk)
    assert supporters.login(session, PHONE, "s3cretpass", T0) is None and supporters.login(session, PHONE, temp, T0) is not None
    with pytest.raises(PermissionDenied):
        supporters.admin_reset_password(session, s.id, staff(session, "patron", "pat1"))


def test_perks_follow_the_paid_season(session):
    s = active_supporter(session)
    assert supporters.perk_active(s, datetime(2026, 7, 1).date()) and supporters.perk_active(s, datetime(2027, 6, 30).date())
    assert not supporters.perk_active(s, datetime(2027, 7, 1).date()) and not supporters.perk_active(s, datetime(2026, 6, 30).date())
    assert rules.season_for(datetime(2027, 6, 30).date()) == "2026/27" and rules.season_for(datetime(2027, 7, 1).date()) == "2027/28"


def test_seating_plan_creation_rules(session):
    mgr, clerk = staff(session, "manager", "mgr1"), staff(session)
    n = seating.create_section(session, "North Stand", "supporter", 3, 4, mgr)
    assert n == 12 and session.scalar(select(func.count()).select_from(Seat).where(Seat.section == "North Stand")) == 12
    for args in (("North Stand", "supporter", 1, 1), ("", "vip", 1, 1), ("X", "balcony", 1, 1), ("Y", "vip", 0, 5), ("Z", "vip", 27, 5), ("W", "vip", 2, 101)):
        with pytest.raises(ValidationError):
            seating.create_section(session, *args, mgr)
    with pytest.raises(PermissionDenied):
        seating.create_section(session, "South", "vip", 1, 1, clerk)
