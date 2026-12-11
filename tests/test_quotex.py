import unittest

from qxsignal.quotex import QuotexFeed, _ssid_value


class QuotexFeedTests(unittest.TestCase):
    def test_extracts_session_from_authorization_packet(self) -> None:
        self.assertEqual(
            _ssid_value('42["authorization",{"session":"secret","isDemo":1}]'),
            "secret",
        )

    def test_only_exact_non_otc_pair_and_payout_are_accepted(self) -> None:
        feed = QuotexFeed("session", "wss://example.test")
        row = [None] * 20
        row[1] = "EURUSD"
        row[2] = "EUR/USD"
        row[12] = 85
        row[14] = 1
        feed.instruments = [row]
        self.assertEqual(feed.payout_and_open("EUR/USD"), (85.0, True))

        row[2] = "EUR/USD OTC"
        self.assertEqual(feed.payout_and_open("EUR/USD"), (None, False))


if __name__ == "__main__":
    unittest.main()
