"use strict";
// Club Supporters: register, photo, pay, ID card, season seat dashboard, ticket transfers.

function paintBasketIdentity() {
  const s = state.supporter;
  $("guest-fields").hidden = !!s;
  $("as-supporter").hidden = !s;
  if (s) $("as-supporter").textContent = `Ordering as ${s.name}${s.supporter_no ? " (" + s.supporter_no + ")" : ""}.`;
}

async function refreshMe() {
  try { const d = await api("/api/supporters/me"); state.csrf = d.csrf; state.supporter = d.supporter; }
  catch (e) { state.csrf = null; state.supporter = null; }
  paintBasketIdentity();
  await renderSupporter();
}

async function afterAuth(d) {
  state.csrf = d.csrf; state.supporter = d.supporter;
  paintBasketIdentity();
  await Promise.all([loadCatalogue(), renderSupporter()]);
}

function formError() { return el("p", {class: "error", role: "alert"}); }

function authForms() {
  const box = el("div");
  const tabs = el("div", {class: "tabs"});
  const reg = el("button", {type: "button", class: "on", textContent: "Join the club"});
  const log = el("button", {type: "button", textContent: "I already have an account"});
  tabs.append(reg, log);
  const panel = el("div");
  const show = (which) => {
    reg.className = which === "reg" ? "on" : ""; log.className = which === "log" ? "on" : "";
    panel.replaceChildren(which === "reg" ? registerForm() : loginForm());
  };
  reg.addEventListener("click", () => show("reg")); log.addEventListener("click", () => show("log"));
  box.append(tabs, panel); show("reg");
  return box;
}

function registerForm() {
  const err = formError();
  const f = el("form", {id: "register-form", autocomplete: "on"},
    el("label", {}, "Full name ", el("input", {name: "name", required: true, minLength: 2, maxLength: 80, autocomplete: "name"})),
    el("label", {}, "M-Pesa phone number ", el("input", {name: "phone", required: true, inputMode: "tel", autocomplete: "tel", placeholder: "0712 345 678"})),
    el("label", {}, "Email (optional) ", el("input", {name: "email", type: "email", maxLength: 120, autocomplete: "email"})),
    el("label", {}, "Choose a password (8+ characters) ", el("input", {name: "password", type: "password", required: true, minLength: 8, maxLength: 72, autocomplete: "new-password"})),
    el("label", {}, el("input", {name: "adult", type: "checkbox", required: true, style: "width:auto"}), " I am 18 or over"),
    el("button", {type: "submit", textContent: "Create my supporter account"}), err);
  f.addEventListener("submit", async (e) => {
    e.preventDefault(); err.textContent = "";
    const d = new FormData(f);
    try { await afterAuth(await api("/api/supporters/register", "POST", {name: d.get("name"), phone: d.get("phone"), email: d.get("email") || null, password: d.get("password"), adult: d.get("adult") === "on"})); }
    catch (x) { err.textContent = x.message; }
  });
  return f;
}

function loginForm() {
  const err = formError();
  const f = el("form", {id: "login-form"},
    el("label", {}, "Phone number ", el("input", {name: "phone", required: true, inputMode: "tel", autocomplete: "tel"})),
    el("label", {}, "Password ", el("input", {name: "password", type: "password", required: true, autocomplete: "current-password"})),
    el("button", {type: "submit", textContent: "Log in"}), err);
  f.addEventListener("submit", async (e) => {
    e.preventDefault(); err.textContent = "";
    const d = new FormData(f);
    try { await afterAuth(await api("/api/supporters/login", "POST", {phone: d.get("phone"), password: d.get("password")})); }
    catch (x) { err.textContent = x.message; }
  });
  return f;
}

