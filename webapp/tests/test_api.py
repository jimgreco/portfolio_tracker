"""API tests against a real, throwaway PostgreSQL database.

    PORTFOLIO_TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/portfolio_test \
        python -m unittest discover -s tests

Plaid is simulated at the HTTP boundary (plaid_client.post).
"""
import os
import unittest
from datetime import date, timedelta

URL = os.environ.get('PORTFOLIO_TEST_DATABASE_URL')
if URL:
    os.environ.update({'DATABASE_URL': URL, 'LOCAL_DEV': 'true', 'PLAID_CLIENT_ID': 'test', 'PLAID_SECRET': 'test',
                       'PLAID_TOKEN_KEY': 'YrqvL6xM2b7qjK2kZr8o6Q5n0g3s9Vw1t4u7y0aB3cE=', 'PLAID_ENV': 'sandbox'})
    from fastapi.testclient import TestClient
    import app
    import plaid_client
    from plaid_client import PlaidError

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
        cls.client = TestClient(app.app)
        cls.client.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client.__exit__(None, None, None)

    def setUp(self):
        with app.cursor() as cur:
            cur.execute("""TRUNCATE users, plaid_items, accounts, securities, holdings, account_values,
                           holding_values, investment_transactions RESTART IDENTITY CASCADE""")
        self.plaid = FakePlaid()
        self._post, plaid_client.post = plaid_client.post, self.plaid.post
        self._today, app.today = app.today, lambda: TODAY

    def tearDown(self):
        plaid_client.post = self._post
        app.today = self._today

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
        self.assertEqual(june['market'], june['change'] - 2700)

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


if __name__ == '__main__':
    unittest.main()
