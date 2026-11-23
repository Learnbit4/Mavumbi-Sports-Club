from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QComboBox, QDialog, QHBoxLayout, QInputDialog, QLabel, QMessageBox, QPushButton, QVBoxLayout,
                               QWidget)
from sqlalchemy import select

from ..db import session_scope
from ..models import Event, WebOrder
from ..services import webshop
from .theme import WARN
from .widgets import DataTable, guarded, need_selection

VIEWS = (("Awaiting confirmation", "awaiting"), ("Unpaid (no code yet)", "unpaid"), ("Paid", "paid"),
         ("Cancelled / expired", "closed"), ("All", "all"))


class GateResult(QDialog):
    """Big, unmistakable 'let them in' screen. Supporters' photos are shown so staff can compare faces."""

    def __init__(self, parent, r: dict):
        super().__init__(parent)
        self.setWindowTitle("Gate check-in")
        banner = QLabel("VALID: LET THEM IN")
        banner.setStyleSheet("background:#1f9d5c;color:white;font-size:24px;font-weight:bold;padding:12px")
        banner.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay = QVBoxLayout(self)
        lay.addWidget(banner)
        lines = [f"{r['event']} ({r['date']})", f"Ticket holder: {r['holder']}", f"Ticket: {r['tier']}"]
        if r.get("seat"):
            lines.append(f"Seat: {r['seat']}")
        if r.get("supporter_no"):
            lines.append(f"Club supporter {r['supporter_no']}")
        lines.append(f"Checked by: {r['method']}")
        for ln in lines:
            lay.addWidget(QLabel(ln))
        if r.get("photo"):
            pic = QLabel()
            pm = QPixmap()
            pm.loadFromData(r["photo"])
            pic.setPixmap(pm.scaled(300, 300, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            lay.addWidget(pic)
            lay.addWidget(QLabel("Compare this photo with the person in front of you."))
        ok = QPushButton("OK")
        ok.clicked.connect(self.accept)
        lay.addWidget(ok)


class WebOrdersTab(QWidget):
    """Staff side of fan orders: verify M-Pesa payments, issue tickets, scan tickets at the gate."""

    def __init__(self, user):
        super().__init__()
        self.user = user
        self.view = QComboBox()
        for label, key in VIEWS:
            self.view.addItem(label, key)
        self.view.currentIndexChanged.connect(self.refresh)
        self.table = DataTable()
        self.note = QLabel("Check each M-Pesa code against the club's M-Pesa statement BEFORE confirming.")
        self.note.setStyleSheet(f"color:{WARN}")
        btns = []
        for label, fn in (("Confirm payment…", self._confirm), ("Reject…", self._reject),
                          ("Check in ticket…", self._check_in), ("Ticket sales && capacity…", self._capacity),
                          ("Expire lapsed holds", self._expire)):
            b = QPushButton(label)
            b.clicked.connect(fn)
            btns.append(b)
        row = QHBoxLayout()
        for b in btns:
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
                rows = webshop.staff_orders(s, self.view.currentData())
            self.table.load(["Ref", "Customer", "Phone", "Status", "Total", "M-Pesa code", "Placed", "Order"],
                            [[r["ref"], r["customer"], r["phone"], r["status"], r["total"], r["mpesa_code"],
                              r["placed"], r["what"]] for r in rows])
        guarded(self, work)

    def _ref(self):
        ref = self.table.selected_text(0)
        return ref if need_selection(self, ref, "order") else None

    def _confirm(self):
        ref = self._ref()
        if ref is None:
            return
        with session_scope() as s:
            order = s.scalar(select(WebOrder).where(WebOrder.ref == ref))
            total, code = float(order.total), order.mpesa_code
        if not code:
            QMessageBox.information(self, "No code yet", "The customer has not submitted an M-Pesa code for this order.")
            return
        amt, ok = QInputDialog.getDouble(self, "Confirm payment",
                                         f"M-Pesa code {code}\nEnter the amount that ACTUALLY arrived (Ksh):",
                                         total, 0, 10_000_000, 2)
        if not ok:
            return

        def work():
            with session_scope() as s:
                o = webshop.confirm_payment(s, ref, amt, self.user.id)
                self._msg = f"Order {o.ref} confirmed. Stock and ledger updated; any tickets are now visible to the customer."
        if guarded(self, work, lambda: self._msg):
            self.refresh()

    def _reject(self):
        ref = self._ref()
        if ref is None:
            return
        reason, ok = QInputDialog.getText(self, "Reject order", "Reason (kept on the order):")
        if ok:
            def work():
                with session_scope() as s:
                    webshop.reject_order(s, ref, self.user.id, reason)
            if guarded(self, work, "Order cancelled. Its reservation is released."):
                self.refresh()

    def _check_in(self):
        code, ok = QInputDialog.getText(self, "Gate check-in", "Scan the fan's live QR now.\n(Managers only: a ticket reference can be typed as an override.)")
        if not ok or not code.strip():
            return

        def work():
            with session_scope() as s:
                self._res = webshop.check_in(s, code, self.user.id)
        if guarded(self, work):
            GateResult(self, self._res).exec()

    def _capacity(self):
        with session_scope() as s:
            evs = s.execute(select(Event.id, Event.title, Event.event_date, Event.ticket_price)
                            .where(Event.ticket_price > 0).order_by(Event.event_date.desc())).all()
        if not evs:
            QMessageBox.information(self, "No priced events", "Create an event with a ticket price first (Events & fees).")
            return
        pick, ok = QInputDialog.getItem(self, "Ticket sales", "Event:", [f"{t} {d} (#{i})" for i, t, d, _p in evs], 0, False)
        if not ok:
            return
        eid = int(pick.rsplit("#", 1)[1].rstrip(")"))
        cap, ok = QInputDialog.getInt(self, "Ticket sales", "Total capacity (shared by web and door sales):", 200, 0, 1_000_000)
        if ok:
            def work():
                with session_scope() as s:
                    webshop.set_ticketing(s, eid, cap)
            guarded(self, work, "Tickets are now on sale on the website.")

    def _expire(self):
        def work():
            with session_scope() as s:
                self._msg = f"{webshop.expire_holds(s)} order(s) expired."
        if guarded(self, work, lambda: self._msg):
            self.refresh()
