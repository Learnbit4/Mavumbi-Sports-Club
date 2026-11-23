"""SQLAlchemy models = the database schema. One shared Person table, one shared ledger."""
from __future__ import annotations

from datetime import date, datetime, time
from decimal import Decimal

from sqlalchemy import (Boolean, CheckConstraint, Date, DateTime, ForeignKey, Index, Integer, LargeBinary,
                        Numeric, String, Text, Time, UniqueConstraint, func)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

MONEY = Numeric(12, 2)


class Base(DeclarativeBase):
    pass


# ---------------------------------------------------------------- people
class Person(Base):
    """Members, fans, patrons, clerks and sponsor contacts all live here; roles distinguish them."""
    __tablename__ = "person"
    id: Mapped[int] = mapped_column(primary_key=True)
    full_name: Mapped[str] = mapped_column(String(120), index=True)
    gender: Mapped[str | None] = mapped_column(String(10))
    date_of_birth: Mapped[date | None] = mapped_column(Date)
    phone: Mapped[str | None] = mapped_column(String(30))
    email: Mapped[str | None] = mapped_column(String(120))
    sub_county: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class OrgGroup(Base):
    """A school, college or religious organisation enrolling members together."""
    __tablename__ = "org_group"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    org_type: Mapped[str] = mapped_column(String(20))
    __table_args__ = (CheckConstraint("org_type IN ('School','College','Religious','Other')"),)


class Sport(Base):
    __tablename__ = "sport"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(60), unique=True)
    patron_id: Mapped[int | None] = mapped_column(ForeignKey("person.id"))


class Role(Base):
    __tablename__ = "role"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(40), unique=True)


class PersonRole(Base):
    __tablename__ = "person_role"
    id: Mapped[int] = mapped_column(primary_key=True)
    person_id: Mapped[int] = mapped_column(ForeignKey("person.id"), index=True)
    role_id: Mapped[int] = mapped_column(ForeignKey("role.id"))
    sport_id: Mapped[int | None] = mapped_column(ForeignKey("sport.id"))  # patron/captain of which sport
    __table_args__ = (UniqueConstraint("person_id", "role_id", "sport_id"),)


class Member(Base):
    __tablename__ = "member"
    person_id: Mapped[int] = mapped_column(ForeignKey("person.id"), primary_key=True)
    next_of_kin_name: Mapped[str] = mapped_column(String(120))
    next_of_kin_contact: Mapped[str] = mapped_column(String(30))
    institution: Mapped[str | None] = mapped_column(String(120))
    weight_kg: Mapped[Decimal | None] = mapped_column(Numeric(5, 1))
    height_cm: Mapped[Decimal | None] = mapped_column(Numeric(5, 1))
    special_needs: Mapped[str | None] = mapped_column(Text)
    group_id: Mapped[int | None] = mapped_column(ForeignKey("org_group.id"))
    fee_charged: Mapped[Decimal] = mapped_column(MONEY)
    enrolled_on: Mapped[date] = mapped_column(Date)
    person: Mapped[Person] = relationship()
    group: Mapped[OrgGroup | None] = relationship()


class MemberSport(Base):
    """Games of interest in priority order (1 = first choice)."""
    __tablename__ = "member_sport"
    member_id: Mapped[int] = mapped_column(ForeignKey("member.person_id"), primary_key=True)
    sport_id: Mapped[int] = mapped_column(ForeignKey("sport.id"), primary_key=True)
    priority: Mapped[int] = mapped_column(Integer)
    __table_args__ = (UniqueConstraint("member_id", "priority"),)


# ---------------------------------------------------------------- store
class Item(Base):
    __tablename__ = "item"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    channel: Mapped[str] = mapped_column(String(10), default="member")  # member | fan
    unit_price: Mapped[Decimal] = mapped_column(MONEY)
    price_min: Mapped[Decimal | None] = mapped_column(MONEY)  # set for variable-price items (shoes)
    price_max: Mapped[Decimal | None] = mapped_column(MONEY)
    stock_qty: Mapped[int] = mapped_column(Integer, default=0)
    max_stock: Mapped[int] = mapped_column(Integer)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    __table_args__ = (CheckConstraint("stock_qty >= 0"), CheckConstraint("max_stock > 0"),
                      CheckConstraint("channel IN ('member','fan')"))


