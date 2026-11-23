from __future__ import annotations

import bcrypt
from sqlalchemy import select

from ..errors import PermissionDenied, ValidationError
from ..models import User
from . import audit

BCRYPT_ROUNDS = 12   # tests lower this for speed
ROLES = ("admin", "manager", "clerk", "patron")
# Tab-level permissions. admin/manager see everything; clerk runs counter work; patron runs their sports.
PERMISSIONS = {
    "admin": {"members", "store", "events", "equipment", "football", "web", "finance", "reports"},
    "manager": {"members", "store", "events", "equipment", "football", "web", "finance", "reports"},
    "clerk": {"members", "store", "web"},
    "patron": {"members", "events", "equipment", "football"},
}


def can(role: str, permission: str) -> bool:
    return permission in PERMISSIONS.get(role, set())


def require(role: str, permission: str) -> None:
    if not can(role, permission):
        raise PermissionDenied(f"Role '{role}' may not access '{permission}'")


def hash_password(pw: str) -> str:
    if len(pw) < 8:
        raise ValidationError("Password must be at least 8 characters")
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt(rounds=BCRYPT_ROUNDS)).decode()


def create_user(session, username: str, password: str, role: str, person_id=None) -> User:
    if role not in ROLES:
        raise ValidationError(f"Role must be one of {ROLES}")
    if not username.strip():
        raise ValidationError("Username required")
    if session.scalar(select(User).where(User.username == username)):
        raise ValidationError("Username already exists")
    u = User(username=username.strip(), password_hash=hash_password(password), role=role, person_id=person_id)
    session.add(u)
    session.flush()
    return u


def authenticate(session, username: str, password: str) -> User | None:
    u = session.scalar(select(User).where(User.username == username, User.active.is_(True)))
    ok = bool(u) and bcrypt.checkpw(password.encode(), u.password_hash.encode())
    audit.log(session, u.id if u else None, "login_ok" if ok else "login_failed", username)
    return u if ok else None


def require_staff(session, user_id, permission: str) -> User:
    """The signed-in staff user must exist, be active and hold the permission. Enforced in services, not screens."""
    user = session.get(User, user_id) if user_id else None
    if user is None or not user.active:
        raise PermissionDenied("A signed-in staff user is required")
    require(user.role, permission)
    return user
