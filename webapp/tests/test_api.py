"""API tests against a real, throwaway PostgreSQL database.

    PORTFOLIO_TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/portfolio_test \
        python -m unittest discover -s tests

Plaid is simulated at the HTTP boundary (plaid_client.post).
"""
import base64
import hashlib
import os
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import httpx

URL = os.environ.get('PORTFOLIO_TEST_DATABASE_URL')
if URL:
    os.environ.update({'DATABASE_URL': URL, 'LOCAL_DEV': 'true', 'PLAID_CLIENT_ID': 'test', 'PLAID_SECRET': 'test',
                       'PLAID_TOKEN_KEY': 'YrqvL6xM2b7qjK2kZr8o6Q5n0g3s9Vw1t4u7y0aB3cE=', 'PLAID_ENV': 'sandbox'})
    from fastapi.testclient import TestClient
    import app
    import cellartracker
    import plaid_client
    from plaid_client import PlaidError
    import prices

H = {'X-Portfolio': '1'}
TODAY = date(2026, 6, 15)


class FakePlaid:
    """Answers the Plaid endpoints the app calls, from mutable state."""
    def __init__(self):
        self.accounts = [
            {'account_id': 'a-ira', 'name': 'IRA', 'type': 'investment', 'subtype': 'ira', 'mask': '1111',
             'balances': {'current': 1500.0, 'iso_currency_code': 'USD'}},
            {'account_id': 'a-chk', 'name': 'Checking', 'type': 'depository', 'subtype': 'checking',
             'balances': {'current': 300.0}},
            {'account_id': 'a-card', 'name': 'Card', 'type': 'credit', 'subtype': 'credit card',
             'balances': {'current': 100.0}},
        ]
        self.securities = [
            {'security_id': 's-vti', 'ticker_symbol': 'VTI', 'name': 'Vanguard Total', 'type': 'etf',
             'close_price': 100.0, 'close_price_as_of': '2026-06-15'},
            {'security_id': 's-cash', 'ticker_symbol': 'SPAXX', 'name': 'MM', 'type': 'mutual fund',
             'is_cash_equivalent': True, 'close_price': 1.0},
        ]
        # Two lots of VTI: merged into one position.
        self.holdings = [
            {'account_id': 'a-ira', 'security_id': 's-vti', 'quantity': 5, 'institution_price': 100,
             'institution_value': 500, 'cost_basis': 400},
            {'account_id': 'a-ira', 'security_id': 's-vti', 'quantity': 5, 'institution_price': 100,
             'institution_value': 500, 'cost_basis': 450},
            {'account_id': 'a-ira', 'security_id': 's-cash', 'quantity': 500, 'institution_price': 1,
             'institution_value': 500, 'cost_basis': None},
        ]
        self.txns = [
            {'investment_transaction_id': 't1', 'account_id': 'a-ira', 'security_id': None, 'date': '2026-06-01',
             'name': 'Contribution', 'type': 'cash', 'subtype': 'contribution', 'amount': -1000},
            {'investment_transaction_id': 't2', 'account_id': 'a-ira', 'security_id': 's-vti', 'date': '2026-06-02',
             'name': 'BUY VTI', 'type': 'buy', 'subtype': 'buy', 'quantity': 5, 'price': 90, 'amount': 450},
            {'investment_transaction_id': 't3', 'account_id': 'a-ira', 'security_id': 's-vti', 'date': '2026-06-10',
             'name': 'DIV VTI', 'type': 'cash', 'subtype': 'dividend', 'amount': -12.5},
        ]
        self.products = ['transactions']          # as linked today: Investments consented,
        self.consented = ['transactions', 'investments']   # added on first holdings read
        self.link_bodies = []
        self.error = None
        self.calls = []

    def post(self, path, body, timeout=45):
        self.calls.append(path)
        if self.error and path != '/item/remove':
            raise PlaidError(self.error)
        if path == '/link/token/create':
            self.link_bodies.append(body)
            return {'link_token': 'link-123'}
        if path == '/item/get':
            return {'item': {'products': self.products, 'billed_products': self.products,
                             'consented_products': self.consented}}
        if path == '/accounts/get':
            return {'accounts': self.accounts}
        if path == '/item/public_token/exchange':
            return {'access_token': 'access-abc', 'item_id': 'item-1'}
        if path == '/investments/holdings/get':
            return {'accounts': self.accounts, 'holdings': self.holdings, 'securities': self.securities}
        if path == '/investments/transactions/get':
            return {'investment_transactions': self.txns, 'securities': [], 'total_investment_transactions': len(self.txns)}
        if path == '/item/remove':
            return {}
        raise AssertionError(path)