class Sale(Base):
    __tablename__ = "sale"
    id: Mapped[int] = mapped_column(primary_key=True)
    sold_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), index=True)
    channel: Mapped[str] = mapped_column(String(10))
    person_id: Mapped[int | None] = mapped_column(ForeignKey("person.id"))
    subtotal: Mapped[Decimal] = mapped_column(MONEY)
    discount: Mapped[Decimal] = mapped_column(MONEY)
    total: Mapped[Decimal] = mapped_column(MONEY)
    payment_method: Mapped[str] = mapped_column(String(15))
    payment_ref: Mapped[str | None] = mapped_column(String(60))
    served_by: Mapped[int | None] = mapped_column(ForeignKey("app_user.id"))
    lines: Mapped[list[SaleLine]] = relationship(back_populates="sale")
    __table_args__ = (CheckConstraint("payment_method IN ('cash','mobile_money')"),)


class SaleLine(Base):
    __tablename__ = "sale_line"
    id: Mapped[int] = mapped_column(primary_key=True)
    sale_id: Mapped[int] = mapped_column(ForeignKey("sale.id"), index=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("item.id"))
    qty: Mapped[int] = mapped_column(Integer)
    unit_price: Mapped[Decimal] = mapped_column(MONEY)
    line_total: Mapped[Decimal] = mapped_column(MONEY)
    sale: Mapped[Sale] = relationship(back_populates="lines")
    item: Mapped[Item] = relationship()
    __table_args__ = (CheckConstraint("qty > 0"),)


class StockMovement(Base):
    """Every change to stock, with the resulting level: the audit trail for 'subsequent stock levels'."""
    __tablename__ = "stock_movement"
    id: Mapped[int] = mapped_column(primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("item.id"), index=True)
    moved_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    change: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(String(20))  # sale | restock | adjustment
    ref_id: Mapped[int | None] = mapped_column(Integer)
    resulting_qty: Mapped[int] = mapped_column(Integer)


# ---------------------------------------------------------------- equipment
class Equipment(Base):
    """Club equipment loaned to teams (distinct from items sold in the store)."""
    __tablename__ = "equipment"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    sport_id: Mapped[int] = mapped_column(ForeignKey("sport.id"))
    market_value: Mapped[Decimal] = mapped_column(MONEY)
    qty_total: Mapped[int] = mapped_column(Integer)
    qty_available: Mapped[int] = mapped_column(Integer)
    __table_args__ = (CheckConstraint("qty_available >= 0 AND qty_available <= qty_total"),)


# ---------------------------------------------------------------- events
class Event(Base):
    __tablename__ = "event"
    id: Mapped[int] = mapped_column(primary_key=True)
    sport_id: Mapped[int] = mapped_column(ForeignKey("sport.id"))
    title: Mapped[str] = mapped_column(String(120))
    event_date: Mapped[date] = mapped_column(Date, index=True)
    venue: Mapped[str | None] = mapped_column(String(120))
    opponent: Mapped[str | None] = mapped_column(String(120))
    is_external: Mapped[bool] = mapped_column(Boolean, default=False)
    ticket_price: Mapped[Decimal] = mapped_column(MONEY, default=0)
    patron_commission: Mapped[Decimal] = mapped_column(MONEY, default=0)
    commission_posted: Mapped[bool] = mapped_column(Boolean, default=False)


class EventRoster(Base):
    __tablename__ = "event_roster"
    event_id: Mapped[int] = mapped_column(ForeignKey("event.id"), primary_key=True)
    member_id: Mapped[int] = mapped_column(ForeignKey("member.person_id"), primary_key=True)
    is_captain: Mapped[bool] = mapped_column(Boolean, default=False)
    fee_amount: Mapped[Decimal] = mapped_column(MONEY, default=0)
    fee_paid_on: Mapped[date | None] = mapped_column(Date)


