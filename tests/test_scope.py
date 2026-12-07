import ast
import glob
from datetime import date
from decimal import Decimal as D

import pytest
from sqlalchemy import select

from app.errors import NotFound, PermissionDenied, ValidationError
from app.models import Equipment, Sport
from app.services import auth, equipment, events, football, membership, scope, sportstaff

TODAY = date(2026, 12, 1)


def sport(session, name):
    return session.scalar(select(Sport).where(Sport.name == name))


class World:
    """Admin, a Football manager + assistant, a Rugby manager, each with a sport-limited login."""

    def __init__(self, session):
        self.s = session
        self.admin = auth.create_user(session, "adm", "password123", "admin").id
        self.mgr = auth.create_user(session, "mgr", "password123", "manager").id
        self.clerk = auth.create_user(session, "clk", "password123", "clerk").id
        self.fb, self.rg, self.ch = sport(session, "Football"), sport(session, "Rugby"), sport(session, "Chess")
        self.fb_m, self.fb_m_user = self.staff("Football", "manager", "Fiona Football", "0711000001", "fiona")
        self.fb_a, self.fb_a_user = self.staff("Football", "assistant", "Felix Assist", "0711000002", "felix")
        self.rg_m, self.rg_m_user = self.staff("Rugby", "manager", "Rita Rugby", "0711000003", "rita")

    def staff(self, game, kind, name, phone, username):
        p = sportstaff.create_person(self.s, name, phone, user_id=self.admin)
        sportstaff.assign(self.s, sport(self.s, game).id, kind, p.id, self.admin)
        return p, sportstaff.create_login(self.s, p.id, username, "password123", self.admin).id


@pytest.fixture
def w(session):
    return World(session)


def member(make_member, game, **kw):
    return make_member(games=[game], **kw)


def test_scope_follows_posts_and_changes_at_once(session, w):
    assert [scope.user_scope(session, u) for u in (w.admin, w.mgr, w.clerk)] == [None, None, None]
    assert scope.user_scope(session, w.fb_m_user) == {w.fb.id} and scope.user_scope(session, w.rg_m_user) == {w.rg.id}
    sportstaff.assign(session, w.ch.id, "assistant", w.fb_m.id, w.admin)
    assert scope.user_scope(session, w.fb_m_user) == {w.fb.id, w.ch.id}
    sportstaff.clear(session, w.ch.id, "assistant", w.admin)
    sportstaff.assign(session, w.fb.id, "manager", w.rg_m.id, w.admin)
    assert scope.user_scope(session, w.fb_m_user) == set() and scope.user_scope(session, w.rg_m_user) == {w.fb.id, w.rg.id}
    pat = auth.create_user(session, "oldpatron", "password123", "patron").id
    assert scope.user_scope(session, pat) == set()
    for bad in (None, 99999):
        with pytest.raises(PermissionDenied):
            scope.user_scope(session, bad)
    sportstaff.set_login_active(session, w.rg_m.id, False, w.admin)
    with pytest.raises(PermissionDenied):
        scope.user_scope(session, w.rg_m_user)


def test_a_patron_of_a_game_is_scoped_to_it_too(session, w):
    p = sportstaff.create_person(session, "Pat Patron", "0722000009", user_id=w.admin)
    membership.assign_role(session, p.id, "Patron", w.ch.id)
    u = sportstaff.create_login(session, p.id, "pat", "password123", w.admin)
    assert scope.user_scope(session, u.id) == {w.ch.id}
    assert scope.posts_by_sport(session, p.id) == {w.ch.id: {"patron"}}


