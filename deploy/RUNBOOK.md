# Turning on Portfolio

Host steps for the first release. Nothing here prints a secret; keep it that way.
App key `portfolio`, repo `jimgreco/portfolio_tracker`, database `portfolio`,
service `portfolio` (profile `portfolio`, port 8793), URL
`https://portfolio.jim-greco.com`.

## 1. Plaid and Google (owner, in their dashboards)

1. Plaid dashboard (the same Plaid account Spending uses): make sure the
   **Investments** product is enabled for production. Add
   `https://portfolio.jim-greco.com/` to **Allowed redirect URIs** (OAuth
   institutions such as Fidelity, Schwab and Vanguard need it).
2. Google Cloud console (the project the other apps use): a **Web** OAuth
   client, or an existing one, with redirect URI
   `https://portfolio.jim-greco.com/auth/google/callback`.

## 2. Database (shared_db)

```bash
umask 077
MIGRATOR_PW=$(openssl rand -hex 24); RUNTIME_PW=$(openssl rand -hex 24)
docker exec -i shared_db psql -U admin -v ON_ERROR_STOP=1 \
  -v migrator_pw="$MIGRATOR_PW" -v runtime_pw="$RUNTIME_PW" < provision.sql
```

Migrations (now and for every later `webapp/db/NNN_*.sql`), with the migrator
allowed to log in only while they run:

```bash
docker exec shared_db psql -U admin -c "ALTER ROLE portfolio_migrator LOGIN"
docker run --rm --network deploy_default -e MIGRATION_ROLE=portfolio_owner \
  -e MIGRATION_DATABASE_URL="postgresql://portfolio_migrator:$MIGRATOR_PW@shared_db:5432/portfolio" \
  ghcr.io/jimgreco/portfolio_tracker:<sha> python migrate.py
docker exec shared_db psql -U admin -c "ALTER ROLE portfolio_migrator NOLOGIN"
```

Until the migrations have run, `/health` answers 503 and a release does not finish.

## 3. Runtime environment (`~/deploy/portfolio.env`, mode 600)

```
DATABASE_URL=postgresql://portfolio_runtime:<RUNTIME_PW>@shared_db:5432/portfolio
APP_URL=https://portfolio.jim-greco.com
SECRET_KEY=<openssl rand -hex 32>
ALLOWED_EMAILS=<your Google email>
GOOGLE_CLIENT_ID=<web client id>
GOOGLE_CLIENT_SECRET=<web client secret>
PLAID_CLIENT_ID=<same as Spending>
PLAID_SECRET=<same as Spending, production>
PLAID_ENV=production
PLAID_TOKEN_KEY=<python3 -c 'import base64,os;print(base64.urlsafe_b64encode(os.urandom(32)).decode())'>
PLAID_REDIRECT_URI=https://portfolio.jim-greco.com/
```

Google and Plaid credentials are Spending's (copied from `~/deploy/.env` on the
host); the Google client needs this app's redirect URI added (step 1).

**Copy `PLAID_TOKEN_KEY` into your password manager.** The database (and so
every backup) holds Plaid access tokens only encrypted with it; without it,
each institution has to be linked again. Use a new key, not Spending's.

The migrator password is not kept: to run a later migration, set a new one
(`ALTER ROLE portfolio_migrator PASSWORD ...`) for that run.

## 4. Service, proxy, first start

1. Merge the consolidated-deploy PR that adds the `portfolio` service
   (profile `portfolio`, overlay `~/deploy/portfolio.compose.yml`).
2. DNS (Cloudflare): an A record for `portfolio.jim-greco.com` to the host.
   Nginx Proxy Manager: a proxy host `portfolio.jim-greco.com` → `portfolio:8793`
   (http), with a Let's Encrypt certificate and Force SSL, like journal's.
3. Start once by hand (the release engine only replaces running services):
   `PORTFOLIO_IMAGE=ghcr.io/jimgreco/portfolio_tracker:<sha> docker-compose -f docker-compose.yml -f portfolio.compose.yml --profile portfolio up -d --no-deps portfolio`