class EquipmentIssue(Base):
    __tablename__ = "equipment_issue"
    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("event.id"))
    captain_id: Mapped[int] = mapped_column(ForeignKey("member.person_id"))
    issued_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    returned_at: Mapped[datetime | None] = mapped_column(DateTime)
    lines: Mapped[list[EquipmentIssueLine]] = relationship(back_populates="issue")


class EquipmentIssueLine(Base):
    __tablename__ = "equipment_issue_line"
    id: Mapped[int] = mapped_column(primary_key=True)
    issue_id: Mapped[int] = mapped_column(ForeignKey("equipment_issue.id"), index=True)
    equipment_id: Mapped[int] = mapped_column(ForeignKey("equipment.id"))
    qty_out: Mapped[int] = mapped_column(Integer)
    qty_returned: Mapped[int] = mapped_column(Integer, default=0)
    qty_lost: Mapped[int] = mapped_column(Integer, default=0)
    qty_damaged: Mapped[int] = mapped_column(Integer, default=0)
    issue: Mapped[EquipmentIssue] = relationship(back_populates="lines")
    equipment: Mapped[Equipment] = relationship()


class Surcharge(Base):
    """A team member's share of a loss/damage charge. Income is booked only when paid."""
    __tablename__ = "surcharge"
    id: Mapped[int] = mapped_column(primary_key=True)
    issue_id: Mapped[int] = mapped_column(ForeignKey("equipment_issue.id"), index=True)
    member_id: Mapped[int] = mapped_column(ForeignKey("member.person_id"))
    amount: Mapped[Decimal] = mapped_column(MONEY)
    paid_on: Mapped[date | None] = mapped_column(Date)


# ---------------------------------------------------------------- commercial
class TicketSale(Base):
    __tablename__ = "ticket_sale"
    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("event.id"), index=True)
    person_id: Mapped[int | None] = mapped_column(ForeignKey("person.id"))
    qty: Mapped[int] = mapped_column(Integer)
    unit_price: Mapped[Decimal] = mapped_column(MONEY)
    total: Mapped[Decimal] = mapped_column(MONEY)
    sold_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    __table_args__ = (CheckConstraint("qty > 0"),)


class Sponsor(Base):
    __tablename__ = "sponsor"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    contact_person: Mapped[str | None] = mapped_column(String(120))
    phone: Mapped[str | None] = mapped_column(String(30))
    email: Mapped[str | None] = mapped_column(String(120))


class SponsorshipPayment(Base):
    __tablename__ = "sponsorship_payment"
    id: Mapped[int] = mapped_column(primary_key=True)
    sponsor_id: Mapped[int] = mapped_column(ForeignKey("sponsor.id"), index=True)
    amount: Mapped[Decimal] = mapped_column(MONEY)
    received_on: Mapped[date] = mapped_column(Date)
    purpose: Mapped[str | None] = mapped_column(String(200))
    sport_id: Mapped[int | None] = mapped_column(ForeignKey("sport.id"))


# ---------------------------------------------------------------- finance / security
class LedgerEntry(Base):
    """Append-only. Every shilling in or out is one row. Mistakes are fixed by reversal, never by edit."""
    __tablename__ = "ledger_entry"
    id: Mapped[int] = mapped_column(primary_key=True)
    entry_date: Mapped[date] = mapped_column(Date)
    direction: Mapped[str] = mapped_column(String(3))
    category: Mapped[str] = mapped_column(String(30))
    amount: Mapped[Decimal] = mapped_column(MONEY)
    description: Mapped[str | None] = mapped_column(String(255))
    ref_type: Mapped[str | None] = mapped_column(String(30))
    ref_id: Mapped[int | None] = mapped_column(Integer)
    reversal_of: Mapped[int | None] = mapped_column(ForeignKey("ledger_entry.id"), unique=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("app_user.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    __table_args__ = (CheckConstraint("direction IN ('IN','OUT')"), CheckConstraint("amount > 0"),
                      Index("ix_ledger_cat_date", "category", "entry_date"))


class User(Base):
    __tablename__ = "app_user"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(40), unique=True)
    password_hash: Mapped[str] = mapped_column(String(100))
    role: Mapped[str] = mapped_column(String(10))
    person_id: Mapped[int | None] = mapped_column(ForeignKey("person.id"))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    __table_args__ = (CheckConstraint("role IN ('admin','manager','clerk','patron')"),)


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("app_user.id"))
    action: Mapped[str] = mapped_column(String(40))
    detail: Mapped[str | None] = mapped_column(String(500))