def test_login_creation_rules(session, w):
    nobody = sportstaff.create_person(session, "No Post", "0722000010", user_id=w.admin)
    with pytest.raises(ValidationError, match="Assign a post first"):
        sportstaff.create_login(session, nobody.id, "nopost", "password123", w.admin)
    with pytest.raises(ValidationError, match="already has a login"):
        sportstaff.create_login(session, w.fb_m.id, "second", "password123", w.admin)
    sportstaff.assign(session, w.ch.id, "manager", nobody.id, w.admin)
    for kw, exc in ((dict(username="fiona"), ValidationError), (dict(password="short"), ValidationError), (dict(person_id=99999), NotFound)):
        args = dict(person_id=nobody.id, username="chessmgr", password="password123")
        args.update(kw)
        with pytest.raises(exc):
            sportstaff.create_login(session, args["person_id"], args["username"], args["password"], w.admin)
    for uid in (w.clerk, w.fb_m_user, None):
        with pytest.raises(PermissionDenied):
            sportstaff.create_login(session, nobody.id, "chessmgr", "password123", uid)
    u = sportstaff.create_login(session, nobody.id, "chessmgr", "password123", w.mgr)
    assert (u.role, u.person_id) == ("patron", nobody.id) and auth.authenticate(session, "chessmgr", "password123").id == u.id
    sportstaff.reset_login_password(session, nobody.id, "newpassword9", w.admin)
    assert auth.authenticate(session, "chessmgr", "password123") is None and auth.authenticate(session, "chessmgr", "newpassword9")


def test_linking_an_existing_unlinked_login(session, w):
    old = auth.create_user(session, "oldpatron", "password123", "patron")
    assert [u.username for u in sportstaff.unlinked_logins(session)] == ["oldpatron"]
    nobody = sportstaff.create_person(session, "No Post", "0722000010", user_id=w.admin)
    with pytest.raises(ValidationError, match="no post"):
        sportstaff.link_login(session, old.id, nobody.id, w.admin)
    with pytest.raises(ValidationError, match="already has the login"):
        sportstaff.link_login(session, old.id, w.fb_m.id, w.admin)
    with pytest.raises(ValidationError, match="Only sport-staff"):
        sportstaff.link_login(session, w.admin, w.fb_m.id, w.admin)
    sportstaff.assign(session, w.ch.id, "manager", nobody.id, w.admin)
    sportstaff.link_login(session, old.id, nobody.id, w.admin)
    assert scope.user_scope(session, old.id) == {w.ch.id} and sportstaff.unlinked_logins(session) == []
    with pytest.raises(PermissionDenied):
        sportstaff.link_login(session, old.id, nobody.id, w.fb_a_user)


def test_squads_and_injuries_are_limited_to_own_games_and_players(session, w, make_member):
    fb_squad = football.create_squad(session, w.fb.id, "2026/27", user_id=w.fb_m_user)
    with pytest.raises(PermissionDenied, match="do not manage Rugby"):
        football.create_squad(session, w.rg.id, "2026/27", user_id=w.fb_m_user)
    rg_squad = football.create_squad(session, w.rg.id, "2026/27", user_id=w.rg_m_user)
    striker, rugger, chess_kid = member(make_member, "Football"), member(make_member, "Rugby"), member(make_member, "Chess")
    football.add_to_squad(session, fb_squad.id, striker.person_id, 9, "Forward", user_id=w.fb_a_user)
    with pytest.raises(PermissionDenied):
        football.add_to_squad(session, rg_squad.id, rugger.person_id, user_id=w.fb_m_user)
    with pytest.raises(PermissionDenied):
        football.remove_from_squad(session, rg_squad.id, rugger.person_id, user_id=w.fb_m_user)
    inj = football.record_injury(session, striker.person_id, "hamstring", date(2026, 10, 1), today=TODAY, user_id=w.fb_a_user)
    with pytest.raises(PermissionDenied, match="does not play"):
        football.record_injury(session, chess_kid.person_id, "wrist", date(2026, 10, 1), today=TODAY, user_id=w.fb_m_user)
    rug_inj = football.record_injury(session, rugger.person_id, "ankle", date(2026, 10, 1), today=TODAY, user_id=w.rg_m_user)
    with pytest.raises(PermissionDenied):
        football.clear_injury(session, rug_inj.id, user_id=w.fb_m_user)
    football.clear_injury(session, inj.id, date(2026, 10, 20), user_id=w.fb_m_user)
    football.remove_from_squad(session, fb_squad.id, striker.person_id, user_id=w.fb_m_user)


