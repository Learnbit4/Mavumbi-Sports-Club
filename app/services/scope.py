"""Sport-limited logins.

A login with the 'patron' role (the club's sport-staff role) is tied to a Person. That person's reach is exactly the
games where they are the manager, the assistant manager or the patron. admin and manager logins have no sport limit.

Every sport action made on behalf of a logged-in user goes through require_sport()/require_event()/require_member().
user_id=None means an internal call (scripts, tests) and is not checked; the desktop always passes the user.

Limit of this design: it constrains what a person can do THROUGH THE APP. The desktop app connects to the database with a
shared account, so anyone who can read that account's password can bypass the app. Install the app for sport staff only on
machines you control.
"""
from __future__ import annotations

from sqlalchemy import select

from ..errors import NotFound, PermissionDenied
from ..models import Event, EventRoster, MemberSport, PersonRole, Role, Sport, Squad, SquadPlayer, User
from . import auth

SCOPED_ROLE = "patron"
POSTS = {"manager": "Manager", "assistant": "Assistant manager"}


def posts_by_sport(session, person_id: int | None) -> dict[int, set[str]]:
    """{sport_id: {'manager' | 'assistant' | 'patron'}} for one person."""
    out: dict[int, set[str]] = {}
    if person_id is None:
        return out
    for kind, name in POSTS.items():
        role = session.scalar(select(Role).where(Role.name == name))
        if role is None:
            continue
        for pr in session.scalars(select(PersonRole).where(PersonRole.person_id == person_id, PersonRole.role_id == role.id)):
            if pr.sport_id:
                out.setdefault(pr.sport_id, set()).add(kind)
    for sp in session.scalars(select(Sport).where(Sport.patron_id == person_id)):
        out.setdefault(sp.id, set()).add("patron")
    return out


def _user(session, user_id) -> User:
    user = session.get(User, user_id) if user_id else None
    if user is None or not user.active:
        raise PermissionDenied("A signed-in user is required")
    return user


def user_scope(session, user_id) -> set[int] | None:
    """None = no sport limit (admin/manager). A set = only these games (sport-staff logins; empty if unlinked)."""
    user = _user(session, user_id)
    if user.role != SCOPED_ROLE:
        return None
    return set(posts_by_sport(session, user.person_id))


def require_sport(session, user_id, sport_id: int, permission: str, managers_only: bool = False) -> None:
    """The user must hold the role permission and (for sport-staff logins) a post in this game.
    managers_only: assistants are refused (money commitments such as contracts and commission)."""
    if user_id is None:
        return
    user = _user(session, user_id)
    auth.require(user.role, permission)
    if user.role != SCOPED_ROLE:
        return
    sport = session.get(Sport, sport_id)
    name = sport.name if sport else "that game"
    posts = posts_by_sport(session, user.person_id).get(sport_id, set())
    if not posts:
        raise PermissionDenied(f"You do not manage {name}")
    if managers_only and not (posts & {"manager", "patron"}):
        raise PermissionDenied(f"Only the manager or patron of {name} can do that; assistants cannot")


def require_event(session, user_id, event_id: int, permission: str, managers_only: bool = False) -> Event:
    ev = session.get(Event, event_id)
    if ev is None:
        raise NotFound("Event not found")
    require_sport(session, user_id, ev.sport_id, permission, managers_only)
    return ev


def member_ids_in_scope(session, sport_ids: set[int] | None) -> set[int] | None:
    """Members who play in these games: they list it as a game of interest, are in its squad, or were on a team sheet."""
    if sport_ids is None:
        return None
    if not sport_ids:
        return set()
    ids = set(session.scalars(select(MemberSport.member_id).where(MemberSport.sport_id.in_(sport_ids))))
    ids |= set(session.scalars(select(SquadPlayer.member_id).join(Squad, Squad.id == SquadPlayer.squad_id)
                               .where(Squad.sport_id.in_(sport_ids))))
    ids |= set(session.scalars(select(EventRoster.member_id).join(Event, Event.id == EventRoster.event_id)
                               .where(Event.sport_id.in_(sport_ids))))
    return ids


def require_member(session, user_id, member_id: int, permission: str) -> None:
    """Sport-staff logins may only act on members who play in their games."""
    if user_id is None:
        return
    user = _user(session, user_id)
    auth.require(user.role, permission)
    if user.role != SCOPED_ROLE:
        return
    if member_id not in member_ids_in_scope(session, user_scope(session, user_id)):
        raise PermissionDenied("That member does not play in any game you manage")
