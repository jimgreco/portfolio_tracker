# Threat model: Portfolio

Draft from `CLAUDE.md`. Jim owns the "accepted" list; correct it.

## What is worth protecting

1. Plaid access tokens for brokerages, banks and card issuers. Fernet-encrypted at rest.
2. The full picture of the owner's net worth, holdings and account history.
3. The CellarTracker account password, which travels inside the export URL.
4. The weekly-summary token (SHA-256 stored), which also authorizes the value-writing routines.
5. The iPhone app's bearer token, and the last figures it keeps on the phone.

## Trust boundaries

- **Signed-in owner (Google):** full access, on the website or in the iPhone app. Every request checks the email against `ALLOWED_EMAILS`.
- **Routines holding the weekly-summary token:** read `/api/weekly-summary`; write today's value for a home, watch or vehicle only when the matching `*_VALUES_WRITE=true` flag is set. Otherwise those routes are a 404.
- **Third-party data:** Plaid responses, Yahoo closes and quotes, and the CellarTracker export are inputs to arithmetic only.

## Threats we defend against

- Cross-site writes: every mutating `/api/*` call must send `X-Portfolio: 1`.
- An intercepted iPhone sign-in: the app uses the site's own Google sign-in with a one-time verifier (as in PKCE). The code that returns to the app lasts two minutes and is useless without the verifier.
- Someone holding the phone: Face ID or the passcode locks the app whenever it is left, and balances are covered in the app switcher. The token is in the Keychain, on this device only, readable only while unlocked. Cached figures use complete file protection and are removed on sign-out.
- A leaked routine token rewriting history: it can set only today's value, only for the three manual asset kinds, and a move over 20% (15% for vehicles) is refused. Nothing else may be made writable by that token.
- Secrets in logs: never log Plaid tokens, and never put the CellarTracker export URL in an error or log line.
- A routine or price feed returning nonsense: the percentage caps are the guard. Keep them.
- `LOCAL_DEV=true` in production. It skips sign-in and runs migrations.
- The app's test switches in a release: `-PortfolioLocalDev` and `-PortfolioSkipLock` are compiled into debug builds only.
- Surprise Plaid billing or scope: `/investments/*` is called only for items that have or consented to Investments.

## Accepted, by decision

- The repository is public; the data model and endpoint shapes are not secret.
- A single uvicorn worker runs the scheduler; availability is best effort.
- Index closes come from Yahoo's keyless chart endpoint with no integrity check beyond plausibility.

### Known limits, for Jim to accept or change

- App tokens last 90 days, renew while in use, and are signed rather than stored, so one phone cannot be signed out from the server. Removing the email from `ALLOWED_EMAILS` or changing `SECRET_KEY` ends access everywhere.
- On an iPhone with no passcode the app opens unlocked, with a message asking for one.

## Rules for changes

- Schema changes go in `db/NNN_name.sql` and grant the runtime role there. The server never runs migrations in production.
- New endpoints for routines reuse the pattern: own flag, 404 when off, bounded effect.
- A merge to `main` releases; treat every merge as a production change.