def test_contracts_need_the_manager_not_the_assistant(session, w, make_member):
    striker = member(make_member, "Football")
    args = (striker.person_id, w.fb.id, "amateur", date(2026, 11, 1), date(2027, 10, 31))
    with pytest.raises(PermissionDenied, match="assistants cannot"):
        football.sign_contract(session, *args, user_id=w.fb_a_user)
    with pytest.raises(PermissionDenied, match="do not manage"):
        football.sign_contract(session, *args, user_id=w.rg_m_user)
    c = football.sign_contract(session, *args, user_id=w.fb_m_user)
    with pytest.raises(PermissionDenied, match="assistants cannot"):
        football.terminate_contract(session, c.id, date(2027, 1, 31), user_id=w.fb_a_user)
    with pytest.raises(PermissionDenied):
        football.terminate_contract(session, c.id, date(2027, 1, 31), user_id=w.rg_m_user)
    football.terminate_contract(session, c.id, date(2027, 1, 31), user_id=w.fb_m_user)


def test_events_are_limited_to_own_games_and_commission_needs_the_manager(session, w, make_member):
    ev = events.create_event(session, w.fb.id, "Derby", date(2026, 11, 1), "Mavumbi Grounds", "Nyali FC", 300, user_id=w.fb_a_user)
    with pytest.raises(PermissionDenied):
        events.create_event(session, w.rg.id, "Rugby day", date(2026, 11, 1), user_id=w.fb_m_user)
    team = [member(make_member, "Football").person_id for _ in range(2)]
    with pytest.raises(PermissionDenied):
        events.set_roster(session, ev.id, team, team[0], user_id=w.rg_m_user)
    events.set_roster(session, ev.id, team, team[0], user_id=w.fb_a_user)
    with pytest.raises(PermissionDenied):
        events.collect_facilitation(session, ev.id, team[0], user_id=w.rg_m_user)
    for m in team:
        events.collect_facilitation(session, ev.id, m, user_id=w.fb_a_user)
    membership.assign_role(session, w.fb_m.id, "Patron", w.fb.id)
    with pytest.raises(PermissionDenied, match="assistants cannot"):
        events.settle_event(session, ev.id, user_id=w.fb_a_user)
    events.settle_event(session, ev.id, user_id=w.fb_m_user)
    with pytest.raises(PermissionDenied):
        events.sell_door_tickets(session, ev.id, 1, user_id=w.rg_m_user)
    with pytest.raises(PermissionDenied):
        events.sell_door_tickets(session, ev.id, 1, user_id=w.clerk)
    assert events.sell_door_tickets(session, ev.id, 2, user_id=w.fb_a_user).total == D("600.00")
    assert events.sell_door_tickets(session, ev.id, 1, user_id=w.mgr).total == D("300.00")


def test_results_are_limited_to_own_games(session, w, make_member):
    ev = events.create_event(session, w.fb.id, "Derby", date(2026, 11, 1), "Mavumbi Grounds", "Nyali FC", 300)
    team = [member(make_member, "Football").person_id for _ in range(2)]
    events.set_roster(session, ev.id, team, team[0])
    with pytest.raises(PermissionDenied):
        football.record_result(session, ev.id, 2, 1, user_id=w.rg_m_user, today=TODAY)
    football.record_result(session, ev.id, 2, 1, [{"member_id": team[0], "scored": 2}], user_id=w.fb_a_user, today=TODAY)


