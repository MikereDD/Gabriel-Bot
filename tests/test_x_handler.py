"""Integration tests for X card message handling."""

import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image

import gabriel as g

from test_x_providers import (
    POST_ID, QUOTE_ID, POSTER,
    make_status, make_video,
)


URL = f"https://x.com/test_author/status/{POST_ID}"
STATIC_CARD = b"static-card"
ANIMATED_CARD = b"animated-card"


class XHandlerTests(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)

        self.image = Image.new("RGB", (720, 1280))

        self.msg = SimpleNamespace(
            text=URL,
            chat_id=100,
            reply_video=AsyncMock(),
            reply_animation=AsyncMock(),
            reply_photo=AsyncMock(),
            reply_text=AsyncMock(),
        )

        self.update = SimpleNamespace(
            effective_message=self.msg,
            effective_chat=SimpleNamespace(
                id=100,
                type="private",
            ),
            effective_user=SimpleNamespace(id=200),
        )

        self.context = SimpleNamespace(
            bot=SimpleNamespace(
                send_chat_action=AsyncMock(),
            ),
        )

        self.status = make_status()
        self.status["media"] = {
            "videos": [make_video()],
        }

        self.mock("can_use_context", return_value=True)
        self.mock("auto_watch_disabled_for_chat", return_value=False)
        self.mock("message_has_native_media", return_value=False)
        self.mock("is_duplicate", return_value=False)

        self.html = self.mock(
            "fetch_html",
            async_mock=True,
            return_value=("", URL),
        )

        self.syndication = self.mock(
            "fetch_x_syndication",
            async_mock=True,
            return_value=None,
        )

        self.fx = self.mock(
            "fetch_x_metadata",
            async_mock=True,
            return_value=self.status,
        )

        self.images = self.mock(
            "fetch_image",
            async_mock=True,
            side_effect=lambda url: self.image if url else None,
        )

        self.static = self.mock(
            "render_post_card",
            return_value=STATIC_CARD,
        )

        self.quote = self.mock(
            "render_quote_card",
            return_value=STATIC_CARD,
        )

        self.download = self.mock(
            "download_moving_media_with_fallback",
            async_mock=True,
            side_effect=self.download_fixture,
        )

        self.poster = self.mock(
            "extract_video_poster",
            return_value=self.image,
        )

        self.animated = self.mock(
            "render_animated_post_card",
            side_effect=self.render_fixture,
        )

    def mock(self, name, async_mock=False, **kwargs):
        replacement = (
            AsyncMock(**kwargs)
            if async_mock else Mock(**kwargs)
        )

        return self.stack.enter_context(
            patch.object(g, name, replacement)
        )

    async def download_fixture(self, moving, destination):
        destination.write_bytes(b"source-fixture")
        return destination

    def render_fixture(self, *args):
        output = args[-1]
        output.write_bytes(ANIMATED_CARD)
        return output

    async def run_handler(self):
        await g.handle_url(self.update, self.context)

    def assert_video_delivery(self):
        self.msg.reply_video.assert_awaited_once()
        self.msg.reply_animation.assert_not_awaited()
        self.msg.reply_photo.assert_not_awaited()
        self.msg.reply_text.assert_not_awaited()

        self.assertTrue(
            self.msg.reply_video.call_args.kwargs[
                "supports_streaming"
            ]
        )

    def assert_static_delivery(self):
        self.msg.reply_photo.assert_awaited_once()
        self.msg.reply_video.assert_not_awaited()
        self.msg.reply_animation.assert_not_awaited()
        self.msg.reply_text.assert_not_awaited()

        self.assertEqual(
            self.msg.reply_photo.call_args.kwargs["photo"],
            STATIC_CARD,
        )

    async def test_fxtwitter_video_delivery(self):
        await self.run_handler()

        self.syndication.assert_awaited_once_with(POST_ID)
        self.fx.assert_awaited_once_with(POST_ID)
        self.download.assert_awaited_once()
        self.animated.assert_called_once()

        self.assert_video_delivery()

    async def test_animated_gif_delivery(self):
        self.status["media"]["videos"][0]["type"] = "gif"

        await self.run_handler()

        self.msg.reply_animation.assert_awaited_once()
        self.msg.reply_video.assert_not_awaited()
        self.msg.reply_photo.assert_not_awaited()

    async def test_html_failure_recovers_video(self):
        self.html.side_effect = RuntimeError(
            "HTML unavailable"
        )

        await self.run_handler()

        self.fx.assert_awaited_once_with(POST_ID)
        self.assert_video_delivery()

    async def test_redirect_preserves_original_identity(self):
        self.html.return_value = (
            "",
            "https://example.com/unavailable",
        )

        await self.run_handler()

        self.fx.assert_awaited_once_with(POST_ID)
        self.assert_video_delivery()

        caption = self.msg.reply_video.call_args.kwargs[
            "caption"
        ]

        self.assertIn(POST_ID, caption)

    async def test_missing_poster_recovered(self):
        self.status["media"]["videos"][0].pop(
            "thumbnail_url", None
        )

        await self.run_handler()

        self.poster.assert_called_once()
        self.animated.assert_called_once()
        self.assert_video_delivery()

    async def test_failed_poster_request_recovered(self):
        self.images.side_effect = (
            lambda url: self.image
            if url and url != POSTER else None
        )

        await self.run_handler()

        self.poster.assert_called_once()
        self.assert_video_delivery()

    async def test_download_failure_static_fallback(self):
        self.download.side_effect = None
        self.download.return_value = None

        await self.run_handler()

        self.animated.assert_not_called()
        self.assert_static_delivery()

    async def test_render_failure_static_fallback(self):
        self.animated.side_effect = RuntimeError(
            "Renderer failed"
        )

        await self.run_handler()

        self.assert_static_delivery()

    async def test_poster_failure_static_fallback(self):
        self.images.side_effect = None
        self.images.return_value = None
        self.poster.return_value = None

        await self.run_handler()

        self.animated.assert_not_called()
        self.assert_static_delivery()

    async def test_upload_failure_static_fallback(self):
        self.msg.reply_video.side_effect = RuntimeError(
            "Upload failed"
        )

        await self.run_handler()

        self.msg.reply_video.assert_awaited_once()
        self.msg.reply_photo.assert_awaited_once()
        self.msg.reply_animation.assert_not_awaited()

    async def test_text_only_static_delivery(self):
        self.status.pop("media", None)

        await self.run_handler()

        self.download.assert_not_awaited()
        self.animated.assert_not_called()
        self.assert_static_delivery()

    async def test_quote_hierarchy_preserved(self):
        self.status["quote"] = make_status(QUOTE_ID)
        self.status["quote"]["text"] = "Quoted post"
        self.status["quote"]["likes"] = 100

        await self.run_handler()

        self.quote.assert_called_once()
        self.static.assert_not_called()

        args = self.quote.call_args.args

        self.assertEqual(args[2]["id"], QUOTE_ID)
        self.assertEqual(args[2]["text"], "Quoted post")
        self.assertEqual(args[9]["likes"], 100)
        self.assertEqual(args[8]["likes"], self.status["likes"])

        self.download.assert_not_awaited()
        self.animated.assert_not_called()

        self.assert_static_delivery()

    async def test_both_providers_unavailable(self):
        self.fx.return_value = None

        await self.run_handler()

        self.static.assert_called_once()
        self.download.assert_not_awaited()
        self.assert_static_delivery()

    async def test_temporary_files_removed(self):
        await self.run_handler()

        output = self.animated.call_args.args[-1]

        self.assertFalse(output.exists())
        self.assertFalse(output.parent.exists())
        self.assert_video_delivery()


    def assert_linked_caption(self, delivery, media_only=False):
        from test_x_captions import CaptionParser

        kwargs = delivery.call_args.kwargs
        caption = CaptionParser(kwargs["caption"])

        self.assertEqual(kwargs["parse_mode"], g.ParseMode.HTML)
        self.assertEqual(
            caption.links,
            [
                "https://x.com/test_author",
                URL,
            ],
        )
        self.assertNotIn("https://", caption.visible)
        self.assertIn("@test_author", caption.visible)

        if media_only:
            self.assertTrue(caption.visible.endswith("🔗"))
        else:
            self.assertTrue(caption.visible.endswith("”"))

        return caption

    async def test_linked_video_caption(self):
        await self.run_handler()
        self.assert_video_delivery()
        self.assert_linked_caption(self.msg.reply_video)

    async def test_linked_gif_caption(self):
        self.status["media"]["videos"][0]["type"] = "gif"

        await self.run_handler()

        self.msg.reply_animation.assert_awaited_once()
        self.assert_linked_caption(self.msg.reply_animation)

    async def test_linked_static_caption(self):
        self.status.pop("media", None)

        await self.run_handler()

        self.assert_static_delivery()
        self.assert_linked_caption(self.msg.reply_photo)

    async def test_media_only_video_caption(self):
        self.status["text"] = ""
        self.status["raw_text"] = ""

        await self.run_handler()

        self.assert_video_delivery()
        self.assert_linked_caption(
            self.msg.reply_video,
            media_only=True,
        )

    async def test_media_only_static_fallback_caption(self):
        self.status["text"] = ""
        self.status["raw_text"] = ""
        self.download.side_effect = None
        self.download.return_value = None

        await self.run_handler()

        self.assert_static_delivery()
        self.assert_linked_caption(
            self.msg.reply_photo,
            media_only=True,
        )

    async def test_linked_quote_caption_targets_main_post(self):
        self.status["quote"] = make_status(QUOTE_ID)
        self.status["quote"]["text"] = "Quoted post"

        await self.run_handler()

        self.quote.assert_called_once()
        self.assert_static_delivery()

        caption = self.assert_linked_caption(
            self.msg.reply_photo
        )

        self.assertNotIn(QUOTE_ID, "".join(caption.links))

    async def test_upload_fallback_preserves_caption(self):
        self.msg.reply_video.side_effect = RuntimeError(
            "Upload failed"
        )

        await self.run_handler()

        self.msg.reply_video.assert_awaited_once()
        self.msg.reply_photo.assert_awaited_once()

        self.assertEqual(
            self.msg.reply_video.call_args.kwargs["caption"],
            self.msg.reply_photo.call_args.kwargs["caption"],
        )

        self.assert_linked_caption(self.msg.reply_photo)

    async def test_redirect_link_targets_original_post(self):
        self.html.return_value = (
            "",
            f"https://x.com/other_author/status/{QUOTE_ID}",
        )

        await self.run_handler()

        self.assert_video_delivery()
        self.assert_linked_caption(self.msg.reply_video)

    async def test_unresolved_redirect_has_no_false_attribution(self):
        from test_x_captions import CaptionParser

        self.fx.return_value = None
        self.html.return_value = (
            "",
            f"https://x.com/other_author/status/{QUOTE_ID}",
        )

        await self.run_handler()

        self.assert_static_delivery()

        caption = CaptionParser(
            self.msg.reply_photo.call_args.kwargs["caption"]
        )

        self.assertEqual(caption.visible, "🔗")
        self.assertEqual(
            caption.links,
            [f"https://x.com/i/web/status/{POST_ID}"],
        )

    async def test_non_x_handler_caption_unchanged(self):
        url = "https://example.com/article"

        self.msg.text = url
        self.html.return_value = ("", url)

        metadata = {
            "title": "Example article",
            "description": "Example description",
            "domain": "example.com",
            "image": None,
            "favicon": None,
        }

        self.mock("extract_metadata", return_value=metadata)
        self.mock(
            "fetch_favicon",
            async_mock=True,
            return_value=None,
        )
        self.mock("render_card", return_value=STATIC_CARD)

        await self.run_handler()

        self.assert_static_delivery()

        self.assertEqual(
            self.msg.reply_photo.call_args.kwargs["caption"],
            g.build_caption("Example article", url),
        )



if __name__ == "__main__":
    unittest.main()