@unittest.skipUnless(URL, 'PORTFOLIO_TEST_DATABASE_URL not set')
class Api(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app._scheduler = lambda: None
        app._price_scheduler = lambda: None
        cls.client = TestClient(app.app)
        cls.client.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client.__exit__(None, None, None)

    def setUp(self):
        with app.cursor() as cur:
            cur.execute("""TRUNCATE users, plaid_items, accounts, securities, holdings, account_values,
                           holding_values, investment_transactions, index_prices RESTART IDENTITY CASCADE""")
        self.plaid = FakePlaid()
        self.closes = {date(2026, 3, 31): 80.0, date(2026, 5, 29): 100.0, date(2026, 6, 5): 105.0,
                       date(2026, 6, 12): 110.0, date(2026, 6, 15): 120.0}
        self.price_calls = []
        self._fetch, prices.fetch_history = prices.fetch_history, self.fake_fetch
        self._post, plaid_client.post = plaid_client.post, self.plaid.post
        self._today, app.today = app.today, lambda: TODAY
        app._quotes.clear()
        app._quote_refused.clear()

    def tearDown(self):
        plaid_client.post = self._post
        app.today = self._today
        prices.fetch_history = self._fetch

    def fake_fetch(self, ticker, start, end=None):
        self.price_calls.append((ticker, start))
        if ticker != 'SPY' or self.closes is None:
            raise prices.PriceError('no data')
        rows = sorted((d, c) for d, c in self.closes.items() if start <= d <= (end or TODAY))
        if not rows:
            raise prices.PriceError('no data')
        return rows

    def get(self, path):
        r = self.client.get(path)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def post(self, path, body=None, status=200, method='POST'):
        r = self.client.request(method, path, json=body or {}, headers=H)
        self.assertEqual(r.status_code, status, r.text)
        return r.json()

    def link(self):
        return self.post('/api/plaid/exchange', {'public_token': 'public-x', 'institution_name': 'Fidelity'})

    # ── Basics ──────────────────────────────────────────────────────────────
    def test_health_reports_schema(self):
        self.assertEqual(self.get('/health')['db'], True)

    def test_mutations_need_the_custom_header(self):
        r = self.client.post('/api/accounts', json={'name': 'x'})
        self.assertEqual(r.status_code, 403)

    def test_access_tokens_are_stored_encrypted(self):
        self.link()
        with app.cursor() as cur:
            cur.execute('SELECT access_token FROM plaid_items')
            stored = cur.fetchone()['access_token']
        self.assertNotIn('access-abc', stored)
        self.assertEqual(plaid_client.decrypt_token(stored), 'access-abc')

    # ── Plaid sync ──────────────────────────────────────────────────────────
    def test_link_imports_accounts_holdings_and_activity(self):
        result = self.link()['sync']
        self.assertTrue(result['ok'])
        accounts = {a['name']: a for a in self.get('/api/accounts')['accounts']}
        self.assertEqual(accounts['IRA']['category'], 'Retirement')
        self.assertEqual(accounts['Card']['kind'], 'liability')
        self.assertEqual(accounts['Checking']['category'], 'Cash')
        s = self.get('/api/summary')
        self.assertEqual(s['net_worth'], 1500 + 300 - 100)
        self.assertEqual(s['liabilities'], 100)
        classes = {a['name']: a['value'] for a in s['allocation']['asset_class']}
        self.assertEqual(classes, {'Funds': 1000, 'Cash': 800})   # money market + checking
        vti = next(h for h in s['top_holdings'] if h['ticker'] == 'VTI')
        self.assertEqual((vti['quantity'], vti['value'], vti['cost_basis']), (10, 1000, 850))
        act = self.get('/api/activity')
        self.assertEqual(act['total'], 3)
        self.assertEqual(act['totals'], {'Deposits': 1000, 'Buys': 450, 'Income': 12.5})

    def test_one_link_token_for_every_institution(self):
        self.post('/api/plaid/link-token', {})
        body = self.plaid.link_bodies[-1]
        self.assertEqual(body['products'], ['transactions'])
        self.assertEqual(body['additional_consented_products'], ['investments'])

    def test_bank_and_card_connection_never_calls_investments_endpoints(self):
        self.plaid.accounts = [a for a in self.plaid.accounts if a['type'] != 'investment']
        self.assertTrue(self.link()['sync']['ok'])
        self.assertFalse([c for c in self.plaid.calls if c.startswith('/investments/')])
        s = self.get('/api/summary')
        self.assertEqual((s['net_worth'], s['liabilities']), (300 - 100, 100))

    def test_investment_account_without_consent_keeps_its_balance_only(self):
        self.plaid.products, self.plaid.consented = ['liabilities'], ['liabilities']
        self.assertTrue(self.link()['sync']['ok'])
        self.assertFalse([c for c in self.plaid.calls if c.startswith('/investments/')])
        self.assertEqual(self.get('/api/summary')['net_worth'], 1500 + 300 - 100)

    # ── Price days and live quotes ──────────────────────────────────────────
    def priced(self, day):
        for h in self.plaid.holdings:
            h['institution_price_as_of'] = day

    def quote(self, ticker, price, at):
        app._quotes[ticker] = (price, at)
        with app._values_lock, app.cursor() as cur:
            return app.apply_quotes(cur)

    def ira(self):
        aid = next(a['id'] for a in self.get('/api/accounts')['accounts'] if a['name'] == 'IRA')
        d = self.get(f'/api/accounts/{aid}')
        return d, [(v['day'], v['value'], v['source']) for v in reversed(d['values'])]

    def test_a_synced_value_is_dated_by_the_day_of_its_prices(self):
        self.priced('2026-06-12')          # Friday's close, read on Monday
        self.link()
        d, values = self.ira()
        self.assertEqual(values, [('2026-06-12', 1500, 'sync')])
        self.assertEqual(d['prices'], {'day': '2026-06-12', 'at': None})
        self.assertEqual(self.get('/api/summary')['net_worth'], 1500 + 300 - 100)
        # A price day that cannot be right is not believed.
        self.priced('2026-01-02')
        app.today = lambda: TODAY + timedelta(days=1)
        self.post(f"/api/plaid/items/{self.get('/api/plaid/items')['items'][0]['id']}/sync")
        self.assertEqual(self.ira()[1], [('2026-06-12', 1500, 'sync'), ('2026-06-16', 1500, 'sync')])

    def test_a_live_quote_moves_the_account_until_the_next_sync_replaces_it(self):
        self.priced('2026-06-12')
        self.link()
        self.assertEqual(self.quote('VTI', 110.0, datetime(2026, 6, 15, 18, 30, tzinfo=timezone.utc)), 1)
        d, values = self.ira()
        # 10 shares gained 10 each; the 500 in cash stays as synced.
        self.assertEqual(values, [('2026-06-12', 1500, 'sync'), ('2026-06-15', 1600, 'holdings')])
        vti = next(h for h in d['holdings'] if h['ticker'] == 'VTI')
        self.assertEqual((vti['price'], vti['value'], vti['price_as_of']), (110, 1100, '2026-06-15'))
        s = self.get('/api/summary')
        self.assertEqual(s['net_worth'], 1600 + 300 - 100)
        self.assertEqual(s['prices'], {'day': '2026-06-15', 'at': '2026-06-15T14:30:00-04:00'})
        self.assertEqual(s['changes']['1D']['change'], 100)
        self.assertEqual(self.quote('VTI', 110.0, datetime(2026, 6, 15, 18, 40, tzinfo=timezone.utc)), 0)
        # Tuesday: Plaid has Monday's close (108) and a deposit; the quote is at 112.
        app.today = lambda: TODAY + timedelta(days=1)
        self.quote('VTI', 112.0, datetime(2026, 6, 16, 14, 0, tzinfo=timezone.utc))
        self.assertEqual(self.ira()[1][-1], ('2026-06-16', 1620, 'holdings'))
        self.priced('2026-06-15')
        for h in self.plaid.holdings[:2]:
            h.update(institution_price=108, institution_value=540)
        self.plaid.accounts[0]['balances']['current'] = 1680.0
        item = self.get('/api/plaid/items')['items'][0]['id']
        for _ in range(2):
            self.post(f'/api/plaid/items/{item}/sync')
            self.assertEqual(self.ira()[1], [('2026-06-12', 1500, 'sync'), ('2026-06-15', 1680, 'sync'),
                                             ('2026-06-16', 1720, 'holdings')])
        d = self.get(f"/api/accounts/{d['account']['id']}")
        self.assertEqual(d['history']['values'][-3:], [1500, 1680, 1720])

    def test_a_quote_that_is_older_or_too_far_off_is_left_out(self):
        self.priced('2026-06-15')
        self.link()
        self.assertEqual(self.quote('VTI', 99.0, datetime(2026, 6, 12, 20, 0, tzinfo=timezone.utc)), 0)
        self.assertEqual(self.quote('VTI', 140.0, datetime(2026, 6, 15, 18, 0, tzinfo=timezone.utc)), 0)
        self.assertEqual(self.quote('VTI', 101.0, datetime(2026, 6, 16, 18, 0, tzinfo=timezone.utc)), 0)   # tomorrow
        self.assertEqual(self.ira()[1], [('2026-06-15', 1500, 'sync')])

    def test_a_manual_holding_follows_a_linked_quote(self):
        self.link()
        aid = self.post('/api/accounts', {'name': 'Old 401k', 'category': 'Retirement'})['id']
        self.post(f'/api/accounts/{aid}/holdings', {'ticker': 'vti', 'asset_class': 'Funds', 'quantity': 3})
        self.assertEqual(self.quote('VTI', 105.0, datetime(2026, 6, 15, 18, 0, tzinfo=timezone.utc)), 2)
        d = self.get(f'/api/accounts/{aid}')
        self.assertEqual((d['holdings'][0]['value'], d['history']['values'][-1]), (315, 315))
        self.assertIsNone(d['prices'])

    def test_quotes_are_fetched_only_for_tickers_in_linked_accounts(self):
        self.link()
        aid = self.post('/api/accounts', {'name': 'Old 401k', 'category': 'Retirement'})['id']
        self.post(f'/api/accounts/{aid}/holdings', {'ticker': 'ZZZZ', 'asset_class': 'Funds', 'quantity': 3, 'price': 5})
        asked = []

        def fetch(ticker):
            asked.append(ticker)
            if ticker == 'SPAXX':
                raise prices.PriceError('no data')
            return 103.0, datetime(2026, 6, 15, 18, 0, tzinfo=timezone.utc), 'USD'
        with mock.patch.object(prices, 'fetch_quote', fetch), mock.patch.object(app.time, 'sleep', lambda s: None):
            self.assertEqual(app.refresh_quotes(), 1)
        self.assertEqual(asked, ['SPAXX', 'VTI'])
        self.assertEqual(self.ira()[1], [('2026-06-15', 1530, 'holdings')])

    def test_the_market_is_open_on_weekday_trading_hours_only(self):
        at = lambda *a: datetime(*a, tzinfo=app.TZ)
        self.assertTrue(app.market_open(at(2026, 6, 15, 9, 30)))
        self.assertFalse(app.market_open(at(2026, 6, 15, 9, 0)))
        self.assertFalse(app.market_open(at(2026, 6, 15, 17, 0)))
        self.assertFalse(app.market_open(at(2026, 6, 13, 12, 0)))

    def test_resync_is_idempotent_and_drops_sold_positions(self):
        self.link()
        item = self.get('/api/plaid/items')['items'][0]['id']
        self.plaid.holdings = [h for h in self.plaid.holdings if h['security_id'] != 's-cash']
        app.today = lambda: TODAY + timedelta(days=1)
        self.post(f'/api/plaid/items/{item}/sync')
        self.assertEqual(self.get('/api/activity')['total'], 3)
        assets = {a['ticker'] for a in self.get('/api/assets')['assets']}
        self.assertEqual(assets, {'VTI'})
        cash = self.get('/api/assets/2')['history']
        self.assertEqual(cash['values'][-2:], [500, 0])

    def test_sign_in_problems_mark_the_connection(self):
        self.link()
        item = self.get('/api/plaid/items')['items'][0]['id']
        self.plaid.error = 'ITEM_LOGIN_REQUIRED'
        self.post(f'/api/plaid/items/{item}/sync', status=502)
        items = self.get('/api/plaid/items')['items']
        self.assertEqual(items[0]['status'], 'login_required')
        self.assertEqual(self.get('/api/summary')['problems'][0]['error_code'], 'ITEM_LOGIN_REQUIRED')

    def test_disconnect_keeps_history_as_closed_accounts(self):
        self.link()
        item = self.get('/api/plaid/items')['items'][0]['id']
        app.today = lambda: TODAY + timedelta(days=3)
        self.post(f'/api/plaid/items/{item}', method='DELETE')
        accounts = self.get('/api/accounts')['accounts']
        self.assertTrue(all(a['closed_on'] for a in accounts))
        nw = self.get('/api/networth?granularity=daily')['points']
        self.assertEqual(nw[0]['value'], 1700)
        self.assertEqual(nw[-1]['value'], 0)
        self.assertIn('/item/remove', self.plaid.calls)

    # ── Manual accounts ─────────────────────────────────────────────────────
    def test_manual_account_values_backfill_history(self):
        aid = self.post('/api/accounts', {'name': 'House', 'category': 'Real estate', 'value': 500000,
                                          'value_day': '2026-01-01'})['id']
        self.post(f'/api/accounts/{aid}/values', {'day': '2026-04-01', 'value': 520000})
        self.post(f'/api/accounts/{aid}/values', {'day': '2027-01-01', 'value': 1}, status=422)
        monthly = self.get('/api/networth?granularity=monthly')['points']
        self.assertEqual([p['value'] for p in monthly], [500000, 500000, 500000, 520000, 520000, 520000])
        self.assertEqual(monthly[3]['change'], 20000)
        annual = self.get('/api/networth?granularity=annual')['points']
        self.assertEqual(len(annual), 1)
        s = self.get('/api/summary')
        self.assertEqual(s['allocation']['asset_class'], [{'name': 'Real estate', 'value': 520000}])

    def test_manual_holding_follows_linked_close_price(self):
        self.link()
        aid = self.post('/api/accounts', {'name': 'Old 401k', 'category': 'Retirement'})['id']
        self.post(f'/api/accounts/{aid}/holdings', {'ticker': 'vti', 'asset_class': 'Funds', 'quantity': 3})
        detail = self.get(f'/api/accounts/{aid}')
        self.assertEqual(detail['holdings'][0]['value'], 300)
        self.assertEqual(detail['history']['values'][-1], 300)
        # Next day the linked close moves; the manual position revalues.
        self.plaid.securities[0].update(close_price=110.0, close_price_as_of='2026-06-16')
        app.today = lambda: TODAY + timedelta(days=1)
        item = self.get('/api/plaid/items')['items'][0]['id']
        self.post(f'/api/plaid/items/{item}/sync')
        detail = self.get(f'/api/accounts/{aid}')
        self.assertEqual(detail['holdings'][0]['value'], 330)
        self.assertEqual(detail['history']['values'][-2:], [300, 330])

    def test_manual_holding_by_value_and_removal(self):
        aid = self.post('/api/accounts', {'name': 'Angel', 'category': 'Private'})['id']
        sid = self.post(f'/api/accounts/{aid}/holdings', {'name': 'Acme seed', 'asset_class': 'Private',
                                                          'value': 25000, 'cost_basis': 10000})['security_id']
        self.assertEqual(self.get('/api/summary')['unrealized']['gain'], 15000)
        self.post(f'/api/accounts/{aid}/holdings/{sid}', {'name': 'Acme seed', 'asset_class': 'Private',
                                                          'value': 30000, 'cost_basis': 10000}, method='PUT')
        self.assertEqual(self.get('/api/summary')['net_worth'], 30000)
        self.post(f'/api/accounts/{aid}/holdings/{sid}', method='DELETE')
        self.assertEqual(self.get('/api/summary')['net_worth'], 0)

    def test_watch_holding_keeps_brand_and_reference_and_revalues(self):
        aid = self.post('/api/accounts', {'name': 'Watches', 'category': 'Collectibles'})['id']
        self.post(f'/api/accounts/{aid}/holdings', {'brand': 'Rolex', 'asset_class': 'Collectibles', 'value': 1},
                  status=422)
        self.post(f'/api/accounts/{aid}/holdings', {'brand': 'Rolex', 'reference': 'x y!', 'asset_class': 'Collectibles',
                                                    'value': 1}, status=422)
        sid = self.post(f'/api/accounts/{aid}/holdings', {'brand': ' Rolex ', 'reference': '126610 ln',
                                                          'asset_class': 'Collectibles', 'value': 14000,
                                                          'cost_basis': 10250})['security_id']
        h = self.get(f'/api/accounts/{aid}')['holdings'][0]
        self.assertEqual((h['name'], h['brand'], h['reference'], h['price_source']),
                         ('Rolex 126610LN', 'Rolex', '126610LN', 'manual'))
        self.assertEqual(self.get('/api/summary')['allocation']['asset_class'], [{'name': 'Collectibles', 'value': 14000}])
        app.today = lambda: TODAY + timedelta(days=1)
        with app.cursor() as cur:
            app.record_manual_price(cur, sid, 15000, app.today(), 'watch-market')
        d = self.get(f'/api/accounts/{aid}')
        self.assertEqual((d['holdings'][0]['value'], d['holdings'][0]['price_source']), (15000, 'watch-market'))
        self.assertEqual(d['history']['values'][-2:], [14000, 15000])

    def test_linked_holdings_cannot_be_edited_and_linked_accounts_not_deleted(self):
        self.link()
        ira = next(a for a in self.get('/api/accounts')['accounts'] if a['name'] == 'IRA')['id']
        self.post(f'/api/accounts/{ira}/holdings', {'name': 'x', 'value': 1}, status=409)
        self.post(f'/api/accounts/{ira}', method='DELETE', status=409)

    def test_excluded_accounts_leave_net_worth(self):
        aid = self.post('/api/accounts', {'name': 'Car', 'category': 'Vehicles', 'value': 20000})['id']
        self.post(f'/api/accounts/{aid}', {'included': False}, method='PATCH')
        self.assertEqual(self.get('/api/summary')['net_worth'], 0)

    def test_liability_reduces_net_worth(self):
        self.post('/api/accounts', {'name': 'Mortgage', 'category': 'Loans', 'kind': 'liability', 'value': 300000})
        self.assertEqual(self.get('/api/summary')['net_worth'], -300000)

    def test_flows_separate_deposits_new_accounts_and_market(self):
        self.post('/api/accounts', {'name': 'Brokerage', 'category': 'Taxable', 'value': 1000,
                                    'value_day': '2026-05-01'})
        self.link()  # IRA etc. appear on TODAY with $1,700 net
        june = self.get('/api/flows?granularity=monthly&range=ALL')['periods'][-1]
        self.assertEqual(june['accounts'], 1700)
        self.assertEqual(june['deposits'], 1000)
        self.assertEqual(june['income'], 12.5)
        self.assertEqual(june['market'], june['change'] - 1000)
        self.assertEqual(june['end'] - june['start'], june['change'] + 1700)   # new accounts are not a gain

    def test_adding_an_account_is_not_a_gain(self):
        # Held all month: 1,000 on 5/1, 1,100 today. Added on 6/10 at 20,000, 19,500 today.
        old = self.post('/api/accounts', {'name': 'Brokerage', 'category': 'Taxable', 'value': 1000, 'value_day': '2026-05-01'})['id']
        self.post(f'/api/accounts/{old}/values', {'day': '2026-06-15', 'value': 1100})
        car = self.post('/api/accounts', {'name': 'Car', 'category': 'Vehicles', 'value': 20000, 'value_day': '2026-06-10'})['id']
        self.post(f'/api/accounts/{car}/values', {'day': '2026-06-15', 'value': 19500})
        s = self.get('/api/summary')
        self.assertEqual(s['net_worth'], 20600)                      # the total still includes it
        self.assertEqual(s['changes']['1M']['change'], 100 - 500)    # 1,000 -> 1,100; 20,000 -> 19,500
        self.assertEqual(s['changes']['1M']['pct'], -40.0)           # on the 1,000 held at the start
        self.assertEqual(s['changes']['1W']['change'], 100 - 500)
        nw = self.get('/api/networth?granularity=monthly&range=ALL')
        self.assertEqual([p['change'] for p in nw['points']], [None, -400])
        self.assertEqual(nw['change']['change'], -400)
        daily = self.get('/api/networth?granularity=daily&range=1M')
        self.assertEqual({p['day']: p['change'] for p in daily['points']}['2026-06-10'], 0)
        accts = {a['name']: a for a in self.get('/api/accounts')['accounts']}
        self.assertEqual((accts['Car']['change_1m'], accts['Car']['change_1d']), (-500, -500))
        self.assertEqual(accts['Brokerage']['change_1m'], 100)

    def test_a_holding_added_is_not_a_gain(self):
        aid = self.post('/api/accounts', {'name': 'Watches', 'category': 'Collectibles'})['id']
        self.post(f'/api/accounts/{aid}/holdings', {'name': 'Submariner', 'asset_class': 'Other', 'value': 12000})
        a = self.get('/api/assets')['assets'][0]
        self.assertEqual((a['value'], a['change_1d'], a['change_1m']), (12000, 0, 0))
        self.assertEqual(self.get('/api/summary')['changes']['1M']['change'], 0)

    def test_disconnecting_is_not_a_loss(self):
        self.link()
        item = self.get('/api/plaid/items')['items'][0]['id']
        with app.cursor() as cur:   # the accounts existed a month ago, at today's values
            cur.execute("UPDATE account_values SET day = %s", (TODAY - timedelta(days=40),))
        self.post(f'/api/plaid/items/{item}', method='DELETE')     # closed as of yesterday
        app.today = lambda: TODAY + timedelta(days=1)
        s = self.get('/api/summary')
        self.assertEqual((s['net_worth'], s['changes']['1M']['change']), (0, 0))

    def test_other_users_data_is_not_reachable(self):
        with app.cursor() as cur:
            cur.execute("INSERT INTO users (email) VALUES ('other@example.com') RETURNING id")
            other = cur.fetchone()['id']
            cur.execute("""INSERT INTO accounts (user_id, source, name) VALUES (%s, 'manual', 'Theirs') RETURNING id""",
                        (other,))
            theirs = cur.fetchone()['id']
        self.assertEqual(self.client.get(f'/api/accounts/{theirs}').status_code, 404)
        self.post(f'/api/accounts/{theirs}/values', {'day': '2026-01-01', 'value': 1}, status=404)
        self.assertEqual(self.get('/api/accounts')['accounts'], [])

    # ── Index tracking ──────────────────────────────────────────────────────
    def tracked_account(self, value=10000, day='2026-06-01', ref='2026-05-31'):
        aid = self.post('/api/accounts', {'name': '401k', 'category': 'Retirement', 'value': value, 'value_day': day})['id']
        self.post(f'/api/accounts/{aid}', {'track_ticker': ' spy ', 'track_ref_date': ref}, method='PATCH')
        return aid

    def test_tracked_account_follows_its_ticker_since_the_reference_date(self):
        aid = self.tracked_account()
        # Sunday 31 May uses Friday's close (100); today's close is 120.
        self.assertEqual(self.get('/api/summary')['net_worth'], 12000)
        acct = self.get('/api/accounts')['accounts'][0]
        self.assertEqual((acct['current_value'], acct['track_ticker'], acct['tracking']['ref_price']), (12000, 'SPY', 100))
        daily = {p['day']: p['value'] for p in self.get('/api/networth?granularity=daily')['points']}
        self.assertEqual((daily['2026-06-01'], daily['2026-06-05'], daily['2026-06-14'], daily['2026-06-15']),
                         (10000, 10500, 11000, 12000))
        detail = self.get(f'/api/accounts/{aid}')
        self.assertEqual(len(detail['values']), 1)                        # estimates are not recorded values
        self.assertEqual(detail['history']['values'][-1], 12000)
        self.assertEqual(detail['tracking']['change_pct'], 20.0)

    def test_reference_date_is_set_on_its_own_and_reset_by_a_newer_value(self):
        aid = self.tracked_account(ref='2026-06-05')
        self.assertEqual(self.get('/api/summary')['net_worth'], round(10000 * 120 / 105, 2))
        self.post(f'/api/accounts/{aid}', {'track_ref_date': '2026-06-12'}, method='PATCH')
        self.assertEqual(self.get('/api/summary')['net_worth'], round(10000 * 120 / 110, 2))
        self.post(f'/api/accounts/{aid}/values', {'day': '2026-04-01', 'value': 9000})   # older: keeps the date
        self.assertEqual(self.get(f'/api/accounts/{aid}')['account']['track_ref_date'], '2026-06-12')
        self.post(f'/api/accounts/{aid}/values', {'day': '2026-06-10', 'value': 11000})  # newer: resets it
        detail = self.get(f'/api/accounts/{aid}')
        self.assertIsNone(detail['account']['track_ref_date'])
        self.assertEqual(detail['tracking']['ref_day'], '2026-06-10')
        self.assertEqual(self.get('/api/summary')['net_worth'], round(11000 * 120 / 105, 2))
        self.post(f'/api/accounts/{aid}', {'track_ticker': ''}, method='PATCH')         # stop tracking
        self.assertEqual(self.get('/api/summary')['net_worth'], 11000)

    def test_tracking_is_validated(self):
        aid = self.post('/api/accounts', {'name': 'Brokerage', 'value': 100, 'value_day': '2026-06-01'})['id']
        patch = lambda body, status: self.post(f'/api/accounts/{aid}', body, status=status, method='PATCH')
        patch({'track_ticker': '$$$'}, 422)
        patch({'track_ticker': 'NOPE'}, 422)                               # no prices found
        patch({'track_ticker': 'SPY', 'track_ref_date': '2026-07-01'}, 422)
        self.post(f'/api/accounts/{aid}/holdings', {'name': 'Fund', 'value': 50})
        patch({'track_ticker': 'SPY'}, 422)                                # valued by holdings
        self.link()
        plaid_id = next(a['id'] for a in self.get('/api/accounts')['accounts'] if a['source'] == 'plaid')
        self.post(f'/api/accounts/{plaid_id}', {'track_ticker': 'SPY'}, status=422, method='PATCH')

    def test_refresh_restates_closes_for_tracked_tickers(self):
        self.tracked_account()
        self.closes[date(2026, 6, 15)] = 130.0
        self.price_calls.clear()
        self.assertEqual(app.refresh_prices(), {'SPY': 4})
        self.assertEqual(self.price_calls, [('SPY', date(2026, 5, 21))])
        self.assertEqual(self.get('/api/summary')['net_worth'], 13000)
        self.closes = None                                                 # the source is down: keep what we have
        self.assertEqual(app.refresh_prices(), {})
        self.assertEqual(self.get('/api/summary')['net_worth'], 13000)

    def test_weekly_summary_uses_estimates_and_does_not_flag_fresh_tracked_values_stale(self):
        self.summary_on()
        self.tracked_account(day='2026-04-01', ref='2026-03-31')             # recorded long ago, close 80
        d = self.weekly('2026-06-08')['data']
        self.assertEqual(d['current']['netWorth'], 10000 * 110 / 80)
        self.assertEqual(d['current']['market'], round(10000 * 110 / 80 - 10000 * 105 / 80, 2))
        self.assertEqual(d['quality']['staleManual'], [])
        tracked = d['quality']['indexTracked'][0]
        self.assertEqual((tracked['ticker'], tracked['referenceDate'], tracked['recordedValue'], tracked['lastValued']),
                         ('SPY', '2026-03-31', 10000, '2026-04-01'))
        with app.cursor() as cur:                                          # closes stop arriving
            cur.execute("DELETE FROM index_prices WHERE day > '2026-04-01'")
        self.assertEqual(len(self.weekly('2026-06-08')['data']['quality']['staleManual']), 1)

    # ── Weekly summary (weekly-review) ──────────────────────────────────────
    SUMMARY_TOKEN = 'weekly-summary-token-0123456789'

    def summary_on(self, email='local@localhost'):
        import hashlib
        old = (app.WEEKLY_SUMMARY_TOKEN_SHA256, app.WEEKLY_SUMMARY_EMAIL)
        app.WEEKLY_SUMMARY_TOKEN_SHA256 = hashlib.sha256(self.SUMMARY_TOKEN.encode()).hexdigest()
        app.WEEKLY_SUMMARY_EMAIL = email
        self.addCleanup(lambda: (setattr(app, 'WEEKLY_SUMMARY_TOKEN_SHA256', old[0]), setattr(app, 'WEEKLY_SUMMARY_EMAIL', old[1])))

    def weekly(self, week, token=None, status=200):
        r = self.client.get(f'/api/weekly-summary?week={week}',
                            headers={'Authorization': f'Bearer {token or self.SUMMARY_TOKEN}'})
        self.assertEqual(r.status_code, status, r.text)
        return r.json()

    def test_weekly_summary_is_a_404_unless_configured_and_the_token_matches(self):
        self.assertEqual(self.client.get('/api/weekly-summary?week=2026-06-08').status_code, 404)
        self.weekly('2026-06-08', status=404)                       # not configured
        self.summary_on()
        self.weekly('2026-06-08', token='x' * 30, status=404)       # wrong token
        self.assertEqual(self.client.get('/api/weekly-summary?week=2026-06-08').status_code, 404)
        self.assertEqual(self.weekly('2026-06-09', status=400)['error'], 'week must be a Monday (YYYY-MM-DD)')
        self.weekly('nope', status=400)
        # The token opens nothing else, and a session does not open this route.
        app.LOCAL_DEV = False
        self.addCleanup(setattr, app, 'LOCAL_DEV', True)
        r = self.client.get('/api/summary', headers={'Authorization': f'Bearer {self.SUMMARY_TOKEN}'})
        self.assertEqual(r.status_code, 401)

    def test_weekly_summary_unknown_email_and_empty_history(self):
        self.summary_on('nobody@example.com')
        body = self.weekly('2026-06-08')
        self.assertEqual([body['version'], body['app'], body['week']], [1, 'portfolio', {'start': '2026-06-08', 'end': '2026-06-14'}])
        self.assertEqual(body['data'], {'status': 'no-account'})
        self.get('/api/me')                                          # creates the local user
        self.summary_on()
        self.assertEqual(self.weekly('2026-06-08')['data'], {'status': 'no-data', 'firstDay': None})

    def test_weekly_summary_splits_the_week_and_flags_stale_values(self):
        house = self.post('/api/accounts', {'name': 'House', 'category': 'Real estate', 'value': 500000, 'value_day': '2026-04-01'})['id']
        self.post('/api/accounts', {'name': 'Mortgage', 'category': 'Loans', 'kind': 'liability', 'value': 300000, 'value_day': '2026-04-01'})
        brokerage = self.post('/api/accounts', {'name': 'Brokerage', 'category': 'Taxable', 'value': 1000, 'value_day': '2026-05-20'})['id']
        for day, value in (('2026-06-03', 1050), ('2026-06-10', 1150), ('2026-06-15', 1300)):
            self.post(f'/api/accounts/{brokerage}/values', {'day': day, 'value': value})
        self.post('/api/activity', {'account_id': brokerage, 'day': '2026-06-09', 'type': 'cash', 'subtype': 'deposit', 'amount': -40, 'name': 'Deposit'})
        self.summary_on()

        d = self.weekly('2026-06-08')['data']                        # a finished week
        self.assertEqual([d['status'], d['asOf'], d['partialWeek']], ['ok', '2026-06-14', False])
        c = d['current']
        self.assertEqual([c['netWorth'], c['assets'], c['liabilities']], [201150, 501150, 300000])
        self.assertEqual([c['since'], c['change'], c['deposits'], c['market'], c['accountsAddedOrClosed']], ['2026-06-07', 100, 40, 60, 0])
        self.assertEqual(c['changePct'], 0.05)
        self.assertEqual(c['movers'], [{'name': 'Brokerage', 'institution': '', 'category': 'Taxable', 'source': 'manual', 'value': 1150, 'change': 100}])
        self.assertEqual({r['name']: (r['value'], r['change']) for r in c['byCategory']},
                         {'Real estate': (500000, 0), 'Loans': (-300000, 0), 'Taxable': (1150, 100)})
        self.assertEqual([d['previous']['since'], d['previous']['change']], ['2026-05-31', 50])
        self.assertEqual([d['monthToDate']['since'], d['monthToDate']['change'], d['monthToDate']['market']], ['2026-05-31', 150, 110])
        q = d['quality']
        self.assertEqual([q['accounts'], q['manualAccounts'], q['manualSharePct']], [3, 3, 100.0])
        self.assertEqual([(r['name'], r['lastValued'], r['daysOld']) for r in q['staleManual']],
                         [('House', '2026-04-01', 74), ('Mortgage', '2026-04-01', 74)])
        self.assertEqual(q['staleValue'], 800000)

        now = self.weekly('2026-06-15')['data']                      # the week in progress ends today
        self.assertEqual([now['asOf'], now['partialWeek'], now['current']['change']], ['2026-06-15', True, 150])
        self.assertEqual(self.weekly('2026-06-22')['data']['status'], 'no-data')
        self.assertEqual(self.weekly('2026-03-02')['data'], {'status': 'no-data', 'firstDay': '2026-04-01'})
        # An excluded account leaves the summary, as it leaves net worth.
        self.post(f'/api/accounts/{house}', {'included': False}, method='PATCH')
        self.assertEqual(self.weekly('2026-06-08')['data']['current']['netWorth'], -298850)

    def test_weekly_summary_linked_accounts_and_connection_problems(self):
        self.post('/api/accounts', {'name': 'Brokerage', 'category': 'Taxable', 'value': 1000, 'value_day': '2026-05-01'})
        self.link()  # IRA etc. appear on TODAY with $1,700 net: new accounts, not a gain
        self.summary_on()
        d = self.weekly('2026-06-15')['data']
        c = d['current']
        self.assertEqual([c['change'], c['netWorthChange'], c['accountsAddedOrClosed'], c['market']], [0, 1700, 1700, 0])
        self.assertEqual(c['movers'], [])
        self.assertTrue(all(r['change'] == 0 for r in c['byCategory'] + c['byAssetClass']), c)
        self.assertEqual([d['quality']['manualAccounts'], d['quality']['staleLinked'], d['quality']['connectionProblems']], [1, [], []])
        self.assertIn('Cash', {r['name'] for r in d['current']['byAssetClass']})
        with app.cursor() as cur:
            cur.execute("UPDATE plaid_items SET status = 'login_required'")
        self.assertEqual(self.weekly('2026-06-15')['data']['quality']['connectionProblems'],
                         [{'institution': 'Fidelity', 'status': 'login_required'}])

    # ── Home values (monthly routine) ───────────────────────────────────────
    def home(self, method, path, body=None, token=None, status=200, header=True):
        headers = {'Authorization': f'Bearer {token or self.SUMMARY_TOKEN}'}
        if header:
            headers.update(H)
        r = self.client.request(method, path, json=body, headers=headers)
        self.assertEqual(r.status_code, status, r.text)
        return r.json()

    def test_home_values_are_off_unless_turned_on(self):
        self.post('/api/accounts', {'name': '1 Main St', 'category': 'Real estate', 'value': 500000})
        self.summary_on()
        self.home('GET', '/api/home-values', status=404)
        self.home('POST', '/api/home-values/1', {'value': 510000}, status=404)
        app.HOME_VALUES_WRITE = True
        self.addCleanup(setattr, app, 'HOME_VALUES_WRITE', False)
        self.home('GET', '/api/home-values', token='x' * 30, status=404)
        self.assertEqual(len(self.home('GET', '/api/home-values')['homes']), 1)
        # The header a cross-site form cannot set is still required to write.
        self.home('POST', '/api/home-values/1', {'value': 510000}, status=403, header=False)

    def test_home_values_list_and_record_within_bounds(self):
        house = self.post('/api/accounts', {'name': 'Beach house', 'category': 'Real estate', 'value': 1000000,
                                            'value_day': '2026-05-01', 'notes': 'Bought 2019\nAddress: 33 Stratton Sq, East Hampton, NY'})['id']
        flat = self.post('/api/accounts', {'name': '145 Lexington Ave, New York, NY', 'category': 'Real estate', 'value': 2000000})['id']
        self.post('/api/accounts', {'name': 'Mortgage', 'category': 'Real estate', 'kind': 'liability', 'value': 900000})
        car = self.post('/api/accounts', {'name': 'Car', 'category': 'Vehicles', 'value': 20000})['id']
        self.summary_on()
        app.HOME_VALUES_WRITE = True
        self.addCleanup(setattr, app, 'HOME_VALUES_WRITE', False)

        listed = self.home('GET', '/api/home-values')
        self.assertEqual([listed['asOf'], listed['maxMovePct']], ['2026-06-15', 20])
        self.assertEqual({h['id']: (h['address'], h['value'], h['lastValued']) for h in listed['homes']}, {
            house: ('33 Stratton Sq, East Hampton, NY', 1000000, '2026-05-01'),
            flat: ('145 Lexington Ave, New York, NY', 2000000, '2026-06-15')})

        self.assertEqual(self.home('POST', f'/api/home-values/{house}', {'value': 1050000.004}),
                         {'id': house, 'day': '2026-06-15', 'value': 1050000.0, 'previous': 1000000})
        self.assertEqual(next(h for h in self.home('GET', '/api/home-values')['homes'] if h['id'] == house)['value'], 1050000)
        # A move of more than 20% is refused, and so is anything that is not a home.
        self.assertIn('must be entered in the app', self.home('POST', f'/api/home-values/{house}', {'value': 1300000}, status=422)['error'])
        self.home('POST', f'/api/home-values/{car}', {'value': 21000}, status=404)
        self.home('POST', f'/api/home-values/{house}', {'value': -5}, status=422)
        self.home('POST', '/api/home-values/99999', {'value': 5}, status=404)
        self.assertEqual(next(h for h in self.home('GET', '/api/home-values')['homes'] if h['id'] == house)['value'], 1050000)


    # ── Watch values (monthly routine) ──────────────────────────────────────
    def test_watch_values_are_off_unless_turned_on(self):
        aid = self.post('/api/accounts', {'name': 'Watches', 'category': 'Collectibles'})['id']
        sid = self.post(f'/api/accounts/{aid}/holdings', {'brand': 'Rolex', 'reference': '126610LN',
                                                          'asset_class': 'Collectibles', 'value': 14000})['security_id']
        self.summary_on()
        self.home('GET', '/api/watch-values', status=404)
        self.home('POST', f'/api/watch-values/{sid}', {'price': 14500}, status=404)
        app.WATCH_VALUES_WRITE = True
        self.addCleanup(setattr, app, 'WATCH_VALUES_WRITE', False)
        self.home('GET', '/api/watch-values', token='x' * 30, status=404)
        self.assertEqual(len(self.home('GET', '/api/watch-values')['watches']), 1)
        self.home('POST', f'/api/watch-values/{sid}', {'price': 14500}, status=403, header=False)
        # Home values being on does not open watch values, nor the reverse.
        app.WATCH_VALUES_WRITE = False
        app.HOME_VALUES_WRITE = True
        self.addCleanup(setattr, app, 'HOME_VALUES_WRITE', False)
        self.home('GET', '/api/watch-values', status=404)

    def test_watch_values_list_and_record_within_bounds(self):
        aid = self.post('/api/accounts', {'name': 'Watches', 'category': 'Collectibles'})['id']
        sub = self.post(f'/api/accounts/{aid}/holdings', {'brand': 'Rolex', 'reference': '126610LN', 'name': 'Submariner',
                                                          'asset_class': 'Collectibles', 'quantity': 2,
                                                          'price': 14000})['security_id']
        art = self.post(f'/api/accounts/{aid}/holdings', {'name': 'Painting', 'asset_class': 'Collectibles',
                                                          'value': 5000})['security_id']
        self.summary_on()
        app.WATCH_VALUES_WRITE = True
        self.addCleanup(setattr, app, 'WATCH_VALUES_WRITE', False)

        listed = self.home('GET', '/api/watch-values')
        self.assertEqual([listed['asOf'], listed['maxMovePct']], ['2026-06-15', 20])
        self.assertEqual(listed['watches'], [{'id': sub, 'name': 'Submariner', 'brand': 'Rolex', 'reference': '126610LN',
                                              'quantity': 2, 'price': 14000, 'lastValued': '2026-06-15'}])
        app.today = lambda: TODAY + timedelta(days=30)
        self.assertEqual(self.home('POST', f'/api/watch-values/{sub}', {'price': 14700.004}),
                         {'id': sub, 'day': '2026-07-15', 'price': 14700.0, 'previous': 14000})
        self.assertEqual(self.get('/api/summary')['net_worth'], 2 * 14700 + 5000)
        self.assertIn('must be entered in the app',
                      self.home('POST', f'/api/watch-values/{sub}', {'price': 20000}, status=422)['error'])
        self.home('POST', f'/api/watch-values/{art}', {'price': 6000}, status=404)
        self.home('POST', f'/api/watch-values/{sub}', {'price': 0}, status=422)
        self.home('POST', '/api/watch-values/99999', {'price': 5}, status=404)
        # A watch in a closed account is no longer offered.
        self.post(f'/api/accounts/{aid}', {'closed_on': '2026-07-15'}, method='PATCH')
        self.assertEqual(self.home('GET', '/api/watch-values')['watches'], [])

    # ── Vehicle values (monthly routine) ────────────────────────────────────
    def test_vehicle_values_are_off_unless_turned_on(self):
        self.post('/api/accounts', {'name': 'X3', 'category': 'Vehicles', 'value': 30000})
        self.summary_on()
        app.HOME_VALUES_WRITE = True
        self.addCleanup(setattr, app, 'HOME_VALUES_WRITE', False)
        # Home values being on does not open vehicle values.
        self.home('GET', '/api/vehicle-values', status=404)
        self.home('POST', '/api/vehicle-values/1', {'value': 29000}, status=404)
        app.VEHICLE_VALUES_WRITE = True
        self.addCleanup(setattr, app, 'VEHICLE_VALUES_WRITE', False)
        self.home('GET', '/api/vehicle-values', token='x' * 30, status=404)
        self.assertEqual(len(self.home('GET', '/api/vehicle-values')['vehicles']), 1)
        self.home('POST', '/api/vehicle-values/1', {'value': 29000}, status=403, header=False)

    def test_vehicle_values_list_and_record_within_bounds(self):
        car = self.post('/api/accounts', {'name': 'BMW', 'category': 'Vehicles', 'value': 30000, 'value_day': '2026-05-01',
                                          'notes': 'Vehicle: 2022 BMW X3 xDrive30i, M Sport\nMileage: 20,000 on 2025-12-15, 10000 a year\n'
                                                   'Condition: Good\nZIP: 10001'})['id']
        bare = self.post('/api/accounts', {'name': '2019 Honda Civic LX', 'category': 'Vehicles', 'value': 12000})['id']
        self.post('/api/accounts', {'name': 'Car loan', 'category': 'Vehicles', 'kind': 'liability', 'value': 9000})
        house = self.post('/api/accounts', {'name': '1 Main St', 'category': 'Real estate', 'value': 500000})['id']
        self.summary_on()
        app.VEHICLE_VALUES_WRITE = True
        self.addCleanup(setattr, app, 'VEHICLE_VALUES_WRITE', False)

        listed = self.home('GET', '/api/vehicle-values')
        self.assertEqual([listed['asOf'], listed['maxMovePct']], ['2026-06-15', 15])
        by_id = {v['id']: v for v in listed['vehicles']}
        self.assertEqual(set(by_id), {car, bare})
        self.assertEqual(by_id[car], {
            'id': car, 'name': 'BMW', 'vehicle': '2022 BMW X3 xDrive30i, M Sport',
            'mileage': {'miles': 20000, 'asOf': '2025-12-15', 'perYear': 10000, 'estimatedToday': 25000},
            'condition': 'Good', 'zip': '10001', 'value': 30000, 'lastValued': '2026-05-01'})
        self.assertEqual([by_id[bare]['vehicle'], by_id[bare]['mileage'], by_id[bare]['zip']], ['2019 Honda Civic LX', None, None])

        self.assertEqual(self.home('POST', f'/api/vehicle-values/{car}', {'value': 28500}),
                         {'id': car, 'day': '2026-06-15', 'value': 28500.0, 'previous': 30000})
        # More than 15% is refused, and so is anything that is not a vehicle asset.
        self.assertIn('must be entered in the app', self.home('POST', f'/api/vehicle-values/{car}', {'value': 24000}, status=422)['error'])
        self.home('POST', f'/api/vehicle-values/{house}', {'value': 500000}, status=404)
        self.home('POST', '/api/vehicle-values/99999', {'value': 5}, status=404)
        self.assertEqual(next(v for v in self.home('GET', '/api/vehicle-values')['vehicles'] if v['id'] == car)['value'], 28500)

    def test_vehicle_mileage_parsing(self):
        on = app.date(2026, 6, 15)
        self.assertIsNone(app._vehicle_mileage(None, on))
        self.assertIsNone(app._vehicle_mileage('about thirty thousand', on))
        self.assertEqual(app._vehicle_mileage('31,250 miles', on),
                         {'miles': 31250, 'asOf': None, 'perYear': None, 'estimatedToday': 31250})
        self.assertEqual(app._vehicle_mileage('31250 mi on 2026-06-01, 12,000 miles per year', on)['estimatedToday'], 31700)
        self.assertEqual(app._vehicle_mileage('31250 on 2026-02-30, 12000/yr', on)['asOf'], None)

    def test_watch_accounts_described_in_notes(self):
        sub = self.post('/api/accounts', {'name': 'Submariner', 'category': 'Other', 'value': 14000,
                                          'value_day': '2026-06-01', 'notes': 'Rolex Submariner No-Date 124060'})['id']
        tank = self.post('/api/accounts', {'name': "Wife's Tank", 'category': 'Collectibles', 'value': 3250,
                                           'notes': 'Cartier Tank Francaise small steel W51008Q3'})['id']
        self.post('/api/accounts', {'name': 'Rolex shares', 'category': 'Taxable', 'value': 100})
        self.post('/api/accounts', {'name': 'Painting', 'category': 'Collectibles', 'value': 5000})
        self.summary_on()
        app.WATCH_VALUES_WRITE = True
        self.addCleanup(setattr, app, 'WATCH_VALUES_WRITE', False)
        listed = self.home('GET', '/api/watch-values')
        self.assertEqual(listed['watches'], [])
        self.assertEqual([(a['id'], a['notes'], a['value'], a['lastValued']) for a in listed['accounts']], [
            (sub, 'Rolex Submariner No-Date 124060', 14000, '2026-06-01'),
            (tank, 'Cartier Tank Francaise small steel W51008Q3', 3250, '2026-06-15')])
        self.assertEqual(self.home('POST', f'/api/watch-values/accounts/{sub}', {'value': 14350}),
                         {'id': sub, 'day': '2026-06-15', 'value': 14350, 'previous': 14000})
        self.assertIn('must be entered in the app',
                      self.home('POST', f'/api/watch-values/accounts/{tank}', {'value': 5000}, status=422)['error'])
        painting = [a for a in self.get('/api/accounts')['accounts'] if a['name'] == 'Painting'][0]['id']
        self.home('POST', f'/api/watch-values/accounts/{painting}', {'value': 5100}, status=404)
        app.WATCH_VALUES_WRITE = False
        self.home('POST', f'/api/watch-values/accounts/{sub}', {'value': 14400}, status=404)

    # ── CellarTracker ───────────────────────────────────────────────────────
    def cellar_on(self, result=None, error=None):
        calls = []
        def fetch():
            calls.append(1)
            if error:
                raise cellartracker.CellarTrackerError(error)
            return dict(result or {'bottles': 120, 'value': 48250.5, 'unvalued': 3})
        for k, v in {'CELLARTRACKER_USER': 'me', 'CELLARTRACKER_PASSWORD': 'pw'}.items():
            self.addCleanup(os.environ.pop, k, None)
            os.environ[k] = v
        orig = cellartracker.fetch_inventory
        cellartracker.fetch_inventory = fetch
        self.addCleanup(setattr, cellartracker, 'fetch_inventory', orig)
        app._cellar.update(at=None, ok=None, error=None)
        return calls

    def test_cellar_link_records_todays_value_once_a_month(self):
        calls = self.cellar_on()
        wine = self.post('/api/accounts', {'name': 'Wine cellar', 'category': 'Other', 'value': 40000,
                                           'value_day': '2026-01-01', 'notes': 'In the basement'})['id']
        detail = self.get(f'/api/accounts/{wine}')
        self.assertEqual(detail['cellartracker'], {'linkable': True, 'linked': False, 'status': None})
        r = self.post(f'/api/accounts/{wine}/cellartracker', {'linked': True})
        self.assertEqual((r['status']['ok'], r['status']['bottles']), (True, 120))
        detail = self.get(f'/api/accounts/{wine}')
        self.assertEqual(detail['account']['notes'], 'In the basement\nValue: CellarTracker')
        self.assertTrue(detail['cellartracker']['linked'])
        self.assertEqual(detail['values'][0], {'day': '2026-06-15', 'value': 48250.5, 'source': 'sync'})
        self.assertEqual(detail['values'][1]['value'], 40000)
        # Already valued this month: the scheduler leaves CellarTracker alone,
        # later in the month too, and asks again in the next one.
        app._cellar['at'] = None
        self.assertIsNone(app.sync_cellars())
        app.today = lambda: date(2026, 6, 30)
        self.assertIsNone(app.sync_cellars())
        self.assertEqual(len(calls), 1)
        app.today = lambda: date(2026, 7, 1)
        self.assertEqual(app.sync_cellars()['bottles'], 120)
        self.assertEqual(len(calls), 2)
        app.today = lambda: TODAY
        # Unlinking removes the line and keeps the history.
        self.post(f'/api/accounts/{wine}/cellartracker', {'linked': False})
        detail = self.get(f'/api/accounts/{wine}')
        self.assertEqual((detail['account']['notes'], len(detail['values'])), ('In the basement', 3))
        self.post(f'/api/accounts/{wine}/cellartracker/sync', status=409)

    def test_cellar_failure_keeps_the_value_and_reports_it(self):
        self.cellar_on(error='unexpected export (check the CellarTracker login)')
        wine = self.post('/api/accounts', {'name': 'Wine', 'value': 40000, 'value_day': '2026-06-01'})['id']
        r = self.post(f'/api/accounts/{wine}/cellartracker', {'linked': True})
        self.assertEqual((r['status']['ok'], r['status']['error']), (False, 'unexpected export (check the CellarTracker login)'))
        self.assertEqual([v['value'] for v in self.get(f'/api/accounts/{wine}')['values']], [40000])
        # An empty export over a valued cellar is refused too.
        self.cellar_on(result={'bottles': 0, 'value': 0, 'unvalued': 0})
        r = self.post(f'/api/accounts/{wine}/cellartracker/sync')
        self.assertIn('no bottles', r['status']['error'])
        self.assertEqual([v['value'] for v in self.get(f'/api/accounts/{wine}')['values']], [40000])

    def test_cellar_link_is_refused_where_it_does_not_fit(self):
        loan = self.post('/api/accounts', {'name': 'Loan', 'kind': 'liability', 'value': 100})['id']
        self.post(f'/api/accounts/{loan}/cellartracker', {'linked': True}, status=409)  # off: no credentials
        self.cellar_on()
        self.assertFalse(self.get(f'/api/accounts/{loan}')['cellartracker']['linkable'])
        self.post(f'/api/accounts/{loan}/cellartracker', {'linked': True}, status=409)
        app.CELLARTRACKER_EMAIL = 'someone-else@example.com'
        self.addCleanup(setattr, app, 'CELLARTRACKER_EMAIL', '')
        wine = self.post('/api/accounts', {'name': 'Wine', 'value': 1})['id']
        self.post(f'/api/accounts/{wine}/cellartracker', {'linked': True}, status=409)


    # ── iPhone app sign-in ──
    VERIFIER = 'v' * 50

    def challenge(self, verifier=VERIFIER):
        return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()

    def app_code(self):
        r = self.client.get(f'/auth/login?app_challenge={self.challenge()}', follow_redirects=False)
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r.headers['location'].startswith('com.jimgreco.portfolio:/signed-in?code='))
        return parse_qs(urlsplit(r.headers['location']).query)['code'][0]

    def signed_in_for_real(self, emails=('local@localhost',)):
        """Turn the LOCAL_DEV bypass off, with these emails allowed."""
        for name, value in (('LOCAL_DEV', False), ('ALLOWED_EMAILS', set(emails))):
            self.addCleanup(setattr, app, name, getattr(app, name))
            setattr(app, name, value)

    def test_app_sign_in_trades_a_code_for_a_token(self):
        code = self.app_code()
        self.signed_in_for_real()
        wrong = self.client.post('/auth/app/token', json={'code': code, 'verifier': 'w' * 50})
        self.assertEqual(wrong.status_code, 401)
        r = self.client.post('/auth/app/token', json={'code': code, 'verifier': self.VERIFIER})
        self.assertEqual(r.status_code, 200, r.text)
        token = r.json()['token']
        self.assertEqual(self.client.get('/api/me').status_code, 401)
        bearer = {'Authorization': f'Bearer {token}'}
        self.assertEqual(self.client.get('/api/me', headers=bearer).json()['email'], 'local@localhost')
        self.assertEqual(self.client.post('/api/accounts', json={'name': 'x'}, headers=bearer).status_code, 403)
        self.assertEqual(self.client.post('/api/accounts', json={'name': 'x'}, headers={**bearer, **H}).status_code, 200)
        renewed = self.client.post('/auth/app/renew', headers=bearer).json()['token']
        self.assertEqual(self.client.get('/api/me', headers={'Authorization': f'Bearer {renewed}'}).status_code, 200)
        # The code, the token and the web session are not interchangeable.
        self.assertEqual(self.client.get('/api/me', headers={'Authorization': f'Bearer {code}'}).status_code, 401)
        self.assertEqual(self.client.get('/api/me', headers={'Cookie': f'session={token}'}).status_code, 401)
        session = app._signer.dumps({'uid': 1})
        self.assertEqual(self.client.get('/api/me', headers={'Authorization': f'Bearer {session}'}).status_code, 401)
        self.assertEqual(self.client.post('/auth/app/renew', headers={'Cookie': f'session={session}'}).status_code, 401)
        app.ALLOWED_EMAILS = {'someone@else.test'}
        self.assertEqual(self.client.get('/api/me', headers=bearer).status_code, 401)

    def test_app_sign_in_rejects_a_bad_challenge_and_an_old_code(self):
        self.assertEqual(self.client.get('/auth/login?app_challenge=short').status_code, 422)
        code = self.app_code()
        with mock.patch('time.time', return_value=time.time() + app.APP_CODE_MAX_AGE + 5):
            r = self.client.post('/auth/app/token', json={'code': code, 'verifier': self.VERIFIER})
        self.assertEqual(r.status_code, 401)

    def test_google_callback_returns_to_the_app_that_asked(self):
        self.signed_in_for_real(['me@example.test'])

        class Google:
            def __init__(self, **kw): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *a): return False
            async def post(self, url, data): return httpx.Response(200, json={'access_token': 'g'})
            async def get(self, url, headers):
                return httpx.Response(200, json={'id': 'g1', 'email': 'me@example.test', 'verified_email': True, 'name': 'Me'})

        with mock.patch.multiple(app, GOOGLE_CLIENT_ID='id', GOOGLE_CLIENT_SECRET='secret'), \
                mock.patch.object(app.httpx, 'AsyncClient', Google):
            for challenge, expected in ((self.challenge(), 'com.jimgreco.portfolio:/signed-in?code='), (None, '/')):
                r = self.client.get('/auth/login', params={'app_challenge': challenge} if challenge else {}, follow_redirects=False)
                state = parse_qs(urlsplit(r.headers['location']).query)['state'][0]
                back = self.client.get(f'/auth/google/callback?code=c&state={state}', follow_redirects=False)
                self.assertTrue(back.headers['location'].startswith(expected), back.headers['location'])
                self.assertEqual('session=' in back.headers.get('set-cookie', ''), challenge is None)
        self.client.cookies.clear()

    # ── Degenerate and hostile input ────────────────────────────────────────
    def raw(self, path, content, status=422, method='POST', headers=None):
        """A request body sent as written: NaN and Infinity are not JSON, but Python reads them."""
        r = self.client.request(method, path, content=content,
                                headers={**H, 'Content-Type': 'application/json', **(headers or {})})
        self.assertEqual(r.status_code, status, r.text)
        return r.json()

    def pages_load(self):
        for path in ('/api/summary', '/api/networth', '/api/networth?group=asset_class', '/api/flows?range=ALL',
                     '/api/accounts', '/api/assets', '/api/activity'):
            self.get(path)

    def test_net_worth_and_flows_load_with_no_accounts(self):
        self.assertEqual([p['change'] for p in self.get('/api/flows')['periods']], [0])
        aid = self.post('/api/accounts', {'name': 'Hidden', 'value': 100})['id']
        self.post(f'/api/accounts/{aid}', {'included': False}, method='PATCH')
        self.assertEqual(self.get('/api/flows?range=ALL&granularity=weekly')['periods'][-1]['end'], 0)
        self.pages_load()

    def test_numbers_that_are_not_finite_are_refused(self):
        aid = self.post('/api/accounts', {'name': 'Cash', 'value': 100})['id']
        for value in (b'NaN', b'Infinity', b'-Infinity', b'"nan"', b'"inf"', b'1e400'):
            self.raw('/api/accounts', b'{"name": "x", "value": %s}' % value)
            self.raw(f'/api/accounts/{aid}/values', b'{"day": "2026-06-01", "value": %s}' % value)
            self.raw(f'/api/accounts/{aid}/holdings', b'{"name": "h", "value": %s}' % value)
            self.raw(f'/api/accounts/{aid}/holdings', b'{"name": "h", "quantity": %s, "price": 1}' % value)
            self.raw(f'/api/accounts/{aid}/holdings', b'{"name": "h", "value": 5, "cost_basis": %s}' % value)
            self.raw('/api/activity', b'{"account_id": %d, "day": "2026-06-01", "name": "t", "type": "cash", "amount": %s}'
                     % (aid, value))
            self.raw('/api/activity', b'{"account_id": %d, "day": "2026-06-01", "name": "t", "type": "buy", "amount": 1, '
                                      b'"quantity": %s}' % (aid, value))
        self.assertEqual(len(self.get('/api/accounts')['accounts']), 1)
        self.assertEqual(self.get('/api/summary')['net_worth'], 100)
        self.pages_load()

    def test_routine_values_that_are_not_finite_are_refused(self):
        house = self.post('/api/accounts', {'name': '1 Main St', 'category': 'Real estate', 'value': 500000})['id']
        self.summary_on()
        app.HOME_VALUES_WRITE = True
        self.addCleanup(setattr, app, 'HOME_VALUES_WRITE', False)
        for value in (b'NaN', b'Infinity'):
            self.raw(f'/api/home-values/{house}', b'{"value": %s}' % value,
                     headers={'Authorization': f'Bearer {self.SUMMARY_TOKEN}'})
        self.assertEqual(self.get('/api/summary')['net_worth'], 500000)

    def test_numbers_too_large_to_store_are_refused(self):
        aid = self.post('/api/accounts', {'name': 'Cash', 'value': 100})['id']
        self.post('/api/accounts', {'name': 'x', 'value': 1e15}, status=422)
        self.post(f'/api/accounts/{aid}/values', {'day': '2026-06-01', 'value': -1e15}, status=422)
        self.post(f'/api/accounts/{aid}/holdings', {'name': 'h', 'quantity': 1e17, 'price': 1}, status=422)
        self.post(f'/api/accounts/{aid}/holdings', {'name': 'h', 'quantity': 2, 'price': 9e13}, status=422)
        self.post(f'/api/accounts/{aid}/holdings', {'name': 'h', 'quantity': 1e-9, 'value': 1e9}, status=422)
        self.post(f'/api/accounts/{aid}/holdings', {'name': 'h', 'value': 5, 'cost_basis': 1e15}, status=422)
        txn = {'account_id': aid, 'day': '2026-06-01', 'name': 't', 'type': 'buy'}
        self.post('/api/activity', {**txn, 'amount': 1e15}, status=422)
        self.post('/api/activity', {**txn, 'amount': 1, 'quantity': 1e17}, status=422)
        self.post('/api/activity', {**txn, 'amount': 1, 'price': 1e15}, status=422)
        self.assertEqual(len(self.get('/api/accounts')['accounts']), 1)
        self.assertEqual(self.get(f'/api/accounts/{aid}')['holdings'], [])
        self.assertEqual(self.get('/api/activity')['total'], 0)
        # The largest value the columns hold is still accepted.
        self.post(f'/api/accounts/{aid}/values', {'day': '2026-06-01', 'value': 99999999999999.98})

    def test_text_that_cannot_be_stored_is_refused(self):
        aid = self.post('/api/accounts', {'name': 'Cash', 'value': 100})['id']
        self.post('/api/accounts', {'name': 'a\x00b'}, status=422)
        self.post('/api/accounts', {'name': 'x', 'notes': 'n\x00'}, status=422)
        self.raw('/api/accounts', b'{"name": "\\ud800"}')
        self.post(f'/api/accounts/{aid}', {'notes': '\x00'}, status=422, method='PATCH')
        self.post(f'/api/accounts/{aid}/holdings', {'name': 'h\x00', 'value': 5}, status=422)
        self.post(f'/api/accounts/{aid}/holdings', {'name': 'h', 'ticker': '\x00', 'value': 5}, status=422)
        self.post('/api/activity', {'account_id': aid, 'day': '2026-06-01', 'name': 't\x00', 'type': 'cash', 'amount': 1},
                  status=422)
        self.assertEqual(self.get('/api/activity?q=%00')['total'], 0)
        # Any other text is kept as written.
        name = '日本語 😀 \u202e\u0628'
        self.post(f'/api/accounts/{aid}', {'name': name}, method='PATCH')
        self.assertEqual(self.get(f'/api/accounts/{aid}')['account']['name'], name)

    def test_owner_and_custodian_are_free_text_and_blank_by_default(self):
        aid = self.post('/api/accounts', {'name': 'IRA', 'category': 'Retirement'})['id']
        a = self.get(f'/api/accounts/{aid}')['account']
        self.assertEqual((a['owner'], a['custodian']), ('', ''))
        self.post(f'/api/accounts/{aid}', {'owner': ' Jim ', 'custodian': 'Fidelity'}, method='PATCH')
        a = next(x for x in self.get('/api/accounts')['accounts'] if x['id'] == aid)
        self.assertEqual((a['owner'], a['custodian'], a['name']), ('Jim', 'Fidelity', 'IRA'))
        self.post(f'/api/accounts/{aid}', {'owner': ''}, method='PATCH')
        self.assertEqual(self.get(f'/api/accounts/{aid}')['account']['owner'], '')
        self.post(f'/api/accounts/{aid}', {'custodian': None}, status=422, method='PATCH')
        self.post(f'/api/accounts/{aid}', {'owner': 'x' * 121}, status=422, method='PATCH')
        bid = self.post('/api/accounts', {'name': '401k', 'owner': 'Pat', 'custodian': ' Vanguard '})['id']
        b = self.get(f'/api/accounts/{bid}')['account']
        self.assertEqual((b['owner'], b['custodian']), ('Pat', 'Vanguard'))

    def test_taxes_is_an_account_type(self):
        self.assertIn('Taxes', self.get('/api/me')['categories'])
        aid = self.post('/api/accounts', {'name': 'Estimated tax due', 'category': 'Taxes', 'kind': 'liability', 'value': 4000})['id']
        self.assertEqual(self.get(f'/api/accounts/{aid}')['account']['category'], 'Taxes')
        self.post('/api/accounts', {'name': 'x', 'category': 'Nope'}, status=422)

    def test_null_for_a_required_account_field_is_refused(self):
        aid = self.post('/api/accounts', {'name': 'Cash', 'value': 100})['id']
        for field in ('name', 'institution', 'category', 'kind', 'included', 'notes'):
            self.post(f'/api/accounts/{aid}', {field: None}, status=422, method='PATCH')
        self.assertEqual(self.get(f'/api/accounts/{aid}')['account']['name'], 'Cash')

    def test_values_cannot_be_dated_in_the_future_or_before_1900(self):
        self.post('/api/accounts', {'name': 'x', 'value': 5, 'value_day': '2026-06-16'}, status=422)
        self.post('/api/accounts', {'name': 'x', 'value': 5, 'value_day': '0202-06-01'}, status=422)
        self.assertEqual(self.get('/api/accounts')['accounts'], [])
        aid = self.post('/api/accounts', {'name': 'House', 'value': 5, 'value_day': '1950-01-01'})['id']
        self.post(f'/api/accounts/{aid}/values', {'day': '0202-06-01', 'value': 5}, status=422)
        self.post(f'/api/accounts/{aid}/values', {'day': '1899-12-31', 'value': 5}, status=422)
        self.post(f'/api/accounts/{aid}', {'track_ticker': 'SPY', 'track_ref_date': '0001-01-01'}, status=422, method='PATCH')
        self.assertEqual(self.get('/api/networth')['points'][0]['day'], '1950-01-01')

    def test_an_activity_entry_can_only_name_a_security_the_user_can_see(self):
        aid = self.post('/api/accounts', {'name': 'Brokerage', 'value': 100})['id']
        mine = self.post(f'/api/accounts/{aid}/holdings', {'name': 'Fund', 'value': 50})['security_id']
        with app.cursor() as cur:
            cur.execute("INSERT INTO users (email) VALUES ('other@example.com') RETURNING id")
            cur.execute("""INSERT INTO securities (user_id, name, close_price) VALUES (%s, 'Theirs', 4242) RETURNING id""",
                        (cur.fetchone()['id'],))
            theirs = cur.fetchone()['id']
        txn = {'account_id': aid, 'day': '2026-06-01', 'name': 't', 'type': 'buy', 'amount': 1}
        for sid in (theirs, 999999, -1, 2 ** 40):
            self.post('/api/activity', {**txn, 'security_id': sid}, status=404)
        self.assertEqual(self.client.get(f'/api/assets/{theirs}').status_code, 404)
        self.post('/api/activity', {**txn, 'security_id': mine})
        self.assertEqual(self.get('/api/activity')['rows'][0]['security_id'], mine)

    def test_weekly_summary_refuses_a_week_past_the_calendar(self):
        self.summary_on()
        self.assertIn('Monday', self.weekly('9999-12-27', status=400)['error'])

    def test_vehicle_values_list_with_unreadable_mileage_notes(self):
        on = app.date(2026, 6, 15)
        self.assertIsNone(app._vehicle_mileage(',,, on 2026-01-01', on))
        self.assertEqual(app._vehicle_mileage('5 on 2026-01-01, , a year', on)['perYear'], None)
        self.assertIsNone(app._vehicle_mileage('9' * 400 + ' on 2020-01-01, ' + '9' * 400 + ' a year', on))
        car = self.post('/api/accounts', {'name': 'Car', 'category': 'Vehicles', 'value': 30000, 'notes': 'Mileage: ,,,'})['id']
        self.summary_on()
        app.VEHICLE_VALUES_WRITE = True
        self.addCleanup(setattr, app, 'VEHICLE_VALUES_WRITE', False)
        self.assertEqual([(v['id'], v['mileage']) for v in self.home('GET', '/api/vehicle-values')['vehicles']], [(car, None)])

    def test_a_request_waits_for_a_database_connection(self):
        import threading
        holding, release, errors = threading.Semaphore(0), threading.Event(), []

        def hold():
            with app.db():
                holding.release()
                release.wait(10)

        def late():
            try:
                with app.cursor() as cur:
                    cur.execute('SELECT 1')
            except Exception as exc:
                errors.append(exc)

        holders = [threading.Thread(target=hold) for _ in range(8)]
        for t in holders:
            t.start()
        for _ in holders:
            self.assertTrue(holding.acquire(timeout=10))
        ninth = threading.Thread(target=late)
        ninth.start()
        time.sleep(0.2)
        release.set()
        for t in holders + [ninth]:
            t.join(10)
        self.assertEqual(errors, [])

    def test_two_edits_to_an_accounts_holdings_at_once_both_succeed(self):
        import threading
        aid = self.post('/api/accounts', {'name': 'Brokerage'})['id']
        self.post(f'/api/accounts/{aid}/holdings', {'name': 'Fund', 'value': 50})
        with app.cursor() as cur:
            cur.execute('DELETE FROM holding_values')
        errors = []

        def second():
            try:
                with app.cursor() as cur:
                    app.snapshot_holdings(cur, aid, TODAY, 'holdings')
            except Exception as exc:
                errors.append(exc)

        with app.cursor() as cur:
            app.snapshot_holdings(cur, aid, TODAY, 'holdings')
            other = threading.Thread(target=second)
            other.start()
            time.sleep(0.5)   # the second snapshot is now waiting on the first one's rows
        other.join(10)
        self.assertEqual(errors, [])
        self.assertEqual(self.get(f'/api/accounts/{aid}')['history']['values'][-1], 50)

    def test_sync_leaves_out_numbers_that_are_not_finite(self):
        nan = float('nan')
        self.plaid.accounts[1]['balances']['current'] = nan
        self.plaid.accounts[2]['balances']['current'] = {}
        self.plaid.holdings[2]['institution_value'] = nan
        self.plaid.securities.append({'security_id': 's-bad', 'name': 'Bad', 'type': 'equity', 'close_price': float('inf')})
        self.plaid.holdings.append({'account_id': 'a-ira', 'security_id': 's-vti', 'quantity': nan, 'institution_price': 1,
                                    'institution_value': 1})
        self.plaid.holdings.append({'account_id': 'a-ira', 'security_id': 's-vti', 'quantity': 1, 'institution_price': nan,
                                    'institution_value': 1})
        self.plaid.holdings.append({'account_id': 'a-ira', 'security_id': 's-vti', 'quantity': 1, 'institution_price': 1,
                                    'institution_value': 1, 'cost_basis': nan})
        self.plaid.txns[0]['amount'] = nan
        self.plaid.txns[1]['quantity'] = nan
        self.plaid.txns.append({**self.plaid.txns[2], 'investment_transaction_id': 't4', 'fees': nan})
        self.plaid.txns.append(None)
        self.plaid.holdings.append('not a holding')
        self.plaid.securities.append(7)
        self.assertTrue(self.link()['sync']['ok'])
        self.pages_load()
        s = self.get('/api/summary')
        self.assertEqual(s['net_worth'], 1500)                          # Checking and Card have no balance to count
        self.assertEqual([(h['ticker'], h['value']) for h in s['top_holdings']], [('VTI', 1000)])
        self.assertEqual(self.get('/api/activity')['total'], 1)
        self.get('/api/accounts/1')

    def test_sync_data_that_cannot_be_stored_is_a_failed_sync(self):
        for change in (lambda p: p.accounts[0].update(name='IRA\x00'),
                       lambda p: p.accounts[1]['balances'].update(current=1e20),
                       lambda p: p.accounts.append(None),
                       lambda p: p.accounts[0].pop('account_id'),
                       lambda p: p.securities[0].update(close_price_as_of='not-a-date'),
                       lambda p: p.holdings[0].update(quantity=1e20),
                       lambda p: p.txns[0].update(amount=1e20),
                       lambda p: p.txns[0].update(subtype='\x00'),
                       lambda p: setattr(p, 'accounts', None)):
            self.tearDown()
            self.setUp()
            change(self.plaid)
            self.assertEqual(self.link()['sync'], {'ok': False, 'error': 'UNEXPECTED_DATA'})
            item = self.get('/api/plaid/items')['items'][0]
            self.assertEqual((item['status'], item['error_code'], item['accounts']), ('error', 'UNEXPECTED_DATA', 0))
            self.post('/api/plaid/items/1/sync', status=502)
            self.pages_load()
            # Good data on the next sync clears it.
            self.plaid.__init__()
            self.assertTrue(self.post('/api/plaid/items/1/sync')['ok'])
            self.assertEqual(self.get('/api/plaid/items')['items'][0]['status'], 'ok')


if __name__ == '__main__':
    unittest.main()
