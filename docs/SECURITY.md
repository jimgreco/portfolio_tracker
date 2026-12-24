# Threat model: Portfolio

Draft from `CLAUDE.md`. Jim owns the "accepted" list; correct it.

## What is worth protecting

1. Plaid access tokens for brokerages, banks and card issuers. Fernet-encrypted at rest.
2. The full picture of the owner's net worth, holdings and account history.
3. The CellarTracker account password, which travels inside the export URL.
4. The weekly-summary token (SHA-256 stored), which also authorizes the value-writing routines.

## Trust boundaries

- **Signed-in owner (Google):** full access.
- **Routines holding the weekly-summary token:** read `/api/weekly-summary`; write today's value for a home, watch or vehicle only when the matching `*_VALUES_WRITE=true` flag is set. Otherwise those routes are a 404.
- **Third-party data:** Plaid responses, Yahoo closes and the CellarTracker export are inputs to arithmetic only.

## Threats we defend against

- Cross-site writes: every mutating `/api/*` call must send `X-Portfolio: 1`.
- A leaked routine token rewriting history: it can set only today's value, only for the three manual asset kinds, and a move over 20% (15% for vehicles) is refused. Nothing else may be made writable by that token.
- Secrets in logs: never log Plaid tokens, and never put the CellarTracker export URL in an error or log line.
- A routine or price feed returning nonsense: the percentage caps are the guard. Keep them.
- `LOCAL_DEV=true` in production. It skips sign-in and runs migrations.
- Surprise Plaid billing or scope: `/investments/*` is called only for items that have or consented to Investments.

## Accepted, by decision

- The repository is public; the data model and endpoint shapes are not secret.
- A single uvicorn worker runs the scheduler; availability is best effort.
- Index closes come from Yahoo's keyless chart endpoint with no integrity check beyond plausibility.

## Rules for changes

- Schema changes go in `db/NNN_name.sql` and grant the runtime role there. The server never runs migrations in production.
- New endpoints for routines reuse the pattern: own flag, 404 when off, bounded effect.
- A merge to `main` releases; treat every merge as a production change.
