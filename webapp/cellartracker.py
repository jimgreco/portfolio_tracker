"""CellarTracker: the cellar's current value, from the account's CSV export.

The export (xlquery.asp, Table=Inventory) has one row per bottle in the cellar,
with CellarTracker's per-bottle `Valuation` (auction and community pricing) and
the `Price` paid. The cellar's value is the sum of the valuations; a bottle
CellarTracker has no valuation for counts at its purchase price.

The export takes the account password in its query string, so the request URL
never goes into an error or a log line. No database access here.
"""
import csv
import io
import os
import re

import httpx

EXPORT_URL = 'https://www.cellartracker.com/xlquery.asp'
TIMEOUT = 30
# CellarTracker sends a User-Agent containing "portfolio" to its mobile site
# (302 to /m), so this one must not say it.
USER_AGENT = 'networth/1 (personal net worth)'
# A manual account whose notes have this line takes its value from CellarTracker.
LINK_LINE = 'Value: CellarTracker'
_LINK_RE = re.compile(r'^\s*value\s*:\s*cellartracker\s*$', re.I | re.M)
MAX_VALUE = 1e12   # more than this is a broken export, and would not fit account_values


class CellarTrackerError(Exception):
    pass


def credentials():
    user = os.getenv('CELLARTRACKER_USER', '').strip()
    password = os.getenv('CELLARTRACKER_PASSWORD', '')
    return (user, password) if user and password else None


def enabled():
    return credentials() is not None


def is_linked(notes):
    return bool(_LINK_RE.search(notes or ''))


def link_notes(notes, linked):
    """The notes with the link line added or removed; other lines are kept."""
    lines = [l for l in (notes or '').splitlines() if not _LINK_RE.fullmatch(l)]
    while lines and not lines[-1].strip():
        lines.pop()
    if linked:
        lines.append(LINK_LINE)
    return '\n'.join(lines)


def decode(data: bytes) -> str:
    """The export is Windows-1252 unless it is valid UTF-8."""
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError:
        text = data.decode('cp1252', errors='replace')
    return text.lstrip('﻿')


def _amount(value):
    s = re.sub(r'[$,\s]', '', value or '')
    if not s:
        return None
    try:
        n = float(s)
    except ValueError:
        return None
    return n if n == n and abs(n) != float('inf') else None


def cellar_value(text: str) -> dict:
    """{bottles, value, unvalued} from an Inventory export.

    `unvalued` counts bottles with no valuation, which are counted at their
    purchase price (or 0 without one). Raises when the text is not an
    Inventory export, which is what a wrong login returns.
    """
    try:
        return _cellar_value(text)
    except csv.Error:
        raise CellarTrackerError('unexpected export (not readable as CSV)') from None


def _cellar_value(text):
    rows = csv.reader(io.StringIO(text))
    header = next(rows, None)
    names = [h.strip().lower() for h in header or []]
    if 'valuation' not in names or 'wine' not in names:
        raise CellarTrackerError('unexpected export (check the CellarTracker login)')
    iv, ip = names.index('valuation'), names.index('price') if 'price' in names else None
    bottles, total, unvalued = 0, 0.0, 0
    for cells in rows:
        if not any(c.strip() for c in cells):
            continue
        bottles += 1
        val = _amount(cells[iv]) if iv < len(cells) else None
        if val is None or val <= 0:
            unvalued += 1
            val = _amount(cells[ip]) if ip is not None and ip < len(cells) else None
        total += max(val or 0.0, 0.0)
    if not total < MAX_VALUE:
        raise CellarTrackerError('unexpected export (the valuations add up to more than a cellar)')
    return {'bottles': bottles, 'value': round(total, 2), 'unvalued': unvalued}


def fetch_inventory(http=None) -> dict:
    creds = credentials()
    if not creds:
        raise CellarTrackerError('CellarTracker is not configured')
    params = {'User': creds[0], 'Password': creds[1], 'Format': 'csv', 'Table': 'Inventory'}
    client = http or httpx.Client(timeout=TIMEOUT, follow_redirects=False,
                                  headers={'User-Agent': USER_AGENT})
    try:
        r = client.get(EXPORT_URL, params=params)
    except httpx.TimeoutException:
        raise CellarTrackerError('CellarTracker: timed out') from None
    except httpx.HTTPError:
        raise CellarTrackerError('CellarTracker: request failed') from None
    finally:
        if http is None:
            client.close()
    if r.is_redirect:
        where = (r.headers.get('location') or '').split('?')[0]
        raise CellarTrackerError(f'CellarTracker: redirected to {where[:80] or "another page"} instead of the export')
    if r.status_code != 200:
        raise CellarTrackerError(f'CellarTracker: HTTP {r.status_code}')
    return cellar_value(decode(r.content))