function stepper(s) {
  const photoDone = s.photo === "pending" || s.photo === "approved";
  const paid = s.payment === "submitted" || s.payment === "confirmed";
  const active = s.status === "active";
  const steps = [["Account", true], ["Photo", photoDone], [`Pay Ksh ${Number(s.fee).toLocaleString("en-KE")}`, paid], ["Club confirms", active], ["Your ID", active]];
  const ol = el("ol", {class: "steps"});
  let marked = false;
  for (const [label, done] of steps) {
    let cls = done ? "done" : (!marked ? "now" : "");
    if (!done) marked = true;
    ol.append(el("li", {class: cls, textContent: label}));
  }
  return ol;
}

function photoForm(note) {
  const err = formError();
  const input = el("input", {type: "file", name: "file", accept: "image/jpeg,image/png,image/webp", required: true});
  const preview = el("img", {class: "preview", alt: "Photo preview", hidden: true});
  input.addEventListener("change", () => {
    const file = input.files[0]; if (!file) return;
    if (file.size > 5000000) { err.textContent = "That photo is larger than 5 MB. Please choose a smaller one."; input.value = ""; preview.hidden = true; return; }
    err.textContent = ""; preview.src = URL.createObjectURL(file); preview.hidden = false;
  });
  const f = el("form", {id: "photo-form"},
    note ? el("p", {class: "error", textContent: `Your photo was not accepted: ${note}. Please upload a new one.`}) : el("p", {textContent: "Add a clear photo of your face (no sunglasses or hats). It goes on your Supporter ID and is checked at the gate."}),
    el("label", {}, "Your photo ", input), preview, el("button", {type: "submit", textContent: "Upload photo"}), err);
  f.addEventListener("submit", async (e) => {
    e.preventDefault(); err.textContent = "";
    if (!input.files[0]) { err.textContent = "Please choose a photo."; return; }
    const fd = new FormData(); fd.append("file", input.files[0]);
    try { await api("/api/supporters/photo", "POST", fd); await refreshMe(); } catch (x) { err.textContent = x.message; }
  });
  return f;
}

function paymentForm(s) {
  const err = formError();
  const code = el("input", {name: "mpesa_code", required: true, maxLength: 12, placeholder: "M-Pesa code e.g. QJK1A2B3C4", autocomplete: "off"});
  const f = el("form", {id: "fee-form"},
    el("p", {}, "Registration fee: ", el("strong", {textContent: ksh(s.fee)}), ` for the ${s.fee_season || "season"}.`),
    el("p", {textContent: cfg.payment_instructions}),
    el("label", {}, "M-Pesa confirmation code ", code), el("button", {type: "submit", textContent: "I have paid"}), err);
  f.addEventListener("submit", async (e) => {
    e.preventDefault(); err.textContent = "";
    try { await api("/api/supporters/payment", "POST", {mpesa_code: code.value}); await refreshMe(); } catch (x) { err.textContent = x.message; }
  });
  return f;
}

function supporterTicket(t) {
  const card = renderTicketCard(t, state.supporter.phone);
  if (t.pending_transfer) {
    const cancel = el("button", {type: "button", textContent: "Cancel transfer"});
    cancel.addEventListener("click", async () => { try { await api(`/api/supporters/transfers/${t.pending_transfer.id}/cancel`, "POST"); await renderSupporter(); } catch (x) { alert(x.message); } });
    card.append(el("p", {class: "muted", textContent: `Transfer pending to ${t.pending_transfer.to_name} (${t.pending_transfer.to_phone_hint}).`}), cancel);
  } else if (t.can_transfer) {
    const err = formError(), out = el("div");
    const f = el("form", {class: "transfer-form"},
      el("strong", {textContent: "Can't make it? Send this ticket to a friend"}),
      el("label", {}, "Friend's name ", el("input", {name: "to_name", required: true, minLength: 2, maxLength: 80})),
      el("label", {}, "Friend's phone number ", el("input", {name: "to_phone", required: true, inputMode: "tel"})),
      el("button", {type: "submit", textContent: "Create transfer code"}), err, out);
    f.addEventListener("submit", async (e) => {
      e.preventDefault(); err.textContent = "";
      const d = new FormData(f);
      try {
        const r = await api("/api/supporters/transfers", "POST", {code: t.code, to_name: d.get("to_name"), to_phone: d.get("to_phone")});
        out.replaceChildren(el("p", {}, "Give ", el("strong", {textContent: r.to_name}), " this code: ", el("span", {class: "code", textContent: r.transfer_code})),
                            el("p", {class: "muted", textContent: "They open this website, choose “Claim my ticket”, and enter the code with their own phone number. Your QR stops working as soon as they claim it."}));
        f.querySelector("button").disabled = true;
      } catch (x) { err.textContent = x.message; }
    });
    card.append(f);
  }
  return card;
}

