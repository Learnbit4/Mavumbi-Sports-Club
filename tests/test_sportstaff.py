from datetime import date

import pytest
from sqlalchemy import select

from app import seed
from app.errors import NotFound, PermissionDenied, ValidationError
from app.models import AuditLog, Person, PersonRole, Role, Sport
from app.services import auth, reports, sportstaff


def sport(session, name="Football"):
    return session.scalar(select(Sport).where(Sport.name == name))


@pytest.fixture
def boss(session):
    return auth.create_user(session, "mgr1", "password123", "manager").id


def person(session, boss, name, phone):
    return sportstaff.create_person(session, name, phone, user_id=boss)


# ------------------------------------------------------------ assigning posts
def test_every_one_of_the_15_games_can_have_its_own_manager_and_assistant(session, boss):
    names = [s.name for s in session.scalars(select(Sport))]
    assert len(names) == 15
    for i, n in enumerate(names):
        m = person(session, boss, f"Manager {n}", f"07{10000000 + i}")
        a = person(session, boss, f"Assistant {n}", f"07{20000000 + i}")
        sportstaff.assign(session, sport(session, n).id, "manager", m.id, boss)
        sportstaff.assign(session, sport(session, n).id, "assistant", a.id, boss)
    table = sportstaff.staff_table(session)
    assert len(table) == 15 and {r["status"] for r in table} == {"Complete"}
    assert all(r["manager"].full_name == f"Manager {r['sport']}" and r["assistant"].full_name == f"Assistant {r['sport']}" for r in table)


def test_a_new_holder_replaces_the_old_one_and_the_other_post_is_untouched(session, boss):
    fb = sport(session)
    a, b, c = person(session, boss, "Ann One", "0711111111"), person(session, boss, "Bob Two", "0722222222"), person(session, boss, "Cy Three", "0733333333")
    sportstaff.assign(session, fb.id, "manager", a.id, boss)
    sportstaff.assign(session, fb.id, "assistant", b.id, boss)
    sportstaff.assign(session, fb.id, "manager", c.id, boss)
    s = sportstaff.staff_for(session, fb.id)
    assert (s["manager"].id, s["assistant"].id) == (c.id, b.id)
    assert sportstaff.posts_of(session, a.id) == []                                    # Ann no longer holds the post
    mgr_role = session.scalar(select(Role).where(Role.name == "Manager"))
    assert len(list(session.scalars(select(PersonRole).where(PersonRole.role_id == mgr_role.id, PersonRole.sport_id == fb.id)))) == 1


def test_assigning_the_same_person_again_is_harmless(session, boss):
    fb, a = sport(session), None
    a = person(session, boss, "Ann One", "0711111111")
    sportstaff.assign(session, fb.id, "manager", a.id, boss)
    sportstaff.assign(session, fb.id, "manager", a.id, boss)
    assert sportstaff.posts_of(session, a.id) == [("Football", "Manager")]


def test_one_person_cannot_hold_both_posts_of_a_game_but_may_serve_several_games(session, boss):
    a = person(session, boss, "Ann One", "0711111111")
    sportstaff.assign(session, sport(session, "Football").id, "manager", a.id, boss)
    with pytest.raises(ValidationError, match="both posts"):
        sportstaff.assign(session, sport(session, "Football").id, "assistant", a.id, boss)
    sportstaff.assign(session, sport(session, "Chess").id, "assistant", a.id, boss)    # a different game is fine
    assert sportstaff.posts_of(session, a.id) == [("Chess", "Assistant manager"), ("Football", "Manager")]


def test_minors_cannot_be_managers_but_people_without_a_birth_date_can(session, boss, make_member):
    kid, adult = make_member(date_of_birth=date(2012, 1, 1)), make_member(date_of_birth=date(1995, 5, 5))
    fb = sport(session)
    with pytest.raises(ValidationError, match="under 18"):
        sportstaff.assign(session, fb.id, "manager", kid.person_id, boss)
    sportstaff.assign(session, fb.id, "manager", adult.person_id, boss)
    ext = person(session, boss, "Coach Outsider", "0744444444")
    sportstaff.assign(session, fb.id, "assistant", ext.id, boss)                       # not a member, no birth date on file
    assert kid.person_id not in {p.id for p in sportstaff.eligible_people(session)} and adult.person_id in {p.id for p in sportstaff.eligible_people(session)}


