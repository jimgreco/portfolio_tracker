"""Plaid HTTP client and row mapping for investment sync. No database access here.

Sync is off unless PLAID_CLIENT_ID, PLAID_SECRET and PLAID_TOKEN_KEY are all
set. Access tokens are encrypted with PLAID_TOKEN_KEY (a Fernet key) before
they reach the database. Nothing in this module logs tokens or secrets.
"""
import math
import os
from datetime import date, timedelta

import httpx
from cryptography.fernet import Fernet, InvalidToken

HOSTS = {'sandbox': 'https://sandbox.plaid.com', 'production': 'https://production.plaid.com'}
HISTORY_DAYS = 730          # investment transactions Plaid keeps (24 months)
OVERLAP_DAYS = 30           # re-read this much on each sync; late-posting trades
PAGE = 500
MAX_PAGES = 100
RELINK_CODES = {'ITEM_LOGIN_REQUIRED', 'PENDING_EXPIRATION', 'PENDING_DISCONNECT',
                'ACCESS_NOT_GRANTED', 'NO_ACCOUNTS', 'INVALID_ACCESS_TOKEN'}
NOT_READY_CODES = {'PRODUCT_NOT_READY'}
NO_INVESTMENTS_CODES = {'PRODUCTS_NOT_SUPPORTED', 'NO_INVESTMENT_ACCOUNTS', 'NO_INVESTMENT_AUTH_ACCOUNTS'}


class PlaidError(Exception):
    """A Plaid API failure. `code` is Plaid's error_code, safe to store and show."""
    def __init__(self, code, message=''):
        super().__init__(code)
        self.code = code
        self.message = message or code


def _env(name):
    return os.getenv(name, '').strip()


def plaid_env():
    return _env('PLAID_ENV').lower() or 'production'


def enabled():
    return bool(_env('PLAID_CLIENT_ID') and _env('PLAID_SECRET') and _env('PLAID_TOKEN_KEY')
                and plaid_env() in HOSTS)


def redirect_uri():
    """Needed by OAuth institutions (Fidelity, Schwab, Vanguard, Chase...); must
    be registered in the Plaid dashboard and point at this app's home page."""
    return _env('PLAID_REDIRECT_URI')


def _fernet():
    return Fernet(_env('PLAID_TOKEN_KEY').encode())


def encrypt_token(token):
    return _fernet().encrypt(token.encode()).decode()


def decrypt_token(stored):
    try:
        return _fernet().decrypt(stored.encode()).decode()
    except (InvalidToken, ValueError):
        raise PlaidError('TOKEN_KEY_MISMATCH', 'Stored connection cannot be read with the current PLAID_TOKEN_KEY') from None


def post(path, body, timeout=45):
    """POST to Plaid with the app credentials; returns the JSON body or raises PlaidError."""
    payload = {'client_id': _env('PLAID_CLIENT_ID'), 'secret': _env('PLAID_SECRET'), **body}
    try:
        response = httpx.post(HOSTS[plaid_env()] + path, json=payload, timeout=timeout)
        data = response.json()
    except (httpx.HTTPError, ValueError):
        raise PlaidError('PLAID_UNREACHABLE', 'Could not reach Plaid') from None
    if response.status_code != 200:
        if not isinstance(data, dict):
            raise PlaidError(f'HTTP_{response.status_code}')
        code = str(data.get('error_code') or f'HTTP_{response.status_code}')
        raise PlaidError(code, data.get('display_message') or data.get('error_message') or code)
    return data


def create_link_token(client_user_id, access_token=None):
    """A Link token for a new connection, or update mode when access_token is given.

    One kind of connection covers brokerages, card issuers and banks. Link lists
    only institutions and accounts that support every product in `products`, so
    the base is Transactions, which Plaid says every Investments institution and
    nearly every Liabilities one supports. Investments is consented to but not
    initialized: it is added (and billed) only when sync first reads holdings,
    which it does only for items with investment accounts. Card and loan
    balances come from /accounts/get, so Liabilities is not needed."""
    body = {'client_name': 'Portfolio', 'language': 'en', 'country_codes': ['US'],
            'user': {'client_user_id': str(client_user_id)}}
    if access_token:
        body['access_token'] = access_token
    else:
        body['products'] = ['transactions']
        body['additional_consented_products'] = ['investments']
    if redirect_uri():
        body['redirect_uri'] = redirect_uri()
    return post('/link/token/create', body)['link_token']


def exchange_public_token(public_token):
    data = post('/item/public_token/exchange', {'public_token': public_token})
    return data['access_token'], data['item_id']


def institution_name(access_token):
    try:
        item = post('/item/get', {'access_token': access_token})['item']
        inst = item.get('institution_id')
        if not inst:
            return ''
        data = post('/institutions/get_by_id', {'institution_id': inst, 'country_codes': ['US']})
        return data['institution'].get('name', '')
    except (PlaidError, KeyError, TypeError):
        return ''


def remove_item(access_token):
    post('/item/remove', {'access_token': access_token})


def investments_allowed(item):
    """Whether investments endpoints may be called for this /item/get item: it
    has the product, or the user consented to it at Link. Calling them on any
    other item would make Plaid try to add the product."""
    names = set()
    for key in ('products', 'billed_products', 'consented_products'):
        names |= set(item.get(key) or [])
    return 'investments' in names


