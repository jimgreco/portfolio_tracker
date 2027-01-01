# Portfolio — CLAUDE.md

Investment and net worth tracker. FastAPI + PostgreSQL + one static page
(`webapp/index.html`, Chart.js from a CDN). Follows the shared app standard
(`~/code/deploy/docs/APP_STANDARD.md`): app key `portfolio`, repo
`jimgreco/portfolio_tracker`, server and iPhone app.

## Layout

```
webapp/
  app.py            API, auth, Plaid sync, scheduler (one uvicorn worker)
  plaid_client.py   Plaid HTTP calls and row mapping; no database access
  prices.py         daily closes for index-tracking tickers, latest quotes; no database access
  cellartracker.py  CellarTracker export: the wine cellar's value; no database access
  history.py        pure history math (carry-forward, resampling, flows)
  migrate.py        applies db/NNN_*.sql; never run by the server in production
  db/               migrations, applied once each, in order
  index.html        the whole UI (hash routes: #/, #/networth, #/accounts,
                    #/accounts/:id, #/assets, #/assets/:id, #/activity,
                    #/connections)
  seed_demo.py      LOCAL_DEV only: two years of simulated data through the real sync code
  tests/            unittest; API tests need PORTFOLIO_TEST_DATABASE_URL
ios/                SwiftUI iPhone app (ios/README.md); a client of the same API
deploy/             provision.sql and RUNBOOK.md for the host
```

## Page styles

- Colors are CSS tokens on `:root` (light and dark). The navy `.hero` panel, one
  per page, holds the headline number and its chart; it is dark in both schemes
  and redefines the tokens, so chart code inside it must read them with
  `css(name, el)`.
- Below 700px the nav is a bottom tab bar, `.wide` table cells are hidden and
  `.narrow` lines inside the remaining cells replace them. Give any new table
  both.
- Rankings use `barList()` (HTML with written values); Chart.js is for history.

## Data model

- `account_values(account_id, day, value)` is the history. Values carry
  forward between observations; an account counts 0 before its first value and
  after `closed_on`. Liabilities count negative. Manual values can be added
  for any past day (backfill from statements).
- A sync (hourly, `PLAID_SYNC_HOURS`) dates an account's value by the day its
  holdings' prices are from (`institution_price_as_of`, usually the last close;
  today when Plaid gives none or one over a week old), never before a day
  already synced. Banks and cards are dated today.
- Live quotes (`LIVE_QUOTES`, on by default): every `QUOTE_MINUTES` while the
  market is open, `refresh_quotes` reads Yahoo's latest price for each stock,
  ETF and fund ticker in a linked account and `apply_quotes` reprices those
  holdings (and manual holdings with the same ticker). A linked account's
  value moves by what its repriced holdings gained, written on the quote's day
  with source `holdings`: an estimate that the next sync deletes and writes
  again from Plaid's own figures. Quotes live in memory only. A quote older
  than the holding's price, or over 25% from it, is left out. Sync and the
  quote pass hold `_values_lock`. `prices` in `/api/summary` and
  `/api/accounts/:id` says when the linked holdings were priced.
- `holdings` is current positions; `holding_values` snapshots an account's
  whole position list on each sync or edit day. A position missing from a later
  snapshot was sold (0); positions are never carried forward one by one.
- Asset class history splits each account's value by its latest snapshot mix.
- `investment_transactions.amount` uses Plaid's sign: positive = cash out.
  Deposits and withdrawals (cash/transfer subtypes) feed "What moved it".
- Every gain or change figure (dashboard chips, net worth points and range,
  flows, accounts and assets pages, weekly summary) leaves out accounts added
  or closed: an account added in the period counts from its value when added,
  one closed counts to its value when closed (`history.account_moves`,
  `real_change`). Positions bought or sold in a period do the same
  (`snapshot_moves`). Net worth totals still include every open account.
- Manual holdings with a ticker follow the latest close of a linked security
  with the same ticker.
- A manual holding may name a watch by `brand` and `reference` (both or
  neither); the monthly watch routine reprices it per watch through
  `record_manual_price`, with `price_source = 'watch-market'`.
- Disconnecting an institution keeps its accounts, closed as of yesterday.
- An account has free-text `owner` and `custodian` (both may be blank, any
  source). Where an account is named on the page or in the app it reads
  "<owner> <custodian> <name>" (`acctLabel`, `Account.label`), and account
  lists are ordered by type, owner, custodian, name (`acctOrder`,
  `Account.inOrder`).
