from __future__ import annotations

from datetime import date

from PySide6.QtCore import QDate, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QCheckBox, QDateEdit, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QInputDialog, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QVBoxLayout, QWidget)
from sqlalchemy import select

from ..db import session_scope
from ..models import Member
from ..services import auth, sportstaff
from .theme import ACCENT, WARN
from .widgets import DataTable, guarded, need_selection


class PersonPicker(QDialog):
    """Search-as-you-type list of everyone who can hold a post (members and outside staff, adults only)."""

    def __init__(self, parent, title: str, people: list[tuple[int, str]]):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.person_id: int | None = None
        self.search = QLineEdit()
        self.search.setPlaceholderText("Type a name or phone number to filter…")
        self.list = QListWidget()
        for pid, label in people:
            it = QListWidgetItem(label)
            it.setData(Qt.ItemDataRole.UserRole, pid)
            self.list.addItem(it)
        self.search.textChanged.connect(self._filter)
        self.list.itemDoubleClicked.connect(lambda _i: self._ok())
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        box.accepted.connect(self._ok)
        box.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(self.search)
        lay.addWidget(self.list)
        lay.addWidget(box)
        self.resize(520, 440)

    def _filter(self, text: str):
        text = text.strip().lower()
        for i in range(self.list.count()):
            self.list.item(i).setHidden(bool(text) and text not in self.list.item(i).text().lower())

    def _ok(self):
        it = self.list.currentItem()
        if it is None or it.isHidden():
            QMessageBox.information(self, "Choose someone", "Select a person from the list.")
            return
        self.person_id = it.data(Qt.ItemDataRole.UserRole)
        self.accept()


class AddPersonDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Add a person (not a club member)")
        self.name, self.phone, self.email = QLineEdit(), QLineEdit(), QLineEdit()
        self.phone.setPlaceholderText("0712 345 678")
        self.dob_known = QCheckBox("Date of birth known")
        self.dob = QDateEdit(QDate(1990, 1, 1))
        self.dob.setCalendarPopup(True)
        self.dob.setEnabled(False)
        self.dob_known.toggled.connect(self.dob.setEnabled)
        form = QFormLayout()
        for label, w in (("Full name", self.name), ("Phone", self.phone), ("Email (optional)", self.email),
                         ("", self.dob_known), ("Date of birth", self.dob)):
            form.addRow(label, w)
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(QLabel("Managers and assistants must be 18 or over."))
        lay.addWidget(box)

    def birth_date(self) -> date | None:
        return self.dob.date().toPython() if self.dob_known.isChecked() else None


class LoginDialog(QDialog):
    def __init__(self, parent, who: str, suggestion: str = ""):
        super().__init__(parent)
        self.setWindowTitle(f"Create login for {who}")
        self.username, self.pw, self.pw2 = QLineEdit(suggestion), QLineEdit(), QLineEdit()
        for w in (self.pw, self.pw2):
            w.setEchoMode(QLineEdit.EchoMode.Password)
        form = QFormLayout()
        for label, w in (("Username", self.username), ("Password (8+ characters)", self.pw), ("Repeat password", self.pw2)):
            form.addRow(label, w)
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        box.accepted.connect(self._ok)
        box.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(QLabel("This login can only see and act on the games this person manages, assists or patrons."))
        lay.addWidget(box)

    def _ok(self):
        if self.pw.text() != self.pw2.text():
            QMessageBox.warning(self, "Passwords differ", "The two passwords are not the same.")
            return
        self.accept()


