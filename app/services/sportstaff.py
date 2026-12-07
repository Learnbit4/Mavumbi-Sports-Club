"""Who runs each game: one manager and one assistant manager per sport (plus the existing patron).

These are staff ASSIGNMENTS on a person record, not app logins (the app's own 'manager' login role is club-wide).
A person need not be a club member. Assigning replaces whoever held that post before.
"""
from __future__ import annotations

import re
from datetime import date

from sqlalchemy import select

from .. import rules
from ..errors import NotFound, ValidationError
from ..models import Person, PersonRole, Role, Sport, User
from . import audit, auth, scope

KINDS = {"manager": "Manager", "assistant": "Assistant manager"}
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MIN_AGE = 18


def _role(session, kind: str) -> Role:
    if kind not in KINDS:
        raise ValidationError("Post must be 'manager' or 'assistant'")
    name = KINDS[kind]
    r = session.scalar(select(Role).where(Role.name == name))
    if r is None:
        r = Role(name=name)
        session.add(r)
        session.flush()
    return r


def create_person(session, full_name: str, phone: str, email: str = "", date_of_birth: date | None = None,
                  user_id=None) -> Person:
    """A staff person who is not a club member (a coach, a volunteer, someone from outside)."""
    auth.require_staff(session, user_id, "finance")
    name = (full_name or "").strip()
    if not 2 <= len(name) <= 120:
        raise ValidationError("Enter the person's full name")
    try:
        canon = rules.normalize_phone(phone)
    except ValueError as e:
        raise ValidationError(str(e)) from None
    email = (email or "").strip() or None
    if email and (len(email) > 120 or not EMAIL.match(email)):
        raise ValidationError("That email address does not look right")
    if date_of_birth and date_of_birth > date.today():
        raise ValidationError("Date of birth cannot be in the future")
    for existing in session.scalars(select(Person).where(Person.phone.is_not(None))):
        try:
            if rules.normalize_phone(existing.phone) == canon:
                raise ValidationError(f"{existing.full_name} already has that phone number. Select them instead of adding a new person")
        except ValueError:
            continue
    p = Person(full_name=name, phone="0" + canon[3:], email=email, date_of_birth=date_of_birth)   # local format, like members
    session.add(p)
    audit.log(session, user_id, "person_created", f"{name}")
    session.flush()
    return p


def _holders(session, sport_id: int, kind: str) -> list[PersonRole]:
    role = _role(session, kind)
    return list(session.scalars(select(PersonRole).where(PersonRole.role_id == role.id, PersonRole.sport_id == sport_id)))


def assign(session, sport_id: int, kind: str, person_id: int, user_id) -> PersonRole:
    """Make person the manager/assistant of a game, replacing the previous holder of that post."""
    auth.require_staff(session, user_id, "finance")
    role = _role(session, kind)
    sport = session.get(Sport, sport_id)
    if sport is None:
        raise NotFound("Game not found")
    person = session.get(Person, person_id)
    if person is None:
        raise NotFound("Person not found")
    if person.date_of_birth and rules.age_on(person.date_of_birth) < MIN_AGE:
        raise ValidationError(f"{person.full_name} is under {MIN_AGE}. Managers and assistants must be adults")
    other = "assistant" if kind == "manager" else "manager"
    if any(h.person_id == person_id for h in _holders(session, sport_id, other)):
        raise ValidationError(f"{person.full_name} is already the {KINDS[other].lower()} of {sport.name}. "
                              f"One person cannot hold both posts")
    current = _holders(session, sport_id, kind)
    keep = next((h for h in current if h.person_id == person_id), None)
    for h in current:
        if h is not keep:
            session.delete(h)
    if keep is None:
        keep = PersonRole(person_id=person_id, role_id=role.id, sport_id=sport_id)
        session.add(keep)
    audit.log(session, user_id, "sport_staff_assigned", f"{sport.name}: {KINDS[kind]} = {person.full_name}")
    session.flush()
    return keep


def clear(session, sport_id: int, kind: str, user_id) -> None:
    auth.require_staff(session, user_id, "finance")
    sport = session.get(Sport, sport_id)
    if sport is None:
        raise NotFound("Game not found")
    holders = _holders(session, sport_id, kind)
    if not holders:
        raise ValidationError(f"{sport.name} has no {KINDS[kind].lower()} to remove")
    for h in holders:
        session.delete(h)
    audit.log(session, user_id, "sport_staff_removed", f"{sport.name}: {KINDS[kind]}")
    session.flush()