# ---------------------------------------------------------------- football operations
class Squad(Base):
    """A sport's squad for one season. Players are existing Members (no separate player table)."""
    __tablename__ = "squad"
    id: Mapped[int] = mapped_column(primary_key=True)
    sport_id: Mapped[int] = mapped_column(ForeignKey("sport.id"))
    season: Mapped[str] = mapped_column(String(9))
    __table_args__ = (UniqueConstraint("sport_id", "season"),)


class SquadPlayer(Base):
    __tablename__ = "squad_player"
    squad_id: Mapped[int] = mapped_column(ForeignKey("squad.id"), primary_key=True)
    member_id: Mapped[int] = mapped_column(ForeignKey("member.person_id"), primary_key=True)
    shirt_number: Mapped[int | None] = mapped_column(Integer)
    position: Mapped[str | None] = mapped_column(String(30))
    joined_on: Mapped[date] = mapped_column(Date)
    __table_args__ = (UniqueConstraint("squad_id", "shirt_number"),)


class Contract(Base):
    __tablename__ = "contract"
    id: Mapped[int] = mapped_column(primary_key=True)
    member_id: Mapped[int] = mapped_column(ForeignKey("member.person_id"), index=True)
    sport_id: Mapped[int] = mapped_column(ForeignKey("sport.id"))
    contract_type: Mapped[str] = mapped_column(String(12))
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)
    monthly_wage: Mapped[Decimal] = mapped_column(MONEY, default=0)
    terminated_on: Mapped[date | None] = mapped_column(Date)
    notes: Mapped[str | None] = mapped_column(String(255))
    __table_args__ = (CheckConstraint("contract_type IN ('amateur','youth','professional')"),
                      CheckConstraint("end_date > start_date"), CheckConstraint("monthly_wage >= 0"))


class WagePayment(Base):
    __tablename__ = "wage_payment"
    id: Mapped[int] = mapped_column(primary_key=True)
    contract_id: Mapped[int] = mapped_column(ForeignKey("contract.id"), index=True)
    period: Mapped[str] = mapped_column(String(7))  # YYYY-MM
    amount: Mapped[Decimal] = mapped_column(MONEY)
    paid_on: Mapped[date] = mapped_column(Date)
    __table_args__ = (UniqueConstraint("contract_id", "period"),)


class Injury(Base):
    __tablename__ = "injury"
    id: Mapped[int] = mapped_column(primary_key=True)
    member_id: Mapped[int] = mapped_column(ForeignKey("member.person_id"), index=True)
    description: Mapped[str] = mapped_column(String(200))
    injured_on: Mapped[date] = mapped_column(Date)
    expected_return: Mapped[date | None] = mapped_column(Date)
    cleared_on: Mapped[date | None] = mapped_column(Date)


class MatchResult(Base):
    """Club score vs opponent for an external fixture (one result per event)."""
    __tablename__ = "match_result"
    event_id: Mapped[int] = mapped_column(ForeignKey("event.id"), primary_key=True)
    score_for: Mapped[int] = mapped_column(Integer)
    score_against: Mapped[int] = mapped_column(Integer)
    __table_args__ = (CheckConstraint("score_for >= 0 AND score_against >= 0"),)


