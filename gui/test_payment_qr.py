import unittest

from payment_qr import parse_payment


ADDRESS = '1BoatSLRHtKNngkdXEeobR76b53LETtpyT'


class PaymentQRTests(unittest.TestCase):
    def test_address_with_or_without_amount(self):
        self.assertEqual(parse_payment(ADDRESS, 'mainnet'), (ADDRESS, None))
        self.assertEqual(parse_payment(
            f'BITCOIN:{ADDRESS}?label=Example&amount=1.00000002', 'mainnet',
        ), (ADDRESS, 100_000_002))

    def test_rejects_unsafe_or_ambiguous_payloads(self):
        for payload in (
            f'https://example.org/{ADDRESS}',
            f'bitcoin:{ADDRESS}?amount=0.000000001',
            f'bitcoin:{ADDRESS}?amount=0.1&amount=0.2',
            f'bitcoin:{ADDRESS}?req-option=1',
            f'bitcoin:{ADDRESS}?amount=0',
        ):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                parse_payment(payload, 'mainnet')

    def test_rejects_different_network(self):
        with self.assertRaisesRegex(ValueError, 'different network'):
            parse_payment(ADDRESS, 'regtest')