def staff_for(session, sport_id: int) -> dict:
    out = {}
    for kind in KINDS:
        h = _holders(session, sport_id, kind)
        out[kind] = session.get(Person, h[0].person_id) if h else None
    sport = session.get(Sport, sport_id)
    out["patron"] = session.get(Person, sport.patron_id) if sport and sport.patron_id else None
    return out


def staff_table(session) -> list[dict]:
    """One row per game, with who holds each post and what is missing."""
    rows = []
    for sp in session.scalars(select(Sport).order_by(Sport.name)):
        s = staff_for(session, sp.id)
        missing = [KINDS[k].lower() for k in KINDS if s[k] is None]
        rows.append({"sport_id": sp.id, "sport": sp.name, "manager": s["manager"], "assistant": s["assistant"],
                     "patron": s["patron"], "status": "Complete" if not missing else "Needs " + " and ".join(missing),
                     "manager_login": login_name(session, s["manager"]), "assistant_login": login_name(session, s["assistant"])})
    return rows


def posts_of(session, person_id: int) -> list[tuple[str, str]]:
    """[(game, post)] for everything this person manages or assists."""
    out = []
    for kind, name in KINDS.items():
        role = _role(session, kind)
        for pr in session.scalars(select(PersonRole).where(PersonRole.person_id == person_id, PersonRole.role_id == role.id)):
            out.append((session.get(Sport, pr.sport_id).name, name))
    return sorted(out)


def eligible_people(session) -> list[Person]:
    """Everyone on file who is not known to be under 18, for the picker."""
    return [p for p in session.scalars(select(Person).order_by(Person.full_name))
            if not (p.date_of_birth and rules.age_on(p.date_of_birth) < MIN_AGE)]


# ------------------------------------------------------------------ sport-limited logins
def login_for(session, person_id: int) -> User | None:
    return session.scalar(select(User).where(User.person_id == person_id))


def login_name(session, person: Person | None) -> str:
    u = login_for(session, person.id) if person else None
    return u.username if u else ""


def create_login(session, person_id: int, username: str, password: str, user_id) -> User:
    """A login limited to the games this person manages, assists or patrons (role 'patron', linked to the person)."""
    auth.require_staff(session, user_id, "finance")
    person = session.get(Person, person_id)
    if person is None:
        raise NotFound("Person not found")
    if not scope.posts_by_sport(session, person_id):
        raise ValidationError(f"{person.full_name} is not a manager, assistant or patron of any game. Assign a post first")
    if login_for(session, person_id) is not None:
        raise ValidationError(f"{person.full_name} already has a login")
    u = auth.create_user(session, username, password, scope.SCOPED_ROLE, person_id)
    audit.log(session, user_id, "sport_login_created", f"{u.username} for {person.full_name}")
    return u


def unlinked_logins(session) -> list[User]:
    """Sport-staff logins not tied to a person: they can see no game until linked."""
    return list(session.scalars(select(User).where(User.role == scope.SCOPED_ROLE, User.person_id.is_(None)).order_by(User.username)))


def link_login(session, login_user_id: int, person_id: int, user_id) -> User:
    auth.require_staff(session, user_id, "finance")
    u, person = session.get(User, login_user_id), session.get(Person, person_id)
    if u is None or u.role != scope.SCOPED_ROLE:
        raise ValidationError("Only sport-staff logins can be linked to a person")
    if person is None:
        raise NotFound("Person not found")
    if not scope.posts_by_sport(session, person_id):
        raise ValidationError(f"{person.full_name} holds no post yet. Assign one first")
    other = login_for(session, person_id)
    if other is not None and other.id != u.id:
        raise ValidationError(f"{person.full_name} already has the login '{other.username}'")
    u.person_id = person_id
    audit.log(session, user_id, "sport_login_linked", f"{u.username} -> {person.full_name}")
    session.flush()
    return u


def set_login_active(session, person_id: int, active: bool, user_id) -> User:
    auth.require_staff(session, user_id, "finance")
    u = login_for(session, person_id)
    if u is None:
        raise NotFound("That person has no login")
    u.active = active
    audit.log(session, user_id, "sport_login_enabled" if active else "sport_login_disabled", u.username)
    return u


def reset_login_password(session, person_id: int, new_password: str, user_id) -> User:
    auth.require_staff(session, user_id, "finance")
    u = login_for(session, person_id)
    if u is None:
        raise NotFound("That person has no login")
    u.password_hash = auth.hash_password(new_password)
    audit.log(session, user_id, "sport_login_password_reset", u.username)
    return u
