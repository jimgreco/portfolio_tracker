"""Daily closes for index-tracking tickers, and the latest quote for a ticker.
HTTP only, no database access here.

Source: Yahoo Finance's public chart endpoint (no key or account). It gives
dividend-adjusted closes, so a tracked account follows the ticker's total
return. Any failure returns nothing; the caller keeps the closes it has.
"""
import re
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx

URL = 'https://query1.finance.yahoo.com/v8/finance/chart/{}'
HEADERS = {'User-Agent': 'Mozilla/5.0 (compatible; portfolio-tracker)', 'Accept': 'application/json'}
TICKER = re.compile(r'[A-Z0-9][A-Z0-9.\-^=]{0,14}')
MAX_CLOSE = 1e12   # index_prices.close holds less than 1e14


class PriceError(Exception):
    pass


def normalize(ticker):
    t = (ticker or '').strip().upper()
    return t if TICKER.fullmatch(t) else None


def _get(url, params, timeout=20):
    """Seam for tests."""
    response = httpx.get(url, params=params, headers=HEADERS, timeout=timeout, follow_redirects=True)
    if response.status_code == 404:
        raise PriceError('unknown ticker')
    response.raise_for_status()
    return response.json()


def parse_chart(payload):
    """[(day, close)] sorted by day, from a chart response."""
    result = ((payload or {}).get('chart') or {}).get('result') or []
    if not result:
        raise PriceError('no data')
    r = result[0]
    tz = ZoneInfo((r.get('meta') or {}).get('exchangeTimezoneName') or 'America/New_York')
    stamps = r.get('timestamp') or []
    ind = r.get('indicators') or {}
    adj = ((ind.get('adjclose') or [{}])[0] or {}).get('adjclose') or []
    raw = ((ind.get('quote') or [{}])[0] or {}).get('close') or []
    out = {}
    for i, ts in enumerate(stamps):
        v = adj[i] if i < len(adj) and adj[i] is not None else (raw[i] if i < len(raw) else None)
        # A close that is not a plausible price (NaN and Infinity included), or a
        # timestamp that is not a day, is left out like a missing one.
        try:
            v = float(v)
            day = datetime.fromtimestamp(ts, tz).date()
        except (TypeError, ValueError, OverflowError, OSError):
            continue
        if not 0 < v < MAX_CLOSE:
            continue
        out[day] = round(v, 6)
    return sorted(out.items())


def fetch_history(ticker, start, end=None):
    """Daily closes for `ticker` from `start` (a date) through today. Raises PriceError."""
    end = end or date.today()
    params = {'interval': '1d', 'events': 'div,split', 'includeAdjustedClose': 'true',
              'period1': int(datetime.combine(start, time(), timezone.utc).timestamp()),
              'period2': int(datetime.combine(end + timedelta(days=1), time(), timezone.utc).timestamp())}
    try:
        payload = _get(URL.format(ticker), params)
    except PriceError:
        raise
    except (httpx.HTTPError, ValueError) as exc:
        raise PriceError(type(exc).__name__)
    try:
        rows = parse_chart(payload)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        raise PriceError('unexpected data') from None
    if not rows:
        raise PriceError('no data')
    return rows


def yahoo_symbol(ticker):
    """A brokerage ticker as Yahoo spells it: share classes use a dash (BRK.B -> BRK-B)."""
    t = normalize(ticker)
    return t.replace('.', '-') if t else None


def parse_quote(payload):
    """(price, time, currency) of the latest regular-session trade, from a chart response."""
    result = ((payload or {}).get('chart') or {}).get('result') or []
    if not result:
        raise PriceError('no data')
    meta = result[0].get('meta') or {}
    try:
        price = float(meta.get('regularMarketPrice'))
        at = datetime.fromtimestamp(int(meta.get('regularMarketTime')), timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        raise PriceError('no data') from None
    if not 0 < price < MAX_CLOSE:
        raise PriceError('no data')
    return round(price, 6), at, str(meta.get('currency') or '').upper()


def fetch_quote(ticker):
    """(price, time, currency) for `ticker`: the last trade while the market is
    open, the close after it. Not dividend-adjusted. Raises PriceError."""
    symbol = yahoo_symbol(ticker)
    if not symbol:
        raise PriceError('unknown ticker')
    try:
        payload = _get(URL.format(symbol), {'interval': '1d', 'range': '1d'})
    except PriceError:
        raise
    except (httpx.HTTPError, ValueError) as exc:
        raise PriceError(type(exc).__name__)
    try:
        return parse_quote(payload)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        raise PriceError('unexpected data') from None
