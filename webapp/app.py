#!/usr/bin/env python3
"""Portfolio — investment accounts, holdings, activity and net worth history.

FastAPI + PostgreSQL. Plaid brings in linked investment (and bank) accounts;
manual accounts and holdings cover everything else.

Auth: Google OAuth, limited to ALLOWED_EMAILS. LOCAL_DEV=true bypasses it with
a local user and applies migrations on startup (never in production).
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from collections import defaultdict
from contextlib import contextmanager
from datetime import date, datetime, time as dtime, timedelta, timezone
from decimal import Decimal
from typing import Optional
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import httpx
import psycopg2
import psycopg2.extras
import psycopg2.pool
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from pydantic import BaseModel, ConfigDict, Field, field_validator

import cellartracker
import history
import plaid_client
import prices
from migrate import migration_files
from plaid_client import ASSET_CLASSES, PlaidError

load_dotenv(os.path.join(os.path.dirname(__file__), '..', '.env'))

# ── Configuration ────────────────────────────────────────────────────────────────
DATABASE_URL = os.getenv('DATABASE_URL', 'postgresql://localhost/portfolio')
LOCAL_DEV = os.getenv('LOCAL_DEV', 'false').lower() in ('true', '1', 'yes')
APP_URL = os.getenv('APP_URL', 'http://localhost:8000').strip().rstrip('/')
GOOGLE_CLIENT_ID = os.getenv('GOOGLE_CLIENT_ID', '')
GOOGLE_CLIENT_SECRET = os.getenv('GOOGLE_CLIENT_SECRET', '')
GOOGLE_CALLBACK_URL = f'{APP_URL}/auth/google/callback'
ALLOWED_EMAILS = {e.strip().lower() for e in os.getenv('ALLOWED_EMAILS', '').split(',') if e.strip()}
SECRET_KEY = os.getenv('SECRET_KEY') or secrets.token_hex(32)
TZ = ZoneInfo(os.getenv('TZ_NAME', 'America/New_York'))
APP_BUILD = os.getenv('APP_BUILD', 'dev')
VERSION = open(os.path.join(os.path.dirname(__file__), 'VERSION')).read().strip()
SESSION_MAX_AGE = 30 * 24 * 3600
# The iPhone app (ios/) signs in on the same Google page, in a system browser
# sheet, and gets a bearer token back. It renews the token as it is used, so
# only a phone that has not opened the app for this long signs in again.
APP_TOKEN_MAX_AGE = 90 * 24 * 3600
APP_CODE_MAX_AGE = 120
APP_CALLBACK = 'com.jimgreco.portfolio:/signed-in'
SYNC_HOURS = float(os.getenv('PLAID_SYNC_HOURS', '1'))
SCHEDULER_SECONDS = 600
# Read-only weekly summary for the weekly-review routine (its own token, bound to
# one user's email). Either unset: the route is a 404.
WEEKLY_SUMMARY_TOKEN_SHA256 = os.getenv('WEEKLY_SUMMARY_TOKEN_SHA256', '').strip().lower()
WEEKLY_SUMMARY_EMAIL = os.getenv('WEEKLY_SUMMARY_EMAIL', '').strip().lower()
# A manual account with no recorded value for this long is flagged as stale.
# Lets the weekly-summary token also record home values (the monthly home-value
# routine). Off unless set to true: the token is otherwise read-only.
HOME_VALUES_WRITE = os.getenv('HOME_VALUES_WRITE', 'false').lower() in ('true', '1', 'yes')
# A new home value further than this from the last one is refused as a likely mistake.
HOME_VALUE_MAX_MOVE = 0.20
# Lets the same token record watch market prices (the monthly watch-value
# routine). Off unless set to true.
WATCH_VALUES_WRITE = os.getenv('WATCH_VALUES_WRITE', 'false').lower() in ('true', '1', 'yes')
# A new watch price further than this from the last one is refused as a likely mismatch.
WATCH_VALUE_MAX_MOVE = 0.20
# The same for vehicles (the monthly vehicle-value routine), separately switched.
VEHICLE_VALUES_WRITE = os.getenv('VEHICLE_VALUES_WRITE', 'false').lower() in ('true', '1', 'yes')
VEHICLE_VALUE_MAX_MOVE = 0.15
# CellarTracker: an account linked to it takes the cellar's value once a month
# (the first scheduler pass of each calendar month), or when asked.
# With CELLARTRACKER_EMAIL set, only that user's accounts can be linked.
CELLARTRACKER_EMAIL = os.getenv('CELLARTRACKER_EMAIL', '').strip().lower()
CELLAR_RETRY_SECONDS = 6 * 3600   # after a failed download
CELLAR_MIN_SECONDS = 300          # between downloads, even when asked for one
STALE_MANUAL_DAYS = 35
STALE_LINKED_DAYS = 3
# Index-tracking closes are refreshed this often; a tracked account whose latest
# close is older than this many days counts as stale like an untracked one.
PRICE_REFRESH_HOURS = float(os.getenv('INDEX_PRICE_REFRESH_HOURS', '6'))
STALE_PRICE_DAYS = 5
# Live quotes: between syncs, linked stocks, ETFs and funds are repriced from the
# market (share counts stay Plaid's). Fetched this often while the market is
# open, and every QUOTE_IDLE_HOURS otherwise (fund prices arrive in the evening).
LIVE_QUOTES = os.getenv('LIVE_QUOTES', 'true').lower() in ('true', '1', 'yes')
QUOTE_MINUTES = max(1.0, float(os.getenv('QUOTE_MINUTES', '10')))
QUOTE_IDLE_HOURS = 2
QUOTE_TYPES = ['equity', 'etf', 'mutual fund']
# A quote further than this from the price it replaces is taken for another
# security with the same ticker and left out; the next sync's price stands.
QUOTE_MAX_MOVE = 0.25
# A synced price dated further back than this is not used to date the account's value.
PRICE_DAY_MAX_AGE = 7

MANUAL_CATEGORIES = ['Taxable', 'Retirement', 'Education & health', 'Cash', 'Real estate', 'Private',
                     'Crypto', 'Vehicles', 'Collectibles', 'Other', 'Loans', 'Credit cards', 'Taxes']
CATEGORY_CLASS = {'Cash': 'Cash', 'Real estate': 'Real estate', 'Private': 'Private', 'Crypto': 'Crypto',
                  'Collectibles': 'Collectibles'}
FLOW_SUBTYPES = {'deposit', 'withdrawal', 'contribution', 'transfer', 'distribution'}
# A value dated before this is a mistyped year: history is kept per day from the first value.
EARLIEST_DAY = date(1900, 1, 1)

_signer = URLSafeTimedSerializer(SECRET_KEY)
# Separate salts: a session cookie, an app sign-in code and an app token are
# never accepted in place of one another.
_app_code_signer = URLSafeTimedSerializer(SECRET_KEY, salt='app-sign-in-code')
_app_token_signer = URLSafeTimedSerializer(SECRET_KEY, salt='app-token')


def today():
    return datetime.now(TZ).date()


def num(v):
    if v is None:
        return None
    return float(v) if isinstance(v, Decimal) else v


def clean(row):
    out = {}
    for k, v in dict(row).items():
        if isinstance(v, Decimal):
            v = float(v)
        elif isinstance(v, (date, datetime)):
            v = v.isoformat()
        out[k] = v
    return out


# ── Database ─────────────────────────────────────────────────────────────────────
_pool = None
_pool_lock = threading.Lock()
POOL_SIZE = 8
# The pool raises when every connection is out; a request waits for one instead.
_pool_slots = threading.BoundedSemaphore(POOL_SIZE)


def _get_pool():
    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = psycopg2.pool.ThreadedConnectionPool(1, POOL_SIZE, DATABASE_URL)
    return _pool


@contextmanager
def db():
    with _pool_slots:
        conn = _get_pool().getconn()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            _get_pool().putconn(conn)


@contextmanager
def cursor():
    with db() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            yield cur


def schema_ready():
    try:
        with cursor() as cur:
            cur.execute('SELECT name FROM app_schema_versions')
            applied = {r['name'] for r in cur.fetchall()}
        return set(migration_files()) <= applied
    except Exception:
        return False


# ── App, middleware ──────────────────────────────────────────────────────────────
app = FastAPI(title='Portfolio', version=VERSION, docs_url=None, redoc_url=None, openapi_url=None)


class Body(BaseModel):
    """A request body: finite numbers, and text PostgreSQL can store."""
    model_config = ConfigDict(allow_inf_nan=False)

    @field_validator('*')
    @classmethod
    def _storable_text(cls, v):
        if isinstance(v, str):
            if '\x00' in v:
                raise ValueError('Text cannot contain a NUL character')
            try:
                v.encode()
            except UnicodeEncodeError:
                raise ValueError('Text is not valid Unicode') from None
        return v


@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, exc: RequestValidationError):
    """The usual 422. It repeats the input, and a NaN or half a surrogate pair
    there cannot be sent as JSON: those are left out."""
    detail = jsonable_encoder(exc.errors())
    try:
        json.dumps(detail, allow_nan=False, ensure_ascii=False).encode()
    except ValueError:
        detail = [{k: e[k] for k in ('type', 'loc', 'msg') if k in e} for e in detail]
    return JSONResponse({'detail': detail}, status_code=422)


@app.exception_handler(psycopg2.DataError)
async def unstorable_value(request: Request, exc: psycopg2.DataError):
    """A number too large for its column, or the like. The transaction was rolled back."""
    return JSONResponse({'detail': 'A value is out of range'}, status_code=422)


@app.middleware('http')
async def guard(request: Request, call_next):
    # Mutating API calls must carry a header a cross-site form cannot set.
    if (request.method not in ('GET', 'HEAD', 'OPTIONS') and request.url.path.startswith('/api/')
            and request.headers.get('x-portfolio') != '1'):
        return JSONResponse({'detail': 'Missing X-Portfolio header'}, status_code=403)
    response = await call_next(request)
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['X-Frame-Options'] = 'DENY'
    response.headers['Referrer-Policy'] = 'same-origin'
    if request.url.path.startswith('/api/'):
        response.headers['Cache-Control'] = 'no-store'
    return response


@app.on_event('startup')
def startup():
    if os.environ.get('MIGRATION_DATABASE_URL'):
        raise RuntimeError('Remove MIGRATION_DATABASE_URL from the runtime environment.')
    if LOCAL_DEV:
        import migrate
        migrate.migrate(DATABASE_URL)
    elif not ALLOWED_EMAILS:
        print('[warn] ALLOWED_EMAILS is empty: nobody can sign in')
    if not schema_ready():
        print('[warn] database schema is behind; run migrate.py')
    if plaid_client.enabled():
        threading.Thread(target=_scheduler, daemon=True).start()
    threading.Thread(target=_price_scheduler, daemon=True).start()
    if LIVE_QUOTES and plaid_client.enabled():
        threading.Thread(target=_quote_scheduler, daemon=True).start()


@app.get('/health')
def health():
    ok = schema_ready()
    return JSONResponse({'ok': ok, 'db': ok, 'build': APP_BUILD, 'version': VERSION},
                        status_code=200 if ok else 503)


@app.get('/api/version')
def version():
    return {'build': APP_BUILD, 'version': VERSION}


# ── Auth ─────────────────────────────────────────────────────────────────────────
def _local_user():
    with cursor() as cur:
        cur.execute("""INSERT INTO users (google_id, email, name) VALUES ('local', 'local@localhost', 'Local Dev')
                       ON CONFLICT (email) DO UPDATE SET name = EXCLUDED.name
                       RETURNING id, email, name, picture""")
        return dict(cur.fetchone())


def current_user(request: Request) -> dict:
    if LOCAL_DEV:
        return _local_user()
    bearer = re.fullmatch(r'Bearer (\S{20,1024})', request.headers.get('authorization') or '')
    token = bearer.group(1) if bearer else request.cookies.get('session')
    if not token:
        raise HTTPException(401, 'Not signed in')
    try:
        if bearer:
            uid = _app_token_signer.loads(token, max_age=APP_TOKEN_MAX_AGE)['uid']
        else:
            uid = _signer.loads(token, max_age=SESSION_MAX_AGE)['uid']
    except (BadSignature, SignatureExpired, KeyError, TypeError):
        raise HTTPException(401, 'Session expired')
    return _allowed_user(uid)


def _allowed_user(uid) -> dict:
    with cursor() as cur:
        cur.execute('SELECT id, email, name, picture FROM users WHERE id = %s', (uid,))
        user = cur.fetchone()
    if not user or (user['email'].lower() not in ALLOWED_EMAILS and not LOCAL_DEV):
        raise HTTPException(401, 'Not signed in')
    return dict(user)


def _app_redirect(uid, challenge):
    """Back to the iPhone app with a short-lived code. The code is useless without
    the verifier behind `challenge`, which never leaves the app (as in PKCE)."""
    code = _app_code_signer.dumps({'uid': uid, 'challenge': challenge})
    return RedirectResponse(f'{APP_CALLBACK}?' + urlencode({'code': code}), status_code=302)


@app.get('/auth/login')
def auth_login(app_challenge: Optional[str] = Query(None, pattern=r'^[A-Za-z0-9_-]{43}$')):
    """`app_challenge` (base64url SHA-256 of a verifier) starts the iPhone app's sign-in."""
    if LOCAL_DEV:
        if app_challenge:
            return _app_redirect(_local_user()['id'], app_challenge)
        return RedirectResponse('/', status_code=302)
    if not GOOGLE_CLIENT_ID or not GOOGLE_CLIENT_SECRET:
        raise HTTPException(500, 'Google sign-in is not configured')
    state = secrets.token_urlsafe(24)
    params = {'client_id': GOOGLE_CLIENT_ID, 'redirect_uri': GOOGLE_CALLBACK_URL, 'response_type': 'code',
              'scope': 'openid email profile', 'prompt': 'select_account',
              # The app's challenge travels with the state; the cookie holds only the random part.
              'state': f'{state}.{app_challenge}' if app_challenge else state}
    resp = RedirectResponse('https://accounts.google.com/o/oauth2/v2/auth?' + urlencode(params), status_code=302)
    resp.set_cookie('oauth_state', state, max_age=600, httponly=True, samesite='lax',
                    secure=APP_URL.startswith('https://'))
    return resp


