"""CellarTracker export parsing and the request, without the network."""
import os
import unittest

import httpx

import cellartracker
from cellartracker import CellarTrackerError, cellar_value

HEADER = 'iInventory,Barcode,Location,Bin,Size,Currency,ExchangeRate,Valuation,Price,NativePrice,iWine,Vintage,Wine\r\n'


class Parse(unittest.TestCase):
    def test_sums_valuations_and_falls_back_to_price(self):
        csv = HEADER + ('1,,Cellar,A1,750ml,USD,1,"1,250.00",900,900,11,2015,"Château Margaux, Margaux"\r\n'
                        '2,,Cellar,A2,750ml,USD,1,40.5,30,30,12,2020,Wine B\r\n'
                        '3,,Cellar,A3,750ml,USD,1,,25,25,13,1001,NV Bubbles\r\n'
                        '4,,Cellar,A4,750ml,USD,1,0,,,14,2019,No price\r\n'
                        ',,,,,,,,,,,,\r\n')
        self.assertEqual(cellar_value(csv), {'bottles': 4, 'value': 1315.5, 'unvalued': 2})

    def test_a_login_page_is_refused(self):
        with self.assertRaisesRegex(CellarTrackerError, 'check the CellarTracker login'):
            cellar_value('<html><body>You are not logged into CellarTracker</body></html>')
        with self.assertRaises(CellarTrackerError):
            cellar_value('')

    def test_an_export_that_cannot_be_read_as_csv_is_refused(self):
        for text in (HEADER + '1,,C,,750ml,USD,1,' + '9' * 200000 + ',8,8,1,2015,Wine\r\n',
                     HEADER.replace('\r\n', '\r') + '1,,C,,750ml,USD,1,10,8,8,1,2015,Wine\r'):
            with self.assertRaisesRegex(CellarTrackerError, 'unexpected export'):
                cellar_value(text)

    def test_a_value_too_large_to_be_a_cellar_is_refused(self):
        with self.assertRaisesRegex(CellarTrackerError, 'unexpected export'):
            cellar_value(HEADER + '1,,C,,750ml,USD,1,1e308,8,8,1,2015,Wine\r\n' * 2)

    def test_windows_1252_export(self):
        text = cellartracker.decode((HEADER + '1,,C,,750ml,USD,1,10,8,8,1,2015,Château\r\n').encode('cp1252'))
        self.assertIn('Château', text)
        self.assertEqual(cellar_value(text)['value'], 10)

    def test_link_line_in_notes(self):
        self.assertFalse(cellartracker.is_linked('Cellar at home'))
        notes = cellartracker.link_notes('Cellar at home\n', True)
        self.assertEqual(notes, 'Cellar at home\nValue: CellarTracker')
        self.assertTrue(cellartracker.is_linked(notes))
        self.assertTrue(cellartracker.is_linked('value:cellartracker'))
        self.assertEqual(cellartracker.link_notes(notes, False), 'Cellar at home')
        self.assertEqual(cellartracker.link_notes('', True), 'Value: CellarTracker')


class Fetch(unittest.TestCase):
    def setUp(self):
        self._env = {k: os.environ.get(k) for k in ('CELLARTRACKER_USER', 'CELLARTRACKER_PASSWORD')}
        os.environ.update({'CELLARTRACKER_USER': 'me', 'CELLARTRACKER_PASSWORD': 's3cret-pw'})

    def tearDown(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def client(self, handler):
        return httpx.Client(transport=httpx.MockTransport(handler))

    def test_requests_the_inventory_table(self):
        seen = []
        def handler(request):
            seen.append(request.url)
            return httpx.Response(200, content=(HEADER + '1,,C,,750ml,USD,1,55,40,40,1,2015,W\r\n').encode())
        self.assertEqual(cellartracker.fetch_inventory(self.client(handler)), {'bottles': 1, 'value': 55, 'unvalued': 0})
        params = dict(seen[0].params)
        self.assertNotIn('portfolio', cellartracker.USER_AGENT.lower())
        self.assertEqual((params['Table'], params['Format'], params['User']), ('Inventory', 'csv', 'me'))

    def test_errors_never_carry_the_password(self):
        for handler in (lambda r: httpx.Response(500), lambda r: (_ for _ in ()).throw(httpx.ConnectError('x', request=r)),
                        lambda r: httpx.Response(302, headers={'Location': 'https://www.cellartracker.com/login.asp'})):
            with self.assertRaises(CellarTrackerError) as caught:
                cellartracker.fetch_inventory(self.client(handler))
            self.assertNotIn('s3cret-pw', str(caught.exception))
            self.assertIsNone(caught.exception.__cause__)

    def test_a_redirect_names_where_it_went_without_the_query(self):
        handler = lambda r: httpx.Response(302, headers={'Location': '/m?RedirectFrom=xlquery.asp%3FPassword%3Ds3cret-pw'})
        with self.assertRaisesRegex(CellarTrackerError, 'redirected to /m instead of the export') as caught:
            cellartracker.fetch_inventory(self.client(handler))
        self.assertNotIn('s3cret', str(caught.exception))

    def test_off_without_credentials(self):
        os.environ['CELLARTRACKER_PASSWORD'] = ''
        self.assertFalse(cellartracker.enabled())
        with self.assertRaisesRegex(CellarTrackerError, 'not configured'):
            cellartracker.fetch_inventory()


if __name__ == '__main__':
    unittest.main()
