---
name: verify
description: How to check a change to Portfolio end to end. Use after any code change and before reporting work as done.
---

# Verify Portfolio

FastAPI, PostgreSQL and one static page (`webapp/index.html`). Figures on this page are easy to get subtly wrong, so check numbers, not just that the page loads.

## 1. Fast checks

```bash
pip install -r webapp/requirements.txt
cd webapp
PORTFOLIO_TEST_DATABASE_URL=postgresql://localhost/portfolio_test python -m unittest discover -s tests -v
```
API tests are skipped without `PORTFOLIO_TEST_DATABASE_URL`; a run that skipped them does not count.


## 2. Run it

```bash
createdb portfolio
cd webapp
LOCAL_DEV=true DATABASE_URL=postgresql://localhost/portfolio python seed_demo.py
LOCAL_DEV=true DATABASE_URL=postgresql://localhost/portfolio python -m uvicorn app:app --reload --port 8010
```
`seed_demo.py` builds two years of simulated data through the real sync code. `LOCAL_DEV=true` skips Google sign-in and runs migrations at startup.


## 3. Exercise the change

Open `http://localhost:8010` in a browser and visit each hash route you could have affected: `#/`, `#/networth`, `#/accounts/:id`, `#/assets/:id`, `#/activity`, `#/connections`.

- The headline number in the navy hero matches the sum of open accounts (liabilities negative).
- A gain or change figure leaves out accounts added or closed in the period. Add an account in the seeded data and confirm the change chip does not jump by its full value.
- Check both color schemes and a width under 700px: the nav becomes a bottom tab bar and tables show their `.narrow` lines.
- Mutating requests carry `X-Portfolio: 1`; a write without it is refused.


## 4. Before you report done

- Tests pass with the database tests included.
- You looked at the changed page in light, dark and narrow layouts.
- If you added or renamed a table, there is a `db/NNN_name.sql` that grants the runtime role, and you told the owner `tables.json` in consolidated-deploy needs the same change.
- Remember a merge to `main` releases. Say so if the change should not ship yet (`[skip ci]` in the squash subject).

