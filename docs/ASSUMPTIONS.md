# Assumptions and design decisions

The case study is silent or ambiguous on these points. Each is a decision; change it in one place if wrong.

| # | Gap | Decision | Where |
|---|---|---|---|
| 1 | Equipment loaned to teams is not in the store price list | Separate `equipment` table with sport, market value, quantities. **Market values are SAMPLE figures: replace with real prices** | `seed.py` |
| 2 | "Total income" undefined | Gross = membership + store sales + merchandise + facilitation + surcharges + tickets + sponsorship. Net = gross minus patron commission | `ledger.summary` |
| 3 | Fan, jersey, ticket and sponsor income is not in the case study | Added as extra ledger categories (scope extension chosen by the project owner). Fan merchandise prices are SAMPLE values | `store`, `events`, `commercial` |
| 4 | Surcharge split rule | Equal split across the event's whole team including the captain; leftover cents go to the captain | `rules.split_evenly` |
| 5 | Lost vs damaged equipment | Both are written off the club's quantity and both are surcharged at market value + 10% | `equipment.return_issue` |
| 6 | Surcharge income timing | Booked when the member pays, not when charged | `equipment.pay_surcharge` |
| 7 | Commission base | 20% of facilitation fees **collected** (not merely owed), posted once at settlement, as an expense | `events.settle_event` |
| 8 | Facilitation fee | Ksh 500 per team member, external fixtures only; roster locks once any fee is collected | `events.set_roster` |
| 9 | Age category after enrolment | Derived from date of birth at report time, never stored; members who later pass 35 show as "Over-age" | `rules.age_category` |
| 10 | Discount | 5% only when the purchase **exceeds** Ksh 10,000 (exactly 10,000 gets none), applied per sale | `rules.purchase_totals` |
| 11 | Stock alert | Fires when stock is at or below 20% of the item's max stock level | `rules.needs_reorder` |
| 12 | Shoes (Ksh 1,000-4,000) | Item carries a min/max; the price is entered at sale and validated inside the range | `store.sell` |
| 13 | Channels | A sale is either member store (needs a registered member) or fan merchandise (walk-ins allowed); no mixed carts | `store.sell` |
| 14 | Who may collect equipment | Only the captain of that event | `equipment.issue` |
| 15 | Group enrolment | Each person is a full member record, flagged with the group; fee Ksh 500 each; the group is created and filled all-or-nothing | `membership.register_group` |
| 16 | Payment | Cash or mobile money; mobile money requires a transaction reference | `store.sell` |
| 17 | Are players a new kind of person? | No. A player is an existing Member; squads, contracts and stats reference the member | `models.Squad` etc. |
| 18 | Wages | Only professional/youth contracts carry a wage; amateur wage must be 0; professional must be > 0. A full month's wage is paid per calendar month in the contract (no pro-rating). Posted as an OUT `wages` ledger entry, once per contract per month | `football.pay_wage` |
| 19 | Who pays wages | Only roles with finance rights (admin, manager), enforced in the service, not just the screen | `football.pay_wage` |
| 20 | Contracts | One contract per member at a time (no overlaps, termination frees the slot). **No age rule on contracts**: decide whether minors may sign professional deals | `football.sign_contract` |
| 21 | Match results | Recorded only for external fixtures, only on/after match day, once per event. Players' individual scoring may not exceed the team score (own goals are not modelled) | `football.record_result` |
| 22 | Injuries | An open injury (not cleared on the event date) blocks selection for that event | `events.set_roster` |
| 23 | League points | 3 for a win, 1 for a draw, labelled "Pts (3-1-0)". Other sports may score differently | `rules.league_points` |
| 24 | Squad membership | Not enforced against a member's 3 chosen games or against contracts; a squad is an organising list | `football.add_to_squad` |
| 25 | Fan accounts | None: guest checkout. A guest is identified by order reference + phone number; guests are not stored as Person records | `webshop.get_order` |
| 26 | Payment | Manual M-Pesa: fan enters the code, staff verify it against the statement and must key in the exact amount received | `webshop.confirm_payment` |
| 27 | Reservations | Stock and tickets are reserved (not sold) for 24 h after ordering, 48 h after a code is submitted; stock moves only on confirmation | `webshop.HOLD_HOURS` |
| 28 | Abuse limits | Max 3 open unpaid orders per phone; max 20 of one product, 10 of one event's tickets, 10 lines per order | `webshop` constants |
| 29 | Fan pricing | Fan merchandise follows the same 5%-above-Ksh-10,000 discount rule as member sales. **Merchandise prices are SAMPLE values** | `rules.purchase_totals` |
| 30 | Ticket capacity | One capacity per event, shared by web orders and door sales; set per event by staff. Events with no capacity are not sold online | `events.sell_tickets`, `webshop.set_ticketing` |
| 31 | Ticket validity | Single use, valid only on the event date in Africa/Nairobi time; checked by typing the code | `webshop.check_in` |
| 32 | Staff actions | Never exposed to the internet; they live in the desktop app and reach the same database | `app/ui/weborders_tab.py` |
| 33 | Refunds | Not modelled. Rejecting a paid order records the reason; money is returned outside the system | `webshop.reject_order` |
| 34 | Sports catalogue | About 110 products across all 15 games (Equipment, Apparel, Protective, Accessories), tagged by game in `item_sport`. **Names, prices and stock levels are SAMPLE values**: set the real ones with Set price / Stock count | `seed.SPORT_ITEMS` |
| 35 | Where sport items sell | Through the "club shop" channel: at the counter (members or walk-ins) and on the website, from one shared stock pool. Case-study club kit stays member-store only | `store.sell`, `webshop.list_merchandise` |
| 36 | Opening stock | Sample items start fully stocked (stock = max level) so the shop is not empty; a stock count corrects it and is logged as an adjustment | `store.adjust_stock` |
| 37 | Who can change the catalogue | Add item, Set price and Stock count are admin/manager only, enforced in the service; clerks can sell and restock | `store._require_finance` |
| 38 | Price changes vs web orders | A price cannot change while open web orders contain the item (they were priced at the old figure); confirm or reject them first | `store.set_price` |
| 39 | Supporter fee | Ksh 1,200 once per season (1 July to 30 June), paid by manual M-Pesa and confirmed by staff, who must key the exact amount. No ID or seat before confirmation | `supporters.approve_and_activate` |
| 40 | "Exact seat for the whole season" | Each supporter gets one fixed seat from the 'supporter' seats (next free seat on activation; staff may reassign). Activation is refused when no seats remain, so the guarantee is never oversold | `seating.free_supporter_seat` |
| 41 | Match tickets for supporters | The seat is guaranteed, but each match is still booked and paid at the match ticket price. **Decide whether supporters should instead get matches included** | `webshop.create_order` |
| 42 | VIP price for non-supporters | Per match: a supporter VIP price, and non-supporters pay it plus a markup (default 25%). "A bit costly" is therefore a number you set per match | `rules.vip_prices` |
| 43 | VIP seats | A pool of 'vip' seats assigned automatically at order time; one stadium for all matches | `seating.free_vip_seats` |
| 44 | Entry QR timing | "24 to 72 hours before the match" is read as: the QR unlocks 72 hours before kickoff and works until 4 hours after it. Change `QR_RELEASE_HOURS` to move the unlock time | `rules.QR_RELEASE_HOURS` |
| 45 | Screenshots | A website cannot block screenshots; the QR rotates every 30 s, is accepted ~90 s, and tickets are single-use. Live screen-sharing inside the window cannot be prevented; the gate shows the supporter's photo | `qr.py` |
| 46 | Typed ticket references | A reference alone never admits anyone for clerks; only admin/manager can use it as an override | `tickets.check_in` |
| 47 | Transfers | Supporters only; at most 2 per ticket; closes 2 hours before kickoff; the friend needs their own phone number and the one-time code; the old holder's QR dies immediately | `tickets.create_transfer` |
| 48 | Season renewal | Not built: perks apply to matches in the season paid for | `supporters.perk_active` |
| 49 | Age | Supporters confirm they are 18+ by tick-box (a declaration, not a check) | `supporters.register` |
| 50 | Kickoff time | The match date has no time, so each match gets a kickoff time (default 15:00 Nairobi) that drives the QR window | `EventPlan` |
| 51 | Capacity | General-admission capacity is separate from season and VIP seats, which have their own seats | `events.ga_tickets_sold` |
| 52 | Hide from website | Hiding an item removes it from the site and blocks new web orders; the counter can still sell it | `store.set_web_visible` |
| 53 | Game managers | One manager and one assistant manager per game, held on a person's record (not an app login: the app's own 'manager' login role is club-wide). A person may serve in several games but never in both posts of one game | `sportstaff.assign` |
| 54 | Who can be assigned | Any adult on file: club members or outside staff added in the Sport staff tab. People known to be under 18 are refused and hidden from the picker; people with no birth date on file are accepted | `sportstaff.eligible_people` |
| 55 | Replacing | Assigning a new person to a post replaces the old holder at once; removals and changes are audit-logged | `sportstaff.assign` |
| 56 | Who may change it | admin and manager logins only (enforced in the service); everyone with Members access can view | `sportstaff` |
| 57 | Scope | Managers do not get their own logins or sport-limited screens yet; they appear in the Sport staff tab and the "Sport managers & assistants" report | n/a |