def test_only_admin_and_manager_logins_can_change_staff(session, boss):
    clerk, patron = auth.create_user(session, "clerk1", "password123", "clerk").id, auth.create_user(session, "pat1", "password123", "patron").id
    a, fb = person(session, boss, "Ann One", "0711111111"), sport(session)
    for uid in (clerk, patron, None, 99999):
        with pytest.raises(PermissionDenied):
            sportstaff.assign(session, fb.id, "manager", a.id, uid)
        with pytest.raises(PermissionDenied):
            sportstaff.create_person(session, "X Y", "0755555555", user_id=uid)
        with pytest.raises(PermissionDenied):
            sportstaff.clear(session, fb.id, "manager", uid)
    sportstaff.assign(session, fb.id, "manager", a.id, auth.create_user(session, "adm1", "password123", "admin").id)


def test_bad_input_is_rejected(session, boss):
    a = person(session, boss, "Ann One", "0711111111")
    for args, exc in (((99999, "manager", a.id), NotFound), ((sport(session).id, "manager", 99999), NotFound),
                      ((sport(session).id, "captain", a.id), ValidationError)):
        with pytest.raises(exc):
            sportstaff.assign(session, *args, boss)


def test_clear_a_post(session, boss):
    a, fb = person(session, boss, "Ann One", "0711111111"), sport(session)
    with pytest.raises(ValidationError, match="no manager"):
        sportstaff.clear(session, fb.id, "manager", boss)
    sportstaff.assign(session, fb.id, "manager", a.id, boss)
    sportstaff.clear(session, fb.id, "manager", boss)
    row = next(r for r in sportstaff.staff_table(session) if r["sport"] == "Football")
    assert row["manager"] is None and row["status"] == "Needs manager and assistant manager"


# ------------------------------------------------------------ creating a person who is not a member
def test_create_person_rules(session, boss):
    p = sportstaff.create_person(session, "  Coach Joe ", "0712 345 678", "joe@example.com", date(1985, 3, 1), boss)
    assert (p.full_name, p.phone, p.email) == ("Coach Joe", "0712345678", "joe@example.com")
    for kw in (dict(full_name="J"), dict(phone="12345"), dict(email="nope"), dict(date_of_birth=date(2999, 1, 1)),
               dict(phone="+254 712 345 678")):                                     # same number as Coach Joe, different format
        args = dict(full_name="Someone", phone="0799999999", email="", date_of_birth=None)
        args.update(kw)
        with pytest.raises(ValidationError):
            sportstaff.create_person(session, args.pop("full_name"), args.pop("phone"), args.pop("email"), args.pop("date_of_birth"), boss)
    assert session.scalar(select(Person).where(Person.full_name == "Someone")) is None


# ------------------------------------------------------------ audit trail and the report
def test_changes_are_audited_and_the_report_shows_gaps(session, boss):
    fb = sport(session)
    a, b = person(session, boss, "Ann One", "0711111111"), person(session, boss, "Bob Two", "0722222222")
    sportstaff.assign(session, fb.id, "manager", a.id, boss)
    sportstaff.assign(session, fb.id, "assistant", b.id, boss)
    sportstaff.clear(session, fb.id, "assistant", boss)
    log = [r.detail for r in session.scalars(select(AuditLog).where(AuditLog.action.like("sport_staff_%")).order_by(AuditLog.id))]
    assert log == ["Football: Manager = Ann One", "Football: Assistant manager = Bob Two", "Football: Assistant manager"]
    rep = reports.sport_staff(session)
    assert rep.headers[0] == "Game" and len(rep.rows) == 15 and all(len(r) == len(rep.headers) for r in rep.rows)
    row = next(r for r in rep.rows if r[0] == "Football")
    assert row[1:3] == ["Ann One", "0711111111"] and row[3] == "" and row[6] == "Needs assistant manager"
    assert next(r for r in rep.rows if r[0] == "Chess")[6] == "Needs manager and assistant manager"
    assert "Sport managers & assistants" in reports.REGISTRY


def test_patron_is_shown_alongside(session, boss, make_member):
    from app.services import membership
    pat, fb = make_member(full_name="Pat Patron"), sport(session)
    membership.assign_role(session, pat.person_id, "Patron", fb.id)
    assert sportstaff.staff_for(session, fb.id)["patron"].full_name == "Pat Patron"
    assert next(r for r in reports.sport_staff(session).rows if r[0] == "Football")[5] == "Pat Patron"


def test_roles_are_seeded_and_seeding_twice_is_safe(session):
    seed.seed_reference_data(session)
    names = [r.name for r in session.scalars(select(Role))]
    assert names.count("Manager") == 1 and names.count("Assistant manager") == 1
