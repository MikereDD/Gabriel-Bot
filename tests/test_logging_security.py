"""Regression tests for credential-safe logging."""

import logging
import unittest
from unittest.mock import patch

import gabriel as g


class LoggingSecurityTests(unittest.TestCase):

    def setUp(self):
        self.formatter = g.CredentialRedactingFormatter(
            "%(levelname)s %(message)s"
        )
        self.fake = "123456789:TEST_TOKEN_NOT_REAL"

    def format_message(self, message, args=(), exc_info=None):
        record = logging.LogRecord(
            name="httpx",
            level=logging.WARNING,
            pathname="test",
            lineno=1,
            msg=message,
            args=args,
            exc_info=exc_info,
        )
        return self.formatter.format(record)

    def test_telegram_url_redacted(self):
        result = self.format_message(
            "https://api.telegram.org/bot%s/getUpdates",
            (self.fake,),
        )
        self.assertNotIn(self.fake, result)
        self.assertIn("bot[REDACTED]", result)

    def test_configured_token_redacted(self):
        with patch.object(g, "BOT_TOKEN", self.fake):
            result = self.format_message(
                "Credential: %s", (self.fake,)
            )

        self.assertNotIn(self.fake, result)
        self.assertIn("[REDACTED]", result)

    def test_exception_credentials_redacted(self):
        try:
            raise RuntimeError(
                f"https://api.telegram.org/bot{self.fake}/sendVideo"
            )
        except RuntimeError:
            import sys
            result = self.format_message(
                "Request failed",
                exc_info=sys.exc_info(),
            )

        self.assertNotIn(self.fake, result)
        self.assertIn("bot[REDACTED]", result)

    def test_normal_diagnostics_preserved(self):
        result = self.format_message(
            "moving media variant 1/3 accepted"
        )
        self.assertEqual(
            result,
            "WARNING moving media variant 1/3 accepted",
        )

    def test_http_transport_logging_restricted(self):
        for name in ("httpx", "httpcore"):
            self.assertGreaterEqual(
                logging.getLogger(name).getEffectiveLevel(),
                logging.WARNING,
            )

    def test_root_handlers_protected(self):
        handlers = logging.getLogger().handlers
        self.assertTrue(handlers)

        for handler in handlers:
            self.assertIsInstance(
                handler.formatter,
                g.CredentialRedactingFormatter,
            )


if __name__ == "__main__":
    unittest.main()