class PlayerMatchStat(Base):
    __tablename__ = "player_match_stat"
    event_id: Mapped[int] = mapped_column(ForeignKey("event.id"), primary_key=True)
    member_id: Mapped[int] = mapped_column(ForeignKey("member.person_id"), primary_key=True)
    minutes: Mapped[int] = mapped_column(Integer, default=0)
    scored: Mapped[int] = mapped_column(Integer, default=0)
    assists: Mapped[int] = mapped_column(Integer, default=0)
    yellow_cards: Mapped[int] = mapped_column(Integer, default=0)
    red_cards: Mapped[int] = mapped_column(Integer, default=0)
    __table_args__ = (CheckConstraint("minutes BETWEEN 0 AND 240 AND scored >= 0 AND assists >= 0 "
                                      "AND yellow_cards BETWEEN 0 AND 2 AND red_cards BETWEEN 0 AND 1"),)


# ---------------------------------------------------------------- fan web orders
class EventTicketing(Base):
    """Opts an event into ticket sales and caps attendance. Capacity is shared with door sales."""
    __tablename__ = "event_ticketing"
    event_id: Mapped[int] = mapped_column(ForeignKey("event.id"), primary_key=True)
    capacity: Mapped[int] = mapped_column(Integer)
    sales_open: Mapped[bool] = mapped_column(Boolean, default=True)
    __table_args__ = (CheckConstraint("capacity >= 0"),)


class WebOrder(Base):
    """A guest order. Nothing is sold, and no stock moves, until staff confirm the M-Pesa payment."""
    __tablename__ = "web_order"
    id: Mapped[int] = mapped_column(primary_key=True)
    ref: Mapped[str] = mapped_column(String(12), unique=True)
    customer_name: Mapped[str] = mapped_column(String(80))
    phone: Mapped[str] = mapped_column(String(15), index=True)
    email: Mapped[str | None] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(20), default="pending")
    discount: Mapped[Decimal] = mapped_column(MONEY, default=0)
    total: Mapped[Decimal] = mapped_column(MONEY)
    mpesa_code: Mapped[str | None] = mapped_column(String(12), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)            # naive UTC
    hold_expires_at: Mapped[datetime] = mapped_column(DateTime)       # naive UTC
    confirmed_by: Mapped[int | None] = mapped_column(ForeignKey("app_user.id"))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime)
    sale_id: Mapped[int | None] = mapped_column(ForeignKey("sale.id"))
    notes: Mapped[str | None] = mapped_column(String(255))
    lines: Mapped[list[WebOrderLine]] = relationship(back_populates="order", order_by="WebOrderLine.id")
    __table_args__ = (CheckConstraint("status IN ('pending','payment_submitted','paid','cancelled','expired')"),)


class WebOrderLine(Base):
    __tablename__ = "web_order_line"
    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("web_order.id"), index=True)
    kind: Mapped[str] = mapped_column(String(6))
    item_id: Mapped[int | None] = mapped_column(ForeignKey("item.id"))
    event_id: Mapped[int | None] = mapped_column(ForeignKey("event.id"))
    qty: Mapped[int] = mapped_column(Integer)
    unit_price: Mapped[Decimal] = mapped_column(MONEY)
    line_total: Mapped[Decimal] = mapped_column(MONEY)
    order: Mapped[WebOrder] = relationship(back_populates="lines")
    __table_args__ = (CheckConstraint("qty > 0"), CheckConstraint("kind IN ('item','ticket')"))


class Ticket(Base):
    """One admission. The code is the credential: random, unique, single-use."""
    __tablename__ = "ticket"
    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("web_order.id"), index=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("event.id"), index=True)
    ticket_sale_id: Mapped[int | None] = mapped_column(ForeignKey("ticket_sale.id"))
    code: Mapped[str] = mapped_column(String(12), unique=True)
    issued_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    used_at: Mapped[datetime | None] = mapped_column(DateTime)
    used_by: Mapped[int | None] = mapped_column(ForeignKey("app_user.id"))


