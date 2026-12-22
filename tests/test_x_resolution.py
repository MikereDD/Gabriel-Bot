"""Regression tests for X provider orchestration."""

import copy
import unittest
from unittest.mock import AsyncMock, patch

import gabriel as g

from test_x_providers import (
    POST_ID,
    QUOTE_ID,
    PHOTO,
    POSTER,
    HIGH,
    make_status,
    make_video,
)


def make_syndication(post_id=POST_ID):
    return {
        "id_str": post_id,
        "text": "Primary provider text",
        "user": {
            "name": "Primary Author",
            "screen_name": "test_author",
            "profile_image_url_https": (
                "https://pbs.twimg.com/primary-avatar.jpg"
            ),
        },
        "favorite_count": 1,
        "reply_count": 0,
        "created_at": "2026-12-21T21:46:15+00:00",
    }


class XResolutionTests(unittest.IsolatedAsyncioTestCase):

    async def resolve(self, syndication, fx):
        with (
            patch.object(
                g,
                "fetch_x_syndication",
                new_callable=AsyncMock,
            ) as primary,
            patch.object(
                g,
                "fetch_x_metadata",
                new_callable=AsyncMock,
            ) as fallback,
        ):
            if isinstance(syndication, Exception):
                primary.side_effect = syndication
            else:
                primary.return_value = syndication

            if isinstance(fx, Exception):
                fallback.side_effect = fx
            else:
                fallback.return_value = fx

            result = await g.resolve_x_post(POST_ID)

            primary.assert_awaited_once_with(POST_ID)
            fallback.assert_awaited_once_with(POST_ID)

            return result

    async def test_primary_only(self):
        post = await self.resolve(make_syndication(), None)

        self.assertEqual(post["id"], POST_ID)
        self.assertEqual(post["text"], "Primary provider text")
        self.assertEqual(post["main"]["name"], "Primary Author")

    async def test_primary_unavailable_recovers_video(self):
        fx = make_status()
        fx["media"] = {"all": [make_video()]}

        post = await self.resolve(None, fx)

        self.assertEqual(post["id"], POST_ID)
        self.assertEqual(post["moving_media"]["url"], HIGH)
        self.assertEqual(post["media"], [POSTER])
        self.assertIsNone(post["quoted"])

    async def test_primary_exception_recovers(self):
        post = await self.resolve(
            RuntimeError("Primary provider unavailable"),
            make_status(),
        )

        self.assertEqual(post["id"], POST_ID)

    async def test_fallback_exception_preserves_primary(self):
        post = await self.resolve(
            make_syndication(),
            RuntimeError("Fallback unavailable"),
        )

        self.assertEqual(post["text"], "Primary provider text")

    async def test_both_providers_unavailable(self):
        self.assertIsNone(await self.resolve(None, None))

    async def test_both_providers_raise(self):
        self.assertIsNone(
            await self.resolve(
                RuntimeError("Primary unavailable"),
                RuntimeError("Fallback unavailable"),
            )
        )

    async def test_wrong_primary_identity(self):
        post = await self.resolve(
            make_syndication(QUOTE_ID),
            make_status(),
        )

        self.assertEqual(post["id"], POST_ID)
        self.assertEqual(post["text"], "Regression test")

    async def test_wrong_fallback_identity(self):
        fx = make_status(QUOTE_ID)
        fx["likes"] = 99999
        fx["media"] = {"all": [make_video()]}

        post = await self.resolve(make_syndication(), fx)

        self.assertEqual(post["metadata"]["likes"], 1)
        self.assertIsNone(post["moving_media"])

    async def test_both_identities_wrong(self):
        self.assertIsNone(
            await self.resolve(
                make_syndication(QUOTE_ID),
                make_status(QUOTE_ID),
            )
        )

    async def test_missing_media_recovered(self):
        fx = make_status()
        fx["media"] = {"all": [make_video()]}

        post = await self.resolve(make_syndication(), fx)

        self.assertEqual(post["text"], "Primary provider text")
        self.assertEqual(post["main"]["name"], "Primary Author")
        self.assertEqual(post["media"], [POSTER])
        self.assertEqual(post["moving_media"]["url"], HIGH)

    async def test_existing_media_preserved(self):
        primary = make_syndication()
        primary["mediaDetails"] = [
            {
                "type": "photo",
                "media_url_https": PHOTO,
            }
        ]

        fx = make_status()
        fx["media"] = {"all": [make_video()]}

        post = await self.resolve(primary, fx)

        self.assertEqual(post["media"], [PHOTO])

    async def test_engagement_enrichment_preserved(self):
        post = await self.resolve(
            make_syndication(),
            make_status(),
        )

        self.assertEqual(post["metadata"]["likes"], 2)
        self.assertEqual(post["metadata"]["views"], 267)
        self.assertEqual(post["metadata"]["replies"], 0)
        self.assertEqual(post["metadata"]["bookmarks"], 0)

    async def test_existing_quote_preserved(self):
        primary = make_syndication()
        primary["quoted_tweet"] = make_syndication(QUOTE_ID)
        primary["quoted_tweet"]["text"] = "Original quote"

        post = await self.resolve(primary, make_status())

        self.assertEqual(post["quoted"]["id"], QUOTE_ID)
        self.assertEqual(post["quoted"]["text"], "Original quote")

    async def test_missing_quote_recovered(self):
        fx = make_status()
        fx["quote"] = make_status(QUOTE_ID)
        fx["quote"]["text"] = "Recovered quote"

        post = await self.resolve(make_syndication(), fx)

        self.assertEqual(post["quoted"]["id"], QUOTE_ID)
        self.assertEqual(post["quoted"]["text"], "Recovered quote")

    async def test_quote_metadata_independent(self):
        primary = make_syndication()
        primary["quoted_tweet"] = make_syndication(QUOTE_ID)

        fx = make_status()
        fx["quote"] = make_status(QUOTE_ID)
        fx["quote"]["likes"] = 100

        post = await self.resolve(primary, fx)

        self.assertEqual(post["metadata"]["likes"], 2)
        self.assertEqual(post["quoted"]["metadata"]["likes"], 100)

    async def test_wrong_quote_identity_not_merged(self):
        primary = make_syndication()
        primary["quoted_tweet"] = make_syndication(QUOTE_ID)

        fx = make_status()
        fx["quote"] = make_status("9999999999999999999")
        fx["quote"]["likes"] = 99999
        fx["quote"]["media"] = {"all": [make_video()]}

        post = await self.resolve(primary, fx)

        self.assertEqual(post["quoted"]["id"], QUOTE_ID)
        self.assertEqual(post["quoted"]["metadata"]["likes"], 1)
        self.assertIsNone(post["quoted"]["moving_media"])

    async def test_malformed_primary_recovers(self):
        post = await self.resolve(
            ["invalid payload"],
            make_status(),
        )

        self.assertEqual(post["id"], POST_ID)

    async def test_malformed_fallback_preserves_primary(self):
        post = await self.resolve(
            make_syndication(),
            ["invalid payload"],
        )

        self.assertEqual(post["text"], "Primary provider text")

    async def test_provider_inputs_not_modified(self):
        primary = make_syndication()
        fx = make_status()
        fx["media"] = {"all": [make_video()]}

        original_primary = copy.deepcopy(primary)
        original_fx = copy.deepcopy(fx)

        await self.resolve(primary, fx)

        self.assertEqual(primary, original_primary)
        self.assertEqual(fx, original_fx)

    async def test_empty_id_skips_providers(self):
        with (
            patch.object(
                g, "fetch_x_syndication",
                new_callable=AsyncMock,
            ) as primary,
            patch.object(
                g, "fetch_x_metadata",
                new_callable=AsyncMock,
            ) as fallback,
        ):
            self.assertIsNone(await g.resolve_x_post(""))
            primary.assert_not_awaited()
            fallback.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
