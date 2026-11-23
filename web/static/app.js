"use strict";
const $ = (id) => document.getElementById(id);
const ksh = (v) => "Ksh " + Number(v).toLocaleString("en-KE", {minimumFractionDigits: 2, maximumFractionDigits: 2});
const CLUB = "Club merchandise";
const GROUP_PREVIEW = 4;
const expanded = new Set();
const state = {csrf: null, supporter: null};
const cart = {items: new Map(), tickets: new Map(), vip: new Map(), season: new Set()};
const catalogue = {items: {}, events: {}};
let cfg = {payment_instructions: "", supporter_fee: "1200.00"};
let merchAll = [];

function el(tag, props = {}, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "class") n.className = v;
    else if (k.startsWith("aria-") || k.startsWith("data-")) n.setAttribute(k, v);
    else n[k] = v;
  }
  for (const k of kids) n.append(k);
  return n;
}
const clamp = (v, lo, hi) => Math.min(Math.max(parseInt(v || "1", 10) || lo, lo), Math.max(hi, lo));

async function api(path, method = "GET", body = null) {
  const headers = {};
  let payload = null;
  if (body instanceof FormData) payload = body;
  else if (body) { headers["Content-Type"] = "application/json"; payload = JSON.stringify(body); }
  if (method !== "GET" && state.csrf) headers["X-CSRF-Token"] = state.csrf;
  const res = await fetch(path, {method, headers, body: payload});
  let data = {};
  try { data = await res.json(); } catch (_) { /* image or empty response */ }
  if (!res.ok) throw new Error(data.detail || "Something went wrong. Please try again.");
  return data;
}

// ------------------------------------------------------------------ catalogue
const TILE = {Equipment: "t-equip", Apparel: "t-apparel", Protective: "t-protect", Accessories: "t-acc"};
const MONTHS = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"];

function productCard(title, sub, price, max, onAdd, meta = {}) {
  const qty = el("input", {type: "number", min: 1, max: Math.max(max, 1), value: 1, disabled: max < 1, "aria-label": `Quantity of ${title}`});
  const add = el("button", {type: "button", textContent: max < 1 ? "Sold out" : "Add", disabled: max < 1});
  add.addEventListener("click", () => onAdd(clamp(qty.value, 1, max)));
  const tile = el("div", {class: "tile " + (TILE[meta.category] || "t-club")},
                  el("span", {class: "tile-sport", textContent: meta.sport || "Club merchandise"}),
                  el("span", {class: "tile-mark", "aria-hidden": "true"}));
  const chips = el("div", {class: "chips"}, el("span", {class: "chip", textContent: meta.category || "Official merchandise"}),
                   el("span", {class: "chip " + (max < 1 ? "out" : "in"), textContent: max < 1 ? "Out of stock" : "In stock"}));
  return el("div", {class: "card product"}, tile,
            el("div", {class: "card-body"}, el("h3", {textContent: title}), chips,
               el("div", {class: "buy"}, el("span", {class: "price", textContent: ksh(price)}), el("div", {class: "row"}, qty, add))));
}

