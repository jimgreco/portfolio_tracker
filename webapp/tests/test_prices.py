"""Price feed parsing, without the network."""
import unittest
from datetime import date
from unittest import mock

import prices
from prices import PriceError

DAY = 1781533800   # 2026-06-15 10:30 in New York


def chart(stamps, closes, **meta):
    return {'chart': {'result': [{'meta': meta, 'timestamp': stamps,
                                  'indicators': {'adjclose': [{'adjclose': closes}], 'quote': [{'close': closes}]}}]}}


class Parse(unittest.TestCase):
    def test_reads_adjusted_closes_by_exchange_day(self):
        rows = prices.parse_chart(chart([DAY, DAY + 86400], [100.5, None], exchangeTimezoneName='America/New_York'))
        self.assertEqual(rows, [(date(2026, 6, 15), 100.5)])

    def test_closes_that_are_not_usable_numbers_are_left_out(self):
        stamps = [DAY + 86400 * i for i in range(9)]
        closes = [101.0, float('nan'), float('inf'), 1e300, 'abc', {}, -5, 0, 102.0]
        self.assertEqual(prices.parse_chart(chart(stamps, closes)),
                         [(date(2026, 6, 15), 101.0), (date(2026, 6, 23), 102.0)])

    def test_timestamps_that_are_not_days_are_left_out(self):
        stamps = [DAY, 1e30, None, 'x', float('nan'), -1e15, DAY + 86400]
        self.assertEqual(prices.parse_chart(chart(stamps, [5.0] * 7)),
                         [(date(2026, 6, 15), 5.0), (date(2026, 6, 16), 5.0)])

    def test_a_reply_in_another_shape_is_a_price_error(self):
        replies = ['text', [], {'chart': {'result': {'a': 1}}}, {'chart': {'result': [None]}}, {'chart': {'result': [5]}},
                   chart([DAY], [5.0], exchangeTimezoneName='Mars/Phobos'), chart([DAY], [5.0], exchangeTimezoneName=5),
                   chart([DAY], [5.0], exchangeTimezoneName='../../etc/passwd'), chart({'a': 1}, [5.0]),
                   {'chart': {'result': [{'meta': [1], 'timestamp': [DAY]}]}},
                   {'chart': {'result': [{'timestamp': [DAY], 'indicators': {'adjclose': 'x'}}]}},
                   {'chart': {'result': [{'timestamp': [DAY], 'indicators': {'quote': [5]}}]}},
                   chart([DAY], [float('nan')])]
        for reply in replies:
            with mock.patch.object(prices, '_get', lambda url, params, timeout=20, reply=reply: reply):
                with self.assertRaises(PriceError, msg=repr(reply)):
                    prices.fetch_history('SPY', date(2026, 6, 1), date(2026, 6, 15))


if __name__ == '__main__':
    unittest.main()