# ---------------------------------------------------------------- catalogue
class ItemSport(Base):
    """Tags a store item with the game it belongs to and a category. Items with no row are club-wide."""
    __tablename__ = "item_sport"
    item_id: Mapped[int] = mapped_column(ForeignKey("item.id"), primary_key=True)
    sport_id: Mapped[int] = mapped_column(ForeignKey("sport.id"), index=True)
    category: Mapped[str] = mapped_column(String(20))
    __table_args__ = (CheckConstraint("category IN ('Equipment','Apparel','Protective','Accessories')"),)


# ---------------------------------------------------------------- supporters, seating, VIP, tickets (v3)
class ItemWebHidden(Base):
    """A row here means the item is hidden from the website (it can still be sold at the counter)."""
    __tablename__ = "item_web_hidden"
    item_id: Mapped[int] = mapped_column(ForeignKey("item.id"), primary_key=True)
    hidden_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class Seat(Base):
    """One stadium. 'supporter' seats are given out as season seats; 'vip' seats are sold per match."""
    __tablename__ = "seat"
    id: Mapped[int] = mapped_column(primary_key=True)
    section: Mapped[str] = mapped_column(String(30))
    row_label: Mapped[str] = mapped_column(String(6))
    number: Mapped[int] = mapped_column(Integer)
    tier: Mapped[str] = mapped_column(String(10))
    __table_args__ = (UniqueConstraint("section", "row_label", "number"), CheckConstraint("tier IN ('supporter','vip')"))


class Supporter(Base):
    __tablename__ = "supporter"
    id: Mapped[int] = mapped_column(primary_key=True)
    full_name: Mapped[str] = mapped_column(String(80))
    phone: Mapped[str] = mapped_column(String(15), unique=True)
    email: Mapped[str | None] = mapped_column(String(120))
    password_hash: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(12), default="registered")
    supporter_no: Mapped[str | None] = mapped_column(String(12), unique=True)
    season: Mapped[str | None] = mapped_column(String(9))
    adult_confirmed_at: Mapped[datetime] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    activated_at: Mapped[datetime | None] = mapped_column(DateTime)
    activated_by: Mapped[int | None] = mapped_column(ForeignKey("app_user.id"))
    failed_logins: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime)
    __table_args__ = (CheckConstraint("status IN ('registered','active','suspended')"),)


class SupporterPhoto(Base):
    __tablename__ = "supporter_photo"
    supporter_id: Mapped[int] = mapped_column(ForeignKey("supporter.id"), primary_key=True)
    jpeg: Mapped[bytes] = mapped_column(LargeBinary(length=2**24))
    status: Mapped[str] = mapped_column(String(10), default="pending")
    note: Mapped[str | None] = mapped_column(String(120))
    uploaded_at: Mapped[datetime] = mapped_column(DateTime)
    reviewed_by: Mapped[int | None] = mapped_column(ForeignKey("app_user.id"))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime)
    __table_args__ = (CheckConstraint("status IN ('pending','approved','rejected')"),)


class SupporterPayment(Base):
    """The registration fee (Ksh 1,200). The supporter ID is issued only after staff confirm it."""
    __tablename__ = "supporter_payment"
    id: Mapped[int] = mapped_column(primary_key=True)
    supporter_id: Mapped[int] = mapped_column(ForeignKey("supporter.id"), index=True)
    season: Mapped[str] = mapped_column(String(9))
    amount: Mapped[Decimal] = mapped_column(MONEY)
    mpesa_code: Mapped[str | None] = mapped_column(String(12), unique=True)
    status: Mapped[str] = mapped_column(String(10), default="pending")
    created_at: Mapped[datetime] = mapped_column(DateTime)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime)
    confirmed_by: Mapped[int | None] = mapped_column(ForeignKey("app_user.id"))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime)
    __table_args__ = (CheckConstraint("status IN ('pending','submitted','confirmed','rejected')"),)