def test_equipment_is_limited_to_own_games(session, w, make_member):
    ev = events.create_event(session, w.fb.id, "Derby", date(2026, 11, 1), "Mavumbi Grounds", "Nyali FC", 300)
    team = [member(make_member, "Football").person_id for _ in range(3)]
    events.set_roster(session, ev.id, team, team[0])
    ball = session.scalar(select(Equipment).where(Equipment.name == "Football (match)"))
    rugby_ball = session.scalar(select(Equipment).where(Equipment.name == "Rugby ball"))
    with pytest.raises(PermissionDenied):
        equipment.issue(session, ev.id, team[0], [(ball.id, 1)], user_id=w.rg_m_user)
    with pytest.raises(PermissionDenied):
        equipment.issue(session, ev.id, team[0], [(rugby_ball.id, 1)], user_id=w.fb_m_user)
    new = equipment.add_equipment(session, "Cones", w.fb.id, 900, 10, user_id=w.fb_a_user)
    with pytest.raises(PermissionDenied):
        equipment.add_equipment(session, "Scrum sled", w.rg.id, 9000, 2, user_id=w.fb_m_user)
    iss = equipment.issue(session, ev.id, team[0], [(ball.id, 2), (new.id, 1)], user_id=w.fb_a_user)
    with pytest.raises(PermissionDenied):
        equipment.return_issue(session, iss.id, user_id=w.rg_m_user)
    sur = equipment.return_issue(session, iss.id, {iss.lines[0].id: (1, 0)}, user_id=w.fb_a_user)
    with pytest.raises(PermissionDenied):
        equipment.pay_surcharge(session, sur[0].id, user_id=w.rg_m_user)
    equipment.pay_surcharge(session, sur[0].id, user_id=w.fb_a_user)


def test_logins_without_the_role_permission_and_internal_calls(session, w):
    with pytest.raises(PermissionDenied):
        football.create_squad(session, w.fb.id, "2026/27", user_id=w.clerk)
    assert football.create_squad(session, w.fb.id, "2025/26", user_id=w.admin)
    assert football.create_squad(session, w.rg.id, "2025/26", user_id=w.mgr)
    assert football.create_squad(session, w.ch.id, "2025/26")


def test_members_in_scope_come_from_interest_squad_and_team_sheets(session, w, make_member):
    by_interest, by_squad, by_sheet, outsider = (member(make_member, "Football"), member(make_member, "Chess"),
                                                 member(make_member, "Chess"), member(make_member, "Chess"))
    sq = football.create_squad(session, w.fb.id, "2026/27")
    football.add_to_squad(session, sq.id, by_squad.person_id)
    ev = events.create_event(session, w.fb.id, "Derby", date(2026, 11, 1), opponent="X FC")
    events.set_roster(session, ev.id, [by_sheet.person_id], by_sheet.person_id)
    got = scope.member_ids_in_scope(session, {w.fb.id})
    assert {by_interest.person_id, by_squad.person_id, by_sheet.person_id} <= got and outsider.person_id not in got
    assert scope.member_ids_in_scope(session, None) is None and scope.member_ids_in_scope(session, set()) == set()


SCOPED_CALLS = {"football": {"create_squad", "add_to_squad", "remove_from_squad", "sign_contract", "terminate_contract", "record_injury",
                             "clear_injury", "record_result"},
                "events": {"create_event", "set_roster", "collect_facilitation", "settle_event", "sell_door_tickets"},
                "equipment": {"add_equipment", "issue", "return_issue", "pay_surcharge"}}


def test_every_desktop_call_to_a_sport_action_passes_the_logged_in_user():
    missing = []
    for path in glob.glob("app/ui/*.py"):
        for node in ast.walk(ast.parse(open(path, encoding="utf-8").read())):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name)
                    and node.func.value.id in SCOPED_CALLS and node.func.attr in SCOPED_CALLS[node.func.value.id]):
                has_user = any(k.arg == "user_id" for k in node.keywords) or any("user.id" in ast.unparse(a) for a in node.args)
                if not has_user:
                    missing.append(f"{path}:{node.lineno} {node.func.value.id}.{node.func.attr}")
    assert not missing, "UI calls without the user (scope checks would be skipped): " + ", ".join(missing)


def test_the_desktop_never_sells_door_tickets_without_the_scope_check():
    for path in glob.glob("app/ui/*.py"):
        assert "events.sell_tickets(" not in open(path, encoding="utf-8").read(), path