function eventCard(e) {
  const [, mo, da] = e.date.split("-");
  const card = el("article", {class: "card match"});
  card.append(el("div", {class: "match-head"},
    el("div", {class: "datebox"}, el("span", {class: "m", textContent: MONTHS[parseInt(mo, 10) - 1]}), el("span", {class: "d", textContent: String(parseInt(da, 10))})),
    el("div", {}, el("h3", {textContent: e.title}),
       el("div", {class: "meta", textContent: `${e.game}${e.opponent ? " vs " + e.opponent : ""} · kickoff ${(e.kickoff || "").slice(11)}${e.venue ? " · " + e.venue : ""}`}))));
  const body = el("div", {class: "card-pad"});
  const qty = el("input", {type: "number", min: 1, max: Math.max(e.max_per_order, 1), value: 1, disabled: e.max_per_order < 1, "aria-label": "Number of general entry tickets"});
  const ga = el("button", {type: "button", textContent: e.max_per_order < 1 ? "Sold out" : "Add", disabled: e.max_per_order < 1});
  ga.addEventListener("click", () => { cart.tickets.set(e.id, Math.min((cart.tickets.get(e.id) || 0) + clamp(qty.value, 1, e.max_per_order), 10)); render(); });
  const left = e.max_per_order < 1 ? "Sold out" : (e.remaining <= 25 ? `Only ${e.remaining} left` : "Open to everyone");
  body.append(el("div", {class: "tier"}, el("span", {class: "name"}, "General entry", el("small", {textContent: left})),
                 el("span", {class: "price", textContent: ksh(e.price)}), el("div", {class: "row"}, qty, ga)));
  if (e.season_seat_bookable) {
    const seat = el("button", {type: "button", textContent: "Book my season seat"});
    seat.addEventListener("click", () => { cart.season.add(e.id); render(); });
    body.append(el("div", {class: "tier"}, el("span", {class: "name"}, "Your season seat", el("small", {textContent: "Supporters: your exact seat is held"})),
                   el("span", {class: "price", textContent: ksh(e.price)}), el("div", {class: "row"}, seat)));
  }
  if (e.vip) {
    const v = e.vip, cheaper = v.price_for_you !== v.public_price;
    const box = el("div", {class: "vip-box"});
    box.append(el("strong", {textContent: "VIP seat "}), el("span", {class: "badge vip", textContent: "VIP"}), " ");
    if (cheaper) box.append(el("span", {class: "strike", textContent: ksh(v.public_price)}), " ");
    box.append(el("span", {class: "price", textContent: ksh(v.price_for_you)}));
    box.append(el("div", {class: "muted", textContent: cheaper ? "Supporter price" : `Club supporters pay ${ksh(v.supporter_price)}`}));
    const vq = el("input", {type: "number", min: 1, max: Math.max(v.max_per_order, 1), value: 1, disabled: v.max_per_order < 1, "aria-label": "Number of VIP seats"});
    const vb = el("button", {type: "button", textContent: v.max_per_order < 1 ? "VIP sold out" : "Add VIP", disabled: v.max_per_order < 1});
    vb.addEventListener("click", () => { cart.vip.set(e.id, Math.min((cart.vip.get(e.id) || 0) + clamp(vq.value, 1, v.max_per_order), 4)); render(); });
    box.append(el("div", {class: "row"}, vq, vb));
    body.append(box);
  }
  card.append(body);
  return card;
}

function renderHero(events) {
  const box = $("next-match");
  box.replaceChildren();
  const e = events[0];
  if (!e) { box.append(el("p", {class: "muted-light", textContent: "Fixtures will appear here as soon as tickets go on sale."})); return; }
  const [y, mo, da] = e.date.split("-").map((x) => parseInt(x, 10));
  const when = new Date(y, mo - 1, da).toLocaleDateString("en-GB", {weekday: "long", day: "numeric", month: "long"});
  box.append(el("div", {class: "label", textContent: "Next match"}), el("h3", {textContent: e.title}),
             el("div", {class: "when", textContent: `${when} · kickoff ${(e.kickoff || "").slice(11)}`}),
             el("div", {class: "where", textContent: [e.game + (e.opponent ? " vs " + e.opponent : ""), e.venue].filter(Boolean).join(" · ")}),
             el("a", {class: "btn btn-gold", href: "#matches", textContent: "Get tickets"}));
}

async function loadCatalogue() {
  cfg = Object.assign(cfg, await api("/api/config"));
  for (const n of document.querySelectorAll(".club-name")) n.textContent = cfg.club_name;
  $("fee").textContent = Number(cfg.supporter_fee).toLocaleString("en-KE");
  const [events, merch] = await Promise.all([api("/api/events"), api("/api/merchandise")]);
  const eg = $("events");
  eg.replaceChildren();
  catalogue.events = {};
  if (!events.length) eg.append(el("p", {class: "muted", textContent: "No matches on sale right now."}));
  for (const e of events) { catalogue.events[e.id] = e; eg.append(eventCard(e)); }
  renderHero(events);
  merchAll = merch;
  for (const m of merch) catalogue.items[m.id] = m;
  fillFilters();
  renderMerch();
  render();
}