class SportStaffTab(QWidget):
    """Who manages and assists each of the 15 games. Everyone can look; admin/manager logins can change."""

    def __init__(self, user):
        super().__init__()
        self.user = user
        self.can_edit = auth.can(user.role, "finance")
        self.summary = QLabel("")
        self._rows: dict[int, dict] = {}
        self.table = DataTable()
        lay = QVBoxLayout(self)
        lay.addWidget(self.summary)
        lay.addWidget(self.table)
        if self.can_edit:
            row = QHBoxLayout()
            for label, fn in (("Assign manager…", lambda: self._assign("manager")),
                              ("Assign assistant…", lambda: self._assign("assistant")),
                              ("Remove manager", lambda: self._remove("manager")),
                              ("Remove assistant", lambda: self._remove("assistant")),
                              ("Add a person…", self._add_person)):
                b = QPushButton(label)
                b.clicked.connect(fn)
                row.addWidget(b)
            lay.addLayout(row)
            row2 = QHBoxLayout()
            for label, fn in (("Create login…", self._create_login), ("Link existing login…", self._link_login),
                              ("Reset login password…", self._reset_login), ("Enable / disable login…", self._toggle_login)):
                b = QPushButton(label)
                b.clicked.connect(fn)
                row2.addWidget(b)
            lay.addLayout(row2)
        else:
            lay.addWidget(QLabel("Only the club's admin and manager logins can change these assignments."))
        self.refresh()

    def refresh(self):
        keep = self.table.selected_id()

        def work():
            with session_scope() as s:
                rows = sportstaff.staff_table(s)
                orphans = [u.username for u in sportstaff.unlinked_logins(s)]
            self._rows = {r["sport_id"]: r for r in rows}
            full = sum(1 for r in rows if r["status"] == "Complete")
            note = (f"   WARNING: {len(orphans)} sport-staff login(s) ({', '.join(orphans[:4])}) are not linked to a person and see no game."
                    if orphans and self.can_edit else "")
            self.summary.setText(f"{full} of {len(rows)} games have both a manager and an assistant.{note}")
            nm = lambda p: p.full_name if p else "(none)"
            ph = lambda p: p.phone or "" if p else ""
            self.table.load(["ID", "Game", "Manager", "Manager phone", "Manager login", "Assistant", "Assistant phone", "Assistant login", "Patron", "Status"],
                            [[r["sport_id"], r["sport"], nm(r["manager"]), ph(r["manager"]), r["manager_login"] or "-", nm(r["assistant"]),
                              ph(r["assistant"]), r["assistant_login"] or "-", nm(r["patron"]), r["status"]] for r in rows])
            last = self.table.columnCount() - 1
            for i, r in enumerate(rows):
                self.table.item(i, last).setForeground(QColor(ACCENT if r["status"] == "Complete" else WARN))
                if keep is not None and r["sport_id"] == keep:   # keep the same game selected after a change
                    self.table.selectRow(i)
        guarded(self, work)

    def _sid(self):
        sid = self.table.selected_id()
        return sid if need_selection(self, sid, "game") else None

    def _people(self):
        with session_scope() as s:
            members = set(s.scalars(select(Member.person_id)))
            return [(p.id, f"{p.full_name}   ·   {p.phone or 'no phone'}{'   ·   club member' if p.id in members else ''}")
                    for p in sportstaff.eligible_people(s)]

    def _assign(self, kind: str):
        sid = self._sid()
        if sid is None:
            return
        game = self.table.item(self.table.currentRow(), 1).text()
        people = self._people()
        if not people:
            QMessageBox.information(self, "No one to choose", "Add a person first (button below).")
            return
        dlg = PersonPicker(self, f"{sportstaff.KINDS[kind]} for {game}", people)
        if dlg.exec() and dlg.person_id:
            def work():
                with session_scope() as s:
                    sportstaff.assign(s, sid, kind, dlg.person_id, self.user.id)
            if guarded(self, work):
                self.refresh()

    def _remove(self, kind: str):
        sid = self._sid()
        if sid is None:
            return
        game = self.table.item(self.table.currentRow(), 1).text()
        if QMessageBox.question(self, "Remove", f"Remove the {sportstaff.KINDS[kind].lower()} of {game}?") != QMessageBox.StandardButton.Yes:
            return

        def work():
            with session_scope() as s:
                sportstaff.clear(s, sid, kind, self.user.id)
        if guarded(self, work):
            self.refresh()

    def _add_person(self):
        dlg = AddPersonDialog(self)
        if dlg.exec():
            def work():
                with session_scope() as s:
                    sportstaff.create_person(s, dlg.name.text(), dlg.phone.text(), dlg.email.text(), dlg.birth_date(), self.user.id)
            guarded(self, work, "Person added. Use Assign manager / Assign assistant to give them a post.")

    # ------------------------------------------------------------ sport-limited logins
    def _post_person(self, action: str):
        """Ask which post, then return (person, game name) for the selected game."""
        sid = self._sid()
        if sid is None:
            return None
        r = self._rows[sid]
        kind_label, ok = QInputDialog.getItem(self, action, f"Whose login ({r['sport']})?", ["Manager", "Assistant manager"], 0, False)
        if not ok:
            return None
        person = r["manager"] if kind_label == "Manager" else r["assistant"]
        if person is None:
            QMessageBox.information(self, "No one in that post", f"{r['sport']} has no {kind_label.lower()} yet. Assign one first.")
            return None
        return person, r["sport"]

    def _games_of(self, person_id: int) -> list[str]:
        with session_scope() as s:
            return sorted({g for g, _p in sportstaff.posts_of(s, person_id)}) or ["(none)"]

    def _create_login(self):
        got = self._post_person("Create login")
        if got is None:
            return
        person, game = got
        dlg = LoginDialog(self, f"{person.full_name} ({game})", person.full_name.split()[0].lower())
        if dlg.exec():
            def work():
                with session_scope() as s:
                    sportstaff.create_login(s, person.id, dlg.username.text().strip(), dlg.pw.text(), self.user.id)
            if guarded(self, work, f"Login created. {person.full_name} can now sign in and will only see: "
                                   + ", ".join(self._games_of(person.id)) + "."):
                self.refresh()

    def _link_login(self):
        with session_scope() as s:
            orphans = [(u.id, u.username) for u in sportstaff.unlinked_logins(s)]
        if not orphans:
            QMessageBox.information(self, "Nothing to link", "Every sport-staff login is already linked to a person.")
            return
        pick, ok = QInputDialog.getItem(self, "Link login", "Login:", [f"{n} (#{i})" for i, n in orphans], 0, False)
        if not ok:
            return
        uid = int(pick.rsplit("#", 1)[1].rstrip(")"))
        dlg = PersonPicker(self, "Person this login belongs to", self._people())
        if dlg.exec() and dlg.person_id:
            def work():
                with session_scope() as s:
                    sportstaff.link_login(s, uid, dlg.person_id, self.user.id)
            if guarded(self, work, "Login linked."):
                self.refresh()

    def _reset_login(self):
        got = self._post_person("Reset login password")
        if got is None:
            return
        person, _game = got
        pw, ok = QInputDialog.getText(self, "Reset password", f"New password for {person.full_name} (8+ characters):", QLineEdit.EchoMode.Password)
        if ok:
            def work():
                with session_scope() as s:
                    sportstaff.reset_login_password(s, person.id, pw, self.user.id)
            guarded(self, work, "Password changed.")

    def _toggle_login(self):
        got = self._post_person("Enable / disable login")
        if got is None:
            return
        person, _game = got
        with session_scope() as s:
            u = sportstaff.login_for(s, person.id)
            active = bool(u and u.active)
            exists = u is not None
        if not exists:
            QMessageBox.information(self, "No login", f"{person.full_name} has no login yet.")
            return
        if QMessageBox.question(self, "Login", f"{'Disable' if active else 'Enable'} the login of {person.full_name}?") != QMessageBox.StandardButton.Yes:
            return

        def work():
            with session_scope() as s:
                sportstaff.set_login_active(s, person.id, not active, self.user.id)
        if guarded(self, work, "Login disabled." if active else "Login enabled."):
            self.refresh()
