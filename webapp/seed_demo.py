"""Fill a LOCAL_DEV database with two years of made-up data, for trying the UI.

    LOCAL_DEV=true DATABASE_URL=postgresql://.../portfolio python seed_demo.py

Runs the real sync code day by day against a simulated Plaid (random-walk
prices, monthly contributions, dividends), then adds manual accounts. Refuses
to run unless LOCAL_DEV is set. Wipes the local user's data first.
"""
import math
import os
import random
import sys
from datetime import date, timedelta

if os.getenv('LOCAL_DEV', '').lower() not in ('true', '1', 'yes'):
    sys.exit('seed_demo.py only runs with LOCAL_DEV=true')

import app  # noqa: E402
import migrate  # noqa: E402
import plaid_client  # noqa: E402

random.seed(7)
END = app.today()
START = END - timedelta(days=730)

SECURITIES = {
    'sec-vti': dict(ticker='VTI', name='Vanguard Total Stock Market ETF', type='etf', price=210.0, mu=0.10, vol=0.17, div=0.014),
    'sec-vxus': dict(ticker='VXUS', name='Vanguard Total International Stock ETF', type='etf', price=56.0, mu=0.06, vol=0.16, div=0.03),
    'sec-bnd': dict(ticker='BND', name='Vanguard Total Bond Market ETF', type='etf', price=72.0, mu=0.02, vol=0.06, div=0.035),
    'sec-aapl': dict(ticker='AAPL', name='Apple Inc.', type='equity', price=175.0, mu=0.14, vol=0.27, div=0.005),
    'sec-msft': dict(ticker='MSFT', name='Microsoft Corporation', type='equity', price=360.0, mu=0.13, vol=0.24, div=0.008),
    'sec-fxaix': dict(ticker='FXAIX', name='Fidelity 500 Index Fund', type='mutual fund', price=160.0, mu=0.10, vol=0.16, div=0.013),
    'sec-btc': dict(ticker='BTC', name='Bitcoin', type='cryptocurrency', price=42000.0, mu=0.25, vol=0.60, div=0.0),
    'sec-cash': dict(ticker='SPAXX', name='Fidelity Government Money Market', type='mutual fund', price=1.0, mu=0.0, vol=0.0, div=0.045, cash=True),
}
ACCOUNTS = {
    'acc-401k': dict(name='Fidelity 401(k)', type='investment', subtype='401k', item='fid',
                     hold={'sec-fxaix': 900.0, 'sec-bnd': 600.0, 'sec-cash': 4000.0}, contrib=1900, buy=['sec-fxaix', 'sec-bnd']),
    'acc-roth': dict(name='Roth IRA', type='investment', subtype='roth', item='fid',
                     hold={'sec-vti': 220.0, 'sec-vxus': 300.0}, contrib=583, buy=['sec-vti', 'sec-vxus']),
    'acc-brok': dict(name='Individual Brokerage', type='investment', subtype='brokerage', item='sch',
                     hold={'sec-vti': 350.0, 'sec-aapl': 120.0, 'sec-msft': 60.0, 'sec-btc': 0.35, 'sec-cash': 12000.0},
                     contrib=1000, buy=['sec-vti', 'sec-aapl', 'sec-msft']),
    'acc-chk': dict(name='Checking', type='depository', subtype='checking', item='sch', balance=18000.0),
    'acc-card': dict(name='Sapphire Card', type='credit', subtype='credit card', item='sch', balance=2400.0),
}
ITEMS = {'fid': 'Fidelity', 'sch': 'Charles Schwab'}

prices = {k: v['price'] for k, v in SECURITIES.items()}
basis = {(a, s): q * prices[s] * 0.8 for a, acc in ACCOUNTS.items() for s, q in acc.get('hold', {}).items()}
txns = []
state = {'day': START}


