"""What the signed-in user may see. None = everything (admin/manager); a set = only those games / players."""
from __future__ import annotations

from ..db import session_scope
from ..services import scope


def sport_scope(user) -> set[int] | None:
    with session_scope() as s:
        return scope.user_scope(s, user.id)


def member_scope(user) -> set[int] | None:
    with session_scope() as s:
        return scope.member_ids_in_scope(s, scope.user_scope(s, user.id))


def is_limited(user) -> bool:
    return sport_scope(user) is not None
