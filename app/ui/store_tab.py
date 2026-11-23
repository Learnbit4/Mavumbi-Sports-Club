from __future__ import annotations

from decimal import Decimal

from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QHBoxLayout, QInputDialog,
                               QLabel, QLineEdit, QMessageBox, QPushButton, QSpinBox, QVBoxLayout, QWidget)
from sqlalchemy import select

from .. import rules
from ..db import session_scope
from ..models import Member, Person
from ..services import auth, membership, reports, store
from .theme import ERROR
from .widgets import DataTable, guarded, need_selection

ALL, GENERAL = "__all__", "General"


class ItemDialog(QDialog):
    def __init__(self, parent, sports):
        super().__init__(parent)
        self.setWindowTitle("Add item")
        self.name, self.sport, self.cat, self.sell = QLineEdit(), QComboBox(), QComboBox(), QComboBox()
        self.sport.addItem("None (club-wide)", None)
        for sp in sports:
            self.sport.addItem(sp.name, sp.id)
        self.cat.addItems(store.CATEGORIES)
        self.sell.addItem("Club shop: counter and website", "fan")
        self.sell.addItem("Member store only", "member")
        self.price = QDoubleSpinBox()
        self.price.setRange(1, 10_000_000)
        self.price.setValue(1000)
        self.max, self.start = QSpinBox(), QSpinBox()
        for s in (self.max, self.start):
            s.setRange(0, 100000)
        self.max.setValue(20)
        self.max.setMinimum(1)
        form = QFormLayout()
        for label, w in (("Name", self.name), ("Game", self.sport), ("Category (games only)", self.cat),
                         ("Sold through", self.sell), ("Price (Ksh)", self.price), ("Max stock level", self.max),
                         ("Counted stock now", self.start)):
            form.addRow(label, w)
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(box)