async function renderDashboard(root, s) {
  root.append(el("h3", {textContent: "Your Club Supporter ID"}));
  const url = "/api/supporters/id-card.png?ts=" + Date.now();
  root.append(el("img", {class: "idcard", src: url, alt: "Your Club Supporter ID card"}),
              el("p", {}, el("a", {href: url, download: "supporter-id.png", textContent: "Download my ID"})),
              el("p", {}, "Your seat for the whole ", el("strong", {textContent: s.season}), " season: ", el("strong", {textContent: s.seat})),
              el("p", {class: "muted", textContent: "Book your seat for each match under “Match tickets” above. It is held for you and nobody else can take it."}));
  const [tickets, orders] = await Promise.all([api("/api/supporters/tickets"), api("/api/supporters/orders")]);
  root.append(el("h3", {textContent: "My tickets"}));
  if (!tickets.length) root.append(el("p", {class: "muted", textContent: "No tickets yet."}));
  for (const t of tickets) root.append(supporterTicket(t));
  root.append(el("h3", {textContent: "My orders"}));
  if (!orders.length) root.append(el("p", {class: "muted", textContent: "No orders yet."}));
  for (const o of orders) { const b = el("div", {class: "box"}); renderOrder(b, o, s.phone); root.append(b); }
}

async function renderSupporter() {
  const root = $("sup-body");
  root.replaceChildren();
  const s = state.supporter;
  if (!s) { $("sup-pitch").hidden = false; root.append(authForms()); return; }
  $("sup-pitch").hidden = s.status === "active";
  const head = el("div", {class: "row"}, el("strong", {textContent: `Hello ${s.name}`}), " ",
                  el("span", {class: "badge " + (s.status === "active" ? "ok" : s.status === "suspended" ? "warn" : ""), textContent: s.status === "active" ? s.supporter_no : s.status}));
  const out = el("button", {type: "button", textContent: "Log out"});
  out.addEventListener("click", async () => { try { await api("/api/supporters/logout", "POST"); } catch (_) { /* already gone */ } state.csrf = null; state.supporter = null; paintBasketIdentity(); await Promise.all([loadCatalogue(), renderSupporter()]); });
  head.append(out);
  root.append(head);
  if (s.status === "suspended") { root.append(el("p", {class: "error", textContent: "This membership is suspended. Please contact the club."})); return; }
  if (s.status === "active") { await renderDashboard(root, s); return; }
  root.append(stepper(s));
  if (s.photo === "none" || s.photo === "rejected") { root.append(photoForm(s.photo === "rejected" ? s.photo_note : null)); return; }
  root.append(el("img", {class: "preview", src: "/api/supporters/photo?ts=" + Date.now(), alt: "Your photo"}),
              el("p", {class: "muted", textContent: "Photo received: club staff will review it."}));
  if (s.payment === "submitted") root.append(el("p", {textContent: "Thank you. We have your payment code. Club staff will confirm it and issue your Supporter ID and season seat shortly. Log in again later to see it."}));
  else root.append(paymentForm(s));
}

refreshMe().then(loadCatalogue).catch((e) => { $("msg").textContent = e.message; });