4. `curl -s https://portfolio.jim-greco.com/health` → `{"ok":true,"db":true,…}`.
5. Sign in, open **Connections**, link each brokerage.

## 5. Backups

Per the app standard: install `backup-pilot-portfolio.{service,timer}`, widen
the two IAM policies to the `portfolio/` prefix, run the backup and restore
test once by hand, then run the freshness workflow.

## 6. Weekly review (optional)

`GET /api/weekly-summary?week=<Monday>` gives the weekly-review routine one
week of net worth: where it ended, the change split into deposits, accounts
added or closed and market movement, the biggest movers, and how far the
figures can be trusted (manual accounts with no recent value, linked accounts
that stopped syncing, connections that need attention). The contract is in
`jimgreco/weekly-review` `docs/weekly-summary-contract.md`; the steps below
mirror its `deploy/RUNBOOK.md` §1 and §3.

1. On the Mac, make a token and its hash, as for the other apps:

   ```bash
   mkdir -p ~/.weekly-review-tokens && cd ~/.weekly-review-tokens && umask 077
   openssl rand -base64 32 | tr -d '=+/' | cut -c1-40 > portfolio.token
   printf %s "$(cat portfolio.token)" | shasum -a 256 | cut -d' ' -f1 > portfolio.sha256
   ```

2. Add to `~/deploy/portfolio.env` on the host, then recreate only the
   `portfolio` service with its recorded Compose files (a configuration change
   of its own, not part of a release):

   ```
   WEEKLY_SUMMARY_TOKEN_SHA256=<contents of portfolio.sha256>
   WEEKLY_SUMMARY_EMAIL=<the Google email you sign in with>
   ```

   Until both are set the route is a 404. The token opens this one read-only
   route and nothing else (unless §7, §9 or §10 is turned on); a signed-in
   session does not open it.
3. Check from the Mac: the first prints `404`, the second a JSON envelope with
   `"app":"portfolio"`.

   ```bash
   curl -s -o /dev/null -w '%{http_code}\n' "https://portfolio.jim-greco.com/api/weekly-summary?week=2026-12-07"
   curl -s -H "Authorization: Bearer $(cat ~/.weekly-review-tokens/portfolio.token)" "https://portfolio.jim-greco.com/api/weekly-summary?week=2026-12-07" | head -c 300; echo
   ```

4. Give the routine's cloud environment the host and the token
   (weekly-review `deploy/RUNBOOK.md` §8).

## 7. Home values (optional)

A monthly Claude routine (weekly-review `routine/HOME_VALUES.md`) looks up each
home's estimate on Zillow and records it here, so the largest manual values do
not go stale.

- `GET /api/home-values` lists the homes it may revalue: open manual assets in
  the **Real estate** category whose value is entered directly. Each is looked
  up by the `Address:` line in the account's notes, or by the account's name
  when there is none, so give each home one or the other.
- `POST /api/home-values/<id>` with `{"value": N}` records today's value. It is
  refused when the value is more than 20% from the last one (enter those in the
  app), for anything that is not such a home, and for a home with no value yet.

Both use the weekly-summary token (§6) and are a 404 unless this is also set in
`~/deploy/portfolio.env`:

```
HOME_VALUES_WRITE=true
```

Recreate the `portfolio` service after adding it. This is the one write this
variable lets the summary token make (§9 and §10 have their own); with none of
them set the token stays read-only. To stop the routine's writes, remove the
variable and recreate the service.

## 8. Wine cellar from CellarTracker (optional)

A manual asset account can take its value from CellarTracker once a month
(the first check of each calendar month): the
sum of CellarTracker's valuations for the bottles in the cellar, from the
account's CSV export (`xlquery.asp`, `Table=Inventory`). A bottle without a
valuation counts at its purchase price. History before the link is kept.