- Index tracking: a manual account valued directly (no holdings) may set
  `track_ticker` and `track_ref_date` (NULL: its latest value's day; a newer
  recorded value clears it). From the latest recorded value's day on,
  `load_observations` estimates it daily as value x close(day) / close(ref),
  so net worth, flows and the weekly summary all use the estimate; pass
  `estimate=False` for recorded values only. Closes live in `index_prices`
  (dividend-adjusted, from Yahoo's keyless chart endpoint in `prices.py`),
  refreshed every 6 hours and fetched at once when a ticker is set.
- One kind of Plaid connection covers brokerages, banks and card issuers:
  Link requires Transactions (the widest base; Link lists only institutions and
  accounts supporting every required product) and has Investments as an
  additional consented product. Sync reads `/accounts/get` for every item and
  calls `/investments/*` only for items with investment accounts that have or
  consented to Investments: the first such call adds and bills the product.
  Card and loan balances need no Liabilities.

## Running locally

```bash
createdb portfolio            # any Postgres
cd webapp
LOCAL_DEV=true DATABASE_URL=postgresql://localhost/portfolio python seed_demo.py   # optional demo data
LOCAL_DEV=true DATABASE_URL=postgresql://localhost/portfolio python -m uvicorn app:app --reload --port 8010
```

`LOCAL_DEV=true` skips Google sign-in and runs migrations at startup. Plaid is
off unless `PLAID_CLIENT_ID`, `PLAID_SECRET` and `PLAID_TOKEN_KEY` are set
(`PLAID_ENV=sandbox` for the sandbox).

## Tests

```bash
cd webapp
PORTFOLIO_TEST_DATABASE_URL=postgresql://localhost/portfolio_test python -m unittest discover -s tests -v
```

## Rules

- Mutating `/api/*` calls must send `X-Portfolio: 1` (the page does).
- The iPhone app reads the same `/api/*` replies with a bearer token (`/auth/app/*`).
  Phones keep old builds: add fields freely, but don't rename, remove or retype one
  that `ios/Portfolio/Models.swift` decodes. A screen or rule added to one of the
  web page and the app usually belongs in both.
- Never log Plaid tokens or secrets. Tokens are Fernet-encrypted at rest.
- Schema changes: add `db/NNN_name.sql` (grant the runtime role in it), and
  update `tables.json` in consolidated-deploy in the same change when tables
  are added, dropped or renamed. Migrations are run by hand on the host
  (deploy/RUNBOOK.md) before the release that needs them.
- `GET /api/weekly-summary` is for the weekly-review routine only: its own bearer
  token (`WEEKLY_SUMMARY_TOKEN_SHA256`, bound to `WEEKLY_SUMMARY_EMAIL`), a 404
  for anything else, read-only. The token is accepted nowhere else and a session
  is not accepted there. Keep its `data` shape in step with weekly-review's
  `docs/weekly-summary-contract.md`.
- `GET /api/home-values` and `POST /api/home-values/{id}` let the monthly
  home-value routine record today's value for a manual real-estate asset. They
  take the weekly-summary token, are a 404 unless `HOME_VALUES_WRITE=true`, and
  refuse a move of more than 20%.
- `GET /api/watch-values` and `POST /api/watch-values/{security_id}` let the
  monthly watch-value routine record today's market price for a manual holding
  named by `brand` + `reference` (e.g. Rolex 126610LN). Same token, a 404 unless
  `WATCH_VALUES_WRITE=true`, and a move of more than 20% is refused. A watch
  kept as its own account (open manual asset valued directly, a watch brand in
  its name or notes, `WATCH_BRANDS`) is listed under `accounts` with its notes,
  and revalued by `POST /api/watch-values/accounts/{account_id}` `{"value"}`.
- `GET /api/vehicle-values` and `POST /api/vehicle-values/{id}` let the monthly
  vehicle-value routine record today's value for a manual Vehicles asset, priced
  by its `Vehicle:`, `Mileage:`, `Condition:` and `ZIP:` notes lines. Same token,
  a 404 unless `VEHICLE_VALUES_WRITE=true`, and a move of more than 15% is
  refused. Nothing else may be made writable by that token.
- A manual asset account with a `Value: CellarTracker` line in its notes takes
  its value from CellarTracker once a month (`cellartracker.py`, Inventory
  export, `CELLARTRACKER_USER`/`CELLARTRACKER_PASSWORD`). The export URL holds
  the password: never put it in an error or a log line.
- A merge to `main` releases. Put `[skip ci]` in the squash subject for
  changes that must not release.
