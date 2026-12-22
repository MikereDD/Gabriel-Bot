"""Regression coverage for provider hardening and media reconciliation."""

import copy
import unittest

import gabriel as g

from test_x_providers import (
    POST_ID, HIGH, LOW, POSTER, PHOTO,
    make_status, make_video,
)
from test_x_resolution import make_syndication


class ProviderHardeningTests(unittest.TestCase):

    def test_malformed_author_fields(self):
        for normalize in (g._user_fields, g._fx_user_fields):
            with self.subTest(normalize=normalize.__name__):
                result = normalize({
                    "name": [],
                    "screen_name": {},
                    "verified_type": 123,
                    "avatar_url": [],
                    "profile_image_url_https": {},
                })

                self.assertEqual(result["name"], "")
                self.assertEqual(result["handle"], "")
                self.assertIsNone(result["avatar"])
                self.assertIsNone(result["verified"])

    def test_invalid_engagement_values(self):
        result = g._enrichment_metadata({
            "likes": float("inf"),
            "replies": -1,
            "reposts": True,
            "views": {},
            "bookmarks": 0,
        })

        self.assertEqual(result, {"bookmarks": 0})

    def test_syndication_invalid_engagement(self):
        result = g._post_metadata({
            "favorite_count": -1,
            "retweet_count": True,
            "view_count": float("inf"),
            "reply_count": "invalid",
            "conversation_count": 0,
        })

        self.assertEqual(result, {"replies": 0})

    def test_media_only_syndication(self):
        data = make_syndication()
        data.pop("text", None)
        data.pop("full_text", None)

        data["mediaDetails"] = [{
            "type": "photo",
            "media_url_https": PHOTO,
        }]

        result = g.parse_syndication(data)

        self.assertIsNotNone(result)
        self.assertEqual(result["text"], "")
        self.assertEqual(result["media"], [PHOTO])

    def test_malformed_nested_syndication(self):
        data = make_syndication()

        data["entities"] = []
        data["mediaDetails"] = [
            None,
            "invalid",
            {
                "type": "video",
                "video_info": [],
                "original_info": "invalid",
            },
        ]

        data["video"] = []
        data["quoted_tweet"] = "invalid"

        result = g.parse_syndication(data)

        self.assertIsNotNone(result)
        self.assertIsNone(result["moving_media"])
        self.assertIsNone(result["quoted"])

    def test_malformed_video_dimensions(self):
        data = {
            "mediaDetails": [{
                "type": "video",
                "media_url_https": POSTER,
                "original_info": {
                    "width": "invalid",
                    "height": -1,
                },
                "video_info": {
                    "aspect_ratio": {},
                    "variants": [
                        None,
                        {
                            "content_type": "video/mp4",
                            "url": HIGH,
                            "bitrate": float("inf"),
                        },
                    ],
                },
            }],
        }

        result = g._moving_media(data)

        self.assertEqual(result["url"], HIGH)
        self.assertEqual(result["width"], 0)
        self.assertEqual(result["height"], 0)
        self.assertEqual(result["bitrate"], 0)
        self.assertIsNone(result["aspect_ratio"])

    def test_syndication_variant_order(self):
        data = {
            "mediaDetails": [{
                "type": "video",
                "video_info": {
                    "variants": [
                        {
                            "content_type": "video/mp4",
                            "url": LOW,
                            "bitrate": 100,
                        },
                        {
                            "content_type": "video/mp4",
                            "url": HIGH,
                            "bitrate": 200,
                        },
                    ],
                },
            }],
        }

        result = g._moving_media(data)

        self.assertEqual(
            g.moving_media_urls(result),
            [HIGH, LOW],
        )

    def test_self_referencing_quote_rejected(self):
        data = make_syndication()
        data["quoted_tweet"] = make_syndication()

        result = g.parse_syndication(data)

        self.assertIsNotNone(result)
        self.assertIsNone(result["quoted"])

    def test_partial_fx_collections_recovered(self):
        data = make_status()

        data["media"] = {
            "all": [{
                "id": "photo-1",
                "type": "photo",
                "url": PHOTO,
            }],
            "videos": [make_video()],
        }

        result = g.parse_fxtwitter(data, POST_ID)

        self.assertEqual(
            result["media"],
            [PHOTO, POSTER],
        )
        self.assertEqual(
            result["moving_media"]["url"],
            HIGH,
        )

    def test_partial_fx_video_fields_recovered(self):
        data = make_status()
        video = make_video()

        data["media"] = {
            "all": [{
                "id": video["id"],
                "type": "video",
                "url": HIGH,
            }],
            "videos": [video],
        }

        original = copy.deepcopy(data)

        result = g.parse_fxtwitter(data, POST_ID)

        self.assertEqual(
            result["moving_media"]["poster"],
            POSTER,
        )

        self.assertEqual(
            g.moving_media_urls(result["moving_media"]),
            [HIGH, LOW],
        )

        self.assertEqual(data, original)

    def test_invalid_media_url_rejected(self):
        for url in (
            "file:///tmp/video.mp4",
            "javascript:alert(1)",
            "https://user:password@example.com/video.mp4",
            [],
            None,
        ):
            with self.subTest(url=url):
                self.assertIsNone(g._safe_url(url))


class MediaReconciliationTests(unittest.TestCase):

    def setUp(self):
        self.primary = {
            "kind": "video",
            "url": HIGH,
            "poster": None,
            "bitrate": 200,
            "variants": [
                {"url": HIGH, "bitrate": 200},
            ],
        }

        self.fallback = {
            "kind": "video",
            "url": HIGH,
            "poster": POSTER,
            "bitrate": 200,
            "variants": [
                {"url": HIGH, "bitrate": 200},
                {"url": LOW, "bitrate": 100},
            ],
        }

    def test_matching_video_variants_merged(self):
        result = g._reconcile_moving_media(
            self.primary, self.fallback
        )

        self.assertEqual(
            g.moving_media_urls(result),
            [HIGH, LOW],
        )

        self.assertEqual(result["poster"], POSTER)

    def test_unrelated_video_not_merged(self):
        fallback = {
            "kind": "video",
            "url": LOW,
            "poster": POSTER,
            "variants": [
                {"url": LOW, "bitrate": 100},
            ],
        }

        result = g._reconcile_moving_media(
            self.primary, fallback
        )

        self.assertEqual(result, self.primary)
        self.assertIsNone(result["poster"])

    def test_different_media_kind_not_merged(self):
        self.fallback["kind"] = "animated_gif"

        result = g._reconcile_moving_media(
            self.primary, self.fallback
        )

        self.assertEqual(result, self.primary)

    def test_primary_selection_preserved(self):
        self.fallback["url"] = LOW
        self.fallback["bitrate"] = 500
        self.fallback["variants"][1]["bitrate"] = 500

        result = g._reconcile_moving_media(
            self.primary, self.fallback
        )

        self.assertEqual(result["url"], HIGH)

    def test_reconciliation_does_not_modify_inputs(self):
        primary_before = copy.deepcopy(self.primary)
        fallback_before = copy.deepcopy(self.fallback)

        g._reconcile_moving_media(
            self.primary, self.fallback
        )

        self.assertEqual(self.primary, primary_before)
        self.assertEqual(self.fallback, fallback_before)

    def test_missing_primary_media_recovered(self):
        result = g._reconcile_moving_media(
            None, self.fallback
        )

        self.assertEqual(result, self.fallback)
        self.assertIsNot(result, self.fallback)


if __name__ == "__main__":
    unittest.main()