def get_holdings(access_token):
    """(accounts, holdings, securities, investments). Holdings are read only for
    items with investment accounts that allow investments; every other item
    (banks, cards, loans) gets balances from /accounts/get. `investments` says
    whether holdings were read, so sync knows whether to read investment
    transactions too."""
    accounts = post('/accounts/get', {'access_token': access_token})['accounts']
    if not any(a.get('type') == 'investment' for a in accounts):
        return accounts, [], [], False
    if not investments_allowed(post('/item/get', {'access_token': access_token})['item']):
        return accounts, [], [], False
    try:
        data = post('/investments/holdings/get', {'access_token': access_token}, timeout=90)
    except PlaidError as exc:
        if exc.code not in NO_INVESTMENTS_CODES:
            raise
        return accounts, [], [], False
    return data.get('accounts', []), data.get('holdings', []), data.get('securities', []), True


def get_investment_transactions(access_token, start, end):
    """All investment transactions in [start, end]: (transactions, securities)."""
    txns, securities, offset = [], [], 0
    for _ in range(MAX_PAGES):
        data = post('/investments/transactions/get', {
            'access_token': access_token, 'start_date': start.isoformat(), 'end_date': end.isoformat(),
            'options': {'count': PAGE, 'offset': offset}}, timeout=90)
        page = data.get('investment_transactions', [])
        txns += page
        securities += data.get('securities', [])
        offset += len(page)
        if not page or offset >= int(data.get('total_investment_transactions') or 0):
            return txns, securities
    raise PlaidError('SYNC_TOO_LARGE', 'Too many investment transactions to read')


def transactions_window(synced_through, today):
    """The date range to read: everything Plaid keeps the first time, then a
    trailing overlap so late-posting or corrected trades are picked up."""
    if synced_through is None:
        return today - timedelta(days=HISTORY_DAYS), today
    return max(today - timedelta(days=HISTORY_DAYS), synced_through - timedelta(days=OVERLAP_DAYS)), today


# ── Mapping ──────────────────────────────────────────────────────────────────────

ASSET_CLASSES = ['Stocks', 'Funds', 'Bonds', 'Cash', 'Crypto', 'Options', 'Real estate', 'Private', 'Collectibles', 'Other']


def asset_class(security):
    """Plaid security -> one of ASSET_CLASSES."""
    if security.get('is_cash_equivalent'):
        return 'Cash'
    kind = (security.get('type') or '').lower()
    return {'equity': 'Stocks', 'etf': 'Funds', 'mutual fund': 'Funds', 'fixed income': 'Bonds',
            'cash': 'Cash', 'cryptocurrency': 'Crypto', 'derivative': 'Options',
            'loan': 'Bonds'}.get(kind, 'Other')


def _num(value):
    """A finite float, or ValueError: NaN and Infinity cannot be summed or shown."""
    n = float(value)
    if not math.isfinite(n):
        raise ValueError('not a finite number')
    return n


def account_kind(account):
    """Liabilities (cards, loans) reduce net worth."""
    return 'liability' if (account.get('type') or '') in ('credit', 'loan') else 'asset'


def account_value(account):
    """Signed by kind elsewhere: this is the positive balance Plaid reports."""
    balances = account.get('balances') or {}
    value = balances.get('current')
    if value is None:
        value = balances.get('available')
    try:
        return None if value is None else round(_num(value), 2)
    except (TypeError, ValueError):
        return None


def account_category(account):
    kind, sub = (account.get('type') or ''), (account.get('subtype') or '').lower()
    if kind == 'investment':
        if any(s in sub for s in ('401', '403', '457', 'ira', 'roth', 'pension', 'retirement', 'sep', 'simple',
                                  'keogh', 'tsp', 'rrsp', 'tfsa', 'lif', 'lira', 'rrif', 'profit sharing')):
            return 'Retirement'
        if sub in ('529', 'education savings account', 'hsa', 'health reimbursement arrangement'):
            return 'Education & health'
        if 'crypto' in sub:
            return 'Crypto'
        return 'Taxable'
    if kind == 'depository':
        return 'Cash'
    if kind == 'credit':
        return 'Credit cards'
    if kind == 'loan':
        return 'Loans'
    return 'Other'


def holding_row(h):
    """One Plaid holding -> dict, or None to skip."""
    try:
        quantity = _num(h['quantity'])
        value = round(_num(h.get('institution_value') if h.get('institution_value') is not None
                           else quantity * _num(h['institution_price'])), 2)
        price = h.get('institution_price')
        return {'account_id': str(h['account_id']), 'security_id': str(h['security_id']),
                'quantity': quantity, 'value': value,
                'price': None if price is None else _num(price),
                'price_as_of': h.get('institution_price_as_of'),
                'cost_basis': None if h.get('cost_basis') is None else round(_num(h['cost_basis']), 2)}
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


def security_row(s):
    try:
        name = str(s.get('name') or s.get('ticker_symbol') or 'Unknown security').strip()
        return {'plaid_security_id': str(s['security_id']),
                'ticker': (s.get('ticker_symbol') or None),
                'name': name, 'type': (s.get('type') or 'other'),
                'asset_class': asset_class(s),
                'close_price': None if s.get('close_price') is None else _num(s['close_price']),
                'close_price_as_of': s.get('close_price_as_of'),
                'currency': s.get('iso_currency_code') or 'USD'}
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


def transaction_row(t):
    try:
        day = date.fromisoformat(str(t['date']))
        return {'plaid_transaction_id': str(t['investment_transaction_id']),
                'account_id': str(t['account_id']),
                'security_id': None if not t.get('security_id') else str(t['security_id']),
                'day': day, 'name': str(t.get('name') or '').strip() or (t.get('type') or 'Transaction'),
                'type': (t.get('type') or 'other').lower(), 'subtype': (t.get('subtype') or None),
                'quantity': None if t.get('quantity') is None else _num(t['quantity']),
                'price': None if t.get('price') is None else _num(t['price']),
                'amount': round(_num(t['amount']), 2),
                'fees': None if t.get('fees') is None else round(_num(t['fees']), 2)}
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