@app.get('/auth/google/callback')
async def auth_callback(request: Request, code: Optional[str] = None, state: Optional[str] = None,
                        error: Optional[str] = None):
    if error or not code:
        raise HTTPException(400, 'Google sign-in was cancelled or failed')
    expected = request.cookies.get('oauth_state')
    nonce, _, challenge = (state or '').partition('.')
    if not expected or not nonce or not secrets.compare_digest(expected.encode(), nonce.encode()):
        raise HTTPException(400, 'Sign-in expired; try again')
    async with httpx.AsyncClient(timeout=15) as client:
        tok = await client.post('https://oauth2.googleapis.com/token', data={
            'code': code, 'client_id': GOOGLE_CLIENT_ID, 'client_secret': GOOGLE_CLIENT_SECRET,
            'redirect_uri': GOOGLE_CALLBACK_URL, 'grant_type': 'authorization_code'})
        if tok.status_code != 200:
            raise HTTPException(400, 'Google sign-in failed')
        info = (await client.get('https://www.googleapis.com/oauth2/v2/userinfo',
                                 headers={'Authorization': f"Bearer {tok.json()['access_token']}"})).json()
    email = (info.get('email') or '').lower()
    if not info.get('verified_email') or email not in ALLOWED_EMAILS:
        return HTMLResponse('<p>This portfolio is private.</p>', status_code=403)
    with cursor() as cur:
        cur.execute("""INSERT INTO users (google_id, email, name, picture) VALUES (%s, %s, %s, %s)
                       ON CONFLICT (email) DO UPDATE SET google_id = EXCLUDED.google_id, name = EXCLUDED.name,
                           picture = EXCLUDED.picture
                       RETURNING id""", (info['id'], email, info.get('name', ''), info.get('picture')))
        uid = cur.fetchone()['id']
    if re.fullmatch(r'[A-Za-z0-9_-]{43}', challenge):
        # The app keeps its own token; this browser is not signed in.
        resp = _app_redirect(uid, challenge)
        resp.delete_cookie('oauth_state')
        return resp
    resp = RedirectResponse('/', status_code=302)
    resp.set_cookie('session', _signer.dumps({'uid': uid}), max_age=SESSION_MAX_AGE, httponly=True,
                    samesite='lax', secure=APP_URL.startswith('https://'))
    resp.delete_cookie('oauth_state')
    return resp


@app.post('/auth/logout')
def auth_logout():
    resp = RedirectResponse('/', status_code=302)
    resp.delete_cookie('session')
    return resp


class AppTokenBody(Body):
    code: str = Field(min_length=20, max_length=1024)
    verifier: str = Field(min_length=43, max_length=128)


def _app_token(user):
    return {'token': _app_token_signer.dumps({'uid': user['id']}), 'email': user['email'], 'name': user['name']}


@app.post('/auth/app/token')
def auth_app_token(body: AppTokenBody):
    """The iPhone app trades its sign-in code and verifier for a bearer token."""
    try:
        claims = _app_code_signer.loads(body.code, max_age=APP_CODE_MAX_AGE)
    except (BadSignature, SignatureExpired):
        raise HTTPException(401, 'Sign-in expired; try again')
    digest = base64.urlsafe_b64encode(hashlib.sha256(body.verifier.encode()).digest()).rstrip(b'=').decode()
    if not secrets.compare_digest(digest, claims['challenge']):
        raise HTTPException(401, 'Sign-in expired; try again')
    return JSONResponse(_app_token(_allowed_user(claims['uid'])), headers={'Cache-Control': 'no-store'})


@app.post('/auth/app/renew')
def auth_app_renew(request: Request, user: dict = Depends(current_user)):
    """A fresh token for an app that is still signed in. Never for a web session."""
    if not (request.headers.get('authorization') or '').startswith('Bearer '):
        raise HTTPException(401, 'Not signed in')
    return JSONResponse(_app_token(user), headers={'Cache-Control': 'no-store'})


@app.get('/api/me')
def me(user: dict = Depends(current_user)):
    return {**user, 'plaid_enabled': plaid_client.enabled(), 'plaid_env': plaid_client.plaid_env(),
            'today': today().isoformat(), 'asset_classes': ASSET_CLASSES, 'categories': MANUAL_CATEGORIES}


# ── Snapshots ────────────────────────────────────────────────────────────────────
def snapshot_holdings(cur, account_id, day, value_source):
    """Write the account's whole position list and its total as of `day`."""
    cur.execute('DELETE FROM holding_values WHERE account_id = %s AND day = %s', (account_id, day))
    cur.execute("""INSERT INTO holding_values (account_id, security_id, day, quantity, value)
                   SELECT account_id, security_id, %s, quantity, value FROM holdings WHERE account_id = %s
                   ON CONFLICT (account_id, security_id, day) DO UPDATE
                       SET quantity = EXCLUDED.quantity, value = EXCLUDED.value""",
                (day, account_id))
    if value_source == 'holdings':
        cur.execute('SELECT COALESCE(SUM(value), 0) AS total, COUNT(*) AS n FROM holdings WHERE account_id = %s',
                    (account_id,))
        row = cur.fetchone()
        if row['n']:
            set_value(cur, account_id, day, row['total'], 'holdings')


def set_value(cur, account_id, day, value, source):
    cur.execute("""INSERT INTO account_values (account_id, day, value, source) VALUES (%s, %s, %s, %s)
                   ON CONFLICT (account_id, day) DO UPDATE SET value = EXCLUDED.value, source = EXCLUDED.source""",
                (account_id, day, value, source))
    if source == 'manual':
        # A new latest value starts index tracking afresh from its own day.
        cur.execute("""UPDATE accounts SET track_ref_date = NULL WHERE id = %s AND track_ref_date IS NOT NULL
                       AND NOT EXISTS (SELECT 1 FROM account_values WHERE account_id = %s AND day > %s)""",
                    (account_id, account_id, day))


def record_manual_price(cur, security_id, price, day, source):
    """Set a manual security's price as of `day` and revalue every holding of
    it, snapshotting each account so the history shows the move."""
    cur.execute("""UPDATE securities SET close_price = %s, close_price_as_of = %s, price_source = %s, updated_at = NOW()
                   WHERE id = %s AND plaid_security_id IS NULL""", (price, day, source, security_id))
    cur.execute("""UPDATE holdings SET price = %s, value = round(quantity * %s, 2), price_as_of = %s, updated_at = NOW()
                   WHERE security_id = %s RETURNING account_id""", (price, price, day, security_id))
    for account_id in {r['account_id'] for r in cur.fetchall()}:
        snapshot_holdings(cur, account_id, day, 'holdings')


def refresh_manual_prices(cur, user_id):
    """Manual holdings with a ticker follow the latest close Plaid reports for it."""
    cur.execute("""
        WITH latest AS (
            SELECT DISTINCT ON (upper(ticker)) upper(ticker) AS t, close_price, close_price_as_of
            FROM securities WHERE plaid_security_id IS NOT NULL AND ticker IS NOT NULL AND close_price IS NOT NULL
            ORDER BY upper(ticker), close_price_as_of DESC NULLS LAST)
        UPDATE securities s SET close_price = l.close_price, close_price_as_of = l.close_price_as_of, updated_at = NOW()
        FROM latest l
        WHERE s.user_id = %s AND s.plaid_security_id IS NULL AND upper(s.ticker) = l.t
          AND (s.close_price_as_of IS NULL OR l.close_price_as_of > s.close_price_as_of)
        RETURNING s.id""", (user_id,))
    changed = [r['id'] for r in cur.fetchall()]
    if not changed:
        return
    cur.execute("""UPDATE holdings h SET price = s.close_price, value = round(h.quantity * s.close_price, 2),
                       price_as_of = s.close_price_as_of, updated_at = NOW()
                   FROM securities s WHERE s.id = h.security_id AND s.id = ANY(%s)
                   RETURNING h.account_id""", (changed,))
    for account_id in {r['account_id'] for r in cur.fetchall()}:
        snapshot_holdings(cur, account_id, today(), 'holdings')


# ── Plaid sync ───────────────────────────────────────────────────────────────────
def _upsert_security(cur, s):
    cur.execute("""
        INSERT INTO securities (plaid_security_id, ticker, name, type, asset_class, close_price, close_price_as_of, currency)
        VALUES (%(plaid_security_id)s, %(ticker)s, %(name)s, %(type)s, %(asset_class)s, %(close_price)s,
                %(close_price_as_of)s, %(currency)s)
        ON CONFLICT (plaid_security_id) DO UPDATE SET ticker = EXCLUDED.ticker, name = EXCLUDED.name,
            type = EXCLUDED.type, asset_class = EXCLUDED.asset_class,
            close_price = COALESCE(EXCLUDED.close_price, securities.close_price),
            close_price_as_of = COALESCE(EXCLUDED.close_price_as_of, securities.close_price_as_of),
            currency = EXCLUDED.currency, updated_at = NOW()
        RETURNING id""", s)
    return cur.fetchone()['id']


def sync_item(item_db_id):
    """Pull balances, holdings and investment transactions for one connection.
    Data that cannot be read or stored is a failed sync: nothing of it is kept."""
    try:
        return _sync_item(item_db_id)
    except (psycopg2.DataError, psycopg2.IntegrityError, psycopg2.ProgrammingError,
            AttributeError, KeyError, TypeError, ValueError):
        with cursor() as cur:
            cur.execute("""UPDATE plaid_items SET status = 'error', error_code = 'UNEXPECTED_DATA', last_attempt_at = NOW()
                           WHERE id = %s""", (item_db_id,))
        return {'ok': False, 'error': 'UNEXPECTED_DATA'}


def _price_day(value, today_):
    """The day a synced price is from, or None when Plaid does not say or says
    a day that cannot be right."""
    try:
        day = date.fromisoformat(str(value)[:10])
    except ValueError:
        return None
    return day if today_ - timedelta(days=PRICE_DAY_MAX_AGE) <= day <= today_ else None


