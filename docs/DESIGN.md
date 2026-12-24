# Design principles: Portfolio

Draft from `CLAUDE.md` and `webapp/index.html`. Correct anything that is wrong.

## Visual system

- Colors are CSS tokens on `:root`, defined for light and dark. Accent blue is `--accent` (`#1f6fcf` light, `#62a8f5` dark); gains and losses use `--up` and `--down`.
- One navy `.hero` panel per page holds the headline number and its chart. It is dark in both schemes and redefines the tokens, so chart code inside it must read colors with `css(name, el)`.

## Patterns

- Rankings use `barList()`: HTML bars with the value written out. Chart.js is for history only.
- Below 700px the nav is a bottom tab bar, `.wide` table cells are hidden and `.narrow` lines inside the remaining cells replace them. Every new table needs both.
- Pages are hash routes in one file: `#/`, `#/networth`, `#/accounts/:id`, `#/assets/:id`, `#/activity`, `#/connections`.

## Rules

- One headline number per page.
- Never show a change without the period it covers.
- Do not rely on red and green alone; write the sign.
