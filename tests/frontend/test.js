const {JSDOM} = require("jsdom");
const fs = require("fs");
const path = require("path");
const api = JSON.parse(fs.readFileSync(path.join(__dirname, "api.json"), "utf8"));
const read = (f) => fs.readFileSync(path.join(__dirname, "../../web/static", f), "utf8");
const html = read("index.html").replace(/<script[^>]*><\/script>/g, "");
const code = read("app.js") + "\n" + read("supporter.js");
let pass = 0, fail = 0;
const ok = (cond, msg) => { cond ? pass++ : (fail++, console.log("FAIL:", msg)); };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const REG = {name: "Amina Wanjiku", phone: "254712345678", status: "registered", supporter_no: null, season: null, photo: "none", photo_note: null,
             payment: "pending", fee: "1200.00", fee_season: "2026/27", seat: null, id_card_ready: false};
const ACTIVE = Object.assign({}, REG, {status: "active", supporter_no: "SUP-000007", season: "2026/27", photo: "approved", payment: "confirmed",
             seat: "East Stand, row A, seat 7", id_card_ready: true});
const TICKET = {code: "ABCD234567", event: "Derby Day", date: "2026-11-20", venue: "Mavumbi Grounds", kickoff: "2026-11-20 15:00", tier: "season",
                seat: "East Stand, row A, seat 7", holder: "Amina Wanjiku", used: false, qr_state: "open", qr_opens_at: "2026-11-17T12:00:00Z",
                qr_opens_local: "2026-11-17 15:00", transfers_used: 0, can_transfer: true, pending_transfer: null};
const QR_IMG = "data:image/png;base64,iVBORw0KGgo=";

async function boot(ctx = {}) {
  const defaults = {me: null, events: api.events, merch: api.merchandise, tickets: [], orders: [], routes: {}, qrMs: 25};
  for (const k of Object.keys(defaults)) if (!(k in ctx)) ctx[k] = defaults[k];     // mutate in place: tests change ctx while the page runs
  const dom = new JSDOM(html, {runScripts: "outside-only", pretendToBeVisual: true, url: "http://localhost/"});
  const w = dom.window;
  w.URL.createObjectURL = () => "blob:preview"; w.HTMLElement.prototype.scrollIntoView = () => {};
  w.__QR_REFRESH_MS = ctx.qrMs;
  const calls = [];
  w.fetch = async (p, opts = {}) => {
    const method = opts.method || "GET";
    let body = opts.body; if (typeof body === "string") body = JSON.parse(body);
    calls.push({path: p, method, body, headers: opts.headers || {}});
    const key = `${method} ${p.split("?")[0]}`;
    const reply = (status, data) => ({ok: status < 400, status, json: async () => data});
    if (ctx.routes[key]) { const r = await ctx.routes[key](body, calls); return reply(r.status || 200, r.data !== undefined ? r.data : r); }
    if (key === "GET /api/config") return reply(200, Object.assign({}, api.config, {supporter_fee: "1200.00", payment_instructions: "Pay via M-Pesa to Till 123456."}));
    if (key === "GET /api/events") return reply(200, ctx.events);
    if (key === "GET /api/merchandise") return reply(200, ctx.merch);
    if (key === "GET /api/supporters/me") return ctx.me ? reply(200, {supporter: ctx.me, csrf: "csrf-token-123"}) : reply(401, {detail: "Please log in to continue"});
    if (key === "GET /api/supporters/tickets") return reply(200, ctx.tickets);
    if (key === "GET /api/supporters/orders") return reply(200, ctx.orders);
    return reply(404, {detail: "not mocked: " + key});
  };
  w.eval(code);
  for (let i = 0; i < 60 && !(w.document.querySelector("#events .card") && w.document.querySelector("#sup-body").children.length); i++) await sleep(20);
  await sleep(40);
  return {dom, w, doc: w.document, calls, ctx};
}
const txt = (doc, sel) => (doc.querySelector(sel) || {textContent: ""}).textContent;
const heads = (doc) => [...doc.querySelectorAll("#merch h3.group")].map((h) => h.textContent);
const cards = (doc) => [...doc.querySelectorAll("#merch .card h3")].map((h) => h.textContent);
const choose = (dom, id, value) => { const s = dom.window.document.getElementById(id); s.value = value; s.dispatchEvent(new dom.window.Event("change")); };
const submit = (dom, form) => form.dispatchEvent(new dom.window.Event("submit", {cancelable: true}));
const setv = (form, name, value) => { form.elements.namedItem(name).value = value; };
const find = (doc, sel, text) => [...doc.querySelectorAll(sel)].find((n) => n.textContent.includes(text));