function fillFilters() {
  const sports = [...new Set(merchAll.map((m) => m.sport || CLUB))].sort((a, b) => (a === CLUB ? -1 : b === CLUB ? 1 : a.localeCompare(b)));
  const cats = [...new Set(merchAll.map((m) => m.category).filter(Boolean))].sort();
  for (const [id, values, all] of [["sport-filter", sports, "All games"], ["cat-filter", cats, "All categories"]]) {
    const sel = $(id), keep = sel.value || "all";
    sel.replaceChildren(el("option", {value: "all", textContent: all}));
    for (const v of values) sel.append(el("option", {value: v, textContent: v}));
    sel.value = values.includes(keep) ? keep : "all";
  }
}

function renderMerch() {
  const sport = $("sport-filter").value, cat = $("cat-filter").value, box = $("merch");
  box.replaceChildren();
  const rows = merchAll.filter((m) => (sport === "all" || (m.sport || CLUB) === sport) && (cat === "all" || m.category === cat));
  if (!rows.length) { box.append(el("p", {class: "muted", textContent: "No products match that selection."})); return; }
  const groups = new Map();
  for (const m of rows) { const g = m.sport || CLUB; if (!groups.has(g)) groups.set(g, []); groups.get(g).push(m); }
  for (const [name, list] of groups) {
    const showAll = sport !== "all" || expanded.has(name) || list.length <= GROUP_PREVIEW + 1;
    box.append(el("h3", {class: "group", textContent: name}, ""));
    const grid = el("div", {class: "grid"});
    for (const m of (showAll ? list : list.slice(0, GROUP_PREVIEW))) {
      const sub = `${m.category || "Official merchandise"} · ${m.in_stock ? "In stock" : "Out of stock"}`;
      grid.append(productCard(m.display_name, sub, m.price, m.max_per_order, (q) => { cart.items.set(m.id, Math.min((cart.items.get(m.id) || 0) + q, 20)); render(); },
                              {sport: m.sport, category: m.category}));
    }
    box.append(grid);
    if (!showAll) {
      const more = el("button", {type: "button", class: "more", textContent: `Show all ${list.length} ${name} products`});
      more.addEventListener("click", () => { expanded.add(name); renderMerch(); });
      box.append(more);
    }
  }
}
$("sport-filter").addEventListener("change", renderMerch);
$("cat-filter").addEventListener("change", renderMerch);

// ------------------------------------------------------------------ basket and checkout
function row(label, amount, onRemove) {
  const rm = el("button", {type: "button", textContent: "✕", title: "Remove"});
  rm.addEventListener("click", onRemove);
  return el("li", {}, el("span", {textContent: label}), el("span", {}, ksh(amount), " ", rm));
}

function render() {
  const ul = $("lines");
  ul.replaceChildren();
  let merch = 0, rest = 0;
  for (const [id, q] of cart.items) {
    const p = catalogue.items[id]; if (!p) continue;
    merch += Number(p.price) * q;
    ul.append(row(`${q} × ${p.name}`, Number(p.price) * q, () => { cart.items.delete(id); render(); }));
  }
  for (const [id, q] of cart.tickets) {
    const e = catalogue.events[id]; if (!e) continue;
    rest += Number(e.price) * q;
    ul.append(row(`${q} × general entry: ${e.title}`, Number(e.price) * q, () => { cart.tickets.delete(id); render(); }));
  }
  for (const [id, q] of cart.vip) {
    const e = catalogue.events[id]; if (!e || !e.vip) continue;
    rest += Number(e.vip.price_for_you) * q;
    ul.append(row(`${q} × VIP seat: ${e.title}`, Number(e.vip.price_for_you) * q, () => { cart.vip.delete(id); render(); }));
  }
  for (const id of cart.season) {
    const e = catalogue.events[id]; if (!e) continue;
    rest += Number(e.price);
    ul.append(row(`Your season seat: ${e.title}`, Number(e.price), () => { cart.season.delete(id); render(); }));
  }
  if (merch > 10000) merch *= 0.95;   // estimate only: the server applies the real rule
  const total = merch + rest;
  $("total").textContent = ksh(total);
  const count = [...cart.items.values(), ...cart.tickets.values(), ...cart.vip.values()].reduce((a, b) => a + b, 0) + cart.season.size;
  $("cart-count").textContent = String(count);
  $("basket-bar").hidden = count === 0;
  $("fab-text").textContent = `View basket (${count})`;
  $("fab-total").textContent = ksh(total);
}

