---
name: verify
description: How to check a change to Portfolio end to end. Use after any code change and before reporting work as done.
---

# Verify Portfolio

FastAPI, PostgreSQL, one static page (`webapp/index.html`) and a SwiftUI iPhone app (`ios/`) that reads the same `/api/*` replies. Figures are easy to get subtly wrong, so check numbers, not just that a screen loads.

## 1. Fast checks

```bash
pip install -r webapp/requirements.txt
cd webapp
PORTFOLIO_TEST_DATABASE_URL=postgresql://localhost/portfolio_test python -m unittest discover -s tests -v
```
API tests are skipped without `PORTFOLIO_TEST_DATABASE_URL`; a run that skipped them does not count.

iPhone app (needs Xcode):
```bash
cd ios && xcodebuild -project Portfolio.xcodeproj -scheme Portfolio -destination 'platform=iOS Simulator,name=iPhone 17' test
```
After editing `ios/project.yml` or adding a Swift file, run `xcodegen generate` in `ios/` and commit the project.


## 2. Run it

```bash
createdb portfolio
cd webapp
LOCAL_DEV=true DATABASE_URL=postgresql://localhost/portfolio python seed_demo.py
LOCAL_DEV=true DATABASE_URL=postgresql://localhost/portfolio python -m uvicorn app:app --reload --port 8010
```
`seed_demo.py` builds two years of simulated data through the real sync code. `LOCAL_DEV=true` skips Google sign-in and runs migrations at startup.

To run the iPhone app against that server, install a debug build in the simulator and launch it with:
```bash
xcrun simctl launch booted com.jimgreco.portfolio \
  -PortfolioLocalDev -PortfolioSkipLock -PortfolioServer http://127.0.0.1:8010
```
`-PortfolioTab networth` (or `accounts`, `assets`, `activity`) opens on that tab.


## 3. Exercise the change

Open `http://localhost:8010` in a browser and visit each hash route you could have affected: `#/`, `#/networth`, `#/accounts`, `#/accounts/:id`, `#/assets`, `#/assets/:id`, `#/activity`, `#/connections`.

- The headline number in the navy hero matches the sum of open accounts (liabilities negative).
- A gain or change figure leaves out accounts added or closed in the period. Add an account in the seeded data and confirm the change chip does not jump by its full value.
- Check both color schemes and a width under 700px: the nav becomes a bottom tab bar and tables show their `.narrow` lines.
- Mutating requests carry `X-Portfolio: 1`; a write without it is refused.

In the iPhone app, for a change to its screens or to a reply it reads:

- Its figures match the website's for the same account and period, in light and dark.
- Without `-PortfolioSkipLock`, leaving the app locks it, and the app switcher shows the cover instead of balances, also with a form open.
- With the server stopped, the last figures still show.


## 4. Before you report done

- Tests pass with the database tests included.
- You looked at the changed page in light, dark and narrow layouts, and at the changed app screen in the simulator.
- Installed phones keep old builds: you renamed, removed or retyped no field that `ios/Portfolio/Models.swift` decodes. If a reply gained a field the app reads, you recorded `ios/PortfolioTests/Fixtures` again.
- A screen or rule changed on one of web and iPhone was changed on both, or you said why not.
- If you added or renamed a table, there is a `db/NNN_name.sql` that grants the runtime role, and you told the owner `tables.json` in consolidated-deploy needs the same change.
- Remember a merge to `main` releases. Say so if the change should not ship yet (`[skip ci]` in the squash subject).

If the session has no Xcode or simulator (a Linux cloud session), run every check above that does not need one and say plainly in your report that the native check was not run.
