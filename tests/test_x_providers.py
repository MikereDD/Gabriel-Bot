"""Regression tests for Gabriel's X provider normalization."""

import copy
import unittest

import gabriel as g


POST_ID = "1000000000000000001"
QUOTE_ID = "1000000000000000002"

POSTER = "https://pbs.twimg.com/test-poster.jpg"
PHOTO = "https://pbs.twimg.com/test-photo.jpg"
HIGH = "https://video.twimg.com/test-high.mp4"
LOW = "https://video.twimg.com/test-low.mp4"
HLS = "https://video.twimg.com/test.m3u8"


def make_status(post_id=POST_ID):
    return {
        "id": post_id,
        "text": "Regression test",
        "author": {
            "name": "Test Author",
            "screen_name": "test_author",
            "avatar_url": "https://pbs.twimg.com/test-avatar.jpg",
            "verification": {
                "verified": False,
                "type": None,
            },
        },
        "created_timestamp": 1797889575,
        "likes": 2,
        "replies": 0,
        "reposts": 0,
        "views": 267,
        "bookmarks": 0,
    }


def make_video():
    return {
        "id": "2000000000000000001",
        "type": "video",
        "format": "video/mp4",
        "url": HIGH,
        "thumbnail_url": POSTER,
        "width": 720,
        "height": 1280,
        "formats": [
            {
                "url": HLS,
                "container": "m3u8",
            },
            {
                "url": LOW,
                "container": "mp4",
                "bitrate": 632000,
            },
            {
                "url": HIGH,
                "container": "mp4",
                "bitrate": 2176000,
            },
        ],
    }