(async () => {
  // ---------- 1. the shop: all 15 games, filters, basket (guest)
  let {dom, doc, calls} = await boot();
  const groups = heads(doc);
  ok(groups.length === 16 && groups[0] === "Club merchandise", `16 groups with club first, got ${groups.length}`);
  ok(["Swimming","Hockey","Lawn tennis","Table tennis","Darts","Badminton","Volleyball","Basketball","Netball","Football","Baseball","Rugby","Pool","Chess","Draft"].every((g) => groups.includes(g)), "all 15 games on the website");
  ok(!cards(doc).some((n) => n.startsWith("Football - ")) && cards(doc).includes("Match ball (size 5)"), "clean card names");
  // design: per-game preview with "Show all", hero, date boxes, basket counter
  ok([...doc.querySelectorAll("#merch .grid")].every((g) => g.children.length <= 5), "each game shows a short preview, not everything");
  const more = doc.querySelector("#merch .more");
  ok(more && doc.querySelectorAll("#merch .more").length >= 10, "'Show all' buttons for the bigger games");
  const m = more.textContent.match(/Show all (\d+) (.+) products/); const gname = m[2], gcount = parseInt(m[1], 10);
  more.click();
  const grp = [...doc.querySelectorAll("#merch h3.group")].find((h) => h.textContent === gname);
  ok(grp.nextElementSibling.children.length === gcount, `Show all expands ${gname} to ${gcount} products`);
  ok(/Derby Day/.test(txt(doc, "#next-match")) && /Next match/.test(txt(doc, "#next-match")) && doc.querySelector("#next-match a[href='#matches']"), "hero shows the next match with a Get tickets link: " + txt(doc, "#next-match"));
  ok(doc.querySelector("#events .datebox .d") && doc.querySelector("#events .datebox .m"), "match cards have a date block");
  ok(doc.getElementById("basket-bar").hidden && txt(doc, "#cart-count") === "0", "empty basket: counter 0, floating bar hidden");
  choose(dom, "sport-filter", "Football"); choose(dom, "cat-filter", "Protective");
  ok(cards(doc).sort().join("|") === "Goalkeeper gloves|Shin guards", "game + category filters combine");
  choose(dom, "sport-filter", "Chess");
  ok(/No products match/.test(txt(doc, "#merch")), "empty selection message");
  choose(dom, "cat-filter", "all"); choose(dom, "sport-filter", "all");

  // ---------- 2. logged-out: pitch, fee, registration form, VIP shows the dearer price and the supporter saving
  ok(txt(doc, "#fee") === "1,200", "fee shown as 1,200: " + txt(doc, "#fee"));
  ok(!doc.getElementById("sup-pitch").hidden && /Your own seat for the whole season/.test(txt(doc, "#sup-pitch")), "pitch lists the season-seat guarantee");
  ok(/Join the club/.test(txt(doc, "#sup-body")) && doc.getElementById("register-form"), "registration form shown");
  const ev0 = api.events[0], vipBox = doc.querySelector("#events .vip-box");
  ok(vipBox && /Ksh 2,500\.00/.test(vipBox.textContent) && /Club supporters pay Ksh 2,000\.00/.test(vipBox.textContent), "guest sees public VIP price + supporter saving: " + (vipBox && vipBox.textContent));
  ok(!vipBox.querySelector(".strike"), "no struck-through price for guests");
  ok(!find(doc, "#events button", "season seat"), "no season-seat button for guests");
  ok(!doc.getElementById("guest-fields").hidden, "guest fields visible");

  // ---------- 3. register -> steps -> photo guard -> pay
  const ctx3 = {routes: {}};
  ({dom, doc, calls} = await boot(ctx3));
  ctx3.routes["POST /api/supporters/register"] = (body) => { ctx3.me = REG; return {status: 201, data: {supporter: REG, csrf: "csrf-token-123"}}; };
  const rf = doc.getElementById("register-form");
  setv(rf, "name", "Amina Wanjiku"); setv(rf, "phone", "0712345678"); setv(rf, "password", "s3cretpass"); rf.elements.namedItem("adult").checked = true;
  submit(dom, rf); await sleep(80);
  const reg = calls.find((c) => c.path === "/api/supporters/register");
  ok(reg && reg.body.name === "Amina Wanjiku" && reg.body.adult === true && reg.body.email === null && reg.body.password === "s3cretpass", "register payload");
  ok(doc.querySelectorAll(".steps li").length === 5 && doc.querySelector(".steps li.now").textContent === "Photo", "five steps, 'Photo' is current: " + txt(doc, ".steps li.now"));
  ok(doc.getElementById("photo-form") && !doc.getElementById("fee-form"), "photo step first, payment hidden until the photo is in");
  ok(doc.getElementById("guest-fields").hidden && /Ordering as Amina Wanjiku/.test(txt(doc, "#as-supporter")), "basket now orders as the supporter");
  const input = doc.querySelector("#photo-form input[type=file]");
  Object.defineProperty(input, "files", {value: [{size: 6_000_000, name: "big.jpg"}], configurable: true});
  input.dispatchEvent(new dom.window.Event("change"));
  ok(/larger than 5 MB/.test(txt(doc, "#photo-form .error")), "client-side 5 MB guard");
  ctx3.routes["POST /api/supporters/photo"] = (body, c) => { ctx3.me = Object.assign({}, REG, {photo: "pending"}); return {supporter: ctx3.me}; };
  const file = new dom.window.File(["x"], "me.png", {type: "image/png"});
  Object.defineProperty(input, "files", {value: [file], configurable: true});
  submit(dom, doc.getElementById("photo-form")); await sleep(80);
  const up = calls.find((c) => c.path === "/api/supporters/photo");
  ok(up && up.body instanceof dom.window.FormData && up.headers["X-CSRF-Token"] === "csrf-token-123" && !("Content-Type" in up.headers), "photo goes as multipart with the CSRF header and no JSON content-type");
  ok(doc.getElementById("fee-form") && /Ksh 1,200\.00/.test(txt(doc, "#fee-form")) && /Till 123456/.test(txt(doc, "#fee-form")), "payment step shows the fee and instructions");
  ctx3.routes["POST /api/supporters/payment"] = (body) => { ctx3.me = Object.assign({}, ctx3.me, {payment: "submitted"}); return {supporter: ctx3.me}; };
  setv(doc.getElementById("fee-form"), "mpesa_code", "QJK1A2B3C4"); submit(dom, doc.getElementById("fee-form")); await sleep(80);
  ok(calls.find((c) => c.path === "/api/supporters/payment").body.mpesa_code === "QJK1A2B3C4", "payment code sent");
  ok(!doc.getElementById("fee-form") && /staff will confirm/.test(txt(doc, "#sup-body")) && !/SUP-/.test(txt(doc, "#sup-body")), "waiting for staff; no ID yet");
  // photo rejected -> asks for a new one with the reason
  ({dom, doc} = await boot({me: Object.assign({}, REG, {photo: "rejected", photo_note: "Sunglasses on"})}));
  ok(/not accepted: Sunglasses on/.test(txt(doc, "#photo-form")), "rejected photo shows the reason and re-upload form");

  // ---------- 4. active supporter: ID, seat, season-seat booking, supporter VIP price
  const evSup = api.events.map((e) => Object.assign({}, e, {season_seat_bookable: true, vip: Object.assign({}, e.vip, {price_for_you: e.vip.supporter_price})}));
  const ctx4 = {me: ACTIVE, events: evSup, tickets: [TICKET], orders: [], routes: {}};
  ({dom, doc, calls} = await boot(ctx4));
  const idimg = doc.querySelector("#sup-body img.idcard");
  ok(idimg && idimg.src.includes("/api/supporters/id-card.png"), "ID card image shown");
  ok(/SUP-000007/.test(txt(doc, "#sup-body")) && /East Stand, row A, seat 7/.test(txt(doc, "#sup-body")) && doc.getElementById("sup-pitch").hidden, "supporter number and exact seat shown, pitch hidden");
  const seatBtn = find(doc, "#events button", "Book my season seat");
  ok(seatBtn, "season-seat button for supporters");
  seatBtn.click();
  ok(/Your season seat: Derby Day/.test(txt(doc, "#lines")) && /300\.00/.test(txt(doc, "#total")), "season seat in basket at the match price");
  ok(txt(doc, "#cart-count") === "1" && !doc.getElementById("basket-bar").hidden && /View basket \(1\)/.test(txt(doc, "#fab-text")), "nav counter and floating basket bar update");
  const vb = doc.querySelector("#events .vip-box");
  ok(vb.querySelector(".strike") && /Ksh 2,500\.00/.test(vb.querySelector(".strike").textContent) && /Supporter price/.test(vb.textContent), "supporter sees the saving (public price struck through)");
  vb.querySelector("input").value = "2"; vb.querySelector("button").click();
  ok(/2 × VIP seat/.test(txt(doc, "#lines")) && /4,300\.00/.test(txt(doc, "#total")), "VIP x2 at supporter price: " + txt(doc, "#total"));
  ok(txt(doc, "#cart-count") === "3" && /4,300\.00/.test(txt(doc, "#fab-total")), "counter counts seats and quantities");
  ctx4.routes["POST /api/orders"] = (body) => ({status: 201, data: {ref: "MVB-TEST1234", status: "pending", total: "4300.00", discount: "0.00", lines: [], tickets: []}});
  submit(dom, doc.getElementById("checkout")); await sleep(80);
  const ord = calls.find((c) => c.path === "/api/orders");
  ok(ord && JSON.stringify(ord.body.season_events) === JSON.stringify([evSup[0].id]) && ord.body.vip[0].qty === 2 && !("name" in ord.body) && !("phone" in ord.body), "supporter order carries seats and no name/phone");
  ok(ord.headers["X-CSRF-Token"] === "csrf-token-123", "order sent with the CSRF header");

  // ---------- 5. my tickets: transfer form -> code shown; pending state with cancel
  ({dom, doc, calls} = await boot({me: ACTIVE, tickets: [TICKET], routes: {"POST /api/supporters/transfers": () => ({status: 201, data: {transfer_id: 9, transfer_code: "K7M2Q9XD", to_name: "Brian Friend", expires_at: "2026-11-20T10:00:00Z"}})}}));
  const tf = doc.querySelector(".transfer-form");
  ok(tf && /Can't make it/.test(tf.textContent), "transfer form offered when allowed");
  setv(tf, "to_name", "Brian Friend"); setv(tf, "to_phone", "0788111222"); submit(dom, tf); await sleep(80);
  const tr = calls.find((c) => c.path === "/api/supporters/transfers");
  ok(tr && tr.body.code === "ABCD234567" && tr.body.to_name === "Brian Friend" && tr.body.to_phone === "0788111222", "transfer payload");
  ok(/K7M2Q9XD/.test(txt(doc, ".transfer-form")) && /QR stops working as soon as they claim/.test(txt(doc, ".transfer-form")), "transfer code and instructions shown");
  const pending = Object.assign({}, TICKET, {can_transfer: false, pending_transfer: {id: 9, to_name: "Brian Friend", to_phone_hint: "…222", expires_at: "x"}});
  ({dom, doc, calls} = await boot({me: ACTIVE, tickets: [pending], routes: {"POST /api/supporters/transfers/9/cancel": () => ({ok: true})}}));
  ok(/Transfer pending to Brian Friend \(…222\)/.test(txt(doc, "#sup-body")) && !doc.querySelector(".transfer-form"), "pending transfer shown instead of the form");
  find(doc, "#sup-body button", "Cancel transfer").click(); await sleep(60);
  ok(calls.some((c) => c.path === "/api/supporters/transfers/9/cancel" && c.method === "POST"), "cancel calls the API");

  // ---------- 6. live QR: unlocked ticket, auto refresh, stops when removed; locked / used states
  const qrCalls = () => calls.filter((c) => c.path === "/api/tickets/qr");
  let n = 0;
  ({dom, doc, calls} = await boot({me: ACTIVE, tickets: [TICKET], qrMs: 20, routes: {"POST /api/tickets/qr": () => ({image: QR_IMG + (++n), refresh_in: 5, step: 30, server_time: "x", ticket: TICKET})}}));
  ok(!doc.querySelector(".qr") && qrCalls().length === 0, "no QR fetched until the button is pressed");
  find(doc, "#sup-body button", "Show my entry QR").click(); await sleep(150);
  ok(qrCalls().length >= 3, `QR auto-refreshes (calls: ${qrCalls().length})`);
  ok(qrCalls()[0].body.code === "ABCD234567" && qrCalls()[0].body.phone === "254712345678", "QR request uses code + the supporter's phone");
  const img = doc.querySelector(".qr-img");
  ok(img.src.startsWith("data:image/png") && img.src !== QR_IMG + "1", "QR image is replaced with each fresh code");
  ok(doc.querySelector(".qr-clock").textContent.length >= 5 && /screenshot will not work/i.test(txt(doc, ".qr")), "live clock and screenshot warning visible");
  const before = qrCalls().length;
  doc.querySelector(".qr").remove(); await sleep(120);
  ok(qrCalls().length <= before + 1, `polling stops once the panel is gone (${before} -> ${qrCalls().length})`);
  const locked = Object.assign({}, TICKET, {qr_state: "locked"}), used = Object.assign({}, TICKET, {code: "USEDUSED22", qr_state: "used", used: true, can_transfer: false});
  ({dom, doc} = await boot({me: ACTIVE, tickets: [locked, used]}));
  ok(/appears on 2026-11-17 15:00 \(72 hours before kickoff\)/.test(txt(doc, "#sup-body")) && /has been used/.test(txt(doc, "#sup-body")) && !find(doc, "#sup-body button", "Show my entry QR"), "locked and used tickets show no QR button");

  // ---------- 7. guest: ticket lookup + claim a transferred ticket
  const claimed = Object.assign({}, TICKET, {holder: "Brian Friend", can_transfer: undefined});
  ({dom, doc, calls} = await boot({routes: {"POST /api/tickets/claim": () => claimed, "POST /api/tickets/lookup": () => claimed}}));
  const cf = doc.getElementById("claim-form"); setv(cf, "transfer_code", "k7m2q9xd"); setv(cf, "phone", "0788111222"); setv(cf, "name", "Brian Friend");
  submit(dom, cf); await sleep(80);
  const cl = calls.find((c) => c.path === "/api/tickets/claim");
  ok(cl && cl.body.transfer_code === "k7m2q9xd" && cl.body.phone === "0788111222" && cl.body.name === "Brian Friend", "claim payload");
  ok(/The ticket is now yours/.test(txt(doc, "#claim-out")) && /Holder: Brian Friend/.test(txt(doc, "#claim-out")) && find(doc, "#claim-out button", "Show my entry QR"), "claimed ticket shown with QR button");
  const tfm = doc.getElementById("ticket-form"); setv(tfm, "code", "ABCD234567"); setv(tfm, "phone", "0788111222"); submit(dom, tfm); await sleep(60);
  ok(calls.find((c) => c.path === "/api/tickets/lookup").body.code === "ABCD234567" && /Ticket reference: ABCD234567/.test(txt(doc, "#ticket-out")), "ticket lookup form works");
  ok(/only the live QR does/.test(txt(doc, "#ticket-out")), "page states the reference alone does not admit");

  // ---------- 8. errors from the server are shown, not swallowed
  ({dom, doc} = await boot({routes: {"POST /api/supporters/login": () => ({status: 401, data: {detail: "Incorrect phone number or password, or the account is temporarily locked"}})}}));
  find(doc, "#sup-body .tabs button", "already have an account").click();
  const lf = doc.getElementById("login-form"); setv(lf, "phone", "0712345678"); setv(lf, "password", "x"); submit(dom, lf); await sleep(60);
  ok(/Incorrect phone number or password/.test(txt(doc, "#login-form .error")), "login error shown");

  // ---------- 9. logout
  const ctx9 = {me: ACTIVE, routes: {}};
  ({dom, doc, calls} = await boot(ctx9));
  ctx9.routes["POST /api/supporters/logout"] = () => { ctx9.me = null; return {ok: true}; };
  find(doc, "#sup-body button", "Log out").click(); await sleep(100);
  ok(calls.some((c) => c.path === "/api/supporters/logout" && c.headers["X-CSRF-Token"] === "csrf-token-123"), "logout sent with CSRF");
  ok(doc.getElementById("register-form") && !doc.getElementById("guest-fields").hidden, "back to the logged-out view");

  // ---------- 10. hostile text from the server is rendered as text, never as markup
  const evil = '<img src=x onerror="window.__xss=1">';
  const hostile = Object.assign({}, TICKET, {event: evil, holder: evil, seat: evil, code: "EVILEVIL22"});
  const evilMe = Object.assign({}, ACTIVE, {name: evil, seat: evil});
  const evilMerch = JSON.parse(JSON.stringify(api.merchandise)); evilMerch[0].display_name = evil; evilMerch[0].sport = "<b>x</b>";
  const evilEv = JSON.parse(JSON.stringify(api.events)); evilEv[0].title = evil;
  ({dom, doc} = await boot({me: evilMe, tickets: [hostile], merch: evilMerch, events: evilEv}));
  ok(doc.querySelectorAll("img[src=x], #merch b, #sup-body b").length === 0 && dom.window.__xss === undefined, "no server-supplied HTML is interpreted");

  console.log(`front-end checks: ${pass} passed, ${fail} failed`);
  process.exit(fail ? 1 : 0);
})();