def step_prices(d):
    if d.weekday() >= 5:
        return
    for k, s in SECURITIES.items():
        if s['vol']:
            dt = 1 / 252
            prices[k] *= math.exp((s['mu'] - s['vol'] ** 2 / 2) * dt + s['vol'] * math.sqrt(dt) * random.gauss(0, 1))


def add_txn(d, acc, sec, kind, sub, qty, price, amount, name):
    txns.append({'investment_transaction_id': f'txn-{len(txns)}', 'account_id': acc, 'security_id': sec,
                 'date': d.isoformat(), 'name': name, 'type': kind, 'subtype': sub, 'quantity': qty,
                 'price': price, 'amount': round(amount, 2), 'fees': 0})


def step_activity(d):
    for aid, acc in ACCOUNTS.items():
        if 'hold' not in acc:
            continue
        hold = acc['hold']
        if d.day in (1, 15) and acc['contrib']:
            amt = acc['contrib'] / 2
            add_txn(d, aid, None, 'cash', 'contribution' if acc['subtype'] != 'brokerage' else 'deposit', None, None, -amt, 'Contribution')
            sec = random.choice(acc['buy'])
            qty = round(amt / prices[sec], 4)
            hold[sec] = hold.get(sec, 0) + qty
            basis[(aid, sec)] = basis.get((aid, sec), 0) + amt
            add_txn(d, aid, sec, 'buy', 'buy', qty, prices[sec], amt, f"BUY {SECURITIES[sec]['ticker']}")
        if d.month in (3, 6, 9, 12) and d.day == 20:
            for sec, qty in list(hold.items()):
                div = qty * prices[sec] * SECURITIES[sec]['div'] / 4
                if div > 1:
                    hold['sec-cash'] = hold.get('sec-cash', 0) + div
                    basis[(aid, 'sec-cash')] = basis.get((aid, 'sec-cash'), 0) + div
                    add_txn(d, aid, sec, 'cash', 'dividend', None, None, -div, f"DIVIDEND {SECURITIES[sec]['ticker']}")
        if aid == 'acc-brok' and d == START + timedelta(days=400):
            q = round(hold['sec-aapl'] * 0.4, 4)
            hold['sec-aapl'] -= q
            add_txn(d, aid, 'sec-aapl', 'sell', 'sell', -q, prices['sec-aapl'], -q * prices['sec-aapl'], 'SELL AAPL')
            basis[(aid, 'sec-aapl')] *= 0.6
            hold['sec-cash'] += q * prices['sec-aapl']
    ACCOUNTS['acc-chk']['balance'] = max(2000, ACCOUNTS['acc-chk']['balance'] + random.gauss(40, 900))
    ACCOUNTS['acc-card']['balance'] = max(0, 2500 + random.gauss(0, 900))


def fake_holdings(token):
    accounts, holdings = [], []
    for aid, acc in ACCOUNTS.items():
        if acc['item'] != token:
            continue
        if 'hold' in acc:
            total = 0
            for sec, qty in acc['hold'].items():
                value = qty * prices[sec]
                total += value
                holdings.append({'account_id': aid, 'security_id': sec, 'quantity': qty,
                                 'institution_price': prices[sec], 'institution_value': round(value, 2),
                                 'cost_basis': round(basis.get((aid, sec), value), 2),
                                 'institution_price_as_of': state['day'].isoformat()})
            bal = round(total, 2)
        else:
            bal = round(acc['balance'], 2)
        accounts.append({'account_id': aid, 'name': acc['name'], 'type': acc['type'], 'subtype': acc['subtype'],
                         'mask': str(abs(hash(aid)) % 9000 + 1000), 'balances': {'current': bal, 'iso_currency_code': 'USD'}})
    secs = [{'security_id': k, 'ticker_symbol': s['ticker'], 'name': s['name'], 'type': s['type'],
             'is_cash_equivalent': s.get('cash', False), 'close_price': prices[k],
             'close_price_as_of': state['day'].isoformat(), 'iso_currency_code': 'USD'} for k, s in SECURITIES.items()]
    return accounts, holdings, secs, any(a['type'] == 'investment' for a in accounts)