1. Add the CellarTracker sign-in to `~/deploy/portfolio.env`. It is the same
   one weekly-review uses, so copy it from `weekly-review.env` without
   printing it, then recreate only the `portfolio` service:

   ```bash
   cd ~/deploy && umask 077
   grep -E '^CELLARTRACKER_(USER|PASSWORD)=' weekly-review.env >> portfolio.env
   grep -c '^CELLARTRACKER_' portfolio.env   # 2
   ```

   Optionally add `CELLARTRACKER_EMAIL=<the Google email you sign in with>`
   so only your accounts can be linked.
2. In the app, open the wine cellar account and press **Value from
   CellarTracker**. It downloads today's value straight away and adds a
   `Value: CellarTracker` line to the account's notes; remove that line to
   stop. **Sync from CellarTracker** downloads again (at most every 5 minutes).
3. A failed download leaves the last value in place and shows the reason on
   the account page (`unexpected export (check the CellarTracker login)` means
   the handle or password is wrong); `docker logs portfolio` has a
   `[cellartracker]` line for each attempt. Failures are retried after 6 hours.
   An export that lists no bottles is not recorded over a cellar that had value.

After changing the CellarTracker password, update it in both env files.

## 9. Watch values (optional)

A monthly Claude routine (weekly-review `routine/WATCH_VALUES.md`) looks up each
watch's current secondary-market price and records it here.

- Enter each watch once in the app as a holding of a manual account (category
  **Collectibles** suits), with its **Brand** and **Reference** (e.g. Rolex,
  126610LN), a quantity and a first price. The routine never sets a first price.
- `GET /api/watch-values` lists those watches: one row per watch, with its brand,
  reference, quantity, last price and the day it was priced.
- A watch can instead be its own manual account (valued directly, not by
  holdings) whose name or notes name the brand and model, e.g. notes
  `Rolex Submariner No-Date 124060`. These are listed under `accounts` with their
  notes, and `POST /api/watch-values/accounts/<id>` with `{"value": N}` records
  today's value under the same rules.
- `POST /api/watch-values/<security_id>` with `{"price": N}` records today's price
  for one watch, and every holding of it revalues. It is refused when the price is
  more than 20% from the last one (enter those in the app), for anything that is
  not such a watch, and for a watch with no price yet.

Both use the weekly-summary token (§6) and are a 404 unless this is also set in
`~/deploy/portfolio.env`:

```
WATCH_VALUES_WRITE=true
```

Recreate the `portfolio` service after adding it. Migration `003_watches.sql`
must be applied (§2) before the release that needs it. To stop the
routine's writes, remove the variable and recreate the service.

## 10. Vehicle values (optional)

A monthly Claude routine (weekly-review `routine/VEHICLE_VALUES.md`) looks up each
vehicle's current private-party value and records it here.

- Enter each vehicle once in the app as a manual asset account in the
  **Vehicles** category, valued directly, with a first value. The routine never
  sets a first value. Give it these lines in its notes, in any order (without a
  `Vehicle:` line the account name is used):

  ```
  Vehicle: 2021 BMW X3 xDrive30i
  Mileage: 26000 on 2026-12-13, 10000 a year
  Condition: Good
  ZIP: 10016
  ```

  The mileage reading's date and yearly miles are optional; with both, the list
  carries an estimate of today's mileage so the reading need not be updated
  every month.
- `GET /api/vehicle-values` lists those vehicles with the parsed details, last
  value and the day it was valued.
- `POST /api/vehicle-values/<id>` with `{"value": N}` records today's value. It
  is refused when the value is more than 15% from the last one (enter those in
  the app), for anything that is not such a vehicle, and for a vehicle with no
  value yet.

Both use the weekly-summary token (§6) and are a 404 unless this is also set in
`~/deploy/portfolio.env`:

```
VEHICLE_VALUES_WRITE=true
```

Recreate the `portfolio` service after adding it. No migration is needed. To stop
the routine's writes, remove the variable and recreate the service.
