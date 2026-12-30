# Sales Ops — working rules

Live-show operations app for a Whatnot seller. `docs/PLAN.md` is the phased
build plan and the source of truth for scope and order; each phase is a PR
rebased onto `main`, merged only with Javier's OK. `README.md` has the run
commands.

## Stack

- `api/`: Flask 3 app factory (`app/__init__.py`), Flask-SQLAlchemy 3 on
  SQLAlchemy 2, Flask-Migrate/Alembic (`api/migrations/`), psycopg 3,
  pydantic for request validation, pytest, ruff. Python 3.13
  (`.python-version`). Venv at `api/.venv`.
- `web/`: React 19 + Vite 8 + TypeScript, React Router 7, TanStack Query 5,
  plain CSS. Before building or changing any screen, read
  `docs/design-system/README.md` and follow it; shared colours, radii, spacing
  and motion come from its `tokens.json` (generated into
  `src/styles/ds-tokens.css`, never edited by hand). Add a missing piece to the
  design system in the same change. Vitest + Testing Library; Playwright against a
  production build served by Flask (`make e2e`, installed Chrome locally).
  No Tailwind.
- `extension/`: Chrome MV3 extension in TypeScript, bundled with esbuild
  (`build.mjs`). Capture is a pure DOM module (`src/capture/`), storage is
  IndexedDB in the background worker (`src/storage/`), uploads go through an
  outbox (`src/upload/`). Vitest in jsdom; Playwright drives the test build
  on `e2e/fixture/chat.html` and starts the real API on the test DB
  (`APP_ENV=test`) for `e2e/ingest.spec.ts`.
- `shared/`: `chat-event-batch.schema.json`, the contract for
  `POST /api/ingest`; both sides validate the same `shared/fixtures/`.
- Web sessions: signed cookie (`wn_session`; `__Host-wn_session` in
  production, 14 days) carrying the user's `session_token`, which is rotated on
  role change, disable, password reset and "log out everywhere". The CSRF
  token lives in that signed session (never a plain cookie): every non-GET
  `/api` call from the SPA sends it as `X-CSRF-Token` (`web/src/lib/api.ts`
  fetches `/api/auth/csrf` once, keeps it in memory, refetches once on a CSRF
  403). Routes declare a permission with
  `@require("…")` (`api/app/auth.py`); the role → permission matrix is only
  in `api/app/services/permissions.py`, and the SPA gets the user's list
  from `/api/auth/me`. **Per person** (Soto's call 2026-12-15): the role gives the
  defaults and the owner turns any settable permission on or off for one person on the
  Team page (`users.permission_overrides`, only the differences; `allowed(user, …)`,
  never `allowed(user.role, …)` for a person). Owners hold everything; `OWNER_ONLY`
  is never given to anyone else; a role change starts again from the new role; losing
  `team.invite`/`devices.manage` withdraws invites and laptop keys like a demotion.
  **Money is the owner's by default** (`money.prices`, `money.totals`,
  `money.payouts`, and `reports.view`, which is all money). It never leaves the server
  for someone without it: `services/money_view.py` strips money keys from every JSON
  answer (an unknown `*Cents` key is hidden from anyone lacking any money permission:
  name a new money key there) and masks server-written amounts in sentences. A file
  that cannot be stripped (the Excel sheets) is refused instead.
  `tests/test_owner_permissions.py` sweeps every GET page for leaks. Every state change writes `audit_log`
  (`services/audit.py`).
- Ingest auth is a per-device API key, only its SHA-256 is stored
  (`api/app/services/devices.py`). Laptops normally get it by pairing: the
  portal makes a single-use 10-minute code, the extension trades it at
  `POST /api/pair` (conditional UPDATE decides the winner). The portal serves
  the built extension at `/api/extension/download` with its own URL baked in.
- **Admin**: `ADMIN_EMAIL` names the shop's protected owner
  (`services/admin.py`). Only it may sign up, once, and only with the
  one-time `SETUP_TOKEN` (required in production); it cannot be demoted or
  disabled; login restores it. No ADMIN_EMAIL/SETUP_TOKEN in production =
  sign-up closed.
- **Fail closed.** `APP_ENV` defaults to production and must be
  development/test/production; dev conveniences (dev secret, open sign-up,
  links in API responses) only for development/test (`config.is_dev`).
- **Rate limits** live in `services/ratelimit.py` (Postgres counters, own
  transaction): per address for unauthenticated routes and wrong device keys,
  per device for `/api/ingest*`, per user for every signed-in write
  (`auth.require`), uploads, costly reads (`@require(…, heavy=True)`) and team
  invites (each sends an email), per shop for "Parse now" and AI audits. Add a limit to any new unauthenticated
  or costly route. Production trusts `PROXY_HOPS` (default 2: Cloudflare, then
  Render) for the client address; the first visitor request logs a WARNING
  "client address check … match/MISMATCH" against Cloudflare's header.
  Password-reset emails are a `reset_mail` job: the worker needs `MAILGUN_*`
  too, and the web process puts the link's base URL in the job. Invites are mailed inside
  the request, before the commit: a failed send saves nothing and says so (502), and when
  an invite could reach no one (`accounts.invite_delivery()` is "none") inviting is refused
  up front (503) and the Team page says why. `RATE_LIMITS=off` works
  only in dev/test (the browser e2e sets it).
- **Text from outside** (captured chat, uploaded CSVs, the show URL) goes
  through `services/text.py` before it is stored: no control characters or
  invisible / bidi marks, show URLs only on whatnot.com. Store and show it as
  plain text; never render it as HTML. What staff type (names, notes,
  reasons) is cleaned the same way on assignment (`models/clean.py`).
- **No internal names on screen.** The browser gets words, not codes: the
  activity log is built as sentences by `services/activity.py` (never raw
  `audit_log.details` or action codes), the SPA labels every status, role and
  lot type through `web/src/lib/labels.ts`, the Excel sheets use the same
  words, and errors never name a setting (`ADMIN_EMAIL`, `AI_PROVIDER`…), a
  permission or a vendor's raw error text. Stock history shows people's
  names, not emails (every role reads it).
- **Who hosts** (`services/hosts.py`): the shop's host handle (Settings) and the handle of
  every connected Whatnot account, in every show (one shop, one team). The classifier, the
  AI's corroboration, offers and the winner's-chat reader all take that set
  (`hosts.of_org`); never compare a line with `host_username` alone.
- **Chat is attacker-controlled.** Anyone watching can type in it: never let
  a viewer line become a sale, a cancel or the current listing without the
  host/platform or a person. The AI may auto-apply only what
  `supervisor._corroborated` ties to a host/platform line. Excel cells are
  always written as text. Security regressions: `api/tests/test_security.py`. Rows are idempotent by
  `(show_id, client_id)`; a batch is all-or-nothing.
- Deploy: Render Blueprint (`render.yaml`), one Python web service that
  builds `web/dist` and serves it through Flask (`api/app/spa.py`). Same
  origin, no CORS.

## Rules

- **Database safety.** `DATABASE_URL` has no default; the app refuses to
  start without it. `make` targets that touch the DB print the host first
  (`make db-url`). Local `.env` points at Postgres.app `localhost:5432`.
  Never run a seed, migration or admin command against a host you have not
  just printed and confirmed.
- **Migrations.** Create with `cd api && FLASK_APP=wsgi.py .venv/bin/flask db
  migrate -m "<name>"`, review the file, then `flask db upgrade`. A migration
  that has run on prod is frozen; schema changes go in a new revision.
- **Money is integer cents. Time is tz-aware UTC** via
  `datetime.now(timezone.utc)`; render in the shop's zone (America/Chicago;
  show date rolls at 5 AM, see `docs/PLAN.md`).
- **Atomic gates.** Inventory reserve/commit/release, single-use codes and
  job claims use `SELECT … FOR UPDATE` (or `SKIP LOCKED` for jobs), never
  count-then-insert. All stock changes go through
  `api/app/services/inventory.py::move()`; nothing writes `Sku.on_hand` or
  `Sku.reserved` directly. Movements with a `source_type`/`source_id` are
  idempotent (unique per SKU + kind); `tests/test_inventory.py` has the
  50-thread no-lost-updates test — keep it passing.