def fake_txns(token, start, end):
    mine = {aid for aid, a in ACCOUNTS.items() if a['item'] == token}
    return [t for t in txns if t['account_id'] in mine and start.isoformat() <= t['date'] <= end.isoformat()], []


def main():
    migrate.migrate(app.DATABASE_URL)
    user = app._local_user()
    with app.cursor() as cur:
        cur.execute('DELETE FROM accounts WHERE user_id = %s', (user['id'],))
        cur.execute('DELETE FROM plaid_items WHERE user_id = %s', (user['id'],))
        cur.execute('DELETE FROM securities WHERE user_id = %s OR plaid_security_id LIKE %s', (user['id'], 'sec-%'))
        item_ids = {}
        for key, name in ITEMS.items():
            cur.execute("""INSERT INTO plaid_items (user_id, item_id, access_token, institution_name)
                           VALUES (%s, %s, %s, %s) RETURNING id""", (user['id'], f'demo-{key}', key, name))
            item_ids[key] = cur.fetchone()['id']
    plaid_client.decrypt_token = lambda t: t
    plaid_client.get_holdings = fake_holdings
    plaid_client.get_investment_transactions = fake_txns
    app.today = lambda: state['day']
    d = START
    while d <= END:
        state['day'] = d
        step_prices(d)
        step_activity(d)
        for item in item_ids.values():
            app.sync_item(item)
        d += timedelta(days=1)

    # Manual accounts: a house with occasional appraisals, its mortgage, a private fund.
    with app.cursor() as cur:
        cur.execute("""INSERT INTO accounts (user_id, source, name, institution, type, kind, category)
                       VALUES (%s, 'manual', 'Home', 'Zillow estimate', 'manual', 'asset', 'Real estate') RETURNING id""",
                    (user['id'],))
        home = cur.fetchone()['id']
        cur.execute("""INSERT INTO accounts (user_id, source, name, institution, type, kind, category)
                       VALUES (%s, 'manual', 'Mortgage', 'Rocket', 'manual', 'liability', 'Loans') RETURNING id""",
                    (user['id'],))
        mortgage = cur.fetchone()['id']
        cur.execute("""INSERT INTO accounts (user_id, source, name, institution, type, kind, category)
                       VALUES (%s, 'manual', 'Angel investments', '', 'manual', 'asset', 'Private') RETURNING id""",
                    (user['id'],))
        private = cur.fetchone()['id']
        m = START.replace(day=1)
        bal = 410000.0
        while m <= END:
            app.set_value(cur, home, m, round(720000 * (1.045 ** ((m - START).days / 365))), 'manual')
            app.set_value(cur, mortgage, m, round(bal), 'manual')
            bal -= 1150
            m = (m + timedelta(days=32)).replace(day=1)
    app.today = lambda: END
    for name, value, basis_v in (('Seed round — Acme Robotics', 25000, 25000), ('Series A — Fieldnote', 40000, 15000)):
        with app.cursor() as cur:
            cur.execute("""INSERT INTO securities (user_id, name, type, asset_class, close_price, close_price_as_of)
                           VALUES (%s, %s, 'manual', 'Private', %s, %s) RETURNING id""", (user['id'], name, value, END))
            sid = cur.fetchone()['id']
            cur.execute("""INSERT INTO holdings (account_id, security_id, quantity, price, value, cost_basis, price_as_of)
                           VALUES (%s, %s, 1, %s, %s, %s, %s)""", (private, sid, value, value, basis_v, END))
            app.set_value(cur, private, START + timedelta(days=200), 40000, 'manual')
            app.snapshot_holdings(cur, private, END, 'holdings')
    print(f'Seeded {len(txns)} transactions, {(END - START).days + 1} days of history.')


if __name__ == '__main__':
    main()
