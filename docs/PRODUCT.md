# Product principles: Portfolio

Draft written from `CLAUDE.md`. Jim owns this file; correct anything that is not how he thinks about the product.

## What it is

A private investment and net worth tracker: linked accounts through Plaid, manual assets (homes, vehicles, watches, wine), and a history of what everything was worth each day. It is a website and an iPhone app over one server.

## Principles

1. **History is the product.** `account_values` by day is the record. Values carry forward between observations; nothing is interpolated or invented.
2. **A change figure must mean performance.** Gains and changes leave out accounts and positions added or closed in the period. Net worth totals still include every open account.
3. **Say when a number is an estimate.** Index-tracked accounts are estimated daily from a reference close; recorded values stay separately available (`estimate=False`). Stale values are reported as stale.
4. **Manual assets are first-class.** A house, a car, a watch or a cellar is valued by a routine on a schedule, each with a cap on how far one update may move it.
5. **Read-only toward the outside world.** The app never moves money or trades.
6. **Disconnecting keeps the past.** A removed institution's accounts are closed as of yesterday, not deleted.
7. **Web and iPhone show the same figures.** The app covers Overview, Net Worth, Accounts, Assets and Activity. Linking or reconnecting an institution stays on the website.

## Not goals

- Trading, rebalancing advice or tax reporting.
- Being the system of record for month-end figures; the Budget sheet is.