## Not built (yet)
Training schedules, transfers, player ratings, own-goal tracking, academy tracking, payroll and expenses beyond patron commission, member self-service, automatic M-Pesa (Daraja) integration, QR tickets, email/SMS notifications, refunds,
database backups (use `mysqldump` on a schedule), and an in-app user-management screen (use `manage.py create-user`).

## Sport-limited logins (added with game managers)
| # | Decision | Where |
|---|---|---|
| 58 | A sport-staff login is a normal login with the `patron` role linked to a person. Its reach is exactly the games where that person is manager, assistant or patron; admin and manager logins are unlimited | `scope.user_scope` |
| 59 | **Existing `patron` logins are now limited.** One that is not linked to a person sees no game until you link it (Sport staff tab, "Link existing login") | `sportstaff.link_login` |
| 60 | Sport staff can run squads, injuries, results, events, team sheets, door tickets, fee collection and equipment for their own games only; they see only the players of their games (members who list the game, are in its squad, or were on its team sheets) and cannot enrol members | `app/services/scope.py` |
| 61 | Assistants cannot sign or end contracts or settle patron commission (money commitments); managers and patrons can | `managers_only` |
| 62 | Limits are enforced in the services for every logged-in action. They stop mistakes and curiosity inside the app, not someone who holds the database password, which the desktop app needs. Install the app for sport staff only on machines you control | `scope.py` docstring |