- **Overselling is allowed** (Javier's call, 2026-10-20): a reserve never
  fails for lack of stock. `available` goes negative and `Sku.short` is how
  many to buy; Inventory, the dashboard and the Excel sheet show it. Counts
  (adjust) may land below what is held, but never below zero. Only the
  spreadsheet import may carry the sheet's own negative count
  (`allow_negative`, Javier's call 2026-10-24); it shows as `short`.
- **Receiving and counts** live in `services/stock.py` (`receive()`,
  `count()`, `levels()`, `activity()`); both take a client request id so a
  retried form moves nothing twice. Keep the Inventory page's numbers there.
- **Secrets** only from env; never printed, logged or committed. `.env` is
  gitignored.
- **Parser.** Classification rules live only in `api/app/services/rules.py`
  (pure, tested against `tests/fixtures/chat_corpus.jsonl`, which is
  synthetic — say so whenever quoting its numbers). State changes to sales
  go through `pipeline.set_sale_status()`; review decisions through
  `pipeline.resolve()`. Both are idempotent on replay. One parse per show at
  a time: `process_show` takes a per-show advisory try-lock and raises
  `ParseBusy` (the route answers 409, the job re-queues itself). Shop-wide
  buyer lookups go through `lower(buyer_username)`, which
  `ix_sales_org_lower_buyer` covers; keep new ones on that shape.
- **Jobs.** `api/app/services/jobs.py` is the queue (`SELECT … FOR UPDATE
  SKIP LOCKED`); handlers register with `@handler("kind")`. `JOBS_INLINE=1`
  runs them synchronously (dev, e2e, CI); production runs `python -m
  app.worker`. `parse_show` is claimed before other kinds. A claim is
  `locked_by` + `attempts`. While a handler runs, a thread beside it (its own
  connection, one short UPDATE) stamps `jobs.heartbeat_at` every 15 s, and every
  worker's poll (`worker._give_back`, not the 5-minute sweep) gives back a
  `running` job silent for 90 s (`SILENT_SECONDS`, database time); a row with no
  heartbeat (from before 0038) keeps the 15-minute rule on `locked_at`.
  `requeue_stale` fails a stale job whose last allowed attempt never finished
  (instead of re-queueing a job that kills its worker forever). The worker calls
  it only while `jobs.reach.proven()`: the process has itself reached the
  database, with no failure anywhere in it (the loop, a give-back, housekeeping,
  a handler, its own heartbeat thread), for 90 s; a process that has just
  started is not proven. While the database is away every live worker's beats
  fail too, and that silence is not death. Any new database path in the worker
  goes through `jobs.reach.watch()`. The beat and the job's end (`_settle`) are
  conditional UPDATEs on the claim: a worker that was given up on writes
  nothing. The worker survives a database outage (backs off) and never exits on
  one. Known gap: a job whose own beats fail while its handler still reaches the
  database can be run a second time by another worker.
- **Migrations.** `flask db migrate` prints the generated path — rename
  *that* file (never `ls -t`), and when a downgrade drops tables that use
  Postgres enums, drop the enum types too (see 0004).
- **Orders** derive `open / paid / cancelled` from their sales
  (`services/orders.refresh()`), and only `advance()` moves them through
  fulfilment, which requires every item paid or settled with no product (see "Settled
  wins" below). Whatnot charges the winner at
  the win, so `pipeline.autopay()` marks every won sale paid at once (orders
  never wait for payment). A decline — read by the extension from Whatnot's
  player / Sold tab (`extension/src/capture/decline.ts`, unverified against a
  real decline), said by the host/platform, or in the Seller Hub CSV — closes
  it `payment_failed` and restocks unless picking began; a person may restore
  it once in Review, except while Whatnot's own order for it says failed
  (`pipeline.whatnot_failed_order`, Javier's call 2026-11-20: Whatnot decides; its paid
  order restores the sale). That counts the orders tied to the sale and Whatnot's stored
  orders as applying them would match them (a failed order read but not applied yet), and
  a payment file's paid row is held to it too (`reconcile.hold_for_whatnot`). A sale a person
  restored before Whatnot had any order, then declined by Whatnot's failed order, has used
  its one "paid again" ledger round: Whatnot's later paid order is recorded as a NEW sale
  (`whatnot/orders.RECORDED_AGAIN`, `Plan.record_again`; the declined sale stays closed,
  its questions answered, and gives up the order id), or, when the decline came after
  picking and its units never went back, marks the same sale paid (`pipeline.needs_round`).
  Only for a one-product win whose buyer's order is not being picked, packed or shipped
  (`pipeline.may_record_again`); anything else is "unmatched", a person decides. The
  recorded-again sale keeps the product named for the win (`create_sale_from_order(named=…)`)
  unless its Whatnot listing is linked to a product. A declined sale whose buyer's order already shipped
  is never paid again by a payment row, Whatnot's or a file's (`pipeline.shipped_without`:
  "unmatched", a person decides): paying it there was refused inside and aborted every
  apply of the show. A viewer's chat line never pays or declines anything.
  **Where Whatnot's orders are applied as they arrive** (`whatnot/orders.decides(show)`:
  mode "auto", the recording matched to a followed show, a token that can read orders
  with their buyers), only Whatnot's order or a person declines a sale: a decline read
  from the stream (the player, a host's line, the AI's reading of chat) closes nothing,
  because half the cards declined at the win are paid a minute later. **A declined
  payment is always put to a person** (Javier's call, 2026-11-13), and the item clears
  itself when the payment goes through: the stream's decline flags the standing sale
  (`pipeline.flag_decline`, reason `decline_seen`), and the buyer's order cannot move
  into picking while that item is open (`orders.card_in_doubt`); a sale Whatnot's failed
  order closes
  gets `payment_declined`; a failed order with no sale here gets `order_declined`
  (`whatnot/orders._flag_declines`). A declined win that never had a product and is then
  paid on Whatnot goes back to waiting for its product (`pipeline.await_product`, the
  one allowed step back: no stock was ever held, and never once the buyer's order has
  shipped); with a product it is paid again through `_repay`.
  **Paid on a retry** (`orders.paid_on_retry`, derived on every read, never stored): a
  declined sale whose win the same buyer paid in a LATER Whatnot order, in the same Whatnot
  show, on the same numbered auction lot, with that payment standing as its own sale here (a
  retry the 30-minute pairing missed, or a second sale an older build recorded), is history,
  not a decline. The Orders pages, Review and the show's sales list never show it as declined
  (`paidOnRetry`), applying Whatnot's orders answers its open `payment_declined` item
  (`_answer_paid_retries`), and "They paid after all" is refused for it
  (`pipeline.refuse_restoring`: the win would count twice). It moves no money and no stock.
  The pairing window itself is unchanged; the dashboard's and buyers' decline counts and the
  Excel sheets still count it (the owner's call).
- **Paid wins waiting for their product** ("CHOOSE ANY…": the winner picks in chat). Such a
  sale stays `detected` (no stock held, not paid here, its order `open`, picking refused)
  until its product is named; what Whatnot says about its money is derived, never stored.
  ONE rule decides it, `orders.to_pick_sales()` / `to_pick_ids()`: detected, no product,
  its Whatnot order (`external_order_id`) is paid, and its listing is not one a person
  marked "Not one of ours" (link `off`) unless the title says the winner chooses
  (`rules.is_choice_title`: such a listing is a lot, never one product). Tiles carry `toPick` / `revenueToPickCents` apart:
  "Paid revenue" is `revenuePaidCents` on every screen, the Revenue sheet (its own last
  column) and the Buyers page; the screens show the to-pick money as a note, and "Sales so
  far" reads `revenueSoldCents` (added in dashboard.py, never on a screen). Orders and sales
  carry `toPick`; the pick list pulls every paid named item, even of an open order, and
  lists the wins to pick (`orders.to_pick`). Only for a sale that rule matches is "Ignore"
  refused (`pipeline.must_name`, 409; Review hides it from `sale.toPick`) and its question
  reopened at the next orders read (`pipeline.ask_for_product`); an AI "dismiss" is
  refused the same way (`pipeline.refuse_ignoring`). The way out is naming the product, or,
  for a title that is not a winner's choice, marking the listing "Not one of ours". A win read from chat alone (Compare
  only, not connected) keeps "Ignore"; nothing on that screen offers to cancel a sale.
  "Name it once" is never offered (the Orders banner, the picker's box) and is refused by
  the review route for a title that says the winner chooses (`rules.is_choice_title`). No
  AI call for such a title, from a chat line or an order. A win made more than
  `picks.NEAR_WINDOW` before the first recorded chat line reads `not_recorded`, never "did
  not pick". **The carrier's news ships an open order too** (Javier's call, 2026-11-21):
  when the carrier has every parcel of a buyer, a win Whatnot's order says is paid and
  nobody named leaves as it is (`orders.ship_by_carrier` → `_left_unnamed`: still
  `detected`, no product, no stock moved, its product questions dismissed, off the pick
  list for good); staff fix the count in Inventory by hand. What still holds an order is
  only `orders._goes_with_the_parcel` saying no: a win only chat saw (no paid Whatnot
  order) or a reserved sale. Money questions in Review are never closed by it, and
  none of them brings the product question back: a win that left
  (`orders._left_unnamed_sql`) is off the pick list and settled whatever else is open on
  it, a "CHOOSE ANY…" title included, and naming it afterwards is refused
  (`pipeline._refuse_naming_what_left`: it would take a second unit out of stock). The
  screens say "Shipped with no product named" (`leftUnnamed`), never "not one of ours".
  Every row of Orders says where the buyer's parcel is (`shipping.parcels_of`), shipped
  here or not. Such a
  held order is shipped by the next shipments pass once it is settled
  (`shipping.sync_shipments_job`: the parcel's own buyer, in any recording of the show).
- **One win per auction** (Javier's rule, 2026-11-13). An auction is a numbered lot of
  one show ("$1 BEAUTY PULLS #520": `pipeline.auction_of`; a title with no lot number
  names none and may be won many times), and only within half an hour: lot numbers start
  again in the next show a recording runs into. **The stream never cancels a sale for
  it** (an adversarial pass proved four ways a banner alone cancels a paying buyer). On
  Whatnot's own "won the auction" banner, never a typed line: the same buyer on the same
  lot again is the same win (no second sale); a different buyer is recorded too and each
  unconfirmed sale gets a `lot_won_twice` item (`pipeline.ask_which_win`), which keeps
  both orders out of picking and off the ready slips (`orders.in_doubt`). **Whatnot's paid
  auction order decides** (`whatnot/orders._one_win`): the payment is its buyer's sale
  for that lot whatever price the laptop read; once every order of the show has been
  read after it ended, any other sale standing for the lot with no order of its own
  gives way (`pipeline.give_way`: cancelled, stock back); the first buyer's open decline
  is answered; a buyer whose sale gave way and whose own paid order turns up later has
  the win recorded again; a payment for another listing id is never a declined card's
  retry. "Buy it now" orders are left alone.
- **"Is this a separate sale?" is answered by Whatnot's orders** (Javier's call,
  2026-12-04: staff are not asked what a record already says). A win line the parser held
  back as `possible_duplicate` (a second laptop, the host typing it, a re-captured line)
  closes itself at an apply once every paid order of its buyer that could be that win
  (`pipeline.same_win`) has its sale here (`whatnot/orders._answer_duplicates`). Only the
  questions about a LINE: one about a sale ("cancel it if it is the same win") stays a
  person's. Only where Whatnot decides (`decides`) and no order of the show may hide its
  buyer (`_may_hide`), nor while the buyer has an order the app cannot read (no title, a
  state it does not know: `_unreadable`); a question whose row a person holds is skipped
  (SKIP LOCKED). It moves no stock: a real second win is recorded by its own order. A parse
  that holds a line back queues the show's apply (`pipeline.ask_orders`), so it is not left
  waiting for the next order. **Review's "Record it" never sells such a win twice**
  (`record_sale_from_event`, a person's and the AI's, any held-back line, "low confidence"
  too): by the same rule (`orders_of_the_win`, `whatnot/orders.recorded_already`) it is
  refused, naming the sale, for a line held back after the last apply. The check holds the
  show's parse lock, try-only (a busy show answers "try again"). It never claims an order's
  sale for the line (`claim_order_sale`): a held-back line is mostly a copy of a win that
  has its line already. Compare only keeps the person's word: nothing there records a real
  second win by itself.
- **A sale's products are rows** (`services/sale_items.py`, table `sale_items`). A sale
  can hold several products ("two for one") and any of them can be changed any number of
  times. Stock is held row by row: the sale's FIRST row keeps the sale's own keys in the
  ledger ("sale" / "sale_repaid", the sale's id), a row opened later is keyed
  "<sale id>:<row id>" (`sale_items.key`), so `pipeline.set_sale_status`, `_repay` and
  `units_out` loop over `sale_items.rows(sale)`. Only `sale_items` makes or closes rows
  (`change`, `add`, `remove`: order locked, then the sale). **Changing a product**
  (`change`) puts the old one back in stock at the change, at any step short of shipped
  (Javier's call, 2026-11-19, replacing "nothing is put back by itself"), under the cancel's
  own ledger key (row round + row key), so once only; a shipped order's sale cannot be
  changed. After picking began the sale is flagged and Review gets a `swapped_after_picking`
  note that no decline or cancel sweeps away: swap the unit in the package and put the old
  one back on the shelf, never "count it in again". Taking a product off (`remove`) after
  picking still leaves the count-back to a person. `Sale.sku_id` is the first open row's product. Anything
  that counts units or money per product reads `sale_items.lines()` (SQL) or
  `sale_items.products(sale)` (Python), never `Sale.sku_id`/`Sale.quantity`: a win's price
  is split evenly in whole cents over its products, the odd cents to the first
  (`sale_items.split`), so products add up to the show's total. `inventory.move` locks
  the product row with `populate_existing`: keep it (a stale copy lost units).
- **One product at a time** (a show sold as "one product per listing"). The winner, the
  item and the payment all come from Whatnot's orders, so such a show needs no laptop when
  orders are applied as they arrive (`sale_mode.laptop_needed`; the show page and Settings
  → Laptops say so). A linked listing names its sale (`catalog.resolver`). An unnamed win
  reads "listing not linked"; naming it in Review offers "Always use this product for this
  listing" (`linkListing` on the resolve route → `catalog.link_sale_listing`), which links
  the listing and names the show's other waiting wins of it, each through
  `pipeline.resolve` as the person. Never in a winner's-pick show (there the listing is a
  "choose any" lot) and never for a listing marked "not one of ours". A listing made during
  a show is read when its first order is (`catalog.learn_listings`, from
  `sync._after_orders`, a few per pass inside a SAVEPOINT): the daily catalog read pauses
  while a show is on air. "Check now" in Settings also queues a read. A product is changed
  from the Orders row menu or the order's own page (`ChangeProduct`).
- **Offers** (`services/offers.py`). A win holds one product unless the host or a trusted
  moderator (`Organization.trusted_mods`, set in Settings) types an offer that names the
  lot ("#45 bogo", "#45 is two for one"; the words are only in `rules.offer`), its listing
  title opens with one (`rules.title_offer`: "BOGO - Choose 1 & We Choose 1 For You", or a
  bundle, "Bundle - Choose 2 #45", where the winner picks every product; "Red bundle #752"
  is a lot type, one product), or a person sets `Sale.products_allowed` on that one sale. The latest word on a lot stands, only for
  its show. A viewer's line never sets an offer (`tests/test_offers.py`). The pick worker
  takes up to that many spots from the winner (`picks._final`, `add_extras` through
  `sale_items.add`); fewer than allowed is left for a person ("picked 1 of 2").
- **The Orders page by show** (`services/order_board.py`, Javier's calls 2026-11-24). Three
  tabs, one section per show: every buyer of a show is in exactly one, all their wins and
  Whatnot giveaways of the show together (one box, one label). ONE rule places them,
  `order_board.tab_of`: the box left (order shipped, or a giveaway-only buyer's parcel with
  the carrier) is Shipped and done, whatever is still open on it (a product can be named later
  or the count fixed by hand); an order Whatnot cancelled, an open order, an open `HOLDS`
  question (no product, a declined or in-doubt card, two winners) or a giveaway with no product
  is Need review (cancelled ones can be hidden on the page, never by the server); the rest is
  Ready to pack. A buyer who won only a giveaway is a row like an order, marked "Giveaway", with
  no Order row and no sale. A manager's "Mark ready to pack" (`pack_overrides`, `review.act`,
  audited) moves a held box to Ready to pack, never for an open order (Javier's call,
  2026-12-04: such an order cannot start picking, so a cancel would restock a unit already in
  the box). It stores the keys of what held the box
  (`covered`: question, waiting win, cancel and giveaway ids); any other key, however old or
  late-read, puts the box back. It never covers `DOUBT` (a card in doubt, a lot two buyers won:
  Whatnot decides; a box packed past one is restocked behind the packer's back) and changes no
  order, sale, stock or gate. The tab counts, the per-show list and the slips' `only=pack`
  printout all read `tab_of`; that printout also holds back an unmarked box whose slip fails
  `order_slips._packable` (a "No Pick" row, a sale Whatnot does not list). The page lists the
  shows of the last 60 days and any older one with work left (a cancelled order counts while a
  question on it is open), and reads a show's giveaways with no window (`giveaways.of_shows`). The
  copper/silver/gold badge is `buyers.tier_of` (paid and show dates, both; no money on screen).
- **Giveaways** (`services/giveaways.py`, `/app/orders/giveaways`). A giveaway in
  Whatnot's orders is never a sale: no price, not in any sales count or revenue, untouched
  by the pick worker. It waits in "Giveaways to assign" until a person names its product
  (`giveaway_items`, keyed by Whatnot's id of the order line; one open row per giveaway,
  under an advisory lock). Stock leaves when the product is named and comes back when it
  is changed or taken off, each row under its own ledger key ("giveaway", row id). Only
  Whatnot's orders make one: a chat "won the giveaway!" line never does. On the slips,
  Whatnot's giveaways replace the ones read from chat and print the chosen product.
- **The pick worker** (`services/picks.py`, job `pick_show`). In a winner's-pick show
  the winner names the product by typing a shelf spot ("B4"; `shelves.said` reads each
  win's final pick). Ten minutes after the show ends on Whatnot, the wins still waiting
  are settled: the product is named through `pipeline.resolve` (actor "pick", the spot
  kept on the decision) only when the shop switched it on (`Organization.auto_pick`, off
  by default) AND the line is the win's own buyer's, after the win and before the show
  ended, naming exactly one spot with a product in use, AND Whatnot holds the win's
  order as paid, AND every laptop that recorded the chat is KNOWN to be in step
  (`picks.clocks_sure`: "cannot be told" is not enough), AND nothing about the sale is in
  doubt. Everything else is left to a person with what was found on the review item
  (`proposal["pick"]`: the pick and why it was held, did not pick, a spot with no
  product, several spots, or "not read" when a clock was out). Never loosen a gate
  without a money-safety review: chat is typed by anyone watching.
- **Order slips** (`services/order_slips.py`, `/app/orders/slips/:showId`) are
  the per-show packing document staff used to build from Whatnot's shipments
  tab: a cover with totals, then one printed page per buyer. Auction Number
  comes from the lot title (`rules.lot_label`); "Gift N" is
  `Sale.gift_count`, set only by a person; giveaways are "Gift" rows and
  count as items.
- **Shelves** (`services/shelves.py`, `show_shelves`): "B4" = shelf B spot 4 → a product.
  Review only *suggests* the product on the spot a winner typed in their own latest line
  after the win (never remembered as a name); a person applies it. Its own table, so saving
  never moves `Show.updated_at`.
- **Shelving units** (`services/shelf_layouts.py`; tables `shelf_layouts`, `shelf_units`,
  `shelf_spots`; the Shelves page `/app/shelves`, its own menu item; Javier's calls
  2026-12-04). **The shop has ONE layout** (`show_id` NULL, `/api/shelves`), laid out by
  people with `review.act` (owners, managers), and every show uses it until a person changes
  it. A show keeps a copy (what its picks read, and what is left once it is over): a new
  winner's-pick show takes the shop's when it is made (`adopt`, from ingest and the made
  show; never a show already over or a recording first uploaded 12 h late), a show switched
  to winner's-pick takes it then (`catch_up`), the later half of a split recording still on now
  takes it at the split (`follow`: its copy came from a show that is over), and **every save of the shop's reaches every
  winner's-pick show on now** (`following`, `_reach`: started in the last 2 days, not over
  by `showend`; one per Whatnot show). A show that is over keeps its last copy. Nobody lays
  out one show apart from the shop: the show page has no Shelves tab, and
  `GET /api/shows/<id>/shelves` is read only. Units are lettered (the letter is the unit's
  name: moving a unit never changes a code); spots number on from the top shelf down, left
  to right ("A7"), may be empty and may say how many were put there. Only `shelf_layouts`
  writes a layout, and every write puts a show's spots that hold a product into
  `show_shelves` in the same transaction: picks keep reading only that (`shelves.spots` /
  `said`), and `shelves._sources` counts a show with units as laid out. A save names the
  version it read (409 when stale). **Wins never refuse a save** (Javier's call 2026-12-04,
  replacing "spots are fixed once a show has a win": shelves are laid out by an admin
  "regardless of what people win"). A winner's pick is read after the show against the
  layout as it is then, so a save that changes what a spot a winner typed names (product
  changed, put on, taken off, or the spot gone or renumbered) is put to the person first: the
  SERVER works out each show on now's new copy once (`_plan`), and when a typed spot changes
  (`_moves`) it writes nothing and answers 409 with those picks (`PicksMoved`); the same save
  sent with their keys in `acknowledged` (show, spot, from → to, or "gone") goes through, and
  its audit row keeps those keys (`picks`), so what a typed spot named can be told afterwards. "Copy units…" is
  a save and asks the same way. Typed = every spot a buyer of the show typed from
  `picks.NEAR_WINDOW` before their first win on (`_typed`, a superset of what picks and Review
  read: `tests/test_pick_worker.py` pins it); when the clocks cannot tell who typed what, every
  spot whose product changes counts. The page never works this out itself. A product gone out of use stays on a spot a
  winner of a show on now typed, in that show's copy, where the copy already held it
  (`_kept`): the show still says what the winner saw. Picks themselves are unchanged: a
  product out of use is never named or suggested (`shelves.spots`), a person decides. Copying goes only into
  the shop's layout and never overwrites: a unit keeps its letter when free, else takes the
  next one; a product no longer in use comes as an empty spot. Merges and splits carry the
  units (`carry`). **The live board** (the Shelves page's "Full-screen board" while a
  winner's-pick show is on now, `GET /api/shelves/board`, `shelf_layouts.board`): each spot's
  count less the standing wins whose winner last typed it (`shelves.said`), with LOW (2 or
  fewer), GONE and OVER; unconfirmed, read only, never moves stock; a clock that is out counts
  nothing down.
- **Whatnot shipments** (`services/shipments.py`, `POST /api/ingest/shipments`,
  `extension/src/shipments/`): after a show the host opens Seller Hub →
  Shipments, picks the show in Whatnot's show filter and presses "Send
  shipments" in the panel. It reads every page by column header and opens
  each row (Expand) for its lots: listing title, Whatnot order number, qty,
  price, shipping, sale type (`whatnot_lots`, unique per order number). The
  show comes from the filter label ("<title> Oct 22•1:44 AM EDT", shop zone,
  5 AM rollover); "All Shows" is refused. Row Order Dates are only "Oct 22"
  (no year/time) and are a fallback for older scrapers. With lots read, the
  order slips ARE the final pick list: one row per Whatnot lot, joined to a
  sale by `external_order_id`, else buyer + lot number (+ price); the product
  is the sale's SKU, else "No Pick" plus what the winner said in chat
  (`sale_chat`) — the winner picks the product in chat. Read-only: never
  changes a sale, order, payment or stock; only the username is kept.
- **Whatnot Seller API** (`services/whatnot/`, `docs/WHATNOT_API.md`). Whatnot decides
  what was sold, whether it was paid and where a parcel is; the app decides which
  product, the gifts, picking and packing. `client.py` is the only code that calls
  Whatnot (shared 8 req/s budget per seller account in `throttle.py`, `budget_key`; a
  write is retried only when safe). **One shop is heading for several Whatnot accounts**
  (Javier's call 2026-12-10: one owner, one inventory, one team, shows on two accounts;
  design in claude-reports/Whatnot-Multi-Account). Migration 0047 dropped the one-account
  keys, so a shop may hold several `WhatnotConnection` rows. The owner connects the first
  with `connection.connect` and each further one in Settings → Whatnot → "Other Whatnot
  accounts" (`connection.available` / `add_account` / `remove_account`): only accounts the
  server holds a token for are offered, by handle and an opaque key (never a token, a
  setting's name or Whatnot's seller id); a new one starts in "Compare only" and each has
  its own `orders_mode` (`PATCH /api/whatnot/settings` with `connectionId`). **A show's
  account** is `whatnot/accounts.account_of` (its Whatnot show, its page address, the
  channel the laptop read, the only account); every shop-wide "same win" lookup
  (`claim_order_sale`, `_declined_win`, `_player_sales_near`, `_same_win_elsewhere`,
  `orders._unclaimed_win`) keeps to it through `accounts.same_account`, the clock ties a
  recording only within its account (`sync.link_recordings`), and a split reads only its
  account's shows. A one-account shop is unchanged.
  The client comes from the ROW, never from the shop: `client_for(conn)` with the
  account from `connection.of_row(row)` (an event, a shipment), `for_payload(payload)` (a
  job; none named = the shop's first) or the loop over `all_active`; with the wrong
  token the other seller's object reads as missing, and the code takes that as news.
  `client_for(<shop id>)` is kept only for tests and refuses a shop with several accounts.
  A client knows its account (`client.connection_id`) and every row stored from what it
  read is stamped with it (`connection_id` on the eight mirror tables, migration 0046);
  `connection.adopt_orphans` (each timer sweep) gives rows an older release stored to the
  shop's first account. **Every read is one account's**: its bookkeeping row
  (`connection.sync_state(org, resource, connection_id)`; none named = the shop's first,
  only for what is shop-wide: `tests/test_whatnot_two_accounts.py` checks every call), its
  rows (`sync._of_account`: a row with no account is the first's), its jobs (payload
  `connection_id`, dedupe keys with the account) and its on-air pause (`on_air_now(org,
  cid)`; the 90-day backfill and the daily catalog read pause while ANY account is live:
  they share the one worker). One account's read never marks, sweeps as gone or re-reads
  another's shows, orders, listings or ledger lines, and an upsert never rewrites a row
  another account holds (`sync.same_account`, logged as a collision). **A money gate reads
  the account of the show it is about**: `orders.decides` and the auto-apply
  (`apply_show_job`, `queue_apply`) use that account's `orders_mode`, `auto_since` and
  `problem`, never the shop's first. Whatnot allows up to three selling accounts per
  person; the app never sends one account's data to another and builds nothing to hide
  that one shop runs them.
  **Tokens.** One per account, from env only, never stored or logged: `WHATNOT_API_TOKEN`
  (slot MAIN) and `WHATNOT_API_TOKEN_<NAME>` (`[A-Z0-9]{1,20}`, a label the developer
  picks); `tokens.py` learns each token's seller from `/users/me` (kept 10 minutes in
  memory) and gives an account the token whose seller it is. Only the plain token, alone on
  the server, of a shop with ONE account goes to it unchecked (no call); a named token, or
  any token once the shop holds two accounts, goes only to the seller Whatnot says it is
  (a wrong token would read the other seller's orders as this one's, and the collision
  guards would keep them so). An account with no token on the server is flagged
  `token_missing` (`connection.client_or_flag`: its jobs return quietly, the others go on;
  it counts as blind in `orders.BLIND`). **One refused call is not a rejected token**: before
  `connection.note_failure` flags `token_rejected` (the banner's "make a new access token",
  and orders stop deciding), it asks Whatnot who the account's token is
  (`_token_still_works`); when that answers with the account's own seller, only the read's
  own row notes the failure (`tests/test_token_blip.py`). Webhook secrets follow the same pattern
  (`WHATNOT_WEBHOOK_SECRET`, `WHATNOT_WEBHOOK_SECRET_<NAME>`): a delivery signed with any
  of them is accepted and belongs to the seller its body names.
  The token and the webhook signing secret come from env and are never stored; there is no sandbox, so no test may
  reach the real API (`fake.py`, the `fake_whatnot` fixture; `WHATNOT_API=fake` for
  dev and e2e). A webhook is a hint: handlers read the resource again and never act
  on the body (`webhooks.py`, stored once by `webhook-id`). Orders run through the
  payment-file engine (`whatnot/orders.py` → `reconcile.py`, actor `whatnot`):
  `orders_mode` "shadow" only compares (Payments tab, a person applies), "auto"
  applies as they arrive, but never a show that was over before "auto" was chosen
  (`sync.history`, `auto_since`: a first connection reads weeks of old shows whose orders
  keep changing); a failed order that a later paid order of the same win retried is left
  out (`orders._skip_retried`); an order with no sale becomes one
  (`pipeline.create_sale_from_order`), and a later win line claims it
  (`claim_order_sale`) instead of making a second. A recording belongs to the show its page address names
  (`/live/<id>`); the clock is only the fallback, never for a recording made on another
  stream's page when the show has its own (`sync.link_recordings`). A link is written with
  `sync.tie`, which leaves `Show.updated_at` alone: that column means "chat last arrived"
  (the Live pill, the show's length). **One label per Whatnot
  package** (`whatnot/shipping.py`, Javier's call, 2026-12-07, replacing one package and one label
  per buyer): Whatnot splits a buyer into several shipments itself (by weight, or when the seller
  splits one in Seller Hub) and each shipment that ships is one package with its own label; a
  buyer in two open packages is no longer called out. Labels only after the show ended and was
  read in full; each request is claimed on its own shipment row (`_claim`), so none is asked for
  twice, and a cancelled parcel or a pickup is no package to label. "Print labels" prints one
  label per package, in the slips' order (buyers as on the slips, a buyer's packages by
  shipment id), and an order ships by the carrier's news only when EVERY package that ships has
  been handed over. A buyer with a paid item in no parcel that ships, or held by Whatnot, or
  held by an open refund, gets no label for any of their packages. Label PDFs and links are fetched when printed
  and never stored (they show the address). Only the buyer's id and username are kept.
  "Print labels" for a show (`shipping.print_labels`, `POST /api/shipping/shows/<id>/labels/print`)
  joins the next labels not printed yet into one PDF in memory, in the order of the order
  slips, at most `LABELS_PER_PRINT` a time; only `label_printed_at` (a time) is kept, and it
  is set without touching the shipment's `updated_at` (read as when Whatnot's data changed).
  Orders → Shipped shows where each shipped order's parcel is (`shipping.parcels_of`: one
  word per order from the mirrored shipments, read-only, a fixed number of queries per list;
  no new order status).
  A show's results and the financial ledger (`whatnot/results.py`, read-only, shown via
  `dashboard.whatnot_show` / `whatnot_ledger` to roles with `reports.view`): ledger
  lines are stored once by Whatnot's transaction id; the "net" is the sum of Whatnot's
  own signed lines in the shop's currency, and the app never derives one from the fee
  columns.
- **What the winner said** (`services/sale_chat.py`, `services/shelves.py`). A sale made
  from Whatnot's order is placed in time by when Whatnot FIRST recorded an order for the win
  (`Sale.ordered_at`; for a card declined and then paid that is the declined attempt, set by
  `whatnot/orders._note_order_time`, and it only ever moves earlier). Chat is read from the
  win on (`picks_from`): a win read from the video player from its own line; a sale with no
  win line from the order's time less `ORDER_LAG` (3 s, a guess until the real gap is
  measured; kept short because a wide margin hands the buyer's previous win's pick to this
  one). One show on Whatnot is one chat however many recordings it was made in: every
  recording's lines are read, a line two laptops recorded counts once, a buyer's wins in all
  of them decide together which win a line goes to, and the shelf layout is the show's (saved
  to every recording; all use the oldest one's). **A laptop's clock is judged, never
  corrected** (`clocks`: in step, out, or cannot be told, from typed vs received times of
  minutes uploaded live). A "correction" from upload delays goes wrong by minutes when the
  Wi-Fi drops. A show with a laptop whose clock is out, or with two laptops not both known to
  be in step, gets no suggested picks (`unsafe`) and the show page says why
  (`clock_problems`). Anything that assigns a product from chat must go through `unsafe`. Do
  not read chat or a layout by `show_id` alone: use `sale_chat.around` / `shelves.read` /
  `suggest`.
- **Reads from Whatnot are complete and mend themselves** (`services/whatnot/sync.py`,
  `results.py`; the rules are in `docs/WHATNOT_API.md`, "How reads stay complete"). The
  dashboard's 30-day money is only as good as the orders held, so:
  - A show counts as read (`orders_synced_at`) only when the read got down to its own start:
    a catch-up that stops at its limit (`MAX_NEW_ORDERS`) never marks the shows it did not
    reach. The timer reads ended shows back `RECENT_SHOWS` (30 days, the dashboard's window).
    Shows the old cap wrongly marked read are read again once per shop (`begin_repair`,
    bookkeeping row `repair:capped-reads`; it waits while a show is on air, like the late
    reads). A walk that hits its page limit storing nothing new is spaced six hours.
  - A read that fails part-way keeps the orders already read (each stored whole, `store_order`;
    "new" is what the insert did, never a select before it) and marks nothing read. A repair
    never fails the read it rides on (`repair_items` skips an order Whatnot refuses).
  - A failed show-list or open-order read is recorded and due again after
    `RETRY_AFTER_FAILURE` (2 minutes), **and the pass goes on** (`_attempt`): the shows it
    did learn about are applied, and the orders, results, ledger, catalog and parcels behind
    it are never starved by it. The pass finishes first; a failed orders read is raised at
    its END (so the job is retried), never in the middle of it. Never let one failing read
    stop the reads behind it.
  - An ended show's orders are listed again at 1, 6 and 24 hours and at two and three days
    after the end (`LATE_READS`, ending at `PARCELS_AFTER`), because a declined card's retry
    is a NEW order and Whatnot can cancel a completed order days later. Each late read queues
    the show's apply even when nothing looks changed (another read, the backfill's top-up, may
    have stored the cancel first). After three days only the `orders.updated` webhook brings
    a cancel. Whoever stores an order the
    app had not seen (a list read, a webhook, a parcel) queues its apply through
    `sync.queue_apply`. Whatnot's GENERATED show results are asked again until 3 days after the
    show (`results.results_due`) and are only replaced by newer GENERATED figures, never by
    "still working", "will not be calculated" or an empty answer.
  - None of these re-reads is started by the timer while a show is on air (`sync.on_air`):
    the live show's orders need the 8 req/s budget. A show-ended webhook or a person's
    "Read again" still reads at once.
  - **An order the app cannot read never stops the show** (no buyer, no listing, a state it
    does not know): it is left out, counted in `info`, and Review says so in words
    (`orders_left_out`); only a show where more than one order in five has no buyer is "blind"
    and applies nothing. Never word that as the token's fault. While a paid order has no buyer
    or no items yet (`whatnot/orders._may_hide`),
    no sale is called out as unpaid, none gives way to another win, **and a failed order is
    not a decline when a paid order with no buyer could be its retry** (`MAYBE_RETRIED`):
    undoing a sale a buyer paid is worse than leaving a decline for a person. That hold is
    for ONE buyer's attempts only (`_hold_for_nameless`: the closest failed attempt before
    the payment, plus that buyer's other attempts at the same win), never several buyers'.
    An order held with no items yet is counted too (`info.noItems`), and the show's one
    `orders_left_out` item names the first three left-out orders by Seller Hub order number
    and buyer and counts the rest; it clears itself once the items come.
- **Whatnot listings** (`services/whatnot/catalog.py`, `/app/inventory/whatnot`). The
  shop's Whatnot inventory is mirrored (`whatnot_variants`) and each listing linked to a
  SKU: by an exact code match, or by a person ("off" = none of ours, never re-linked).
  An order item for a linked listing carries its product (`reconcile.Row.sku_id`): a new
  sale gets it, and a win waiting for its product is named through `pipeline.resolve`
  (`name_from_listing`, actor `whatnot`), never by writing `Sale.sku` directly; a listing
  marked "off" never names a product, not even by its title (`Row.listing_off`). **The
  app never changes Whatnot's stock**: a push was built and removed after review
  (Whatnot counts its own sales down, and the app learns of a sale only when its order
  is applied, so setting a count puts sold units back). Do not add an inventory write
  without a design checked against the live shop. The daily catalog read waits while a
  show is on air (it shares the request budget the orders need). So do the hourly re-read
  of unsettled orders (every 6 h while webhooks arrive) and the listing reads for a
  "CHOOSE ANY…" lot with no SKU (the winner names the product; the daily read mirrors it).
  A labelled parcel's items are not asked for again (a label closes the bundle).
- **Selling mode** (`services/sale_mode.py`). A show sells one of two ways: "winners_pick"
  (a lot's title names no product; the winner says which one in chat, by its shelf spot,
  "A5") or "listing" (one product per listing; the listing's link names it). The shop has a
  usual way (`Organization.sale_mode`, the owner, Settings) and a show can differ
  (`ShowSaleMode`, managers, the show page); a choice is written to every recording of the
  same Whatnot show, and a recording that appears later follows the others. A listing linked
  to a product names its sale in either mode: the mode says what a win with no product waits
  for. Read a show's mode only through `sale_mode.of_show` / `of_shows`; the screens word it
  through `labels.ts`. The laptop learns it from `GET /api/ingest/stock` (`show`), with
  whether winners reach the app from Whatnot's own orders. A listing title that names one lot
  of one show ("… #520", "CHOOSE ANY…") is never learned as a product's name from a sale
  (`rules.names_a_lot`): lot numbers start again in every show.
- **Buyers** (`services/buyers.py`, `/app/buyers`). A profile row holds only who a buyer
  is (Whatnot's user id, every username they used) and what the team says (a note, a
  `vip` / `watch` flag, audited). What they bought is never stored: it comes from the
  sales by name through `dashboard.buyer_figures` (a "show" is a show date), with a
  person's names added up. Everything that changes who holds a name runs under the
  shop's buyers lock in a short transaction of its own: `link()` is a job queued after
  Whatnot's orders are read (never inside the order sync), `annotate()` is the team's
  save. A name moves to another Whatnot account only on a strictly newer, dated order (a
  tie or an undated order changes nothing, so reading everything again settles); a flag
  never follows a name to a different account, and `BuyerName.since_date` keeps what the
  earlier account won out of the new holder's figures (`dashboard.held_since`: use it in
  any new query that reads sales or orders by buyer name). The flag is shown beside the name on screen,
  never printed; the laptop (`POST /api/ingest/buyers`) gets the flag and counts, no note
  and no money.
- **Deleting a recording's laptop data** (`services/recordings.py`, owner only,
  `shows.delete`; `GET`/`DELETE /api/shows/:id/laptop-data`, the show page's "Delete
  show…"). A show with no chat and no laptop sales that holds nothing else (no sale, order or
  Review question) is deleted outright (`_delete_empty`, audited `show.deleted`); its key is
  kept, and a deleted made show is not made again until its Whatnot show has an order
  (`sync._deleted_and_unsold`). One holding only Whatnot's sales is refused. Removes only what the laptop collected: chat, parsed lines, sales only
  its chat vouches for (`event_id` set, no `external_order_id`), their orders and Review
  questions. Never Whatnot's own data: its shows, orders, payments, shipments, ledger,
  giveaway products, and any sale tied to a Whatnot order (it only loses its line); a show
  that keeps such data stays as "made". A win another laptop's recording surely also saw
  (same buyer and lot, a host/player line with no sale) MOVES there with its stock; a
  looser match or an open copy in Review blocks; a copy whose box here is being picked or
  packed waits for the packing, a shipped one just closes (never moves: no double pack).
  Other sales close through `set_sale_status` (stock back unless packed; the "take it out
  of the package" note stays). Kept sales lose their chat, so an unnamed product is named
  by hand (Javier's call, 2026-11-14: sales are tracked from Whatnot's API). Refused while chat arrived in the last 10 minutes or the show is being parsed.
  `deleted_recordings` keeps the key: ingest drops a late upload (200, `deleted: true`).
- **One show here per Whatnot show** (`services/show_merge.py`). A Whatnot show nobody
  records gets a "made" show after `UNRECORDED_GRACE`; when a laptop then records the same
  show, the made show FOLDS into the laptop's recording and is deleted: sales, Orders,
  Review questions, Whatnot lots and parcels, the AI call log, and the selling way and
  shelves in use are re-pointed (never cancelled and made again: sale ids, ledger keys and
  stock stay as they are), and a buyer's two Orders become one. On its own
  (`show_merge.fold_made`, retried at every read of Whatnot's shows by
  `sync.link_recordings`) only MADE shows fold, and only into a recording whose own page
  address names the show. Everything else is the owner's "Merge into one show" on the show
  page (`shows.merge`, preview + confirm, audited `show.merged` as the owner): a recording
  tied by the clock alone (it may be re-decided), one a person matched ("Match" never
  merges), one whose laptop data was deleted. Nothing sweeps old shows: a split already on
  production stays until the owner merges it. Refused (nothing changes) while a buyer's box
  is being picked, packed or shipped in one half and has items in the other. Only a show
  with no laptop chat is folded: two laptops that both recorded separately stay two recordings
  (no split card), but see "Two laptops, one show". While a Whatnot show has several app shows, `sync.recordings_of` orders
  them: a recording that is the show's for good (`sync.is_sure`: matched by a person or by
  its address), then the made show, then a recording tied by the clock, then the oldest;
  never by sales count. Its first is where new order sales, Whatnot's lots and giveaways
  go, and only it counts and prints Whatnot's giveaways. Whatnot's apply re-reads the shows
  after taking their parse locks and starts again (`ShowsChanged`) if a fold moved them.
- **Two laptops, one show** (`services/joins.py`, tables `recording_joins`, `chat_copies`,
  Soto's ask 2026-12-12). A laptop whose new recording names the same Whatnot stream
  (`/live/<id>`) as a show another laptop is recording now (chat within `LIVE_WITHIN`, begun
  within 12 h, no line of this laptop's in it) JOINS that show: its key is kept in
  `recording_joins` and its lines go to the show under the show's own key (split parts,
  routing and deletes as for the first laptop). A line both laptops caught is stored once: same
  source, sender and words from a DIFFERENT laptop within `COPY_WINDOW` (10 s chat, 20 s
  player) is a copy (`chat_copies`, at most one per line per laptop); a laptop's own repeats
  are never copies. A laptop starting again on its own show is a new recording, as before.
  `show_split.current` and `/api/ingest/shows/<key>` follow a join; deleting a show's laptop
  data records every joined key too (`recordings.delete_laptop_data`), and an owner's merge
  re-points the joins. Two laptops' clocks are still judged per laptop (`sale_chat.clocks`).
- **Colours** (Soto's call 2026-12-12: "wireless headphone, 10 pink, 15 black"). A product in
  several colours is one product with a SKU per colour (`Sku.name` is the colour; the
  Products page's "Add variant"), each with its own stock. A shelf spot holds any one of its
  SKUs and means the product. The colour is chosen per win: a winner's pick line naming one
  spot may name exactly one of that product's colours as whole words ("D2 pink", "d2 light
  blue": `shelves.colour_said`), and that SKU is the pick. Otherwise the pick keeps the
  product with `colourOpen` and its `colours`, is held `colour` (never auto-assigned;
  `apply_proposal` is refused) and Review shows the colours as buttons. Never guess a
  colour: two colours, or a colour on a line with two spots, stay open.
- **The Shows list** hides a show with no chat and no sale that started over 12 hours ago
  (`empty` on `GET /api/shows`; "Show them" brings them back). A show made from Whatnot's
  orders with sales is never hidden. Every chat view (the Messages tab, a win's chat, Review)
  marks in light green a line where a buyer picked a spot: any viewer's line naming exactly
  one shelf spot ("I pick A24", `web/src/lib/shelves.ts::picksASpot`, never a host or platform
  line), plus on the Messages tab the server's picks (`shelves.picked_lines`, `GET
  /api/shows/:id/messages/picks`). Display only: it names, holds or moves nothing.
- **Numbers.** Dashboard tiles and the Excel sheets both read
  `services/dashboard.py`; add a metric there, never inline in a route or
  the workbook builder. The gifts tile counts Whatnot's giveaway orders for a
  show linked to Whatnot, else the host/platform chat lines. The dashboard's
  money, Shows revenue and top buyers are Whatnot's for roles with
  `reports.view` when the shop has a working connection
  (`dashboard.whatnot_money`, `GET /api/dashboard/whatnot?days=7|30|90`): paid orders
  split by new and returning customers (`_customers`: returning = a paid order from
  the same Whatnot account before the period; the app only holds orders since the
  connection, said as `knownSince`), no failed payments (Javier's call 2026-11-14: neither
  their dollars nor their count is on the dashboard), the discounts
  Whatnot took off (`discountCents`) and the cancelled orders, so Sales lines up with
  Whatnot's own "Gross Sales" (before discounts and cancellations: `grossCents`, words in
  `labels.salesLineUpWords`), net
  from the ledger only (`results.nets_by_show` = `figures` per show), top buyers by
  Whatnot account. The packing role, the show pages, the live band and the Excel
  sheet keep the app's own counts. Reports are built synchronously with openpyxl
  (`services/reports.py`); move them to a job if a shop outgrows that.
- **The show score** (`services/show_score.py`, `GET /api/shows/<id>/score`, `/api/shows/scores`
  for the newest 30 that sold; Soto's ask 2026-12-27): of a show's standing wins, how many the
  app read right with nobody correcting it. Derived on every read, never stored, no money. Every
  win is in exactly one group (`auto`, `confirmed`: a person accepted the product suggested,
  `byHand`, `waiting`, `leftUnnamed`); paid Whatnot orders with no sale here are `missed`, None
  (never 0) until the orders were read in full after the end and applied. While it is None
  the percent is only of the wins recorded here and both screens say so. No percent while the
  show is on (or never aired on Whatnot). A person's decision is a Review item with `resolved_by_id` or a product change in
  the audit log: a new way for a person to correct a win must leave one of those, and a new
  Review reason that is only news for the packer goes in `_NOT_ABOUT_THE_READING`. Stock a count
  corrected is told beside the score, never in it. "Clean" is what stage 10 of the plan waits for.
- **Discounts.** Whatnot states an order's price AFTER the discount the buyer used, a win
  line's may be before it. `pipeline.same_win(..., discount_a/discount_b=unit_discount(...))`
  accepts a price gap only when the order's own discount explains it (one item: exactly its
  discount per unit; several items: anywhere up to the whole discount, only to tell whether
  two lines are one win; never a higher order price) and ranks an exact price above a
  discounted one. A matched sale's price is NEVER rewritten (a second laptop's copy and a
  decline are looked up by the price the player showed). Reconcile keeps quiet about a price
  gap only for an order of ONE item whose discount explains it; with several items the gap
  opens the usual price review. A sale an order made carries the discounted price, so the
  lookups that read a banner's price (`_declined_win`, `_same_win_elsewhere`) fall back to
  `pipeline.priced_before_discount` (one-item orders only). An order is one per buyer per
  show whatever the case of the name (`orders.attach`). A win added to an order that already
  shipped opens a `won_after_shipping` note.
- **Settled wins, and the owner's calls of 2026-11-19.**
  - **Settled wins.** A paid win on a Whatnot listing a person marked "Not one of ours",
    whose "which product" question a person ignored, is settled
    (`orders.settled_unnamed_sales`, derived on every read, never stored). It holds no order
    open, holds no stock, is never on the pick list or in "to pick", and its slip is ready.
    Its money counts in Paid revenue. Once it has left in its buyer's parcel
    (`orders._left_in_parcel`) it stays settled: linking the listing never asks about it or
    names it again. Cancelled or declined on Whatnot after picking began, it opens the same
    "take it out of the package" note as a named item (nothing goes back on the shelf).
    Deleting a laptop recording keeps the person's Ignore of a win that stays
    (`recordings._kept_decision`). A person cannot cancel a paid win that is waiting to be
    named, and neither can the AI (`refuse_cancelling`).
  - **A decline lands only on the same lot** (`pipeline._declined_win`, `_same_lot`: same
    title, lot number aside; two different lot numbers never match; a discounted match only
    inside the win window) and never on a sale whose own Whatnot order is paid; one settled
    and one open sale of the lot is put to a person. A failed order and a later paid one are
    one retried win when their prices agree after each order's own discount
    (`whatnot/orders._retry_key`); an exact price is the surer pair and two listings never
    pair.
  - **A win's money is what Whatnot charged** (`dashboard.charged()`): its line in the Whatnot
    order it is tied to (`external_order_id` and the line's `sale_id`), after any discount,
    else quantity x its own price. Tiles, the Revenue and Customers sheets, the Buyers page
    and top buyers all use it, the same whichever arrived first. Never rewrite
    `Sale.price_cents` to make figures agree, and never sum `price_cents x quantity` inline:
    use `_rev` / `charged()` / `charged_cents()`. The workbook's per-line Price columns and an
    order's total on the Orders page still show the player's price.
  - **The dashboard's Whatnot card**: Sales is the paid orders' item subtotals; the shipping
    buyers paid on those same orders and "Sales with shipping" are shown beside it and never
    added into Sales (no giveaway's shipping, no tax). The Gifts tile and the Excel sheet use
    Whatnot's giveaway count, 0 included, once the show's orders were read in full after it
    ended; the chat's count only before that.
  - **"CHOOSE ANY…" always waits for the winner**, in either selling mode
    (`rules.is_choice_title`): neither the listing's link nor its SKU code names a product
    (`catalog.resolver`, `pipeline.name_from_listing`, `create_sale_from_order`), and "Always
    use this product for this listing" is refused for it. Only a winner's-pick show reads the
    pick from chat (`picks.run`); in a listing show a person names it.
  - **Labels.** Opening a label's PDF marks it printed; "Not printed" on its row
    (`POST /api/shipping/shipments/:id/not-printed`, `orders.fulfill`, a conditional UPDATE,
    audited) puts it back with the labels to print. Once a show was read in full after it
    ended, a buyer with a PAID item in no parcel on Whatnot is `no_parcel` (computed, never
    stored): the Shipping page lists them apart and says to make the parcel in Seller Hub,
    then Read again. The app never makes parcels and never labels that buyer. An item counts
    as in a parcel only when that parcel ships (`shipping._ships`, read by both `_view` and
    `_state`): an item only in a parcel Whatnot cancelled (also "tracking stuck") is in none,
    so no label for the buyer's open parcel and no auto "shipped" from their other one. A
    cancelled parcel never takes an item from one that ships while Whatnot still lists it
    there (`_held_by_a_parcel_that_ships` asks Whatnot; the stored pointer is not proof), and
    `_mend` reads the other parcel again for rows already stranded (a labelled one only
    takes back what is still stranded, moving its existing lot, `_take_back`; at most
    `MAX_MENDS` calls a read; a Whatnot error there ends the mending, never the read).
  - **Older-orders backfill** (`whatnot/backfill.py`): the end of Whatnot's list counts as the
    floor only after `STOP_AFTER` older orders in a row or two reads ending on the same order;
    a few old orders before an end never finish a run.
- **Whose show (channel).** When a show ends, Whatnot moves a viewer to another seller's
  show in the same tab (Javier, 2026-11-19). `extension/src/capture/channel.ts` reads the
  seller's name off the page: the `/user/<handle>` address, else the small `CHANNEL_SOURCES`
  table, which is NOT verified on whatnot.com (change only that table once checked). A
  recording's channel is fixed only by the host's choice: the page where they click a chat
  line after Start or Pick chat, or the address they started at. A name read later is never
  adopted, by the panel or by the laptop's store. A different readable name pauses capture
  and keeps nothing of that show; on a recording with no channel, any name that shows up is
  a doubt: capture pauses and the panel asks the host to press Pick chat. Each line carries
  the channel read when it was captured; the uploader sends one batch per show and channel
  (`show.channel`, optional, so old builds are accepted). `services/ingest.py` keeps it on
  `shows.channel` (first one wins) and refuses the whole batch (422, in words) when it
  is none of the shop's connected Whatnot accounts' usernames, case aside
  (`ingest.shop_channels`, a set): nothing is stored, the lines
  are counted in `devices.other_channel_lines`, and another seller's name is never stored or
  logged. Every doubt reads as "not read", never as another channel. Deploy the API before
  an extension that sends a new field, and roll them back together: against an older API
  the uploader resends a batch once without `show.channel` only on that API's own
  unknown-field 400 (`refusedUnknownShowField`), never on a 422, and that older API cannot
  check the channel (`shared/README.md`).
- **When a show is over** is decided only in `services/whatnot/showend.py` (`ending`,
  `end_of`, `is_over`, `on_air`, `ended_within`). Never compare Whatnot's status or
  `ended_at` yourself. Whatnot's own end time wins and is never written over. Otherwise a
  show is over 12 hours after it began (`started_at`, else when the app saw it go live,
  `live_seen_at`, never an older schedule), or sooner on a show laptop's moved-on word
  (`shows.moved_on_at`, the server's time). While Whatnot still calls the show live or
  paused, that word counts only with proof: every order read at least 30 minutes after the
  move and none placed after it (an undated order counts from `first_stored_at`). A show
  over by the app's rule that Whatnot still calls live keeps its orders read at every timer
  pass, whatever the webhooks do (`showend.still_read`); if it sells again it goes back on
  air, and labels, picks and "every order read" wait again. Nothing done while it looked
  over is undone (a label, a pick, a sale that gave way), so keep anything irreversible
  behind `end_of`. **An apply more than three days after a show's end** (whoever ended it:
  `whatnot/orders._ended_long_ago`, `GIVE_WAY_WITHIN`) never makes a sale give way by
  itself, a person's Apply included: the win keeps its "no order on Whatnot" item, no stock
  moves, and a person decides. That keeps the 12-hour rule, an end time Whatnot fills in
  late, and a first full read of an old show from cancelling paid sales days afterwards.
- **One recording, two shows** (`services/show_split.py`). The laptop keeps one key from
  Start to "Clear this show", so one recording can run through two of the shop's shows.
  Only at a read of Whatnot's shows (`sync.sync_shows`, the shows webhook), never inside an
  order apply, a recording with chat in the last 2 days is split when it holds sure wins of
  two shows, each said while that show alone was on air. The split falls at the longest
  quiet stretch of its own chat between them, and the later part becomes its own show by
  re-pointing (chat, sales, per-buyer Orders, Review questions, lots, parcels), never
  cancel-and-recreate: no stock moves. What Whatnot's orders told a person with no sale or
  line to follow goes to the half whose Whatnot show it is about, as it was (open, dismissed
  or resolved), so that show's next apply never asks twice
  (`show_split._move_whatnot_questions`, before the re-tie and the made-show fold). Both halves get `whatnot_link` "split" (never
  re-tied by the clock). Ingest routes each later line by capture time and never stores a
  client id either half already holds. A box being picked, packed or shipped with a win
  from the later show blocks the split (one Review item). Never split: a recording a person
  matched, a made show, or one whose own address names the later show.
- **Query cost.** A page or job must not cost a statement per row: eager-load what the
  serializer reads (`selectinload`), and batch-load what a loop reads
  (`reconcile.load_sales`) instead of `session.get` per row. `tests/test_query_counts.py`
  and `tests/test_whatnot_efficiency.py` pin the counts (a few rows vs many); add a case
  for a new list page. Applying Whatnot's orders re-plans the whole show each run on
  purpose (retries, one win per auction and uncovered sales need every order); keep each
  run's statements constant instead. In the SPA, an action refreshes the keys it changes
  (`web/src/lib/invalidate.ts`), never a bare `invalidateQueries()`. A page opened is read
  again (laptops and Whatnot change data outside the tab: never give queries a staleTime
  that skips that); coming back to the window re-reads only data older than 15 s, and a
  4xx is never retried (`main.tsx`).
- **AI** only proposes. Providers implement `ai/base.py::AiProvider` and are
  chosen by `AI_PROVIDER` (`claude` via the official `anthropic` SDK with
  `output_config.format` structured output, `jev`, `fake` for tests). What may
  be applied without a person is only `ai/policy.py`; applied changes go
  through `supervisor.apply_proposal()` → the same pipeline/inventory
  functions as a human action, actor `ai`, audited. Never call a provider
  outside `supervisor.ask()` (it logs `ai_calls`). Tests use `FakeProvider`;
  no test may reach a real vendor.
- **Footer and legal pages** (`web/src/components/Footer.tsx`, `pages/Legal.tsx`:
  `/terms` and `/privacy`, open to everyone). The footer closes every page and is
  never printed. It says Sales Ops is *built to follow* Whatnot's policies and may
  change with them; never word that as a guarantee or as Whatnot's endorsement.
  Privacy lists what is really stored and who really receives it: change it, and
  `LEGAL_UPDATED` in `lib/legal.ts`, in the same PR that starts storing a new kind of
  data or sends data to a new service. The wording is a plain-language draft, not
  reviewed by a lawyer.
- **Licence.** Proprietary (`LICENSE.md`): the shop owns its data, SotoDev owns
  the software. Its promises are product rules: no client data in the repo
  (fixtures stay synthetic; `claude-reports/` is gitignored), no Client Data to
  an AI provider or tool not listed in §7.2/§7.4, and a new service that receives
  Client Data is a subprocessor (update §7.4, keep "Who else handles it" on the
  Privacy page saying the same, and tell Javier). After changing a runtime
  dependency of `web/` or `extension/`, run `make licenses` (`make lint` and CI
  fail while `THIRD_PARTY_LICENSES.txt` is out of date) and update
  `NOTICE.md`; keep the copyright banners in `web/vite.config.ts` and
  `extension/build.mjs`.
- **Licence acceptance** (`services/licence.py`, `licence_acceptances`): the shop's
  click-to-accept record (§2.2): version, who, when (UTC), client address, once per
  shop per version, written with a conditional INSERT and audited. Sign-up refuses
  without the box ticked; a shop with no record for the current version asks its
  owners (never staff, never the IT support account) with a banner until one accepts
  (`POST /api/auth/licence`, the version the page showed). Publishing a new
  `LICENSE.md` version means changing `LICENCE_VERSION` beside it (a test keeps them
  equal); every shop is then asked again. People read the terms at `/license`
  (`pages/LicenceTerms.tsx` draws the served `LICENSE.md` with `components/Markdown.tsx`,
  as text, never HTML): keep the file to the Markdown `lib/markdown.ts` knows, or the
  sign-up browser test fails. The Privacy page lists this record.
- Commits only when asked, on a feature branch; stage by path.

## Commands

```bash
make install      # api venv + web npm install
make db-create    # local whatnot_ops + whatnot_ops_test
make api          # Flask :5050 (debug; 5000 is macOS AirPlay)
make web          # Vite :5174, proxies /api → :5050
make check        # ruff + pytest, eslint + tsc + vitest
make e2e          # build web, serve via Flask :5055, Playwright
```