$("checkout").addEventListener("submit", async (ev) => {
  ev.preventDefault(); $("msg").textContent = "";
  const f = new FormData(ev.target), btn = ev.target.querySelector("button[type=submit]");
  const payload = {
    items: [...cart.items].map(([item_id, qty]) => ({item_id, qty})),
    tickets: [...cart.tickets].map(([event_id, qty]) => ({event_id, qty})),
    vip: [...cart.vip].map(([event_id, qty]) => ({event_id, qty})),
    season_events: [...cart.season]};
  let phone;
  if (state.supporter) phone = state.supporter.phone;
  else {
    if (!f.get("name") || !f.get("phone")) { $("msg").textContent = "Please enter your name and M-Pesa phone number."; return; }
    Object.assign(payload, {name: f.get("name"), phone: f.get("phone"), email: f.get("email") || null});
    phone = f.get("phone");
  }
  btn.disabled = true;
  try {
    const order = await api("/api/orders", "POST", payload);
    cart.items.clear(); cart.tickets.clear(); cart.vip.clear(); cart.season.clear(); render();
    const box = $("done"); box.hidden = false; box.replaceChildren(el("h2", {textContent: "Order placed"}));
    renderOrder(box, order, phone);
    box.scrollIntoView({behavior: "smooth"});
    loadCatalogue();
  } catch (e) { $("msg").textContent = e.message; } finally { btn.disabled = false; }
});

// ------------------------------------------------------------------ orders, tickets and the live entry QR
const QR_MS = (seconds) => (typeof window.__QR_REFRESH_MS === "number" ? window.__QR_REFRESH_MS : seconds * 1000);

function qrPanel(code, phone) {
  const img = el("img", {class: "qr-img", alt: "Your entry QR code"});
  const bar = el("div", {class: "qr-bar"});
  const clock = el("div", {class: "qr-clock"});
  const msg = el("p", {class: "error", role: "alert"});
  const box = el("div", {class: "qr"}, img, bar, clock, msg,
                 el("p", {class: "muted", textContent: "This code changes every 30 seconds. A screenshot will not work: keep this page open and show it at the turnstile."}));
  let timer = null, ticker = null;
  const stop = () => { clearTimeout(timer); clearInterval(ticker); };
  const tick = () => { clock.textContent = new Date().toLocaleTimeString("en-KE", {hour12: false}); };
  async function fetchQr() {
    if (!document.body.contains(box)) { stop(); return; }
    let next = 10;
    try {
      const r = await api("/api/tickets/qr", "POST", {code, phone});
      img.src = r.image; msg.textContent = "";
      bar.style.animation = "none"; void bar.offsetWidth; bar.style.animation = `qrbar ${r.refresh_in}s linear forwards`;
      next = r.refresh_in + 1;
    } catch (e) { msg.textContent = e.message; }
    timer = setTimeout(fetchQr, QR_MS(next));
  }
  ticker = setInterval(tick, 1000); tick();
  timer = setTimeout(fetchQr, 0);          // after the panel is attached to the page, or it would think it was removed
  return box;
}

function renderTicketCard(t, phone) {
  const card = el("div", {class: "box ticket" + (t.used ? " used" : "")});
  card.append(el("strong", {textContent: t.event}), " ",
              el("span", {class: "badge " + (t.tier === "vip" ? "vip" : t.tier === "season" ? "season" : ""), textContent: t.tier === "general" ? "General entry" : t.tier === "vip" ? "VIP" : "Season seat"}));
  card.append(el("div", {class: "muted", textContent: `${t.date} · kickoff ${(t.kickoff || "").slice(11)}${t.venue ? " · " + t.venue : ""}`}));
  if (t.seat) card.append(el("div", {textContent: `Seat: ${t.seat}`}));
  card.append(el("div", {class: "muted", textContent: `Holder: ${t.holder}`}),
              el("div", {}, "Ticket reference: ", el("span", {class: "code", textContent: t.code})));
  const slot = el("div");
  if (t.qr_state === "locked") slot.append(el("p", {textContent: `Your entry QR appears on ${t.qr_opens_local} (72 hours before kickoff).`}));
  else if (t.qr_state === "used") slot.append(el("p", {class: "muted", textContent: "This ticket has been used."}));
  else if (t.qr_state === "closed") slot.append(el("p", {class: "muted", textContent: "The entry window for this ticket has closed."}));
  else {
    const show = el("button", {type: "button", textContent: "Show my entry QR"});
    show.addEventListener("click", () => { slot.replaceChildren(qrPanel(t.code, phone)); });
    slot.append(show, el("p", {class: "muted", textContent: "The reference alone does not get you in: only the live QR does."}));
  }
  card.append(slot);
  return card;
}

