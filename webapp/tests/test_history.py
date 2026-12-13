import unittest
from datetime import date, timedelta

import history


D = date(2026, 1, 1)


def d(n):
    return D + timedelta(days=n)


class CarryForward(unittest.TestCase):
    def test_zero_before_first_value_then_carries_forward(self):
        days = history.days_between(d(0), d(5))
        self.assertEqual(history.carry_forward([(d(2), 100), (d(4), 150)], days), [0, 0, 100, 100, 150, 150])

    def test_closed_account_counts_zero_after_closing(self):
        days = history.days_between(d(0), d(3))
        self.assertEqual(history.carry_forward([(d(0), 10)], days, closed_at=d(1)), [10, 10, 0, 0])

    def test_grouped_daily_subtracts_liabilities(self):
        days = history.days_between(d(0), d(1))
        ents = {1: {'sign': 1, 'closed_at': None, 'g': 'a'}, 2: {'sign': -1, 'closed_at': None, 'g': 'a'}}
        obs = {1: [(d(0), 500)], 2: [(d(1), 200)]}
        self.assertEqual(history.grouped_daily(ents, obs, days, lambda e: e['g']), {'a': [500, 300]})



class Tracking(unittest.TestCase):
    PRICES = [(d(0), 100.0), (d(3), 110.0), (d(5), 90.0)]

    def test_price_on_uses_the_last_close_on_or_before(self):
        self.assertIsNone(history.price_on(self.PRICES, d(-1)))
        self.assertEqual(history.price_on(self.PRICES, d(4)), (d(3), 110.0))

    def test_estimates_from_the_latest_recorded_value(self):
        obs = [(d(-10), 500), (d(1), 1000)]
        out = history.tracked_observations(obs, self.PRICES, d(0), d(6))
        self.assertEqual(out[0], (d(-10), 500))                        # older values unchanged
        self.assertEqual([v for _, v in out[1:]], [1000, 1000, 1100, 1100, 900, 900])

    def test_no_close_by_the_reference_date_leaves_values_alone(self):
        obs = [(d(1), 1000)]
        self.assertEqual(history.tracked_observations(obs, self.PRICES, d(-2), d(6)), obs)


class Resample(unittest.TestCase):
    def test_monthly_and_annual_pick_the_last_day_of_each_period(self):
        days = history.days_between(date(2025, 12, 30), date(2026, 2, 2))
        m = [days[i] for i in history.resample_index(days, 'monthly')]
        self.assertEqual(m, [date(2025, 12, 31), date(2026, 1, 31), date(2026, 2, 2)])
        y = [days[i] for i in history.resample_index(days, 'annual')]
        self.assertEqual(y, [date(2025, 12, 31), date(2026, 2, 2)])

    def test_weekly_periods_start_monday(self):
        self.assertEqual(history.period_key(date(2026, 12, 6), 'weekly'), '2026-11-30')

    def test_changes(self):
        self.assertEqual(history.with_changes([100, 110, 99]), [(None, None), (10, 10.0), (-11, -10.0)])

    def test_range_start_clamps_to_earliest(self):
        today = date(2026, 12, 7)
        self.assertEqual(history.range_start('YTD', today, date(2020, 1, 1)), date(2026, 1, 1))
        self.assertEqual(history.range_start('1Y', today, date(2026, 6, 1)), date(2026, 6, 1))
        self.assertEqual(history.range_start('ALL', today, date(2024, 3, 3)), date(2024, 3, 3))
        self.assertEqual(history.range_start('3M', today, None), date(2026, 9, 7))


class Flows(unittest.TestCase):
    def test_change_splits_into_deposits_accounts_and_market(self):
        days = history.days_between(date(2026, 1, 30), date(2026, 2, 2))
        totals = [1000, 1000, 1600, 1700]   # +500 deposit and +100 market on 2/1, +100 on 2/2
        out = history.flows_by_period(days, totals, {date(2026, 2, 1): 500}, 'monthly', {date(2026, 2, 2): 60})
        # The $60 account added on 2/2 is not part of the change.
        self.assertEqual(out[-1], {'period': '2026-02', 'start': 1000, 'end': 1700, 'change': 640,
                                   'deposits': 500, 'accounts': 60, 'market': 140})


class RealChanges(unittest.TestCase):
    def test_account_moves_on_first_value_and_after_closing(self):
        obs = [(d(2), 100), (d(5), 120)]
        self.assertEqual(history.account_moves(obs), {d(2): 100})
        self.assertEqual(history.account_moves(obs, closed_at=d(6), through=d(9)), {d(2): 100, d(7): -120})
        self.assertEqual(history.account_moves(obs, closed_at=d(6), through=d(6)), {d(2): 100})
        self.assertEqual(history.account_moves([]), {})

    def test_change_since_added_or_since_start(self):
        days = history.days_between(d(0), d(4))
        # An old account 1000 -> 1050, and one added on day 2 at 500 that ends at 520.
        totals = [1000, 1010, 1520, 1530, 1570]
        moves = {d(0): 1000, d(2): 500}
        self.assertEqual(history.real_change(totals, moves, days, 0, 4), 70)
        self.assertEqual(history.real_change(totals, moves, days, 2, 4), 50)   # added before the period: counts whole
        self.assertEqual(history.real_change(totals, moves, days, 1, 2), 10)

    def test_closed_account_counts_to_its_value_when_closed(self):
        days = history.days_between(d(0), d(3))
        series = history.carry_forward([(d(0), 100), (d(1), 90)], days, closed_at=d(2))
        moves = history.account_moves([(d(0), 100), (d(1), 90)], d(2), d(3))
        self.assertEqual(series, [100, 90, 90, 0])
        self.assertEqual(history.real_change(series, moves, days, 0, 3), -10)

    def test_snapshot_moves_for_bought_and_sold_positions(self):
        days = history.days_between(d(0), d(3))
        snaps = {d(-5): {'A': 10}, d(1): {'A': 11, 'B': 5}, d(3): {'B': 6}}
        self.assertEqual(history.snapshot_moves(snaps, days), {'B': {d(1): 5}, 'A': {d(3): -11}})
        series = history.snapshot_series(snaps, days)
        mv = history.snapshot_moves(snaps, days)
        self.assertEqual(history.real_change(series['A'], mv['A'], days, 0, 3), 1)   # 10 -> 11, then sold
        self.assertEqual(history.real_change(series['B'], mv['B'], days, 0, 3), 1)   # bought at 5, now 6


class Snapshots(unittest.TestCase):
    def test_sold_positions_drop_to_zero(self):
        days = history.days_between(d(0), d(3))
        snaps = {d(0): {'A': 10, 'B': 5}, d(2): {'A': 12}}
        self.assertEqual(history.snapshot_series(snaps, days), {'A': [10, 10, 12, 12], 'B': [5, 5, 0, 0]})


if __name__ == '__main__':
    unittest.main()