class SupporterSession(Base):
    __tablename__ = "supporter_session"
    id: Mapped[int] = mapped_column(primary_key=True)
    supporter_id: Mapped[int] = mapped_column(ForeignKey("supporter.id"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    csrf_token: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime)
    expires_at: Mapped[datetime] = mapped_column(DateTime)


class SeasonSeat(Base):
    __tablename__ = "season_seat"
    id: Mapped[int] = mapped_column(primary_key=True)
    supporter_id: Mapped[int] = mapped_column(ForeignKey("supporter.id"))
    seat_id: Mapped[int] = mapped_column(ForeignKey("seat.id"))
    season: Mapped[str] = mapped_column(String(9))
    __table_args__ = (UniqueConstraint("seat_id", "season"), UniqueConstraint("supporter_id", "season"))


class EventPlan(Base):
    """Kickoff time (drives the QR window) and VIP pricing. VIP seats come from the 'vip' seats of the stadium."""
    __tablename__ = "event_plan"
    event_id: Mapped[int] = mapped_column(ForeignKey("event.id"), primary_key=True)
    kickoff_time: Mapped[time] = mapped_column(Time)
    vip_price: Mapped[Decimal | None] = mapped_column(MONEY)           # supporter price
    vip_markup_pct: Mapped[int] = mapped_column(Integer, default=25)    # non-supporters pay this much more
    __table_args__ = (CheckConstraint("vip_markup_pct BETWEEN 0 AND 200"),)


class SeatBooking(Base):
    """A seat held (unpaid order) or sold (paid) for one match. One booking per seat per match."""
    __tablename__ = "seat_booking"
    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("event.id"), index=True)
    seat_id: Mapped[int] = mapped_column(ForeignKey("seat.id"))
    tier: Mapped[str] = mapped_column(String(8))
    supporter_id: Mapped[int | None] = mapped_column(ForeignKey("supporter.id"))
    order_id: Mapped[int] = mapped_column(ForeignKey("web_order.id"), index=True)
    unit_price: Mapped[Decimal] = mapped_column(MONEY)
    status: Mapped[str] = mapped_column(String(6), default="held")
    ticket_id: Mapped[int | None] = mapped_column(ForeignKey("ticket.id"))
    __table_args__ = (UniqueConstraint("event_id", "seat_id"), CheckConstraint("tier IN ('season','vip')"),
                      CheckConstraint("status IN ('held','paid')"))


class TicketDetail(Base):
    """Who holds a ticket now, which seat, and the secret that signs its rotating QR code."""
    __tablename__ = "ticket_detail"
    ticket_id: Mapped[int] = mapped_column(ForeignKey("ticket.id"), primary_key=True)
    tier: Mapped[str] = mapped_column(String(8), default="general")
    seat_id: Mapped[int | None] = mapped_column(ForeignKey("seat.id"))
    supporter_id: Mapped[int | None] = mapped_column(ForeignKey("supporter.id"))
    holder_name: Mapped[str] = mapped_column(String(80))
    holder_phone: Mapped[str] = mapped_column(String(15), index=True)
    qr_secret: Mapped[str] = mapped_column(String(64))
    transfers: Mapped[int] = mapped_column(Integer, default=0)
    __table_args__ = (CheckConstraint("tier IN ('general','season','vip')"),)


class TicketTransfer(Base):
    __tablename__ = "ticket_transfer"
    id: Mapped[int] = mapped_column(primary_key=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("ticket.id"), index=True)
    from_supporter_id: Mapped[int] = mapped_column(ForeignKey("supporter.id"))
    to_name: Mapped[str] = mapped_column(String(80))
    to_phone: Mapped[str] = mapped_column(String(15))
    code_hash: Mapped[str] = mapped_column(String(64), unique=True)
    status: Mapped[str] = mapped_column(String(10), default="pending")
    created_at: Mapped[datetime] = mapped_column(DateTime)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime)
    __table_args__ = (CheckConstraint("status IN ('pending','accepted','cancelled','expired')"),)
