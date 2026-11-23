from __future__ import annotations

from datetime import time

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFormLayout, QHBoxLayout,
                               QInputDialog, QLabel, QLineEdit, QMessageBox, QPushButton, QSpinBox, QTabWidget, QTimeEdit,
                               QVBoxLayout, QWidget)
from sqlalchemy import select

from .. import rules
from ..db import session_scope
from ..models import Event, EventPlan, Seat
from ..services import auth, seating, supporters
from ..services.timeutil import nairobi_today
from .widgets import DataTable, guarded, need_selection


def _pixmap(data: bytes, size: int) -> QPixmap:
    pm = QPixmap()
    pm.loadFromData(data)
    return pm.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)


class PhotoDialog(QDialog):
    def __init__(self, parent, title: str, jpeg: bytes, note: str = ""):
        super().__init__(parent)
        self.setWindowTitle(title)
        pic = QLabel()
        pic.setPixmap(_pixmap(jpeg, 380))
        lay = QVBoxLayout(self)
        lay.addWidget(pic)
        lay.addWidget(QLabel(note or "Check: face clearly visible, one person, no sunglasses or hat."))
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        box.rejected.connect(self.reject)
        box.accepted.connect(self.accept)
        box.button(QDialogButtonBox.StandardButton.Close).clicked.connect(self.accept)
        lay.addWidget(box)


class SectionDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Add seating section")
        self.name, self.tier = QLineEdit(), QComboBox()
        self.tier.addItem("Supporters' season seats", "supporter")
        self.tier.addItem("VIP seats (sold per match)", "vip")
        self.rows, self.per = QSpinBox(), QSpinBox()
        self.rows.setRange(1, 26)
        self.per.setRange(1, 100)
        self.rows.setValue(10)
        self.per.setValue(20)
        form = QFormLayout()
        for label, w in (("Section name", self.name), ("Use for", self.tier), ("Rows (A, B, C…)", self.rows), ("Seats per row", self.per)):
            form.addRow(label, w)
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(box)


class PlanDialog(QDialog):
    def __init__(self, parent, title: str, plan: EventPlan | None):
        super().__init__(parent)
        self.setWindowTitle(f"Kickoff and VIP: {title}")
        self.kick, self.vip, self.mark = QTimeEdit(), QDoubleSpinBox(), QSpinBox()
        self.kick.setDisplayFormat("HH:mm")
        self.kick.setTime(plan.kickoff_time if plan else time(15, 0))
        self.vip.setRange(0, 10_000_000)
        self.vip.setValue(float(plan.vip_price) if plan and plan.vip_price else 0)
        self.mark.setRange(0, 200)
        self.mark.setValue(plan.vip_markup_pct if plan else rules.DEFAULT_VIP_MARKUP_PCT)
        self.hint = QLabel()
        for w in (self.vip, self.mark):
            w.valueChanged.connect(self._hint)
        self._hint()
        form = QFormLayout()
        for label, w in (("Kickoff (Nairobi time)", self.kick), ("VIP price for supporters (0 = no VIP)", self.vip),
                         ("Non-supporters pay this much more (%)", self.mark)):
            form.addRow(label, w)
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(self.hint)
        lay.addWidget(QLabel(f"The entry QR unlocks {rules.QR_RELEASE_HOURS} hours before kickoff."))
        lay.addWidget(box)

    def _hint(self):
        if self.vip.value() > 0:
            sp, pub = rules.vip_prices(self.vip.value(), self.mark.value())
            self.hint.setText(f"VIP: supporters pay Ksh {sp:,.2f}, everyone else Ksh {pub:,.2f}")
        else:
            self.hint.setText("No VIP seats on sale for this match")


