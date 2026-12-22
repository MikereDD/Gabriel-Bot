"""Regression tests for moving-media acquisition and recovery."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import gabriel as g

from test_x_providers import HIGH, LOW, POSTER


def make_moving():
    return {
        "kind": "video",
        "url": HIGH,
        "poster": POSTER,
        "variants": [
            {"url": LOW, "bitrate": 632000},
            {"url": HIGH, "bitrate": 2176000},
        ],
    }


def valid_probe():
    return {
        "width": 720,
        "height": 1280,
        "duration": 7.792,
        "video_codec": "h264",
        "audio_codec": "aac",
        "has_audio": True,
        "size_bytes": 1000000,
    }


class MovingMediaTests(unittest.TestCase):

    def test_preferred_variant_first(self):
        self.assertEqual(
            g.moving_media_urls(make_moving()),
            [HIGH, LOW],
        )

    def test_duplicate_urls_removed(self):
        moving = make_moving()
        moving["variants"].append(
            {"url": HIGH, "bitrate": 2176000}
        )

        self.assertEqual(
            g.moving_media_urls(moving),
            [HIGH, LOW],
        )

    def test_legacy_single_url(self):
        self.assertEqual(
            g.moving_media_urls({"url": HIGH}),
            [HIGH],
        )

    def test_invalid_urls_rejected(self):
        moving = {
            "url": "file:///invalid.mp4",
            "variants": [
                None,
                {"url": ""},
                {"url": LOW, "bitrate": 1},
            ],
        }

        self.assertEqual(
            g.moving_media_urls(moving),
            [LOW],
        )

    def test_valid_probe(self):
        self.assertTrue(
            g.usable_moving_media(valid_probe())
        )

    def test_invalid_probes(self):
        for info in (None, {}, [], "invalid"):
            with self.subTest(info=info):
                self.assertFalse(
                    g.usable_moving_media(info)
                )

    def test_invalid_media_properties(self):
        cases = [
            ("duration", 0),
            ("duration", -1),
            ("duration", float("nan")),
            ("duration", float("inf")),
            ("width", 0),
            ("height", 0),
            ("video_codec", ""),
            ("size_bytes", 0),
            ("size_bytes", g.MAX_MOVING_MEDIA_BYTES + 1),
        ]

        for field, value in cases:
            with self.subTest(field=field, value=value):
                info = valid_probe()
                info[field] = value

                self.assertFalse(
                    g.usable_moving_media(info)
                )

    def test_missing_ffmpeg(self):
        with patch.object(
            g.shutil, "which", return_value=None
        ):
            self.assertIsNone(
                g.extract_video_poster(Path("unused.mp4"))
            )


class MovingMediaDownloadTests(
    unittest.IsolatedAsyncioTestCase
):

    async def run_download(
        self, download_results, probe_results
    ):
        attempts = []
        results = iter(download_results)

        async def fake_download(url, destination):
            attempts.append(url)

            if next(results):
                destination.write_bytes(b"fixture")
                return destination

            return None

        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "source.mp4"

            with (
                patch.object(
                    g,
                    "download_moving_media",
                    side_effect=fake_download,
                ),
                patch.object(
                    g,
                    "probe_media",
                    side_effect=probe_results,
                ),
            ):
                result = await (
                    g.download_moving_media_with_fallback(
                        make_moving(),
                        destination,
                    )
                )

                return (
                    result is not None,
                    attempts,
                    destination.exists(),
                )

    async def test_preferred_download_succeeds(self):
        result = await self.run_download(
            [True],
            [valid_probe()],
        )

        self.assertEqual(
            result,
            (True, [HIGH], True),
        )

    async def test_lower_quality_download_fallback(self):
        result = await self.run_download(
            [False, True],
            [valid_probe()],
        )

        self.assertEqual(
            result,
            (True, [HIGH, LOW], True),
        )

    async def test_invalid_video_triggers_fallback(self):
        result = await self.run_download(
            [True, True],
            [None, valid_probe()],
        )

        self.assertEqual(
            result,
            (True, [HIGH, LOW], True),
        )

    async def test_all_downloads_fail(self):
        result = await self.run_download(
            [False, False],
            [],
        )

        self.assertEqual(
            result,
            (False, [HIGH, LOW], False),
        )

    async def test_invalid_downloads_cleaned_up(self):
        result = await self.run_download(
            [True, True],
            [None, None],
        )

        self.assertEqual(
            result,
            (False, [HIGH, LOW], False),
        )

    async def test_no_candidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "source.mp4"

            with patch.object(
                g,
                "download_moving_media",
                new_callable=AsyncMock,
            ) as download:
                result = await (
                    g.download_moving_media_with_fallback(
                        {},
                        destination,
                    )
                )

                self.assertIsNone(result)
                download.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