def _sync_item(item_db_id):
    with cursor() as cur:
        cur.execute('SELECT * FROM plaid_items WHERE id = %s', (item_db_id,))
        item = cur.fetchone()
    if not item:
        return
    day = today_ = today()
    try:
        token = plaid_client.decrypt_token(item['access_token'])
        accounts, holdings, securities, investments = plaid_client.get_holdings(token)
        txns, txn_secs, window = [], [], None
        if investments:
            window = plaid_client.transactions_window(item['txns_synced_through'], day)
            try:
                txns, txn_secs = plaid_client.get_investment_transactions(token, *window)
            except PlaidError as exc:
                if exc.code not in plaid_client.NOT_READY_CODES | plaid_client.NO_INVESTMENTS_CODES:
                    raise
                window = None
    except PlaidError as exc:
        status = 'login_required' if exc.code in plaid_client.RELINK_CODES else 'error'
        with cursor() as cur:
            cur.execute("""UPDATE plaid_items SET status = %s, error_code = %s, last_attempt_at = NOW()
                           WHERE id = %s""", (status, exc.code, item_db_id))
        return {'ok': False, 'error': exc.code}

    with _values_lock, cursor() as cur:
        sec_ids = {}
        for s in securities + txn_secs:
            row = plaid_client.security_row(s)
            if row and row['plaid_security_id'] not in sec_ids:
                sec_ids[row['plaid_security_id']] = _upsert_security(cur, row)
        acct_ids = {}
        for a in accounts:
            kind = plaid_client.account_kind(a)
            cur.execute("""
                INSERT INTO accounts (user_id, source, plaid_item_id, plaid_account_id, name, official_name,
                    institution, mask, type, subtype, kind, category, currency)
                VALUES (%s, 'plaid', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (plaid_account_id) DO UPDATE SET plaid_item_id = EXCLUDED.plaid_item_id,
                    official_name = EXCLUDED.official_name, institution = EXCLUDED.institution, mask = EXCLUDED.mask,
                    type = EXCLUDED.type, subtype = EXCLUDED.subtype, kind = EXCLUDED.kind, closed_on = NULL
                RETURNING id""",
                (item['user_id'], item_db_id, a['account_id'], a.get('name') or 'Account', a.get('official_name'),
                 item['institution_name'], a.get('mask'), a.get('type') or 'other', a.get('subtype'), kind,
                 plaid_client.account_category(a), (a.get('balances') or {}).get('iso_currency_code') or 'USD'))
            acct_ids[a['account_id']] = cur.fetchone()['id']
        by_account = defaultdict(list)
        for h in holdings:
            row = plaid_client.holding_row(h)
            if row and row['account_id'] in acct_ids and row['security_id'] in sec_ids:
                row['price_as_of'] = _price_day(row['price_as_of'], today_)
                by_account[row['account_id']].append(row)
        for a in accounts:
            aid = acct_ids[a['account_id']]
            rows = by_account.get(a['account_id'], [])
            # Plaid reads a brokerage about once a day, so the prices it returns
            # are usually the last close: the value belongs to that day, not to
            # the day of this sync. Never before a day already synced, so the
            # latest value is always this one.
            day = today_
            if rows:
                day = max((r['price_as_of'] for r in rows if r['price_as_of']), default=today_)
                cur.execute("""SELECT MAX(day) AS day FROM account_values
                               WHERE account_id = %s AND source = 'sync' AND day <= %s""", (aid, today_))
                day = max(day, cur.fetchone()['day'] or day)
            if a.get('type') == 'investment' or rows:
                cur.execute('DELETE FROM holdings WHERE account_id = %s', (aid,))
                merged = {}
                for r in rows:  # Plaid can split one security into lots
                    key = sec_ids[r['security_id']]
                    m = merged.setdefault(key, {'quantity': 0.0, 'value': 0.0, 'cost_basis': None,
                                                'price': r['price'], 'price_as_of': r['price_as_of']})
                    m['quantity'] += r['quantity']
                    m['value'] += r['value']
                    if r['cost_basis'] is not None:
                        m['cost_basis'] = (m['cost_basis'] or 0) + r['cost_basis']
                for sid, m in merged.items():
                    cur.execute("""INSERT INTO holdings (account_id, security_id, quantity, price, value, cost_basis, price_as_of)
                                   VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                                (aid, sid, m['quantity'], m['price'], round(m['value'], 2), m['cost_basis'],
                                 m['price_as_of']))
                snapshot_holdings(cur, aid, day, 'sync')
            value = plaid_client.account_value(a)
            if value is not None:
                set_value(cur, aid, day, value, 'sync')
                # Later days held only estimates from live quotes on the old
                # positions; apply_quotes below writes them again from these.
                cur.execute("""DELETE FROM account_values WHERE account_id = %s AND day > %s AND source = 'holdings'
                               RETURNING day""", (aid, day))
                stale = [r['day'] for r in cur.fetchall()]
                if stale:
                    cur.execute('DELETE FROM holding_values WHERE account_id = %s AND day = ANY(%s)', (aid, stale))
        for t in txns:
            row = plaid_client.transaction_row(t)
            if not row or row['account_id'] not in acct_ids:
                continue
            row['account_id'] = acct_ids[row['account_id']]
            row['security_id'] = sec_ids.get(row['security_id'])
            cur.execute("""
                INSERT INTO investment_transactions (account_id, plaid_transaction_id, security_id, day, name, type,
                    subtype, quantity, price, amount, fees, source)
                VALUES (%(account_id)s, %(plaid_transaction_id)s, %(security_id)s, %(day)s, %(name)s, %(type)s,
                    %(subtype)s, %(quantity)s, %(price)s, %(amount)s, %(fees)s, 'plaid')
                ON CONFLICT (plaid_transaction_id) DO UPDATE SET security_id = EXCLUDED.security_id, day = EXCLUDED.day,
                    name = EXCLUDED.name, type = EXCLUDED.type, subtype = EXCLUDED.subtype,
                    quantity = EXCLUDED.quantity, price = EXCLUDED.price, amount = EXCLUDED.amount, fees = EXCLUDED.fees
                """, row)
        refresh_manual_prices(cur, item['user_id'])
        apply_quotes(cur)
        cur.execute("""UPDATE plaid_items SET status = 'ok', error_code = NULL, last_attempt_at = NOW(),
                           last_synced_at = NOW(), txns_synced_through = COALESCE(%s, txns_synced_through)
                       WHERE id = %s""", (window[1] if window else None, item_db_id))
    return {'ok': True, 'accounts': len(accounts), 'holdings': len(holdings), 'transactions': len(txns)}


# ── Live quotes ──────────────────────────────────────────────────────────────────
# {TICKER: (price, time)}: kept in memory only (one worker). After a restart the
# stored values stand until the first pass, about a minute later.
_quotes = {}
_quote_refused = set()
# Sync and the quote pass both rewrite holdings and the account value built from them.
_values_lock = threading.Lock()


def _quote_tickers(cur):
    cur.execute("""SELECT DISTINCT upper(s.ticker) AS t
                   FROM holdings h JOIN securities s ON s.id = h.security_id JOIN accounts a ON a.id = h.account_id
                   WHERE a.source = 'plaid' AND a.closed_on IS NULL AND s.plaid_security_id IS NOT NULL
                     AND s.ticker IS NOT NULL AND s.currency = 'USD' AND s.type = ANY(%s) AND h.quantity <> 0
                   ORDER BY 1""", (QUOTE_TYPES,))
    return [r['t'] for r in cur.fetchall() if prices.normalize(r['t'])]


def refresh_quotes():
    """Fetch a quote for every ticker held in a linked account, then reprice.
    A ticker that fails keeps the quote it had. Returns the number fetched."""
    with cursor() as cur:
        tickers = _quote_tickers(cur)
    fetched = 0
    for t in tickers:
        try:
            price, at, currency = prices.fetch_quote(t)
        except prices.PriceError as exc:
            if str(exc) == 'HTTPStatusError':   # refused or rate limited: stop asking this pass
                break
            continue
        if currency == 'USD':
            _quotes[t] = (price, at)
            fetched += 1
        time.sleep(0.2)
    for t in set(_quotes) - set(tickers):
        del _quotes[t]
    with _values_lock, cursor() as cur:
        apply_quotes(cur)
    return fetched


def apply_quotes(cur):
    """Reprice holdings from the quotes in memory and move each account's value
    by the difference. Callers hold _values_lock.

    A linked account's value is its last value plus what its repriced holdings
    gained (so cash and anything unquoted stay as synced), written as an
    estimate (`holdings`) on the quote's day; the next sync replaces it. A
    manual holding follows a linked security with the same ticker, as before."""
    quotes = dict(_quotes)
    if not quotes:
        return 0
    cur.execute("""SELECT h.account_id, h.security_id, h.quantity, h.price, h.value, h.price_as_of,
                          upper(s.ticker) AS t, a.source
                   FROM holdings h JOIN securities s ON s.id = h.security_id JOIN accounts a ON a.id = h.account_id
                   WHERE a.closed_on IS NULL AND s.currency = 'USD' AND upper(s.ticker) = ANY(%s)
                     AND ((s.plaid_security_id IS NOT NULL AND s.type = ANY(%s))
                          OR (s.plaid_security_id IS NULL AND s.brand IS NULL))
                   ORDER BY h.account_id, h.security_id FOR UPDATE OF h""", (list(quotes), QUOTE_TYPES))
    moved = {}
    t_ = today()
    for r in cur.fetchall():
        price, at = quotes[r['t']]
        day = at.astimezone(TZ).date()
        old, quantity, value = num(r['price']), float(r['quantity']), float(r['value'])
        if day > t_ or (r['price_as_of'] and day < r['price_as_of']) or not old or old <= 0 or not quantity:
            continue
        # Priced some other way than quantity x price (a bond, a contract): leave it.
        if abs(value - quantity * old) > max(0.02, abs(value) * 0.01):
            continue
        if abs(price / old - 1) > QUOTE_MAX_MOVE:
            if r['t'] not in _quote_refused:
                _quote_refused.add(r['t'])
                print(f'[quotes] {r["t"]}: quote is too far from the synced price; left out')
            continue
        if price == old and r['price_as_of'] == day:
            continue
        new = value if price == old else round(quantity * price, 2)
        cur.execute("""UPDATE holdings SET price = %s, value = %s, price_as_of = %s, updated_at = NOW()
                       WHERE account_id = %s AND security_id = %s""", (price, new, day, r['account_id'], r['security_id']))
        if new != value:
            m = moved.setdefault(r['account_id'], {'delta': 0.0, 'day': day, 'source': r['source']})
            m['delta'] += new - value
            m['day'] = max(m['day'], day)
    for account_id, m in moved.items():
        cur.execute('SELECT day, value FROM account_values WHERE account_id = %s ORDER BY day DESC LIMIT 1', (account_id,))
        last = cur.fetchone()
        day = max(m['day'], last['day']) if last else m['day']
        if m['source'] == 'manual':
            snapshot_holdings(cur, account_id, day, 'holdings')
            continue
        snapshot_holdings(cur, account_id, day, 'sync')
        if last:
            set_value(cur, account_id, day, round(float(last['value']) + m['delta'], 2), 'holdings')
    return len(moved)


def market_open(now):
    """Whether US stocks may be trading (holidays are not known: a pass then finds nothing new)."""
    return now.weekday() < 5 and dtime(9, 30) <= now.time() <= dtime(16, 15)


def _quote_scheduler():
    time.sleep(40)
    last = None
    while True:
        try:
            now = datetime.now(TZ)
            due = last is None or now - last >= timedelta(hours=QUOTE_IDLE_HOURS) or (
                market_open(now) and now - last >= timedelta(minutes=QUOTE_MINUTES - 0.5))
            if due and schema_ready():
                last = now
                refresh_quotes()
        except Exception as exc:  # never let the loop die
            print(f'[quotes] scheduler error: {type(exc).__name__}')
        time.sleep(60)


def prices_as_of(cur, user_id, account_id=None):
    """{'day', 'at'}: the day most of the linked holdings' value is priced at,
    and the time of the latest quote that day when live quotes set it (else
    None). None when no linked holding has a dated price."""
    cur.execute("""SELECT h.price_as_of AS day, array_agg(DISTINCT upper(s.ticker)) AS tickers
                   FROM holdings h JOIN securities s ON s.id = h.security_id JOIN accounts a ON a.id = h.account_id
                   WHERE a.user_id = %s AND a.source = 'plaid' AND a.closed_on IS NULL AND h.price_as_of IS NOT NULL
                     AND (a.id = %s OR (%s IS NULL AND a.included))
                   GROUP BY h.price_as_of ORDER BY SUM(h.value) DESC, h.price_as_of DESC LIMIT 1""",
                (user_id, account_id, account_id))
    row = cur.fetchone()
    if not row:
        return None
    times = [at for t, (_, at) in dict(_quotes).items() if t in set(row['tickers']) and at.astimezone(TZ).date() == row['day']]
    return {'day': row['day'].isoformat(), 'at': max(times).astimezone(TZ).isoformat() if times else None}


# ── CellarTracker ────────────────────────────────────────────────────────────────
_cellar = {'at': None, 'ok': None, 'error': None, 'bottles': None, 'unvalued': None, 'value': None}
_cellar_lock = threading.Lock()


def _cellar_user_ok(email):
    return not CELLARTRACKER_EMAIL or (email or '').lower() == CELLARTRACKER_EMAIL


def _cellar_linkable(account, email):
    return (cellartracker.enabled() and _cellar_user_ok(email) and account['source'] == 'manual'
            and account['kind'] == 'asset' and not account['closed_on'])


def _cellar_accounts(cur):
    """Open manual asset accounts, without holdings, linked to CellarTracker."""
    cur.execute("""SELECT a.id, a.notes, u.email,
                          (SELECT value FROM account_values v WHERE v.account_id = a.id ORDER BY day DESC LIMIT 1) AS last_value,
                          EXISTS (SELECT 1 FROM account_values v WHERE v.account_id = a.id AND v.day >= %s
                                  AND v.source = 'sync') AS synced_this_month
                   FROM accounts a JOIN users u ON u.id = a.user_id
                   WHERE a.source = 'manual' AND a.kind = 'asset' AND a.closed_on IS NULL
                     AND NOT EXISTS (SELECT 1 FROM holdings h WHERE h.account_id = a.id)""", (today().replace(day=1),))
    return [dict(r) for r in cur.fetchall() if cellartracker.is_linked(r['notes']) and _cellar_user_ok(r['email'])]


def sync_cellars(force=False):
    """Record today's cellar value on every linked account: once a month, or now
    when forced. Returns the result, or None when nothing was downloaded."""
    if not cellartracker.enabled():
        return None
    with _cellar_lock:
        now = time.time()
        if _cellar['at'] and now - _cellar['at'] < (CELLAR_MIN_SECONDS if force or _cellar['ok'] else CELLAR_RETRY_SECONDS):
            return None
        with cursor() as cur:
            linked = _cellar_accounts(cur)
        if not linked or (not force and all(a['synced_this_month'] for a in linked)):
            return None
        _cellar['at'] = now
        try:
            result = cellartracker.fetch_inventory()
            # A cellar that empties overnight is more likely a bad export than a party.
            if not result['bottles'] and any(a['last_value'] and a['last_value'] > 0 for a in linked):
                raise cellartracker.CellarTrackerError('CellarTracker: the export listed no bottles; value left as it was')
        except cellartracker.CellarTrackerError as exc:
            _cellar.update(ok=False, error=str(exc))
            print(f'[cellartracker] {exc}')
            return None
        with cursor() as cur:
            for a in linked:
                set_value(cur, a['id'], today(), result['value'], 'sync')
        _cellar.update(ok=True, error=None, **result)
        print(f'[cellartracker] {result["bottles"]} bottles valued for {len(linked)} account(s)')
        return result


def cellar_status():
    at = _cellar['at']
    return {**{k: v for k, v in _cellar.items() if k != 'at'},
            'at': datetime.fromtimestamp(at, timezone.utc).isoformat() if at else None}


def _scheduler():
    time.sleep(20)
    while True:
        try:
            sync_cellars()
        except Exception as exc:  # never let the loop die; never log secrets
            print(f'[cellartracker] scheduler error: {type(exc).__name__}')
        try:
            with cursor() as cur:
                cur.execute("""UPDATE plaid_items SET last_attempt_at = NOW()
                               WHERE id = (SELECT id FROM plaid_items
                                           WHERE status <> 'login_required'
                                             AND (last_attempt_at IS NULL OR last_attempt_at < NOW() - %s * INTERVAL '1 hour')
                                           ORDER BY last_attempt_at NULLS FIRST LIMIT 1
                                           FOR UPDATE SKIP LOCKED)
                               RETURNING id""", (SYNC_HOURS,))
                row = cur.fetchone()
            if row:
                sync_item(row['id'])
                continue
        except Exception as exc:  # never let the loop die; never log secrets
            print(f'[sync] scheduler error: {type(exc).__name__}')
        time.sleep(SCHEDULER_SECONDS)


# ── Index tracking prices ────────────────────────────────────────────────────────
def _tracked_tickers(cur, ticker=None):
    """{ticker: earliest day a close is needed} for every tracked manual account."""
    cur.execute("""SELECT a.track_ticker AS t, MIN(LEAST(COALESCE(a.track_ref_date, v.day), v.day)) AS start
                   FROM accounts a
                   JOIN LATERAL (SELECT day FROM account_values WHERE account_id = a.id ORDER BY day DESC LIMIT 1) v ON TRUE
                   WHERE a.track_ticker IS NOT NULL AND a.source = 'manual'""" + (' AND a.track_ticker = %s' if ticker else '') +
                """ GROUP BY a.track_ticker""", (ticker,) if ticker else ())
    return {r['t']: r['start'] for r in cur.fetchall()}


def refresh_prices(ticker=None, start=None):
    """Fetch closes for tracked tickers (or one) and store them. The whole needed
    range is re-read each time, so dividend adjustments stay consistent.
    Returns {ticker: rows stored}; a ticker that failed is left out."""
    with cursor() as cur:
        wanted = _tracked_tickers(cur, ticker)
    if ticker and start:
        wanted[ticker] = min(start, wanted.get(ticker, start))
    stored = {}
    for t, first in wanted.items():
        try:
            rows = prices.fetch_history(t, first - timedelta(days=10), today())
        except prices.PriceError as exc:
            print(f'[prices] {t}: {exc}')
            continue
        with cursor() as cur:
            psycopg2.extras.execute_values(cur, """
                INSERT INTO index_prices (ticker, day, close) VALUES %s
                ON CONFLICT (ticker, day) DO UPDATE SET close = EXCLUDED.close, updated_at = NOW()""",
                [(t, d, c) for d, c in rows])
        stored[t] = len(rows)
    return stored


def _price_scheduler():
    time.sleep(30)
    while True:
        try:
            if schema_ready():
                refresh_prices()
        except Exception as exc:  # never let the loop die
            print(f'[prices] scheduler error: {type(exc).__name__}')
        time.sleep(PRICE_REFRESH_HOURS * 3600)


def load_tracking(cur, specs):
    """specs: {account_id: (ticker, ref_day or None, base_day)}. Returns
    {account_id: {'ticker', 'ref_day', 'prices'}}; the prices are [(day, close)]."""
    if not specs:
        return {}
    first = min(min(r or b, b) for _, r, b in specs.values()) - timedelta(days=10)
    cur.execute('SELECT ticker, day, close FROM index_prices WHERE ticker = ANY(%s) AND day >= %s ORDER BY ticker, day',
                (list({t for t, _, _ in specs.values()}), first))
    by_ticker = defaultdict(list)
    for r in cur.fetchall():
        by_ticker[r['ticker']].append((r['day'], float(r['close'])))
    return {aid: {'ticker': t, 'ref_day': r or b, 'prices': by_ticker.get(t, [])} for aid, (t, r, b) in specs.items()}


def tracking_summary(track, base_value, through):
    """What the account page shows: the closes used and today's estimate."""
    ref = history.price_on(track['prices'], track['ref_day'])
    now = history.price_on(track['prices'], through)
    out = {'ticker': track['ticker'], 'ref_day': track['ref_day'].isoformat(), 'ref_price': ref and ref[1],
           'price': now and now[1], 'price_day': now and now[0].isoformat(), 'recorded_value': num(base_value),
           'value': None, 'change_pct': None}
    if ref and now and base_value is not None:
        out['value'] = round(float(base_value) * now[1] / ref[1], 2)
        out['change_pct'] = round((now[1] / ref[1] - 1) * 100, 2)
    return out


def _require_plaid():
    if not plaid_client.enabled():
        raise HTTPException(503, 'Plaid is not configured on this server')


def _own_item(cur, user_id, item_id):
    cur.execute('SELECT * FROM plaid_items WHERE id = %s AND user_id = %s', (item_id, user_id))
    item = cur.fetchone()
    if not item:
        raise HTTPException(404, 'Connection not found')
    return item


@app.get('/api/plaid/items')
def plaid_items(user: dict = Depends(current_user)):
    with cursor() as cur:
        cur.execute("""SELECT i.id, i.institution_name, i.status, i.error_code, i.last_synced_at, i.last_attempt_at,
                              i.created_at, COUNT(a.id) AS accounts
                       FROM plaid_items i LEFT JOIN accounts a ON a.plaid_item_id = i.id
                       WHERE i.user_id = %s GROUP BY i.id ORDER BY i.institution_name, i.id""", (user['id'],))
        return {'enabled': plaid_client.enabled(), 'items': [clean(r) for r in cur.fetchall()]}


class LinkBody(Body):
    item_id: Optional[int] = None


@app.post('/api/plaid/link-token')
def plaid_link_token(body: LinkBody, user: dict = Depends(current_user)):
    _require_plaid()
    access = None
    if body.item_id:
        with cursor() as cur:
            access = plaid_client.decrypt_token(_own_item(cur, user['id'], body.item_id)['access_token'])
    try:
        return {'link_token': plaid_client.create_link_token(user['id'], access)}
    except PlaidError as exc:
        raise HTTPException(502, f'Plaid: {exc.message}')


class ExchangeBody(Body):
    public_token: str = Field(min_length=1, max_length=500)
    institution_name: str = Field(default='', max_length=200)


@app.post('/api/plaid/exchange')
def plaid_exchange(body: ExchangeBody, user: dict = Depends(current_user)):
    _require_plaid()
    try:
        access, item_id = plaid_client.exchange_public_token(body.public_token)
    except PlaidError as exc:
        raise HTTPException(502, f'Plaid: {exc.message}')
    name = body.institution_name.strip() or plaid_client.institution_name(access)
    with cursor() as cur:
        cur.execute("""INSERT INTO plaid_items (user_id, item_id, access_token, institution_name, last_attempt_at)
                       VALUES (%s, %s, %s, %s, NOW())
                       ON CONFLICT (item_id) DO UPDATE SET access_token = EXCLUDED.access_token, status = 'ok'
                       RETURNING id""", (user['id'], item_id, plaid_client.encrypt_token(access), name))
        db_id = cur.fetchone()['id']
    return {'id': db_id, 'sync': sync_item(db_id)}


@app.post('/api/plaid/items/{item_id}/sync')
def plaid_sync(item_id: int, user: dict = Depends(current_user)):
    _require_plaid()
    with cursor() as cur:
        _own_item(cur, user['id'], item_id)
    result = sync_item(item_id)
    if not result['ok']:
        raise HTTPException(502, f"Plaid: {result['error']}")
    return result


@app.post('/api/plaid/items/{item_id}/reconnected')
def plaid_reconnected(item_id: int, user: dict = Depends(current_user)):
    with cursor() as cur:
        _own_item(cur, user['id'], item_id)
        cur.execute("UPDATE plaid_items SET status = 'ok', error_code = NULL WHERE id = %s", (item_id,))
    return sync_item(item_id)


@app.delete('/api/plaid/items/{item_id}')
def plaid_remove(item_id: int, user: dict = Depends(current_user)):
    """Disconnect. Its accounts stay as closed accounts (last counted
    yesterday, so net worth drops today), keeping their history."""
    with cursor() as cur:
        item = _own_item(cur, user['id'], item_id)
    if plaid_client.enabled():
        try:
            plaid_client.remove_item(plaid_client.decrypt_token(item['access_token']))
        except PlaidError as exc:
            if exc.code not in plaid_client.RELINK_CODES | {'TOKEN_KEY_MISMATCH', 'ITEM_NOT_FOUND'}:
                raise HTTPException(502, f'Plaid: {exc.message}')
    with cursor() as cur:
        cur.execute("""UPDATE accounts SET closed_on = %s, plaid_account_id = NULL
                       WHERE plaid_item_id = %s AND closed_on IS NULL""", (today() - timedelta(days=1), item_id))
        cur.execute('DELETE FROM holdings WHERE account_id IN (SELECT id FROM accounts WHERE plaid_item_id = %s)',
                    (item_id,))
        cur.execute('DELETE FROM plaid_items WHERE id = %s', (item_id,))
    return {'ok': True}


# ── Loading the user's data ──────────────────────────────────────────────────────
def load_accounts(cur, user_id, include_excluded=False):
    cur.execute("""
        SELECT a.*, i.status AS item_status, i.last_synced_at,
               v.value AS current_value, v.day AS value_day,
               (SELECT COUNT(*) FROM holdings h WHERE h.account_id = a.id) AS holdings_count
        FROM accounts a
        LEFT JOIN plaid_items i ON i.id = a.plaid_item_id
        LEFT JOIN LATERAL (SELECT value, day FROM account_values WHERE account_id = a.id
                           ORDER BY day DESC LIMIT 1) v ON TRUE
        WHERE a.user_id = %s""" + ('' if include_excluded else ' AND a.included') +
        ' ORDER BY a.closed_on NULLS FIRST, a.kind, a.institution, a.name', (user_id,))
    rows = [dict(r) for r in cur.fetchall()]
    tracked = {a['id']: (a['track_ticker'], a['track_ref_date'], a['value_day']) for a in rows if is_tracked(a)}
    tracks = load_tracking(cur, tracked)
    for a in rows:
        a['tracking'] = None
        if a['id'] in tracks:
            a['tracking'] = tracking_summary(tracks[a['id']], a['current_value'], today())
            if a['tracking']['value'] is not None:
                a['current_value'] = a['tracking']['value']
    return rows


def is_tracked(a):
    """Index tracking applies to a manual account valued directly (not by holdings)
    that has a recorded value."""
    return bool(a.get('track_ticker') and a['source'] == 'manual' and a.get('value_day')
                and not a.get('holdings_count'))


def load_observations(cur, account_ids, estimate=True):
    """{account_id: [(day, value)]}: recorded values, and for index-tracked
    accounts a daily estimate from the latest recorded value through today
    (estimate=False: recorded values only)."""
    obs = defaultdict(list)
    if not account_ids:
        return obs
    cur.execute("""SELECT account_id, day, value FROM account_values WHERE account_id = ANY(%s)
                   ORDER BY account_id, day""", (list(account_ids),))
    for r in cur.fetchall():
        obs[r['account_id']].append((r['day'], float(r['value'])))
    if not estimate:
        return obs
    cur.execute("""SELECT a.id, a.track_ticker, a.track_ref_date FROM accounts a
                   WHERE a.id = ANY(%s) AND a.track_ticker IS NOT NULL AND a.source = 'manual'
                     AND NOT EXISTS (SELECT 1 FROM holdings h WHERE h.account_id = a.id)""", (list(account_ids),))
    specs = {r['id']: (r['track_ticker'], r['track_ref_date'], obs[r['id']][-1][0])
             for r in cur.fetchall() if obs.get(r['id'])}
    for aid, track in load_tracking(cur, specs).items():
        obs[aid] = history.tracked_observations(obs[aid], track['prices'], track['ref_day'], today())
    return obs


def load_snapshots(cur, account_ids, by='class'):
    """{account_id: {day: {key: value}}} where key is an asset class or security id."""
    out = defaultdict(lambda: defaultdict(dict))
    if not account_ids:
        return out
    cur.execute("""SELECT hv.account_id, hv.day, hv.security_id, hv.value,
                          COALESCE(s.class_override, s.asset_class) AS cls
                   FROM holding_values hv JOIN securities s ON s.id = hv.security_id
                   WHERE hv.account_id = ANY(%s)""", (list(account_ids),))
    for r in cur.fetchall():
        key = r['cls'] if by == 'class' else r['security_id']
        snap = out[r['account_id']][r['day']]
        snap[key] = snap.get(key, 0.0) + float(r['value'])
    return out


def account_class(acct):
    return CATEGORY_CLASS.get(acct['category'], 'Cash' if acct['type'] == 'depository' else 'Other')


def entities_for(accounts):
    return {a['id']: {'sign': -1 if a['kind'] == 'liability' else 1, 'closed_at': a['closed_on'],
                      'account': a} for a in accounts}


def net_worth_daily(cur, user_id, group='total'):
    """(days, {group: [values]}) from the first observation to today."""
    accounts = load_accounts(cur, user_id)
    obs = load_observations(cur, [a['id'] for a in accounts])
    start = history.first_day(obs) or today()
    days = history.days_between(start, today())
    ents = entities_for(accounts)
    if group == 'asset_class':
        return days, class_series(cur, accounts, obs, days)
    keys = {
        'total': lambda e: 'Net worth',
        'account': lambda e: e['account']['id'],
        'category': lambda e: e['account']['category'],
        'kind': lambda e: 'Liabilities' if e['sign'] < 0 else 'Assets',
        'institution': lambda e: e['account']['institution'] or 'Manual',
    }
    return days, history.grouped_daily(ents, obs, days, keys[group])


def class_series(cur, accounts, obs, days, moves=None):
    """Assets by asset class per day: each account's value split by the class mix
    of its latest holdings snapshot (or its own class when it has none).

    With moves ({account_id: {day: value}}, from account_moves), returns
    (series, {class: {day: value}}): each account's appearance split by its mix
    that day, and its closure by its mix the day before."""
    assets = [a for a in accounts if a['kind'] == 'asset']
    snaps = load_snapshots(cur, [a['id'] for a in assets])
    out = defaultdict(lambda: [0.0] * len(days))
    class_moves = defaultdict(lambda: defaultdict(float))
    index = {d: i for i, d in enumerate(days)}
    for a in assets:
        values = history.carry_forward(obs.get(a['id'], []), days, a['closed_on'])
        mine = (moves or {}).get(a['id'], {})
        # Day index whose split prices each move: the day itself when it adds
        # value, the day before when it takes value away (closed: 0 that day).
        want = {}
        for d, v in mine.items():
            i = index.get(d if v >= 0 else d - timedelta(days=1))
            if i is not None:
                want.setdefault(i, []).append((d, v))
        snap_days = sorted(snaps.get(a['id'], {}))
        j, mix = 0, None
        for i, d in enumerate(days):
            while j < len(snap_days) and snap_days[j] <= d:
                mix = snaps[a['id']][snap_days[j]]
                j += 1
            v = values[i]
            if not v:
                continue
            total = sum(mix.values()) if mix else 0
            split = {cls: cv / total for cls, cv in mix.items()} if total > 0 else {account_class(a): 1.0}
            for cls, share in split.items():
                out[cls][i] += v * share
            for d, mv in want.get(i, []):
                for cls, share in split.items():
                    class_moves[cls][d] += mv * share
    series = {k: [round(x, 2) for x in vals] for k, vals in out.items()}
    return series if moves is None else (series, class_moves)


def account_moves(accounts, obs):
    """{account_id: {day: value}}: each account's first value on the day it
    appears, and minus its last value on the day after it closes. Unsigned."""
    t = today()
    return {a['id']: history.account_moves(obs.get(a['id'], []), a['closed_on'], t) for a in accounts}


def grouped_moves(accounts, moves, key=lambda a: 'all'):
    """Signed moves (liabilities negative) summed per group: {group: {day: value}}."""
    out = defaultdict(lambda: defaultdict(float))
    for a in accounts:
        sign = -1 if a['kind'] == 'liability' else 1
        for d, v in moves.get(a['id'], {}).items():
            out[key(a)][d] += sign * v
    return out


def change_since(days, totals, start, moves=None):
    """Change in totals from the closing value on/before `start` to the latest,
    apart from accounts added or closed since then (moves: {day: value})."""
    if not days:
        return None
    idx = max((i for i, d in enumerate(days) if d <= start), default=0)
    base = totals[idx]
    change = history.real_change(totals, moves or {}, days, idx, len(days) - 1)
    return {'change': change, 'pct': None if not base else round(change / abs(base) * 100, 2),
            'since': days[idx].isoformat()}


# ── Summary (portfolio view) ─────────────────────────────────────────────────────
@app.get('/api/summary')
def summary(user: dict = Depends(current_user)):
    with cursor() as cur:
        accounts = load_accounts(cur, user['id'])
        days, groups = net_worth_daily(cur, user['id'], 'kind')
        moves = grouped_moves(accounts, account_moves(accounts, load_observations(cur, [a['id'] for a in accounts])))['all']
        totals = [a + b for a, b in zip(groups.get('Assets', [0.0] * len(days)),
                                       groups.get('Liabilities', [0.0] * len(days)))]
        cur.execute("""
            SELECT s.id, s.ticker, s.name, COALESCE(s.class_override, s.asset_class) AS asset_class,
                   SUM(h.quantity) AS quantity, SUM(h.value) AS value, SUM(h.cost_basis) AS cost_basis,
                   COUNT(*) FILTER (WHERE h.cost_basis IS NULL) AS missing_basis, MAX(s.close_price) AS price
            FROM holdings h JOIN securities s ON s.id = h.security_id JOIN accounts a ON a.id = h.account_id
            WHERE a.user_id = %s AND a.included AND a.closed_on IS NULL
            GROUP BY s.id ORDER BY SUM(h.value) DESC""", (user['id'],))
        positions = [clean(r) for r in cur.fetchall()]
        cur.execute('SELECT id, institution_name, status, error_code FROM plaid_items WHERE user_id = %s AND status <> %s',
                    (user['id'], 'ok'))
        problems = [clean(r) for r in cur.fetchall()]
        priced = prices_as_of(cur, user['id'])
    t = today()
    live = [a for a in accounts if not a['closed_on']]
    with_holdings = {a['id'] for a in live if a['holdings_count']}
    by_class = defaultdict(float)
    for p in positions:
        by_class[p['asset_class']] += p['value'] or 0
    for a in live:
        if a['kind'] == 'asset' and a['id'] not in with_holdings and a['current_value']:
            by_class[account_class(a)] += float(a['current_value'])
    by_category, by_institution = defaultdict(float), defaultdict(float)
    for a in live:
        v = float(a['current_value'] or 0) * (-1 if a['kind'] == 'liability' else 1)
        by_category[a['category']] += v
        by_institution[a['institution'] or 'Manual'] += v
    gain_rows = [p for p in positions if p['cost_basis'] is not None and not p['missing_basis']]
    cost = sum(p['cost_basis'] for p in gain_rows)
    gain = sum(p['value'] for p in gain_rows) - cost
    assets = groups.get('Assets', [0.0])[-1] if days else 0
    liabilities = -groups.get('Liabilities', [0.0])[-1] if days else 0
    return {
        'as_of': t.isoformat(),
        'prices': priced,
        'net_worth': round(totals[-1], 2) if totals else 0,
        'assets': round(assets, 2), 'liabilities': round(liabilities, 2),
        'invested': round(sum(p['value'] or 0 for p in positions), 2),
        'changes': {k: change_since(days, totals, s, moves) for k, s in {
            '1D': t - timedelta(days=1), '1W': t - timedelta(days=7), '1M': t - timedelta(days=30),
            'YTD': date(t.year - 1, 12, 31), '1Y': t - timedelta(days=365)}.items()},
        'unrealized': {'cost_basis': round(cost, 2), 'gain': round(gain, 2),
                       'pct': None if not cost else round(gain / cost * 100, 2),
                       'covered_value': round(sum(p['value'] for p in gain_rows), 2)},
        'allocation': {
            'asset_class': sorted([{'name': k, 'value': round(v, 2)} for k, v in by_class.items() if v], key=lambda x: -x['value']),
            'category': sorted([{'name': k, 'value': round(v, 2)} for k, v in by_category.items() if v], key=lambda x: -x['value']),
            'institution': sorted([{'name': k, 'value': round(v, 2)} for k, v in by_institution.items() if v], key=lambda x: -x['value']),
            'account': sorted([{'id': a['id'], 'name': a['name'], 'value': float(a['current_value'] or 0) * (-1 if a['kind'] == 'liability' else 1)}
                               for a in live if a['current_value']], key=lambda x: -x['value']),
        },
        'top_holdings': positions[:15],
        'problems': problems,
        'spark': [round(v, 2) for v in totals[-90:]],
    }


# ── Net worth history ────────────────────────────────────────────────────────────
@app.get('/api/networth')
def networth(granularity: str = Query('daily', pattern='^(daily|weekly|monthly|annual)$'),
             range: str = Query('ALL', alias='range', pattern='^(1M|3M|6M|YTD|1Y|3Y|5Y|ALL)$'),
             group: str = Query('total', pattern='^(total|account|category|kind|institution|asset_class)$'),
             user: dict = Depends(current_user)):
    with cursor() as cur:
        days, groups = net_worth_daily(cur, user['id'], group)
        names = {}
        if group == 'account':
            cur.execute('SELECT id, name, institution FROM accounts WHERE user_id = %s', (user['id'],))
            names = {r['id']: r['name'] for r in cur.fetchall()}
        _, totals_g = net_worth_daily(cur, user['id'], 'total') if group != 'total' else (days, groups)
        accounts = load_accounts(cur, user['id'])
        moves = grouped_moves(accounts, account_moves(accounts, load_observations(cur, [a['id'] for a in accounts])))['all']
    totals = totals_g.get('Net worth', [0.0] * len(days))
    if not days:
        return {'points': [], 'series': [], 'flows': []}
    start = history.range_start(range, days[-1], days[0])
    # Closing value of the period before the window, so the first change is real.
    lo = max(0, next(i for i, d in enumerate(days) if d >= start) - 1)
    idx = history.resample_index(days, granularity)
    picks = [i for i in idx if i >= lo]
    # Each point's change since the one before, apart from accounts added or closed.
    points = []
    for n, i in enumerate(picks):
        c = p = None
        if n:
            prev = totals[picks[n - 1]]
            c = history.real_change(totals, moves, days, picks[n - 1], i)
            p = None if not prev else round(c / abs(prev) * 100, 2)
        points.append({'day': days[i].isoformat(), 'period': history.period_key(days[i], granularity),
                       'value': round(totals[i], 2), 'change': c, 'pct': p})
    if granularity == 'daily' and len(points) > 1 and days[picks[0]] < start:
        points = points[1:]
    first_idx = picks[len(picks) - len(points)]
    range_change = history.real_change(totals, moves, days, first_idx, picks[-1])
    base = totals[first_idx]
    series = []
    if group != 'total':
        for key, vals_g in sorted(groups.items(), key=lambda kv: -abs(kv[1][-1])):
            if not any(vals_g[i] for i in picks):
                continue
            series.append({'key': key, 'name': names.get(key, key) if group == 'account' else key,
                           'values': [round(vals_g[i], 2) for i in picks[-len(points):]]})
    return {'granularity': granularity, 'range': range, 'group': group, 'points': points, 'series': series,
            'change': {'change': range_change, 'pct': None if not base else round(range_change / abs(base) * 100, 2),
                       'since': days[first_idx].isoformat()}}


def flow_maps(accounts, obs, txns, days):
    """({day: net deposits}, {day: investment income}, {day: value of accounts added or closed})."""
    deposits, income = defaultdict(float), defaultdict(float)
    for t in txns:
        sub = (t['subtype'] or '').lower()
        if t['type'] in ('cash', 'transfer') and sub in FLOW_SUBTYPES:
            deposits[t['day']] += -float(t['amount'])
        if any(w in sub for w in ('dividend', 'interest', 'capital gain')):
            income[t['day']] += -float(t['amount'])
    # An account's first value (and its value going to 0 when closed) moves net
    # worth without being a gain: report it apart from the change.
    opened = grouped_moves(accounts, account_moves(accounts, obs))['all']
    return deposits, income, opened


@app.get('/api/flows')
def flows(granularity: str = Query('monthly', pattern='^(weekly|monthly|annual)$'),
          range: str = Query('1Y', pattern='^(3M|6M|YTD|1Y|3Y|5Y|ALL)$'),
          user: dict = Depends(current_user)):
    """Change in net worth per period, split into net deposits and market movement,
    plus investment income (dividends and interest) from linked activity."""
    with cursor() as cur:
        days, groups = net_worth_daily(cur, user['id'], 'total')
        accounts = load_accounts(cur, user['id'])
        obs = load_observations(cur, [a['id'] for a in accounts])
        cur.execute("""SELECT t.day, t.type, t.subtype, t.amount FROM investment_transactions t
                       JOIN accounts a ON a.id = t.account_id WHERE a.user_id = %s AND a.included""", (user['id'],))
        txns = cur.fetchall()
    if not days:
        return {'periods': []}
    deposits, income, opened = flow_maps(accounts, obs, txns, days)
    totals = groups.get('Net worth', [0.0] * len(days))
    periods = history.flows_by_period(days, totals, deposits, granularity, opened)
    start = history.range_start(range, days[-1], days[0])
    start_key = history.period_key(start, granularity)
    inc = defaultdict(float)
    for d, v in income.items():
        inc[history.period_key(d, granularity)] += v
    out = [{**p, 'income': round(inc.get(p['period'], 0.0), 2)} for p in periods if p['period'] >= start_key]
    return {'granularity': granularity, 'periods': out}


# ── Weekly summary (weekly-review routine) ───────────────────────────────────────
def _summary_token_ok(request):
    """The weekly-summary token, and only on that route. Never a session."""
    if not re.fullmatch(r'[0-9a-f]{64}', WEEKLY_SUMMARY_TOKEN_SHA256) or not WEEKLY_SUMMARY_EMAIL:
        return False
    m = re.fullmatch(r'Bearer (\S{20,256})', request.headers.get('authorization') or '')
    if not m:
        return False
    return hmac.compare_digest(hashlib.sha256(m.group(1).encode()).hexdigest(), WEEKLY_SUMMARY_TOKEN_SHA256)


def _pct(change, base):
    return None if not base else round(change / abs(base) * 100, 2)


def weekly_summary_data(cur, user_id, monday):
    """One Monday-Sunday week of net worth for the weekly review: where it ended,
    what moved it, and how far the figures can be trusted. A week in progress
    ends today."""
    accounts = load_accounts(cur, user_id)
    obs = load_observations(cur, [a['id'] for a in accounts])
    first = history.first_day(obs)
    end = min(monday + timedelta(days=6), today())
    if not first or end < first or monday > today():
        return {'status': 'no-data', 'firstDay': first.isoformat() if first else None}
    days = history.days_between(first, today())
    ents = entities_for(accounts)
    cur.execute("""SELECT t.day, t.type, t.subtype, t.amount FROM investment_transactions t
                   JOIN accounts a ON a.id = t.account_id WHERE a.user_id = %s AND a.included""", (user_id,))
    deposits, income, opened = flow_maps(accounts, obs, cur.fetchall(), days)
    totals = history.grouped_daily(ents, obs, days, lambda e: 'all').get('all', [0.0] * len(days))
    kinds = history.grouped_daily(ents, obs, days, lambda e: 'liabilities' if e['sign'] < 0 else 'assets')
    by_account = history.grouped_daily(ents, obs, days, lambda e: e['account']['id'])
    by_category = history.grouped_daily(ents, obs, days, lambda e: e['account']['category'])
    moves = account_moves(accounts, obs)
    account_mv = grouped_moves(accounts, moves, lambda a: a['id'])
    category_mv = grouped_moves(accounts, moves, lambda a: a['category'])
    classes, class_mv = class_series(cur, accounts, obs, days, moves)

    def at(series, day):
        # Before the first observation the opening value stands in, as in /api/flows.
        return series[min(max((day - first).days, 0), len(series) - 1)]

    def real(series, mv, base, close):
        """Change from the close of `base` to the close of `close`, apart from
        accounts added or closed in between."""
        return round(at(series, close) - at(series, base) - history.moves_in(mv, max(base, first), close), 2)

    def period(base, close):
        """Change from the close of `base` to the close of `close`, split by cause."""
        lo, hi = max(base + timedelta(days=1), first + timedelta(days=1)), close
        span = history.days_between(lo, hi) if lo <= hi else []
        dep = round(sum(deposits.get(d, 0.0) for d in span), 2)
        added = round(sum(opened.get(d, 0.0) for d in span), 2)
        moved = round(at(totals, close) - at(totals, base), 2)
        change = round(moved - added, 2)
        return {'since': max(base, first).isoformat(), 'netWorth': round(at(totals, close), 2),
                'change': change, 'changePct': _pct(change, at(totals, base)), 'netWorthChange': moved,
                'deposits': dep, 'accountsAddedOrClosed': added, 'market': round(change - dep, 2),
                'income': round(sum(income.get(d, 0.0) for d in span), 2)}

    base = monday - timedelta(days=1)
    current = period(base, end)
    current.update({
        'assets': round(at(kinds.get('assets', [0.0]), end), 2),
        'liabilities': round(-at(kinds.get('liabilities', [0.0]), end), 2),
        'byCategory': sorted(({'name': k, 'value': round(at(v, end), 2), 'change': real(v, category_mv.get(k, {}), base, end)}
                              for k, v in by_category.items() if at(v, end) or at(v, base)), key=lambda r: -abs(r['value'])),
        'byAssetClass': sorted(({'name': k, 'value': round(at(v, end), 2), 'change': real(v, class_mv.get(k, {}), base, end)}
                                for k, v in classes.items() if at(v, end) or at(v, base)), key=lambda r: -abs(r['value'])),
    })
    movers = []
    for a in accounts:
        series = by_account.get(a['id'])
        if not series:
            continue
        change = real(series, account_mv.get(a['id'], {}), base, end)
        if change:
            movers.append({'name': a['name'], 'institution': a['institution'], 'category': a['category'],
                           'source': a['source'], 'value': round(at(series, end), 2), 'change': change})
    current['movers'] = sorted(movers, key=lambda r: -abs(r['change']))[:8]

    month_base = end.replace(day=1) - timedelta(days=1)
    previous = period(base - timedelta(days=7), base) if base >= first else None

    # How far to trust it: linked accounts refresh themselves; manual ones are
    # only as fresh as their last recorded value.
    # Index-tracked accounts are estimated daily from their ticker: stale only
    # when the ticker's closes stop arriving, not when no value was recorded.
    live = [a for a in accounts if not a['closed_on'] or a['closed_on'] >= end]
    recorded = load_observations(cur, [a['id'] for a in live], estimate=False)
    gross = manual_gross = 0.0
    stale_manual, stale_linked, tracked, manual_count = [], [], [], 0
    for a in live:
        seen = [d for d, _ in recorded.get(a['id'], []) if d <= end]
        if not seen:
            continue
        value = abs(at(by_account[a['id']], end))
        gross += value
        age = (end - seen[-1]).days
        row = {'name': a['name'], 'institution': a['institution'], 'category': a['category'],
               'value': round(at(by_account[a['id']], end), 2), 'lastValued': seen[-1].isoformat(), 'daysOld': age}
        t = a.get('tracking')
        price_age = (end - date.fromisoformat(t['price_day'])).days if t and t['price_day'] else None
        if t and t['value'] is not None:
            tracked.append({**row, 'ticker': t['ticker'], 'referenceDate': t['ref_day'],
                            'recordedValue': t['recorded_value'], 'priceAsOf': t['price_day']})
        if a['source'] == 'manual':
            manual_count += 1
            manual_gross += value
            fresh_estimate = price_age is not None and price_age <= STALE_PRICE_DAYS
            if age > STALE_MANUAL_DAYS and not fresh_estimate:
                stale_manual.append(row)
        elif age > STALE_LINKED_DAYS:
            stale_linked.append(row)
    cur.execute('SELECT institution_name, status FROM plaid_items WHERE user_id = %s AND status <> %s', (user_id, 'ok'))
    quality = {
        'accounts': len(live), 'manualAccounts': manual_count,
        'manualSharePct': None if not gross else round(manual_gross / gross * 100, 1),
        'staleManual': sorted(stale_manual, key=lambda r: -abs(r['value']))[:12],
        'staleLinked': sorted(stale_linked, key=lambda r: -abs(r['value']))[:12],
        'staleValue': round(sum(abs(r['value']) for r in stale_manual + stale_linked), 2),
        'connectionProblems': [{'institution': r['institution_name'], 'status': r['status']} for r in cur.fetchall()],
        'indexTracked': sorted(tracked, key=lambda r: -abs(r['value']))[:12],
    }
    return {'status': 'ok', 'asOf': end.isoformat(), 'partialWeek': end < monday + timedelta(days=6),
            'current': current, 'previous': previous,
            'monthToDate': period(month_base, end) if month_base >= first else None,
            'quality': quality}


@app.get('/api/weekly-summary')
def weekly_summary(request: Request, week: str = ''):
    """Contract: weekly-review docs/weekly-summary-contract.md. 404 unless the
    route is configured and the token matches; the token works nowhere else."""
    if not _summary_token_ok(request):
        return JSONResponse({'error': 'not found'}, status_code=404)
    try:
        monday = date.fromisoformat(week) if re.fullmatch(r'\d{4}-\d{2}-\d{2}', week) else None
        sunday = monday and monday + timedelta(days=6)
    except (ValueError, OverflowError):
        monday = None
    if monday is None or monday.weekday() != 0:
        return JSONResponse({'error': 'week must be a Monday (YYYY-MM-DD)'}, status_code=400)
    try:
        with cursor() as cur:
            cur.execute('SELECT id FROM users WHERE lower(email) = %s', (WEEKLY_SUMMARY_EMAIL,))
            user = cur.fetchone()
            data = weekly_summary_data(cur, user['id'], monday) if user else {'status': 'no-account'}
    except Exception as e:
        print(f'[weekly-summary] {type(e).__name__}')
        return JSONResponse({'error': 'internal'}, status_code=500)
    return {'version': 1, 'app': 'portfolio',
            'week': {'start': monday.isoformat(), 'end': sunday.isoformat()},
            'generatedAt': datetime.now(timezone.utc).isoformat(), 'data': data}


# ── Home values (monthly routine) ────────────────────────────────────────────────
def _note_line(account, key):
    """The text after a `Key:` line in the account's notes, or None."""
    for line in (account['notes'] or '').splitlines():
        m = re.match(r'\s*' + re.escape(key) + r'\s*:\s*(.+)', line, re.I)
        if m:
            return m.group(1).strip()
    return None


def _home_address(account):
    """The address to look a home up by: an `Address:` line in the account's
    notes, or else its name."""
    return _note_line(account, 'address') or account['name']


def _homes(cur, user_id):
    """Open manual real-estate assets whose value is recorded directly."""
    return [a for a in load_accounts(cur, user_id, include_excluded=True)
            if a['source'] == 'manual' and a['kind'] == 'asset' and a['category'] == 'Real estate'
            and not a['closed_on'] and not a['holdings_count']]


def _home_values_user(request, cur):
    """The summary token's user, when home values are turned on; else None."""
    if not HOME_VALUES_WRITE or not _summary_token_ok(request):
        return None
    cur.execute('SELECT id FROM users WHERE lower(email) = %s', (WEEKLY_SUMMARY_EMAIL,))
    return cur.fetchone()


@app.get('/api/home-values')
def home_values(request: Request):
    """The homes the monthly routine may revalue, with the address to look each
    up by. Same token and 404 rules as the weekly summary, and off unless
    HOME_VALUES_WRITE is set."""
    with cursor() as cur:
        user = _home_values_user(request, cur)
        if not user:
            return JSONResponse({'error': 'not found'}, status_code=404)
        homes = [{'id': a['id'], 'name': a['name'], 'address': _home_address(a),
                  'value': num(a['current_value']), 'lastValued': a['value_day'].isoformat() if a['value_day'] else None}
                 for a in _homes(cur, user['id'])]
    return {'asOf': today().isoformat(), 'maxMovePct': round(HOME_VALUE_MAX_MOVE * 100), 'homes': homes}


class HomeValueBody(Body):
    value: float = Field(gt=0, lt=1e9)


@app.post('/api/home-values/{account_id}')
def home_value_set(account_id: int, body: HomeValueBody, request: Request):
    """Record today's value for one home. This is the only thing the summary
    token can change: a manual real-estate asset, today, within a set distance
    of its last value. Anything further off is refused for the owner to enter."""
    with cursor() as cur:
        user = _home_values_user(request, cur)
        if not user:
            return JSONResponse({'error': 'not found'}, status_code=404)
        home = next((a for a in _homes(cur, user['id']) if a['id'] == account_id), None)
        if not home:
            return JSONResponse({'error': 'not a home this route can revalue'}, status_code=404)
        last = num(home['current_value'])
        value = round(body.value, 2)
        if not last or last <= 0:
            return JSONResponse({'error': 'the home has no value yet; enter the first one in the app'}, status_code=422)
        move = abs(value - last) / last
        if move > HOME_VALUE_MAX_MOVE:
            return JSONResponse({'error': f'{value:.0f} is {move * 100:.0f}% from the last value {last:.0f}; '
                                          f'more than {HOME_VALUE_MAX_MOVE * 100:.0f}% must be entered in the app'},
                                status_code=422)
        set_value(cur, account_id, today(), value, 'manual')
    return {'id': account_id, 'day': today().isoformat(), 'value': value, 'previous': last}


# ── Watch values (monthly routine) ───────────────────────────────────────────────
def _watches(cur, user_id):
    """Manual holdings named by brand and reference, in open manual accounts,
    one row per watch security (a watch held twice is priced once)."""
    cur.execute("""SELECT s.id, s.name, s.brand, s.reference, s.close_price, s.close_price_as_of,
                          SUM(h.quantity) AS quantity
                   FROM securities s JOIN holdings h ON h.security_id = s.id JOIN accounts a ON a.id = h.account_id
                   WHERE s.user_id = %s AND s.plaid_security_id IS NULL AND s.reference IS NOT NULL
                     AND a.user_id = %s AND a.source = 'manual' AND a.closed_on IS NULL
                   GROUP BY s.id ORDER BY s.id""", (user_id, user_id))
    return cur.fetchall()


def _watch_values_user(request, cur):
    """The summary token's user, when watch values are turned on; else None."""
    if not WATCH_VALUES_WRITE or not _summary_token_ok(request):
        return None
    cur.execute('SELECT id FROM users WHERE lower(email) = %s', (WEEKLY_SUMMARY_EMAIL,))
    return cur.fetchone()


@app.get('/api/watch-values')
def watch_values(request: Request):
    """The watches the monthly routine may reprice, by brand and reference.
    Same token and 404 rules as the weekly summary, and off unless
    WATCH_VALUES_WRITE is set."""
    with cursor() as cur:
        user = _watch_values_user(request, cur)
        if not user:
            return JSONResponse({'error': 'not found'}, status_code=404)
        watches = [{'id': w['id'], 'name': w['name'], 'brand': w['brand'], 'reference': w['reference'],
                    'quantity': num(w['quantity']), 'price': num(w['close_price']),
                    'lastValued': w['close_price_as_of'].isoformat() if w['close_price_as_of'] else None}
                   for w in _watches(cur, user['id'])]
        accounts = [{'id': a['id'], 'name': a['name'], 'notes': (a['notes'] or '')[:1000],
                     'value': num(a['current_value']),
                     'lastValued': a['value_day'].isoformat() if a['value_day'] else None}
                    for a in _watch_accounts(cur, user['id'])]
    return {'asOf': today().isoformat(), 'maxMovePct': round(WATCH_VALUE_MAX_MOVE * 100), 'watches': watches,
            'accounts': accounts}


@app.post('/api/watch-values/accounts/{account_id}')
def watch_account_value_set(account_id: int, body: HomeValueBody, request: Request):
    """Record today's value for a watch kept as its own account. Same rules
    as a watch holding: today only, and within a set distance of the last value."""
    with cursor() as cur:
        user = _watch_values_user(request, cur)
        if not user:
            return JSONResponse({'error': 'not found'}, status_code=404)
        acct = next((a for a in _watch_accounts(cur, user['id']) if a['id'] == account_id), None)
        if not acct:
            return JSONResponse({'error': 'not a watch this route can revalue'}, status_code=404)
        last = num(acct['current_value'])
        value = round(body.value, 2)
        if not last or last <= 0:
            return JSONResponse({'error': 'the watch has no value yet; enter the first one in the app'}, status_code=422)
        move = abs(value - last) / last
        if move > WATCH_VALUE_MAX_MOVE:
            return JSONResponse({'error': f'{value:.0f} is {move * 100:.0f}% from the last value {last:.0f}; '
                                          f'more than {WATCH_VALUE_MAX_MOVE * 100:.0f}% must be entered in the app'},
                                status_code=422)
        set_value(cur, account_id, today(), value, 'manual')
    return {'id': account_id, 'day': today().isoformat(), 'value': value, 'previous': last}


WATCH_BRANDS = re.compile(
    r'\b(rolex|cartier|omega|tudor|patek|audemars|vacheron|jaeger|lange|breitling|panerai|iwc|tag heuer|'
    r'heuer|grand seiko|seiko|hublot|longines|zenith|blancpain|breguet|chopard|bulgari|bvlgari|tissot|'
    r'oris|hermes|herm\u00e8s|piaget|richard mille|ulysse nardin|girard|glash\u00fctte|nomos|bell & ross)\b', re.I)
NOT_WATCH_CATEGORIES = {'Real estate', 'Vehicles', 'Cash', 'Loans', 'Credit cards', 'Taxes', 'Retirement', 'Taxable',
                        'Education & health', 'Crypto'}


def _watch_accounts(cur, user_id):
    """Open manual assets valued directly whose name or notes name a watch
    brand: a watch kept as its own account, described in its notes."""
    return [a for a in load_accounts(cur, user_id, include_excluded=True)
            if a['source'] == 'manual' and a['kind'] == 'asset' and not a['closed_on']
            and not a['holdings_count'] and not is_tracked(a) and a['category'] not in NOT_WATCH_CATEGORIES
            and WATCH_BRANDS.search(f"{a['name']}\n{a['notes'] or ''}")]


class WatchValueBody(Body):
    price: float = Field(gt=0, lt=1e8)


@app.post('/api/watch-values/{security_id}')
def watch_value_set(security_id: int, body: WatchValueBody, request: Request):
    """Record today's market price for one watch (per watch, not per holding).
    The only other thing the summary token can change: a manual watch holding,
    today, within a set distance of its last price."""
    with cursor() as cur:
        user = _watch_values_user(request, cur)
        if not user:
            return JSONResponse({'error': 'not found'}, status_code=404)
        watch = next((w for w in _watches(cur, user['id']) if w['id'] == security_id), None)
        if not watch:
            return JSONResponse({'error': 'not a watch this route can reprice'}, status_code=404)
        last = num(watch['close_price'])
        price = round(body.price, 2)
        if not last or last <= 0:
            return JSONResponse({'error': 'the watch has no price yet; enter the first one in the app'}, status_code=422)
        move = abs(price - last) / last
        if move > WATCH_VALUE_MAX_MOVE:
            return JSONResponse({'error': f'{price:.0f} is {move * 100:.0f}% from the last price {last:.0f}; '
                                          f'more than {WATCH_VALUE_MAX_MOVE * 100:.0f}% must be entered in the app'},
                                status_code=422)
        record_manual_price(cur, security_id, price, today(), 'watch-market')
    return {'id': security_id, 'day': today().isoformat(), 'price': price, 'previous': last}



# ── Vehicle values (monthly routine) ─────────────────────────────────────────────
def _vehicle_mileage(text, on):
    """`24000 on 2026-12-12, 10000 a year` (date and yearly miles optional) as
    the recorded reading and an estimate for `on`; None if no reading."""
    m = re.match(r'\s*(\d[\d,]{0,11})\s*(?:mi(?:les)?)?\b', text or '', re.I)
    if not m:
        return None
    miles = int(m.group(1).replace(',', ''))
    d = re.search(r'\b(\d{4}-\d{2}-\d{2})\b', text)
    y = re.search(r'\b(\d[\d,]{0,11})\s*(?:mi(?:les)?\s*)?(?:a|per|/)\s*(?:year|yr)\b', text, re.I)
    try:
        as_of = date.fromisoformat(d.group(1)) if d else None
    except ValueError:
        as_of = None
    per_year = int(y.group(1).replace(',', '')) if y else None
    estimate = miles
    if as_of and per_year and on > as_of:
        estimate = round(miles + per_year * (on - as_of).days / 365.25, -2)
    return {'miles': miles, 'asOf': as_of.isoformat() if as_of else None, 'perYear': per_year,
            'estimatedToday': int(estimate)}


def _vehicles(cur, user_id):
    """Open manual vehicle assets whose value is recorded directly."""
    return [a for a in load_accounts(cur, user_id, include_excluded=True)
            if a['source'] == 'manual' and a['kind'] == 'asset' and a['category'] == 'Vehicles'
            and not a['closed_on'] and not a['holdings_count']]


def _vehicle_values_user(request, cur):
    """The summary token's user, when vehicle values are turned on; else None."""
    if not VEHICLE_VALUES_WRITE or not _summary_token_ok(request):
        return None
    cur.execute('SELECT id FROM users WHERE lower(email) = %s', (WEEKLY_SUMMARY_EMAIL,))
    return cur.fetchone()


@app.get('/api/vehicle-values')
def vehicle_values(request: Request):
    """The vehicles the monthly routine may revalue, with what to price each by:
    the `Vehicle:`, `Mileage:`, `Condition:` and `ZIP:` lines of its notes. Same
    token and 404 rules as the weekly summary, and off unless VEHICLE_VALUES_WRITE."""
    t = today()
    with cursor() as cur:
        user = _vehicle_values_user(request, cur)
        if not user:
            return JSONResponse({'error': 'not found'}, status_code=404)
        vehicles = [{'id': a['id'], 'name': a['name'], 'vehicle': _note_line(a, 'vehicle') or a['name'],
                     'mileage': _vehicle_mileage(_note_line(a, 'mileage'), t),
                     'condition': _note_line(a, 'condition'), 'zip': _note_line(a, 'zip'),
                     'value': num(a['current_value']),
                     'lastValued': a['value_day'].isoformat() if a['value_day'] else None}
                    for a in _vehicles(cur, user['id'])]
    return {'asOf': t.isoformat(), 'maxMovePct': round(VEHICLE_VALUE_MAX_MOVE * 100), 'vehicles': vehicles}


@app.post('/api/vehicle-values/{account_id}')
def vehicle_value_set(account_id: int, body: HomeValueBody, request: Request):
    """Record today's value for one vehicle: a manual vehicle asset, today,
    within a set distance of its last value. Anything further off is refused
    for the owner to enter."""
    with cursor() as cur:
        user = _vehicle_values_user(request, cur)
        if not user:
            return JSONResponse({'error': 'not found'}, status_code=404)
        car = next((a for a in _vehicles(cur, user['id']) if a['id'] == account_id), None)
        if not car:
            return JSONResponse({'error': 'not a vehicle this route can revalue'}, status_code=404)
        last = num(car['current_value'])
        value = round(body.value, 2)
        if not last or last <= 0:
            return JSONResponse({'error': 'the vehicle has no value yet; enter the first one in the app'}, status_code=422)
        move = abs(value - last) / last
        if move > VEHICLE_VALUE_MAX_MOVE:
            return JSONResponse({'error': f'{value:.0f} is {move * 100:.0f}% from the last value {last:.0f}; '
                                          f'more than {VEHICLE_VALUE_MAX_MOVE * 100:.0f}% must be entered in the app'},
                                status_code=422)
        set_value(cur, account_id, today(), value, 'manual')
    return {'id': account_id, 'day': today().isoformat(), 'value': value, 'previous': last}

# ── Accounts ─────────────────────────────────────────────────────────────────────
def _own_account(cur, user_id, account_id):
    cur.execute('SELECT * FROM accounts WHERE id = %s AND user_id = %s', (account_id, user_id))
    a = cur.fetchone()
    if not a:
        raise HTTPException(404, 'Account not found')
    return dict(a)


@app.get('/api/accounts')
def accounts_list(user: dict = Depends(current_user)):
    with cursor() as cur:
        accounts = load_accounts(cur, user['id'], include_excluded=True)
        obs = load_observations(cur, [a['id'] for a in accounts])
        cur.execute("""SELECT h.account_id, SUM(h.cost_basis) AS cost, SUM(h.value) FILTER (WHERE h.cost_basis IS NOT NULL) AS covered
                       FROM holdings h JOIN accounts a ON a.id = h.account_id WHERE a.user_id = %s
                       GROUP BY h.account_id""", (user['id'],))
        basis = {r['account_id']: r for r in cur.fetchall()}
    t = today()
    days = history.days_between(t - timedelta(days=90), t)
    out = []
    moves = account_moves(accounts, obs)
    last = len(days) - 1
    for a in accounts:
        series = history.carry_forward(obs.get(a['id'], []), days, a['closed_on'])
        mv = moves.get(a['id'], {})
        row = clean(a)
        b = basis.get(a['id'])
        row.update({
            'spark': [round(v, 2) for v in series],
            # Since the start of the period, or since added when added during it.
            'change_1d': history.real_change(series, mv, days, last - 1, last),
            'change_1m': history.real_change(series, mv, days, last - 30, last),
            'gain': None if not b or b['cost'] is None else round(float(b['covered']) - float(b['cost']), 2),
        })
        out.append(row)
    return {'accounts': out}


@app.get('/api/accounts/{account_id}')
def account_detail(account_id: int, user: dict = Depends(current_user)):
    with cursor() as cur:
        a = _own_account(cur, user['id'], account_id)
        cur.execute("""SELECT s.id AS security_id, s.ticker, s.name, s.type, COALESCE(s.class_override, s.asset_class) AS asset_class,
                              s.plaid_security_id IS NULL AS manual, s.brand, s.reference, s.price_source, h.quantity, h.price, h.value, h.cost_basis, h.price_as_of
                       FROM holdings h JOIN securities s ON s.id = h.security_id
                       WHERE h.account_id = %s ORDER BY h.value DESC""", (account_id,))
        holdings = [clean(r) for r in cur.fetchall()]
        cur.execute('SELECT day, value, source FROM account_values WHERE account_id = %s ORDER BY day', (account_id,))
        values = cur.fetchall()
        cur.execute("""SELECT t.*, s.ticker, s.name AS security_name FROM investment_transactions t
                       LEFT JOIN securities s ON s.id = t.security_id
                       WHERE t.account_id = %s ORDER BY t.day DESC, t.id DESC LIMIT 50""", (account_id,))
        txns = [clean(r) for r in cur.fetchall()]
        snaps = load_snapshots(cur, [account_id]).get(account_id, {})
        obs = load_observations(cur, [account_id]).get(account_id, [])
        priced = prices_as_of(cur, user['id'], account_id) if a['source'] == 'plaid' else None
        tracking = None
        if is_tracked({**a, 'value_day': values[-1]['day'] if values else None, 'holdings_count': len(holdings)}):
            tracking = tracking_summary(load_tracking(cur, {account_id: (a['track_ticker'], a['track_ref_date'], values[-1]['day'])})[account_id],
                                        values[-1]['value'], today())
    start = obs[0][0] if obs else today()
    days = history.days_between(start, today())
    series = history.carry_forward(obs, days, a['closed_on'])
    class_hist = defaultdict(lambda: [0.0] * len(days))
    snap_days = sorted(snaps)
    j, mix = 0, None
    for i, d in enumerate(days):
        while j < len(snap_days) and snap_days[j] <= d:
            mix = snaps[snap_days[j]]
            j += 1
        if mix and sum(mix.values()) > 0:
            tot = sum(mix.values())
            for k, v in mix.items():
                class_hist[k][i] = round(series[i] * v / tot, 2)
    linked = cellartracker.is_linked(a['notes']) and not holdings
    cellar = {'linkable': _cellar_linkable(a, user['email']) and not holdings, 'linked': linked,
              'status': cellar_status() if linked else None}
    return {'account': clean(a), 'holdings': holdings, 'transactions': txns, 'cellartracker': cellar,
            'tracking': tracking, 'prices': priced,
            'history': {'days': [d.isoformat() for d in days], 'values': [round(v, 2) for v in series],
                        'by_class': dict(class_hist)},
            'values': [clean(r) for r in reversed(values)][:400]}


class AccountBody(Body):
    name: str = Field(min_length=1, max_length=120)
    institution: str = Field(default='', max_length=120)
    owner: str = Field(default='', max_length=120)
    custodian: str = Field(default='', max_length=120)
    category: str = 'Other'
    kind: str = Field(default='asset', pattern='^(asset|liability)$')
    value: Optional[float] = None
    value_day: Optional[date] = None
    notes: str = Field(default='', max_length=2000)


def _check_value_day(day):
    if day > today():
        raise HTTPException(422, 'That date is in the future')
    if day < EARLIEST_DAY:
        raise HTTPException(422, f'That date is before {EARLIEST_DAY.year}')


@app.post('/api/accounts')
def account_create(body: AccountBody, user: dict = Depends(current_user)):
    if body.category not in MANUAL_CATEGORIES:
        raise HTTPException(422, 'Unknown category')
    if body.value is not None and body.value_day:
        _check_value_day(body.value_day)
    with cursor() as cur:
        cur.execute("""INSERT INTO accounts (user_id, source, name, institution, owner, custodian, type, kind, category, notes)
                       VALUES (%s, 'manual', %s, %s, %s, %s, 'manual', %s, %s, %s) RETURNING id""",
                    (user['id'], body.name.strip(), body.institution.strip(), body.owner.strip(), body.custodian.strip(),
                     body.kind, body.category, body.notes))
        aid = cur.fetchone()['id']
        if body.value is not None:
            set_value(cur, aid, body.value_day or today(), round(body.value, 2), 'manual')
    return {'id': aid}


class AccountPatch(Body):
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    institution: Optional[str] = Field(default=None, max_length=120)
    owner: Optional[str] = Field(default=None, max_length=120)          # free text, '' for none
    custodian: Optional[str] = Field(default=None, max_length=120)
    category: Optional[str] = None
    kind: Optional[str] = Field(default=None, pattern='^(asset|liability)$')
    included: Optional[bool] = None
    notes: Optional[str] = Field(default=None, max_length=2000)
    closed_on: Optional[date] = None
    reopen: bool = False
    track_ticker: Optional[str] = Field(default=None, max_length=15)   # '' or null stops tracking
    track_ref_date: Optional[date] = None                               # null: the latest value's day


@app.patch('/api/accounts/{account_id}')
def account_update(account_id: int, body: AccountPatch, user: dict = Depends(current_user)):
    if body.category is not None and body.category not in MANUAL_CATEGORIES + ['Education & health']:
        raise HTTPException(422, 'Unknown category')
    with cursor() as cur:
        a = _own_account(cur, user['id'], account_id)
        fields = {k: v for k, v in body.model_dump(exclude_unset=True).items() if k not in ('reopen',)}
        for k in ('name', 'institution', 'owner', 'custodian', 'category', 'kind', 'included', 'notes'):
            if k in fields and fields[k] is None:
                raise HTTPException(422, f'{k} cannot be null')
        for k in ('owner', 'custodian'):
            if k in fields:
                fields[k] = fields[k].strip()
        if a['source'] == 'plaid':
            fields.pop('institution', None)
            if a['plaid_account_id']:
                fields.pop('closed_on', None)
        if body.reopen:
            fields['closed_on'] = None
        if 'track_ticker' in fields or 'track_ref_date' in fields:
            _check_tracking(cur, a, fields)
        if fields:
            sets = ', '.join(f'{k} = %s' for k in fields)
            cur.execute(f'UPDATE accounts SET {sets} WHERE id = %s', (*fields.values(), account_id))
    return {'ok': True}


def _check_tracking(cur, a, fields):
    """Validate a change to index tracking, and fetch the ticker's closes when it
    is new so the estimate shows at once."""
    if a['source'] != 'manual':
        raise HTTPException(422, 'Only manual accounts can track an index')
    if 'track_ticker' in fields:
        raw = fields['track_ticker']
        if raw is None or not raw.strip():
            fields['track_ticker'] = None
            fields['track_ref_date'] = None
            return
        ticker = prices.normalize(raw)
        if not ticker:
            raise HTTPException(422, 'That is not a ticker symbol')
        fields['track_ticker'] = ticker
    ref = fields.get('track_ref_date', a['track_ref_date'])
    if ref and ref > today():
        raise HTTPException(422, 'The reference date is in the future')
    if ref and ref < EARLIEST_DAY:
        raise HTTPException(422, f'The reference date is before {EARLIEST_DAY.year}')
    cur.execute('SELECT COUNT(*) AS n FROM holdings WHERE account_id = %s', (a['id'],))
    if cur.fetchone()['n']:
        raise HTTPException(422, 'This account is valued by its holdings; remove them to track an index')
    ticker = fields.get('track_ticker', a['track_ticker'])
    if not ticker:
        return
    cur.execute('SELECT day FROM account_values WHERE account_id = %s ORDER BY day DESC LIMIT 1', (a['id'],))
    last = cur.fetchone()
    start = min(d for d in (ref, last and last['day'], today()) if d)
    cur.execute('SELECT MIN(day) AS first FROM index_prices WHERE ticker = %s', (ticker,))
    first = cur.fetchone()['first']
    if first is None or first > start:
        try:
            rows = prices.fetch_history(ticker, start - timedelta(days=10), today())
        except prices.PriceError:
            raise HTTPException(422, f'Could not find daily prices for {ticker}')
        psycopg2.extras.execute_values(cur, """
            INSERT INTO index_prices (ticker, day, close) VALUES %s
            ON CONFLICT (ticker, day) DO UPDATE SET close = EXCLUDED.close, updated_at = NOW()""",
            [(ticker, d, c) for d, c in rows])


@app.delete('/api/accounts/{account_id}')
def account_delete(account_id: int, user: dict = Depends(current_user)):
    """Deletes the account and all its history. Linked accounts must be
    disconnected first (that keeps them as closed accounts)."""
    with cursor() as cur:
        a = _own_account(cur, user['id'], account_id)
        if a['source'] == 'plaid' and a['plaid_account_id']:
            raise HTTPException(409, 'Disconnect the institution first, or exclude the account instead')
        cur.execute('DELETE FROM accounts WHERE id = %s', (account_id,))
        cur.execute("""DELETE FROM securities s WHERE s.user_id = %s AND s.plaid_security_id IS NULL
                       AND NOT EXISTS (SELECT 1 FROM holdings h WHERE h.security_id = s.id)
                       AND NOT EXISTS (SELECT 1 FROM holding_values hv WHERE hv.security_id = s.id)""", (user['id'],))
    return {'ok': True}


class CellarLinkBody(Body):
    linked: bool


@app.post('/api/accounts/{account_id}/cellartracker')
def cellar_link(account_id: int, body: CellarLinkBody, user: dict = Depends(current_user)):
    """Link a manual asset account to CellarTracker (or unlink it): a line in
    its notes. Linking downloads today's value straight away."""
    with cursor() as cur:
        a = _own_account(cur, user['id'], account_id)
        if body.linked:
            if not _cellar_linkable(a, user['email']):
                raise HTTPException(409, 'This account cannot take its value from CellarTracker')
            cur.execute('SELECT 1 FROM holdings WHERE account_id = %s LIMIT 1', (account_id,))
            if cur.fetchone():
                raise HTTPException(409, 'Remove the holdings first: a linked account is valued as a whole')
        cur.execute('UPDATE accounts SET notes = %s WHERE id = %s',
                    (cellartracker.link_notes(a['notes'], body.linked), account_id))
    if body.linked:
        sync_cellars(force=True)
    return {'linked': body.linked, 'status': cellar_status()}


@app.post('/api/accounts/{account_id}/cellartracker/sync')
def cellar_sync(account_id: int, user: dict = Depends(current_user)):
    with cursor() as cur:
        a = _own_account(cur, user['id'], account_id)
    if not cellartracker.is_linked(a['notes']) or not _cellar_linkable(a, user['email']):
        raise HTTPException(409, 'This account is not linked to CellarTracker')
    sync_cellars(force=True)
    return {'status': cellar_status()}


class ValueBody(Body):
    day: date
    value: float


@app.post('/api/accounts/{account_id}/values')
def value_set(account_id: int, body: ValueBody, user: dict = Depends(current_user)):
    _check_value_day(body.day)
    with cursor() as cur:
        _own_account(cur, user['id'], account_id)
        cur.execute('SELECT source FROM account_values WHERE account_id = %s AND day = %s', (account_id, body.day))
        row = cur.fetchone()
        if row and row['source'] == 'sync':
            raise HTTPException(409, 'That day has a synced value; pick another day')
        set_value(cur, account_id, body.day, round(body.value, 2), 'manual')
    return {'ok': True}


@app.delete('/api/accounts/{account_id}/values/{day}')
def value_delete(account_id: int, day: date, user: dict = Depends(current_user)):
    with cursor() as cur:
        _own_account(cur, user['id'], account_id)
        cur.execute("DELETE FROM account_values WHERE account_id = %s AND day = %s AND source <> 'sync'",
                    (account_id, day))
    return {'ok': True}


class HoldingBody(Body):
    name: str = Field(default='', max_length=200)
    ticker: Optional[str] = Field(default=None, max_length=20)
    brand: Optional[str] = Field(default=None, max_length=60)
    reference: Optional[str] = Field(default=None, max_length=40)
    asset_class: str = 'Other'
    quantity: Optional[float] = None
    price: Optional[float] = None
    value: Optional[float] = None
    cost_basis: Optional[float] = None
    security_id: Optional[int] = None


def _watch_fields(body):
    """(brand, reference) for a holding, both or neither: a reference alone
    can't be looked up, and a brand alone names no watch."""
    brand = re.sub(r'\s+', ' ', body.brand or '').strip() or None
    reference = re.sub(r'\s+', '', body.reference or '').upper() or None
    if bool(brand) != bool(reference):
        raise HTTPException(422, 'Give both the brand and the reference number, or neither')
    if reference and not re.fullmatch(r'[A-Z0-9][A-Z0-9.\-/]{1,39}', reference):
        raise HTTPException(422, 'Reference numbers are letters, digits, dots, dashes and slashes')
    return brand, reference


def _holding_numbers(body, plaid_price):
    price = body.price if body.price is not None else plaid_price
    if body.quantity is not None and price is not None:
        return body.quantity, price, round(body.quantity * price, 2)
    if body.value is not None:
        q = body.quantity if body.quantity else 1.0
        return q, round(body.value / q, 6), round(body.value, 2)
    raise HTTPException(422, 'Give a value, or a quantity and a price')


@app.post('/api/accounts/{account_id}/holdings')
def holding_add(account_id: int, body: HoldingBody, user: dict = Depends(current_user)):
    if body.asset_class not in ASSET_CLASSES:
        raise HTTPException(422, 'Unknown asset class')
    ticker = (body.ticker or '').strip().upper() or None
    with cursor() as cur:
        a = _own_account(cur, user['id'], account_id)
        if a['source'] != 'manual':
            raise HTTPException(409, 'Holdings of linked accounts come from the institution')
        plaid_price, as_of = None, None
        if ticker:
            cur.execute("""SELECT close_price, close_price_as_of FROM securities
                           WHERE plaid_security_id IS NOT NULL AND upper(ticker) = %s AND close_price IS NOT NULL
                           ORDER BY close_price_as_of DESC NULLS LAST LIMIT 1""", (ticker,))
            r = cur.fetchone()
            if r:
                plaid_price, as_of = float(r['close_price']), r['close_price_as_of']
        quantity, price, value = _holding_numbers(body, plaid_price)
        brand, reference = _watch_fields(body)
        name = body.name.strip() or ticker or (f'{brand} {reference}' if reference else '')
        if not name:
            raise HTTPException(422, 'Name the holding')
        cur.execute("""INSERT INTO securities (user_id, ticker, name, type, asset_class, close_price, close_price_as_of,
                                                brand, reference, price_source)
                       VALUES (%s, %s, %s, 'manual', %s, %s, %s, %s, %s, 'manual') RETURNING id""",
                    (user['id'], ticker, name, body.asset_class, price,
                     as_of if body.price is None and plaid_price is not None else today(), brand, reference))
        sid = cur.fetchone()['id']
        cur.execute("""INSERT INTO holdings (account_id, security_id, quantity, price, value, cost_basis, price_as_of)
                       VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                    (account_id, sid, quantity, price, value, body.cost_basis, today()))
        snapshot_holdings(cur, account_id, today(), 'holdings')
    return {'security_id': sid}


@app.put('/api/accounts/{account_id}/holdings/{security_id}')
def holding_update(account_id: int, security_id: int, body: HoldingBody, user: dict = Depends(current_user)):
    with cursor() as cur:
        a = _own_account(cur, user['id'], account_id)
        if a['source'] != 'manual':
            raise HTTPException(409, 'Holdings of linked accounts come from the institution')
        cur.execute("""SELECT s.* FROM holdings h JOIN securities s ON s.id = h.security_id
                       WHERE h.account_id = %s AND h.security_id = %s""", (account_id, security_id))
        sec = cur.fetchone()
        if not sec:
            raise HTTPException(404, 'Holding not found')
        quantity, price, value = _holding_numbers(body, None)
        ticker = (body.ticker or '').strip().upper() or None
        if body.asset_class not in ASSET_CLASSES:
            raise HTTPException(422, 'Unknown asset class')
        brand, reference = _watch_fields(body)
        cur.execute("""UPDATE securities SET name = %s, ticker = %s, asset_class = %s, close_price = %s,
                           close_price_as_of = %s, brand = %s, reference = %s, price_source = 'manual',
                           updated_at = NOW() WHERE id = %s AND user_id = %s""",
                    (body.name.strip() or ticker or sec['name'], ticker, body.asset_class, price, today(),
                     brand, reference, security_id, user['id']))
        cur.execute("""UPDATE holdings SET quantity = %s, price = %s, value = %s, cost_basis = %s, price_as_of = %s,
                           updated_at = NOW() WHERE account_id = %s AND security_id = %s""",
                    (quantity, price, value, body.cost_basis, today(), account_id, security_id))
        snapshot_holdings(cur, account_id, today(), 'holdings')
    return {'ok': True}


@app.delete('/api/accounts/{account_id}/holdings/{security_id}')
def holding_delete(account_id: int, security_id: int, user: dict = Depends(current_user)):
    with cursor() as cur:
        a = _own_account(cur, user['id'], account_id)
        if a['source'] != 'manual':
            raise HTTPException(409, 'Holdings of linked accounts come from the institution')
        cur.execute('DELETE FROM holdings WHERE account_id = %s AND security_id = %s', (account_id, security_id))
        snapshot_holdings(cur, account_id, today(), 'holdings')
        cur.execute('SELECT COUNT(*) AS n FROM holdings WHERE account_id = %s', (account_id,))
        if not cur.fetchone()['n']:
            set_value(cur, account_id, today(), 0, 'holdings')
    return {'ok': True}


# ── Assets ───────────────────────────────────────────────────────────────────────
@app.get('/api/assets')
def assets(user: dict = Depends(current_user)):
    with cursor() as cur:
        cur.execute("""
            SELECT s.id, s.ticker, s.name, s.type, COALESCE(s.class_override, s.asset_class) AS asset_class,
                   s.class_override IS NOT NULL AS overridden, s.close_price, s.close_price_as_of,
                   s.plaid_security_id IS NULL AS manual,
                   SUM(h.quantity) AS quantity, SUM(h.value) AS value, SUM(h.cost_basis) AS cost_basis,
                   COUNT(*) FILTER (WHERE h.cost_basis IS NULL) AS missing_basis,
                   json_agg(json_build_object('account_id', a.id, 'account', a.name, 'institution', a.institution,
                            'quantity', h.quantity, 'value', h.value) ORDER BY h.value DESC) AS positions
            FROM holdings h JOIN securities s ON s.id = h.security_id JOIN accounts a ON a.id = h.account_id
            WHERE a.user_id = %s AND a.included AND a.closed_on IS NULL
            GROUP BY s.id ORDER BY SUM(h.value) DESC""", (user['id'],))
        rows = [clean(r) for r in cur.fetchall()]
        accounts = load_accounts(cur, user['id'])
        ids = [a['id'] for a in accounts if a['kind'] == 'asset']
        snaps = load_snapshots(cur, ids, by='security')
    # 30-day change per security, from position snapshots: since the start of the
    # period, or since bought (or added) when that was during it; a position
    # sold during it counts to its last value.
    t = today()
    days = history.days_between(t - timedelta(days=30), t)
    last = len(days) - 1
    agg = defaultdict(lambda: [0.0] * len(days))
    mvs = defaultdict(dict)
    for aid, s in snaps.items():
        for key, vals in history.snapshot_series(s, days).items():
            agg[key] = [x + y for x, y in zip(agg[key], vals)]
        for key, m in history.snapshot_moves(s, days).items():
            mvs[key] = history.merge_moves(mvs[key], m)
    total = sum(r['value'] or 0 for r in rows)
    for r in rows:
        v = agg.get(r['id'])
        r['weight'] = None if not total else round((r['value'] or 0) / total * 100, 2)
        r['change_1d'] = None if not v else history.real_change(v, mvs[r['id']], days, last - 1, last)
        r['change_1m'] = None if not v else history.real_change(v, mvs[r['id']], days, 0, last)
        if r['cost_basis'] is not None and not r['missing_basis']:
            r['gain'] = round(r['value'] - r['cost_basis'], 2)
        else:
            r['gain'] = None
    return {'assets': rows, 'total': round(total, 2)}


def _visible_security(cur, user_id, security_id):
    """A security the user made, has held or has activity in; else a 404."""
    cur.execute("""SELECT s.*, COALESCE(s.class_override, s.asset_class) AS effective_class FROM securities s
                   WHERE s.id = %s AND (s.user_id = %s OR EXISTS (
                       SELECT 1 FROM holding_values hv JOIN accounts a ON a.id = hv.account_id
                       WHERE hv.security_id = s.id AND a.user_id = %s)
                     OR EXISTS (SELECT 1 FROM investment_transactions t JOIN accounts a ON a.id = t.account_id
                       WHERE t.security_id = s.id AND a.user_id = %s))""",
                (security_id, user_id, user_id, user_id))
    sec = cur.fetchone()
    if not sec:
        raise HTTPException(404, 'Asset not found')
    return sec


@app.get('/api/assets/{security_id}')
def asset_detail(security_id: int, user: dict = Depends(current_user)):
    with cursor() as cur:
        sec = _visible_security(cur, user['id'], security_id)
        cur.execute("""SELECT a.id AS account_id, a.name AS account, a.institution, h.quantity, h.price, h.value, h.cost_basis
                       FROM holdings h JOIN accounts a ON a.id = h.account_id
                       WHERE h.security_id = %s AND a.user_id = %s ORDER BY h.value DESC""", (security_id, user['id']))
        positions = [clean(r) for r in cur.fetchall()]
        cur.execute("""SELECT hv.account_id, hv.day, hv.security_id, hv.value, hv.quantity FROM holding_values hv
                       JOIN accounts a ON a.id = hv.account_id WHERE a.user_id = %s AND a.included
                       AND hv.account_id IN (SELECT account_id FROM holding_values WHERE security_id = %s)""",
                    (user['id'], security_id))
        snaps, qsnaps = defaultdict(lambda: defaultdict(dict)), defaultdict(lambda: defaultdict(dict))
        for r in cur.fetchall():
            snaps[r['account_id']][r['day']][r['security_id']] = float(r['value'])
            qsnaps[r['account_id']][r['day']][r['security_id']] = float(r['quantity'])
        cur.execute("""SELECT t.*, a.name AS account FROM investment_transactions t JOIN accounts a ON a.id = t.account_id
                       WHERE t.security_id = %s AND a.user_id = %s ORDER BY t.day DESC, t.id DESC LIMIT 200""",
                    (security_id, user['id']))
        txns = [clean(r) for r in cur.fetchall()]
    first = min((d for s in snaps.values() for d in s), default=today())
    days = history.days_between(first, today())
    values, qty = [0.0] * len(days), [0.0] * len(days)
    for aid in snaps:
        v = history.snapshot_series(snaps[aid], days).get(security_id, [0.0] * len(days))
        q = history.snapshot_series(qsnaps[aid], days).get(security_id, [0.0] * len(days))
        values = [x + y for x, y in zip(values, v)]
        qty = [x + y for x, y in zip(qty, q)]
    return {'security': clean(sec), 'positions': positions, 'transactions': txns,
            'history': {'days': [d.isoformat() for d in days], 'values': [round(v, 2) for v in values],
                        'quantity': [round(q, 6) for q in qty]}}


class SecurityPatch(Body):
    asset_class: Optional[str] = None


@app.patch('/api/securities/{security_id}')
def security_update(security_id: int, body: SecurityPatch, user: dict = Depends(current_user)):
    """Override a security's asset class (applies to the whole history)."""
    if body.asset_class is not None and body.asset_class not in ASSET_CLASSES:
        raise HTTPException(422, 'Unknown asset class')
    with cursor() as cur:
        cur.execute("""SELECT 1 FROM holdings h JOIN accounts a ON a.id = h.account_id
                       WHERE h.security_id = %s AND a.user_id = %s LIMIT 1""", (security_id, user['id']))
        if not cur.fetchone():
            raise HTTPException(404, 'Asset not found')
        cur.execute('UPDATE securities SET class_override = %s WHERE id = %s', (body.asset_class, security_id))
    return {'ok': True}


# ── Activity ─────────────────────────────────────────────────────────────────────
def bucket(t):
    sub = (t['subtype'] or '').lower()
    if any(w in sub for w in ('dividend', 'interest', 'capital gain')):
        return 'Income'
    if t['type'] == 'buy':
        return 'Buys'
    if t['type'] == 'sell':
        return 'Sells'
    if t['type'] == 'fee' or 'fee' in sub:
        return 'Fees'
    if t['type'] in ('cash', 'transfer') and sub in FLOW_SUBTYPES:
        return 'Deposits' if float(t['amount']) < 0 else 'Withdrawals'
    return 'Other'


BUCKETS = ['Deposits', 'Withdrawals', 'Buys', 'Sells', 'Income', 'Fees', 'Other']


@app.get('/api/activity')
def activity(account_id: Optional[int] = None, kind: Optional[str] = None, q: str = '',
             start: Optional[date] = None, end: Optional[date] = None,
             limit: int = Query(200, ge=1, le=1000), offset: int = Query(0, ge=0),
             user: dict = Depends(current_user)):
    where, args = ['a.user_id = %s'], [user['id']]
    if account_id:
        where.append('t.account_id = %s')
        args.append(account_id)
    if start:
        where.append('t.day >= %s')
        args.append(start)
    if end:
        where.append('t.day <= %s')
        args.append(end)
    q = q.replace('\x00', '')
    if q.strip():
        where.append('(t.name ILIKE %s OR s.ticker ILIKE %s OR s.name ILIKE %s)')
        args += [f'%{q.strip()}%'] * 3
    with cursor() as cur:
        cur.execute(f"""SELECT t.id, t.account_id, t.day, t.name, t.type, t.subtype, t.quantity, t.price, t.amount,
                               t.fees, t.source, s.id AS security_id, s.ticker, s.name AS security_name,
                               a.name AS account, a.institution
                        FROM investment_transactions t JOIN accounts a ON a.id = t.account_id
                        LEFT JOIN securities s ON s.id = t.security_id
                        WHERE {' AND '.join(where)} ORDER BY t.day DESC, t.id DESC""", args)
        rows = cur.fetchall()
    for r in rows:
        r['bucket'] = bucket(r)
    if kind:
        rows = [r for r in rows if r['bucket'] == kind]
    by_month = defaultdict(lambda: defaultdict(float))
    totals = defaultdict(float)
    for r in rows:
        m = r['day'].strftime('%Y-%m')
        by_month[m][r['bucket']] += abs(float(r['amount']))
        totals[r['bucket']] += abs(float(r['amount']))
    months = sorted(by_month)
    return {'total': len(rows), 'rows': [clean(r) for r in rows[offset:offset + limit]],
            'buckets': BUCKETS, 'totals': {k: round(v, 2) for k, v in totals.items()},
            'by_month': [{'month': m, **{k: round(v, 2) for k, v in by_month[m].items()}} for m in months]}


class TxnBody(Body):
    account_id: int
    day: date
    name: str = Field(min_length=1, max_length=200)
    type: str = Field(pattern='^(buy|sell|cash|fee|transfer)$')
    subtype: Optional[str] = Field(default=None, max_length=40)
    amount: float
    quantity: Optional[float] = None
    price: Optional[float] = None
    security_id: Optional[int] = None


@app.post('/api/activity')
def activity_add(body: TxnBody, user: dict = Depends(current_user)):
    with cursor() as cur:
        _own_account(cur, user['id'], body.account_id)
        if body.security_id is not None:
            _visible_security(cur, user['id'], body.security_id)
        cur.execute("""INSERT INTO investment_transactions (account_id, security_id, day, name, type, subtype, quantity,
                           price, amount, source) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'manual') RETURNING id""",
                    (body.account_id, body.security_id, body.day, body.name.strip(), body.type, body.subtype,
                     body.quantity, body.price, round(body.amount, 2)))
        return {'id': cur.fetchone()['id']}


@app.delete('/api/activity/{txn_id}')
def activity_delete(txn_id: int, user: dict = Depends(current_user)):
    with cursor() as cur:
        cur.execute("""DELETE FROM investment_transactions t USING accounts a
                       WHERE t.id = %s AND t.account_id = a.id AND a.user_id = %s AND t.source = 'manual'
                       RETURNING t.id""", (txn_id, user['id']))
        if not cur.fetchone():
            raise HTTPException(404, 'Only manual entries can be deleted')
    return {'ok': True}


# ── Page ─────────────────────────────────────────────────────────────────────────
_INDEX = os.path.join(os.path.dirname(__file__), 'index.html')


@app.get('/', response_class=HTMLResponse)
def index():
    with open(_INDEX) as f:
        return HTMLResponse(f.read())


if __name__ == '__main__':
    import uvicorn
    uvicorn.run('app:app', host='127.0.0.1', port=int(os.getenv('PORT', '8000')), reload=True)