class ReviewPanel(QWidget):
    def __init__(self, user, club_name: str = "Mavumbi Sports Club"):
        super().__init__()
        self.user, self.club_name = user, club_name
        self.view = QComboBox()
        for label, key in (("Awaiting review", "awaiting"), ("Active supporters", "active"), ("Everyone", "all")):
            self.view.addItem(label, key)
        self.view.currentIndexChanged.connect(self.refresh)
        self.table = DataTable()
        self.note = QLabel(f"Registration fee: Ksh {rules.SUPPORTER_FEE:,.0f}. Check the M-Pesa code on the club statement and look at the photo BEFORE approving.")
        self.note.setWordWrap(True)
        row = QHBoxLayout()
        specs = [("View photo…", self._photo), ("Approve & confirm payment…", self._approve), ("Reject photo…", self._reject),
                 ("Save ID card…", self._card), ("Reset password…", self._reset)]
        if auth.can(user.role, "finance"):
            specs += [("Suspend / reinstate", self._suspend), ("Reassign seat…", self._seat)]
        for label, fn in specs:
            b = QPushButton(label)
            b.clicked.connect(fn)
            row.addWidget(b)
        lay = QVBoxLayout(self)
        lay.addWidget(self.note)
        lay.addWidget(self.view)
        lay.addWidget(self.table)
        lay.addLayout(row)
        self.refresh()

    def refresh(self):
        def work():
            with session_scope() as s:
                rows = supporters.review_queue(s, self.view.currentData())
            self.table.load(["ID", "Name", "Phone", "Status", "Supporter no.", "Photo", "M-Pesa code", "Registered", "Season seat"],
                            [[r["id"], r["name"], r["phone"], r["status"], r["no"], r["photo"], r["mpesa"], r["registered"], r["seat"]] for r in rows])
        guarded(self, work)

    def _sid(self):
        sid = self.table.selected_id()
        return sid if need_selection(self, sid, "supporter") else None

    def _photo(self):
        sid = self._sid()
        if sid is None:
            return
        with session_scope() as s:
            jpeg = supporters.photo_jpeg(s, sid)
        if jpeg is None:
            QMessageBox.information(self, "No photo", "This supporter has not uploaded a photo yet.")
            return
        PhotoDialog(self, f"Supporter #{sid}: {self.table.item(self.table.currentRow(), 1).text()}", jpeg).exec()

    def _approve(self):
        sid = self._sid()
        if sid is None:
            return
        amt, ok = QInputDialog.getDouble(self, "Confirm registration fee", "Amount that ACTUALLY arrived by M-Pesa (Ksh):",
                                         float(rules.SUPPORTER_FEE), 0, 1_000_000, 2)
        if not ok:
            return

        def work():
            with session_scope() as s:
                sup = supporters.approve_and_activate(s, sid, amt, self.user.id)
                self._msg = f"{sup.supporter_no} is now active with a season seat. Their Supporter ID is ready on the website."
        if guarded(self, work, lambda: self._msg):
            self.refresh()

    def _reject(self):
        sid = self._sid()
        if sid is None:
            return
        reason, ok = QInputDialog.getText(self, "Reject photo", "Reason shown to the supporter (e.g. Face not clearly visible):")
        if ok:
            def work():
                with session_scope() as s:
                    supporters.reject_photo(s, sid, reason, self.user.id)
            if guarded(self, work, "The supporter will be asked to upload a new photo."):
                self.refresh()

    def _card(self):
        sid = self._sid()
        if sid is None:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save ID card", f"supporter-{sid}.png", "*.png")
        if path:
            def work():
                with session_scope() as s:
                    open(path, "wb").write(supporters.id_card_png(s, sid, self.club_name))
            guarded(self, work, f"Saved {path}")

    def _reset(self):
        sid = self._sid()
        if sid is None:
            return
        if QMessageBox.question(self, "Reset password", "Create a temporary password and sign this supporter out everywhere?") != QMessageBox.StandardButton.Yes:
            return

        def work():
            with session_scope() as s:
                self._msg = f"Temporary password: {supporters.admin_reset_password(s, sid, self.user.id)}\n\nRead it to the supporter only. They should log in and keep it private."
        guarded(self, work, lambda: self._msg)

    def _suspend(self):
        sid = self._sid()
        if sid is None:
            return
        suspend = self.table.item(self.table.currentRow(), 3).text() != "suspended"

        def work():
            with session_scope() as s:
                supporters.set_suspended(s, sid, suspend, self.user.id)
        if guarded(self, work):
            self.refresh()

    def _seat(self):
        sid = self._sid()
        if sid is None:
            return
        season = rules.season_for(nairobi_today())
        with session_scope() as s:
            taken = {r for r in s.scalars(select(Seat.id).join(supporters.SeasonSeat, supporters.SeasonSeat.seat_id == Seat.id)
                                          .where(supporters.SeasonSeat.season == season))}
            free = [x for x in s.scalars(select(Seat).where(Seat.tier == "supporter").order_by(Seat.section, Seat.row_label, Seat.number))
                    if x.id not in taken][:300]
            labels = {seating.seat_label(x): x.id for x in free}
        if not labels:
            QMessageBox.information(self, "No free seats", "Every supporters' seat is taken this season.")
            return
        pick, ok = QInputDialog.getItem(self, "Reassign seat", "Free seat:", list(labels), 0, False)
        if ok:
            def work():
                with session_scope() as s:
                    supporters.reassign_seat(s, sid, labels[pick], self.user.id)
            if guarded(self, work, "Seat changed. Matches already booked keep their old seat."):
                self.refresh()