class FxTwitterNormalizationTests(unittest.TestCase):

    def parse(self, status):
        return g.parse_fxtwitter(status, POST_ID)

    def test_text_only(self):
        post = self.parse(make_status())

        self.assertEqual(post["id"], POST_ID)
        self.assertEqual(post["text"], "Regression test")
        self.assertEqual(post["main"]["handle"], "@test_author")
        self.assertEqual(post["media"], [])
        self.assertIsNone(post["moving_media"])
        self.assertIsNone(post["quoted"])

    def test_identity_mismatch(self):
        self.assertIsNone(
            g.parse_fxtwitter(make_status(), QUOTE_ID)
        )

    def test_invalid_payloads(self):
        for payload in (None, {}, [], "invalid"):
            with self.subTest(payload=payload):
                self.assertIsNone(self.parse(payload))

    def test_photo(self):
        status = make_status()
        status["media"] = {
            "all": [
                {
                    "id": "photo-1",
                    "type": "photo",
                    "url": PHOTO,
                },
            ],
        }

        post = self.parse(status)

        self.assertEqual(post["media"], [PHOTO])
        self.assertIsNone(post["moving_media"])

    def test_video_quality_order(self):
        status = make_status()
        status["media"] = {"all": [make_video()]}

        moving = self.parse(status)["moving_media"]

        self.assertEqual(moving["kind"], "video")
        self.assertEqual(moving["url"], HIGH)
        self.assertEqual(moving["poster"], POSTER)
        self.assertEqual(moving["width"], 720)
        self.assertEqual(moving["height"], 1280)
        self.assertEqual(
            [v["url"] for v in moving["variants"]],
            [HIGH, LOW],
        )

    def test_duplicate_media_collections(self):
        status = make_status()
        video = make_video()

        status["media"] = {
            "all": [video, copy.deepcopy(video)],
            "videos": [copy.deepcopy(video)],
        }

        post = self.parse(status)

        self.assertEqual(post["media"], [POSTER])
        self.assertEqual(
            len(post["moving_media"]["variants"]), 2
        )

    def test_video_collection_fallback(self):
        status = make_status()
        status["media"] = {"videos": [make_video()]}

        self.assertEqual(
            self.parse(status)["moving_media"]["url"],
            HIGH,
        )

    def test_animated_gif(self):
        status = make_status()
        video = make_video()
        video["type"] = "gif"

        status["media"] = {"all": [video]}

        self.assertEqual(
            self.parse(status)["moving_media"]["kind"],
            "animated_gif",
        )

    def test_direct_mp4_without_variants(self):
        status = make_status()
        video = make_video()
        video.pop("formats")

        status["media"] = {"all": [video]}

        moving = self.parse(status)["moving_media"]

        self.assertEqual(moving["url"], HIGH)
        self.assertEqual(len(moving["variants"]), 1)

    def test_missing_poster_preserves_video(self):
        status = make_status()
        video = make_video()
        video.pop("thumbnail_url")

        status["media"] = {"all": [video]}

        post = self.parse(status)

        self.assertEqual(post["media"], [])
        self.assertEqual(post["moving_media"]["url"], HIGH)
        self.assertIsNone(post["moving_media"]["poster"])

    def test_media_only_post(self):
        status = make_status()
        status["text"] = ""
        status["media"] = {"all": [make_video()]}

        self.assertIsNotNone(self.parse(status))

    def test_empty_post_rejected(self):
        status = make_status()
        status["text"] = ""

        self.assertIsNone(self.parse(status))

    def test_zero_engagement_preserved(self):
        metadata = self.parse(make_status())["metadata"]

        self.assertEqual(metadata["replies"], 0)
        self.assertEqual(metadata["reposts"], 0)
        self.assertEqual(metadata["bookmarks"], 0)

    def test_missing_engagement_not_fabricated(self):
        status = make_status()
        status.pop("views")
        status.pop("bookmarks")

        metadata = self.parse(status)["metadata"]

        self.assertNotIn("views", metadata)
        self.assertNotIn("bookmarks", metadata)

    def test_invalid_engagement_rejected(self):
        status = make_status()
        status["likes"] = -1
        status["views"] = True
        status["bookmarks"] = "invalid"

        metadata = self.parse(status)["metadata"]

        self.assertNotIn("likes", metadata)
        self.assertNotIn("views", metadata)
        self.assertNotIn("bookmarks", metadata)

    def test_timestamp(self):
        self.assertEqual(
            self.parse(make_status())["metadata"]["created_at"],
            "2026-12-21T21:46:15+00:00",
        )

    def test_verification_colors(self):
        for kind, expected in (
            ("business", g.BADGE_GOLD),
            ("government", g.BADGE_GOV),
            ("blue", g.BADGE_BLUE),
        ):
            with self.subTest(kind=kind):
                status = make_status()
                status["author"]["verification"] = {
                    "verified": True,
                    "type": kind,
                }

                self.assertEqual(
                    self.parse(status)["main"]["verified"],
                    expected,
                )

    def test_quote_hierarchy(self):
        status = make_status()
        quote = make_status(QUOTE_ID)

        quote["text"] = "Quoted post"
        quote["author"]["screen_name"] = "quoted_author"
        quote["likes"] = 100
        quote["media"] = {"all": [make_video()]}

        status["quote"] = quote

        post = self.parse(status)

        self.assertEqual(post["id"], POST_ID)
        self.assertEqual(post["metadata"]["likes"], 2)
        self.assertIsNone(post["moving_media"])

        nested = post["quoted"]

        self.assertEqual(nested["id"], QUOTE_ID)
        self.assertEqual(nested["handle"], "@quoted_author")
        self.assertEqual(nested["text"], "Quoted post")
        self.assertEqual(nested["metadata"]["likes"], 100)
        self.assertEqual(nested["moving_media"]["url"], HIGH)

    def test_embedded_video_is_not_quote(self):
        status = make_status()
        status["media"] = {"all": [make_video()]}
        status["raw_text"] = {
            "facets": [
                {
                    "type": "media",
                    "replacement": (
                        "https://x.com/other/status/"
                        + QUOTE_ID
                        + "/video/1"
                    ),
                },
            ],
        }

        post = self.parse(status)

        self.assertIsNone(post["quoted"])
        self.assertEqual(post["moving_media"]["url"], HIGH)
        self.assertEqual(post["id"], POST_ID)

    def test_input_not_modified(self):
        status = make_status()
        status["media"] = {"all": [make_video()]}
        original = copy.deepcopy(status)

        self.parse(status)

        self.assertEqual(status, original)


if __name__ == "__main__":
    unittest.main()