function renderOrder(box, o, phone) {
  box.append(el("p", {}, "Reference: ", el("span", {class: "code", textContent: o.ref}), " ", el("span", {class: "badge", textContent: o.status.replace("_", " ")})));
  const ul = el("ul", {class: "lines"});
  for (const l of o.lines) ul.append(el("li", {}, el("span", {textContent: `${l.qty} × ${l.name}`}), el("span", {textContent: ksh(l.line_total)})));
  box.append(ul);
  if (Number(o.discount) > 0) box.append(el("p", {class: "muted", textContent: `Includes discount of ${ksh(o.discount)}`}));
  box.append(el("p", {}, "Total to pay: ", el("strong", {textContent: ksh(o.total)})));
  if (o.status === "pending" || o.status === "expired") {
    box.append(el("p", {textContent: cfg.payment_instructions}));
    if (o.status === "expired") box.append(el("p", {class: "muted", textContent: "This order's hold has lapsed. If you have already paid, enter your code and we will check it."}));
    const code = el("input", {name: "mpesa_code", required: true, maxLength: 12, placeholder: "M-Pesa code e.g. QJK1A2B3C4", autocomplete: "off"});
    const err = el("p", {class: "error", role: "alert"});
    const form = el("form", {}, el("label", {}, "M-Pesa confirmation code ", code), el("button", {type: "submit", textContent: "I have paid"}), err);
    form.addEventListener("submit", async (e) => {
      e.preventDefault(); err.textContent = "";
      try { const u = await api(`/api/orders/${encodeURIComponent(o.ref)}/payment`, "POST", {phone, mpesa_code: code.value});
            box.replaceChildren(); renderOrder(box, u, phone); }
      catch (x) { err.textContent = x.message; }
    });
    box.append(form);
  } else if (o.status === "payment_submitted") {
    box.append(el("p", {textContent: "Thank you. We have your payment code and club staff will confirm it shortly. Look this order up again to see your tickets."}));
  } else if (o.status === "paid") {
    box.append(el("p", {textContent: "Payment confirmed."}));
    for (const t of o.tickets) box.append(renderTicketCard(t, phone));
  } else if (o.status === "cancelled") {
    box.append(el("p", {textContent: "This order was cancelled. Contact the club if you think this is a mistake."}));
  }
}

$("lookup").addEventListener("submit", async (ev) => {
  ev.preventDefault(); const f = new FormData(ev.target), box = $("order"); box.replaceChildren();
  try { renderOrder(box, await api("/api/orders/lookup", "POST", {ref: f.get("ref"), phone: f.get("phone")}), f.get("phone")); }
  catch (e) { box.append(el("p", {class: "error", textContent: e.message})); }
});

$("ticket-form").addEventListener("submit", async (ev) => {
  ev.preventDefault(); const f = new FormData(ev.target), box = $("ticket-out"); box.replaceChildren();
  try { box.append(renderTicketCard(await api("/api/tickets/lookup", "POST", {code: f.get("code"), phone: f.get("phone")}), f.get("phone"))); }
  catch (e) { box.append(el("p", {class: "error", textContent: e.message})); }
});

$("claim-form").addEventListener("submit", async (ev) => {
  ev.preventDefault(); const f = new FormData(ev.target), box = $("claim-out"); box.replaceChildren();
  try {
    const t = await api("/api/tickets/claim", "POST", {transfer_code: f.get("transfer_code"), phone: f.get("phone"), name: f.get("name") || null});
    box.append(el("p", {textContent: "The ticket is now yours."}), renderTicketCard(t, f.get("phone")));
  } catch (e) { box.append(el("p", {class: "error", textContent: e.message})); }
});