class SeatingPanel(QWidget):
    def __init__(self, user):
        super().__init__()
        self.user = user
        self.sections, self.matches = DataTable(), DataTable()
        add, plan = QPushButton("Add seating section…"), QPushButton("Kickoff & VIP price for selected match…")
        add.clicked.connect(self._add)
        plan.clicked.connect(self._plan)
        row = QHBoxLayout()
        row.addWidget(add)
        row.addWidget(plan)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Stadium seating (a sample plan is installed: replace it with your real one)"))
        lay.addWidget(self.sections)
        lay.addWidget(QLabel("Matches on sale"))
        lay.addWidget(self.matches)
        lay.addLayout(row)
        self.refresh()

    def refresh(self):
        def work():
            season = rules.season_for(nairobi_today())
            with session_scope() as s:
                secs = seating.seating_summary(s, season)
                evs = s.execute(select(Event, EventPlan).outerjoin(EventPlan, EventPlan.event_id == Event.id)
                                .where(Event.ticket_price > 0).order_by(Event.event_date.desc())).all()
                rows = []
                for ev, plan in evs:
                    sp, pub = rules.vip_prices(plan.vip_price, plan.vip_markup_pct) if plan and plan.vip_price else (None, None)
                    rows.append([ev.id, ev.event_date, ev.title, ev.ticket_price, plan.kickoff_time.strftime("%H:%M") if plan else "15:00 (default)",
                                 sp, pub])
            self.sections.load(["Section", "Use", "Seats", f"Season seats taken ({season})", "Free"], secs)
            self.matches.load(["ID", "Date", "Match", "Ticket", "Kickoff", "VIP (supporters)", "VIP (everyone else)"], rows)
        guarded(self, work)

    def _add(self):
        dlg = SectionDialog(self)
        if dlg.exec():
            def work():
                with session_scope() as s:
                    n = seating.create_section(s, dlg.name.text(), dlg.tier.currentData(), dlg.rows.value(), dlg.per.value(), self.user.id)
                    self._msg = f"{n} seats added."
            if guarded(self, work, lambda: self._msg):
                self.refresh()

    def _plan(self):
        eid = self.matches.selected_id()
        if not need_selection(self, eid, "match"):
            return
        with session_scope() as s:
            ev, plan = s.get(Event, eid), s.get(EventPlan, eid)
            title = ev.title
        dlg = PlanDialog(self, title, plan)
        if dlg.exec():
            def work():
                with session_scope() as s:
                    seating.set_event_plan(s, eid, dlg.kick.time().toPython(), dlg.vip.value() or None, dlg.mark.value(), self.user.id)
            if guarded(self, work, "Saved. New orders use these prices."):
                self.refresh()


class SupportersTab(QWidget):
    def __init__(self, user):
        super().__init__()
        self.panels = [("Review & members", ReviewPanel(user))]
        if auth.can(user.role, "finance"):
            self.panels.append(("Seating & VIP", SeatingPanel(user)))
        tabs = QTabWidget()
        for name, p in self.panels:
            tabs.addTab(p, name)
        lay = QVBoxLayout(self)
        lay.addWidget(tabs)

    def refresh(self):
        for _n, p in self.panels:
            p.refresh()