class StoreTab(QWidget):
    def __init__(self, user):
        super().__init__()
        self.user = user
        self.cart: list[dict] = []
        self.items: dict[int, object] = {}
        self.smap: dict[int, tuple[str, str]] = {}
        self.stock_rows: list[list] = []
        self.stock_headers: list[str] = []
        self.channel, self.customer, self.item, self.sport = QComboBox(), QComboBox(), QComboBox(), QComboBox()
        self.channel.addItem("Member store (club kit)", "member")
        self.channel.addItem("Club shop (sports gear & merchandise)", "fan")
        self.qty = QSpinBox()
        self.qty.setRange(1, 1000)
        self.price = QDoubleSpinBox()
        self.price.setRange(0, 100000)
        self.price.setEnabled(False)
        self.pay, self.ref = QComboBox(), QLineEdit()
        self.pay.addItems(store.PAYMENT_METHODS)
        self.ref.setPlaceholderText("M-Pesa code (mobile money only)")
        self.totals = QLabel("")
        self.alert = QLabel("")
        self.alert.setStyleSheet(f"color:{ERROR};font-weight:bold")
        self.cart_table, self.stock_table = DataTable(), DataTable()
        add, clear, checkout, restock = (QPushButton(t) for t in ("Add to cart", "Clear cart", "Checkout", "Restock…"))
        add.clicked.connect(self._add)
        clear.clicked.connect(self._clear)
        checkout.clicked.connect(self._checkout)
        restock.clicked.connect(self._restock)
        self.channel.currentIndexChanged.connect(self._channel_changed)
        self.sport.currentIndexChanged.connect(self._filter_changed)
        self.item.currentIndexChanged.connect(self._item_changed)
        form = QFormLayout()
        for label, w in (("Sales channel", self.channel), ("Customer", self.customer), ("Game", self.sport),
                         ("Item", self.item), ("Quantity", self.qty), ("Price (variable items)", self.price)):
            form.addRow(label, w)
        left = QVBoxLayout()
        left.addLayout(form)
        row = QHBoxLayout()
        row.addWidget(add)
        row.addWidget(clear)
        left.addLayout(row)
        left.addWidget(self.cart_table)
        left.addWidget(self.totals)
        pr = QHBoxLayout()
        pr.addWidget(self.pay)
        pr.addWidget(self.ref)
        left.addLayout(pr)
        left.addWidget(checkout)
        right = QVBoxLayout()
        right.addWidget(self.alert)
        right.addWidget(QLabel("Stock levels (filtered by the Game selected on the left)"))
        right.addWidget(self.stock_table)
        brow = QHBoxLayout()
        brow.addWidget(restock)
        if auth.can(user.role, "finance"):   # catalogue, prices and stock counts: admin/manager only
            for label, fn in (("Stock count…", self._count), ("Set price…", self._set_price), ("Show/hide on website", self._toggle_web), ("Add item…", self._add_item)):
                b = QPushButton(label)
                b.clicked.connect(fn)
                brow.addWidget(b)
        right.addLayout(brow)
        main = QHBoxLayout(self)
        main.addLayout(left, 1)
        main.addLayout(right, 2)
        self._load(first=True)

    # ------------------------------------------------------------ loading
    def refresh(self):
        self._load()

    def _load(self, first: bool = False):
        def work():
            with session_scope() as s:
                items = store.list_items(s)
                self.smap = store.item_sport_map(s)
                members = s.execute(select(Person.id, Person.full_name).join(Member, Member.person_id == Person.id)
                                    .order_by(Person.full_name)).all()
                sports = membership.list_sports(s)
                rep = reports.stock_levels(s)
                low = [i.name for i in store.low_stock(s)]
            self.items = {i.id: i for i in items}
            self.stock_headers, self.stock_rows = rep.headers, rep.rows
            keep_sport, keep_cust = self.sport.currentData(), self.customer.currentData()
            self.sport.blockSignals(True)
            self.sport.clear()
            self.sport.addItem("All games & items", ALL)
            self.sport.addItem("General (no game)", GENERAL)
            for sp in sports:
                self.sport.addItem(sp.name, sp.name)
            self.sport.setCurrentIndex(max(self.sport.findData(keep_sport), 0))
            self.sport.blockSignals(False)
            self._fill_customers(members, keep_cust)
            self._fill_items()
            self._show_stock()
            self.alert.setText("RE-ORDER NEEDED: " + ", ".join(low[:8]) + (" …" if len(low) > 8 else "") if low else "")
            if not first:
                self._drop_stale_cart_lines()
                self._show_cart()
        guarded(self, work)

    def _fill_customers(self, members, keep):
        self._members = members
        ch = self.channel.currentData()
        self.customer.clear()
        if ch == "fan":
            self.customer.addItem("Walk-in customer", None)
        for pid, name in members:
            self.customer.addItem(f"{name} (#{pid})", pid)
        i = self.customer.findData(keep)
        if i >= 0:
            self.customer.setCurrentIndex(i)

    def _matches_sport(self, item_id: int, sport_name: str | None) -> bool:
        want = self.sport.currentData()
        if want == ALL:
            return True
        have = self.smap.get(item_id, (GENERAL, ""))[0]
        return have == want

    def _fill_items(self):
        ch, keep = self.channel.currentData(), self.item.currentData()
        self.item.blockSignals(True)
        self.item.clear()
        for i in self.items.values():
            if i.channel == ch and self._matches_sport(i.id, None):
                self.item.addItem(f"{i.name}  (Ksh {i.unit_price:,.0f})", i.id)
        j = self.item.findData(keep)
        self.item.setCurrentIndex(max(j, 0))
        self.item.blockSignals(False)
        self._item_changed()

    def _show_stock(self):
        want, keep = self.sport.currentData(), self.stock_table.selected_id()
        rows = [r for r in self.stock_rows if want == ALL or r[2] == want]
        self.stock_table.load(self.stock_headers, rows)
        if keep is not None:   # keep the same row selected after a reload
            for r in range(self.stock_table.rowCount()):
                if self.stock_table.item(r, 0).text() == str(keep):
                    self.stock_table.selectRow(r)
                    break

    def _channel_changed(self):
        self.cart = []
        self._fill_customers(getattr(self, "_members", []), None)
        self._fill_items()
        self._show_cart()

    def _filter_changed(self):
        self._fill_items()
        self._show_stock()

    def _drop_stale_cart_lines(self):
        ch = self.channel.currentData()
        self.cart = [ln for ln in self.cart if ln["item_id"] in self.items and self.items[ln["item_id"]].channel == ch]

    def _item_changed(self):
        it = self.items.get(self.item.currentData())
        variable = bool(it and it.price_min is not None)
        self.price.setEnabled(variable)
        if variable:
            self.price.setRange(float(it.price_min), float(it.price_max))
            self.price.setValue(float(it.unit_price))

    # ------------------------------------------------------------ cart and checkout
    def _add(self):
        iid = self.item.currentData()
        if iid is None:
            return
        self.cart.append({"item_id": iid, "qty": self.qty.value(),
                          "unit_price": Decimal(str(self.price.value())) if self.price.isEnabled() else None})
        self._show_cart()

    def _clear(self):
        self.cart = []
        self._show_cart()

    def _show_cart(self):
        rows, priced = [], []
        for ln in self.cart:
            it = self.items[ln["item_id"]]
            p = ln["unit_price"] or it.unit_price
            rows.append([it.name, ln["qty"], p, rules.money(p * ln["qty"])])
            priced.append((ln["qty"], p))
        self.cart_table.load(["Item", "Qty", "Price", "Line total"], rows)
        sub, disc, tot = rules.purchase_totals(priced)
        self.totals.setText(f"Subtotal {sub:,.2f}   Discount {disc:,.2f}   TOTAL Ksh {tot:,.2f}")

    def _checkout(self):
        def work():
            with session_scope() as s:
                res = store.sell(s, self.cart, self.pay.currentText(), self.channel.currentData(),
                                 self.customer.currentData(), self.ref.text().strip() or None, self.user.id)
                self._last = (res.sale.id, res.sale.total, [i.name for i in res.alerts])
        if guarded(self, work):
            sid, total, alerts = self._last
            msg = f"Sale #{sid} complete: Ksh {total:,.2f}."
            if alerts:
                msg += "\n\nRE-ORDER: " + ", ".join(alerts) + " is at or below 20% of max stock."
            QMessageBox.information(self, "Sale complete", msg)
            self.ref.clear()
            self.cart = []
            self._load()
            self._show_cart()

    # ------------------------------------------------------------ stock and catalogue management
    def _selected_item(self):
        iid = self.stock_table.selected_id()
        return iid if need_selection(self, iid, "stock row") else None

    def _restock(self):
        iid = self._selected_item()
        if iid is None:
            return
        qty, ok = QInputDialog.getInt(self, "Restock", "Units received:", 10, 1, 100000)
        if ok:
            def work():
                with session_scope() as s:
                    store.restock(s, iid, qty, self.user.id)
            if guarded(self, work):
                self._load()

    def _count(self):
        iid = self._selected_item()
        if iid is None:
            return
        cur = self.items[iid]
        qty, ok = QInputDialog.getInt(self, "Stock count", f"{cur.name}\nHow many are physically on the shelf?",
                                      cur.stock_qty, 0, cur.max_stock)
        if ok:
            def work():
                with session_scope() as s:
                    store.adjust_stock(s, iid, qty, self.user.id)
            if guarded(self, work, "Stock count recorded."):
                self._load()

    def _set_price(self):
        iid = self._selected_item()
        if iid is None:
            return
        cur = self.items[iid]
        price, ok = QInputDialog.getDouble(self, "Set price", f"{cur.name}\nNew price (Ksh):", float(cur.unit_price), 1, 10_000_000, 2)
        if ok:
            def work():
                with session_scope() as s:
                    store.set_price(s, iid, price, self.user.id)
            if guarded(self, work, "Price updated. It applies to new sales and new web orders."):
                self._load()

    def _add_item(self):
        with session_scope() as s:
            sports = membership.list_sports(s)
        dlg = ItemDialog(self, sports)
        if dlg.exec():
            sid = dlg.sport.currentData()

            def work():
                with session_scope() as s:
                    store.add_item(s, dlg.name.text(), dlg.price.value(), dlg.max.value(), dlg.sell.currentData(),
                                   dlg.start.value(), sport_id=sid, category=dlg.cat.currentText() if sid else None,
                                   user_id=self.user.id)
            if guarded(self, work, "Item added."):
                self._load()

    def _toggle_web(self):
        iid = self._selected_item()
        if iid is None:
            return
        state = self.stock_table.item(self.stock_table.currentRow(), self.stock_table.columnCount() - 1).text()
        if state == "n/a":
            QMessageBox.information(self, "Not on the website", "Member-store items are never sold on the website.")
            return
        make_visible = state == "Hidden"

        def work():
            with session_scope() as s:
                store.set_web_visible(s, iid, make_visible, self.user.id)
        if guarded(self, work, "Now shown on the website." if make_visible else "Now hidden from the website (still sold at the counter)."):
            self._load()
