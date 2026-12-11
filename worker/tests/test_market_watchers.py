import unittest

from market_watchers import candle_metrics, parse_rss, _fingerprint


class MarketWatcherTests(unittest.TestCase):
    def setUp(self):
        self.candles = []
        for i in range(25):
            close = 100 + i
            self.candles.append({
                "timestamp": f"2026-12-11T{i:02d}:00:00+00:00",
                "open": close - 0.5, "high": close + 1,
                "low": close - 1, "close": close,
                "volume": 100 + i,
            })

    def test_candle_metrics_calculates_change_and_volatility(self):
        result = candle_metrics(self.candles)
        self.assertAlmostEqual(result["change_1_candle_pct"], (124 / 123 - 1) * 100, places=4)
        self.assertGreater(result["atr_14_pct"], 0)
        self.assertEqual(result["trend_20"], "up")
        self.assertEqual(result["candle_timestamp"], self.candles[-1]["timestamp"])

    def test_rejects_too_little_candle_history(self):
        with self.assertRaises(ValueError):
            candle_metrics(self.candles[:20])

    def test_parses_rss_items_with_public_links(self):
        xml = """<?xml version="1.0"?>
        <rss version="2.0"><channel><item>
          <title>Michael Saylor discusses bitcoin position</title>
          <link>https://example.com/story/1</link>
          <description>Public interview excerpt</description>
          <pubDate>Fri, 11 Dec 2026 10:00:00 GMT</pubDate>
        </item></channel></rss>"""
        items = parse_rss(xml)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["link"], "https://example.com/story/1")
        self.assertIn("Michael Saylor", items[0]["title"])

    def test_parses_atom_links(self):
        xml = """<?xml version="1.0"?>
        <feed xmlns="http://www.w3.org/2005/Atom"><entry>
          <title>Trader public note</title><link href="https://example.com/a"/>
          <summary>Public statement</summary><updated>2026-12-11T10:00:00Z</updated>
        </entry></feed>"""
        items = parse_rss(xml)
        self.assertEqual(items[0]["link"], "https://example.com/a")

    def test_fingerprint_is_deterministic(self):
        self.assertEqual(_fingerprint("a", "b"), _fingerprint("a", "b"))
        self.assertNotEqual(_fingerprint("a", "b"), _fingerprint("b", "a"))


if __name__ == "__main__":
    unittest.main()
