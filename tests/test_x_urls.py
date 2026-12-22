"""Regression tests for X status URL recognition."""

import unittest
import gabriel as g


POST_ID = "1000000000000000001"


class XStatusURLTests(unittest.TestCase):

    def test_supported_status_urls(self):
        urls = [
            f"https://x.com/test/status/{POST_ID}",
            f"https://twitter.com/test/status/{POST_ID}",
            f"https://x.com/test/status/{POST_ID}?s=20",
            f"https://x.com/test/status/{POST_ID}/video/1",
            f"https://x.com/i/web/status/{POST_ID}",
            f"https://mobile.twitter.com/test/status/{POST_ID}",
            f"https://x.com/test/status/{POST_ID}#media",
        ]

        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(
                    g.requested_x_status_id(url),
                    POST_ID,
                )

    def test_unrelated_hosts_rejected(self):
        urls = [
            f"https://example.com/test/status/{POST_ID}",
            f"https://x.com.example.com/test/status/{POST_ID}",
            f"https://x.com@example.com/test/status/{POST_ID}",
        ]

        for url in urls:
            with self.subTest(url=url):
                self.assertIsNone(
                    g.requested_x_status_id(url)
                )

    def test_query_and_fragment_not_status_identity(self):
        urls = [
            f"https://x.com/home?next=/test/status/{POST_ID}",
            f"https://x.com/home#/test/status/{POST_ID}",
        ]

        for url in urls:
            with self.subTest(url=url):
                self.assertIsNone(
                    g.requested_x_status_id(url)
                )

    def test_invalid_status_paths(self):
        urls = [
            "https://x.com/test",
            "https://x.com/home",
            "https://x.com/test/status/",
            "https://x.com/test/status/invalid",
            f"https://x.com/test/status/{POST_ID}abc",
        ]

        for url in urls:
            with self.subTest(url=url):
                self.assertIsNone(
                    g.requested_x_status_id(url)
                )

    def test_invalid_input(self):
        for url in ("", None, "not a URL", "https://["):
            with self.subTest(url=url):
                self.assertIsNone(
                    g.requested_x_status_id(url)
                )

    def test_unsupported_scheme(self):
        self.assertIsNone(
            g.requested_x_status_id(
                f"ftp://x.com/test/status/{POST_ID}"
            )
        )


if __name__ == "__main__":
    unittest.main()
