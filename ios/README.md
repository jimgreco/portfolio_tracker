# Portfolio (iPhone)

A SwiftUI app for the Portfolio server, with the same figures and colors as the
website: Overview, Net Worth, Accounts, Assets and Activity. Drag across a chart
to read any day. Accounts, values, holdings and activity entries can be added
and edited. Linking or reconnecting an institution (Plaid) happens on the
website; Settings shows each connection and can sync it.

- Face ID (or the passcode) locks the app whenever you leave it, and balances
  are covered in the app switcher.
- The last figures are kept on the phone, encrypted while it is locked, so the
  app opens at once and works offline for reading. Signing out removes them.

## How it signs in

The app opens the site's own Google sign-in in a system browser sheet, so it
needs no Google client of its own and no server setting:

1. `GET /auth/login?app_challenge=<SHA-256 of a one-time verifier>`
2. After Google, the server returns to `com.jimgreco.portfolio:/signed-in` with
   a code that lasts two minutes and only works with the verifier.
3. `POST /auth/app/token` trades both for a bearer token, kept in the Keychain.

A token lasts 90 days and is renewed (`POST /auth/app/renew`) at most once a day
as the app is used. Tokens are signed, not stored, so one phone can't be signed
out from the server: removing the email from `ALLOWED_EMAILS`, or changing
`SECRET_KEY` (which signs everyone out), ends access.

## Local builds

`Portfolio.xcodeproj` is committed. After editing `project.yml` or adding a
file: `cd ios && xcodegen generate`, and commit the result.

To run against a `LOCAL_DEV` server with demo data (`webapp/seed_demo.py`), use
a debug build in the simulator:

```bash
xcrun simctl launch booted com.jimgreco.portfolio \
  -PortfolioLocalDev -PortfolioSkipLock -PortfolioServer http://127.0.0.1:8010
```

`-PortfolioTab networth` (or `accounts`, `assets`, `activity`) opens on that tab.

Tests:

```bash
xcodebuild -project Portfolio.xcodeproj -scheme Portfolio -destination 'platform=iOS Simulator,name=iPhone 17' test
```

`PortfolioTests/Fixtures` holds replies recorded from the demo server. Record
them again when a reply the app reads changes shape.

## TestFlight, once

Releases follow the shared app standard: a push to `main` uploads a build
through `testflight.yml`. Before the first one:

1. **Developer portal:** App ID `com.jimgreco.portfolio` (no capabilities), and
   an App Store distribution profile for it named `Portfolio App Store`, signed
   by the existing distribution certificate.
2. **App Store Connect:** an app record for that bundle ID, with an internal
   TestFlight group holding only the owner. If Apple refuses the name on upload
   (ITMS-90129), change `CFBundleDisplayName` and `CFBundleName`.
3. **Policy:** `appId`, `profiles.app.uuid` and `groups` in
   `.github/scripts/release-policy.json`. release-tools' `discover-audience`
   prints `appId` and `groups`.
4. **Repository secrets:** the TestFlight set from the app standard. The app
   needs none of its own.
5. **Branch protection:** add `verify / ios-tests` to the required checks.
