# Fan web layer

Guests browse match tickets and merchandise, place an order without an account, pay by M-Pesa, and enter the
M-Pesa code. **Club staff verify the payment in the desktop app**, which then sells the goods, posts the ledger
entries and issues the tickets. Tickets are single-use codes checked at the gate in the same desktop app.

```
 fans' phones ──HTTPS──> Caddy/nginx ──> uvicorn web.main:app ──┐
                                                                ├──> MySQL <── desktop app (staff, over an SSH tunnel)
                          app/services/* (same business rules) ─┘
```

## Club supporters, seats, VIP and the entry QR
**Becoming a supporter** (Ksh 1,200 per season, paid once): register on the website (name, phone, password, "I am 18 or
over") -> upload a photo -> pay by M-Pesa and enter the code -> club staff check the photo and the M-Pesa statement in the
desktop app (Supporters tab) and confirm. Only then is the **Supporter ID** issued (a number like `SUP-000007` and a
downloadable card with photo, name, season and seat) and an exact **season seat** assigned. No payment confirmed = no ID.

**What a supporter gets:** the same seat at every home match of the season (nobody else can book it); VIP seats at the
supporter price (everyone else pays the supporter price plus a markup, 25% by default, set per match); and the right to
transfer a ticket to a friend (up to 2 times per ticket, until 2 hours before kickoff). Match tickets are still paid per
match: the membership guarantees the seat, it does not make the match free.

**Entry QR (anti-screenshot).** A website cannot stop screenshots or screen-sharing, so the QR is made worthless instead:
it is unlocked 72 hours before kickoff, changes every 30 seconds (signed with a per-ticket secret), is accepted by the gate
for about 90 seconds only, and a ticket works once. A screenshot is dead within minutes; the ticket reference printed on the
page does not admit anyone. For supporters the gate screen shows their photo so staff can compare faces. What this does not
stop: a live relay (someone sharing their screen in real time inside that window), which is why single-use and the photo check
exist. Transferring a ticket gives the friend a new secret, so the old holder's QR dies at once.

## What is public and what is not
The internet-facing API has **no staff endpoints and no staff login**. It can only: list products and events,
create a guest order, look an order up (reference + phone), and submit an M-Pesa code. Confirming payments,
rejecting orders, capacity changes and gate check-in exist only in the desktop app (`Web orders` tab).

| Endpoint | Purpose |
|---|---|
| `GET /` | the fan website (static HTML/CSS/JS, no external scripts or fonts) |
| `GET /api/config`, `/api/merchandise`, `/api/events` | catalogue (merchandise carries game, category and a clean display name; the page groups by game with game/category filters); stock is shown as "max per order", not exact counts |
| `POST /api/orders` | place an order (guest, or a logged-in supporter who also gets season-seat booking and supporter VIP prices); **prices are computed on the server**, client prices are ignored |
| `POST /api/supporters/register`, `/login`, `/logout` | account + session cookie (HttpOnly, SameSite=Strict, `Secure` in production); every change also needs the session's `X-CSRF-Token` |
| `POST /api/supporters/photo`, `/payment`; `GET /api/supporters/me`, `/photo`, `/id-card.png`, `/tickets`, `/orders` | supporter's own data only; photos are never public |
| `POST /api/supporters/transfers`, `/transfers/{id}/cancel`; `POST /api/tickets/claim` | pass a ticket to a friend with a one-time code (friend needs their own phone number) |
| `POST /api/tickets/lookup`, `/api/tickets/qr` | a ticket holder (reference + phone) sees the ticket and the live QR |
| `POST /api/orders/lookup` | `{ref, phone}`; both must match, one generic error otherwise |
| `POST /api/orders/{ref}/payment` | `{phone, mpesa_code}`; marks the order "payment submitted" (not paid) |
| `GET /api/health` | liveness + database check |

## Order lifecycle
`pending` (stock/tickets **reserved**, not sold; 24 h hold) -> `payment_submitted` (code entered; 48 h for staff)
-> `paid` (staff confirmed the exact amount; stock sold, ledger posted, tickets issued) or `cancelled` / `expired`.
Stock only moves when staff confirm. A late payer whose hold expired can still submit a code; staff then confirm
if stock remains, or reject and refund.

## Protections in place
- Server-side pricing, availability and discount rules (same functions the desktop app uses).
- Reservations under row locks, so two shoppers cannot both take the last item.
- Max 3 open unpaid orders per phone number; per-IP limits (10 orders/h, 30 lookups/10 min, 20 payments/h).
- One M-Pesa code can only ever belong to one order. Staff must enter the amount that actually arrived; any
  difference is refused.
- Ticket codes are random 10-character codes, unique, single-use, and valid only on the event date (Africa/Nairobi).
- Strict Content-Security-Policy, no inline scripts, `X-Frame-Options: DENY`, `no-store` on API responses, request size
  cap, generic errors (no stack traces), `/docs` off by default.
- The desktop and the API use the same business rules, covered by the automated tests.

## Supporter-specific protections
- Passwords bcrypt-hashed; 5 wrong attempts lock the account for 15 minutes; one generic login error; session tokens are stored
  only as hashes; sessions last 14 days and end when staff suspend the account or reset the password.
- Photos are untrusted uploads: size-capped (5 MB), decoded and re-encoded as a 480x480 JPEG (strips metadata/GPS), format
  allow-list (JPEG/PNG/WebP), decompression-bomb limit; served only to the owner and to staff.
- Staff must approve the photo and the exact fee amount; one M-Pesa code can pay one thing only (membership or order).
- Rate limits on registration, login, uploads, transfers, claims and QR requests.

## Known limits (be aware before going live)
- Season renewal is not built: perks cover the season paid for, and lapse when the next season starts (1 July) until a renewal flow exists.
- The seating plan is a sample (200 supporter seats, 40 VIP): replace it with the real stadium. One stadium only.
- No password self-service: staff reset it from the Supporters tab. No email/SMS for transfers or approvals.
- Supporters are 18+ by a tick-box declaration only. Photos of people are personal data: set a retention rule and a privacy notice.
- Gate scanning uses a keyboard-style barcode/QR scanner (or typing) into the desktop app: there is no dedicated turnstile hardware integration.
- Payment is **manual**: a person must compare each code with the M-Pesa statement. There is no M-Pesa API link yet.
- Ticket check-in is by typing the 10-character code (no QR scanner yet).
- No email/SMS: fans must come back to the site (reference + phone) to see their tickets.
- No refund workflow: a rejected paid order is refunded outside the system.
- Rate limits are in memory per process; behind several workers also set limits on the proxy.
- Guests are not stored as members; only name, phone and optional email are kept on the order.

## Deploying (outline)
1. A small Linux VPS. Install MySQL and set `bind-address = 127.0.0.1` so the database is **never** public.
2. Create the database and **two** MySQL users: the desktop/admin user, and a `web` user for the API with only
   `GRANT SELECT, INSERT, UPDATE ON mavumbi_club.*` (no DELETE/DROP/ALTER).
3. `python -m venv .venv && .venv/bin/pip install -r requirements-web.txt`; copy `.env` (with the `web` user and the
   `WEB_*` settings); run `python manage.py init-db` once with the admin user.
4. Run `.venv/bin/uvicorn web.main:app --host 127.0.0.1 --port 8000` under systemd; put **Caddy** in front for automatic
   HTTPS (`yourdomain.com { request_body { max_size 7MB }  reverse_proxy 127.0.0.1:8000 }`) and set `WEB_TRUST_PROXY=1`
   (this also turns on the `Secure` flag for login cookies; supporters cannot log in safely over plain HTTP).
5. Schedule `python manage.py expire-orders` hourly (cron/systemd timer) and a nightly `mysqldump` backup that is
   copied off the server.
6. Staff machines reach the database through an SSH tunnel, never an open port:
   `ssh -N -L 3307:127.0.0.1:3306 you@yourdomain.com`, then set `MYSQL_HOST=127.0.0.1`, `MYSQL_PORT=3307` in the
   desktop `.env`.

## Personal data
Stored per order: name, phone, optional email, what was bought, the M-Pesa code. Stored per supporter: name, phone, optional email, photo, password hash, M-Pesa code, seat. Decide a retention period (for
example delete or anonymise orders older than 12-24 months), add a short privacy notice (a basic one is in the
page footer), and check whether the club must register as a data controller under Kenya's Data Protection Act 2019.

## Replacing manual confirmation with M-Pesa (next step)
Use Safaricom Daraja: an STK Push when the order is placed, and a callback endpoint that verifies Safaricom's
result and the amount, then calls the same `webshop.confirm_payment` logic. The manual path can stay as a fallback.
