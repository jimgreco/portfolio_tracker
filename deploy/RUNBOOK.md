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
