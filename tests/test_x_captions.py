"""Regression tests for linked X Telegram captions."""

import unittest
from html.parser import HTMLParser

import gabriel as g


POST_ID = "2135129749899166054"
HANDLE = "demonetized_dog"
PROFILE = f"https://x.com/{HANDLE}"
POST = f"{PROFILE}/status/{POST_ID}"


class CaptionParser(HTMLParser):

    def __init__(self, caption):
        super().__init__(convert_charrefs=True)
        self.links = []
        self.text = []
        self.tags = []
        self.feed(caption)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)

        if tag == "a":
            self.links.append(dict(attrs).get("href"))

    def handle_data(self, data):
        self.text.append(data)

    @property
    def visible(self):
        return "".join(self.text)


class XCaptionTests(unittest.TestCase):

    def build(self, text="Ouch", author="demonetized",
              handle=HANDLE, url=POST):
        return CaptionParser(
            g.build_x_caption(author, handle, text, url)
        )

    def test_author_profile_link(self):
        caption = self.build()
        self.assertEqual(caption.links[0], PROFILE)
        self.assertIn(
            "demonetized (@demonetized_dog)",
            caption.visible,
        )

    def test_text_links_to_original_post(self):
        caption = self.build()
        self.assertEqual(caption.links, [PROFILE, POST])
        self.assertTrue(caption.visible.endswith("“Ouch”"))

    def test_media_only_link_icon(self):
        caption = self.build(text="")
        self.assertEqual(caption.links, [PROFILE, POST])
        self.assertTrue(caption.visible.endswith("🔗"))

    def test_whitespace_only_link_icon(self):
        caption = self.build(text=" \n\t ")
        self.assertTrue(caption.visible.endswith("🔗"))

    def test_missing_text_link_icon(self):
        caption = self.build(text=None)
        self.assertTrue(caption.visible.endswith("🔗"))

    def test_no_visible_raw_url(self):
        caption = self.build()
        self.assertNotIn("https://", caption.visible)

    def test_no_redundant_x_heading(self):
        caption = self.build()
        self.assertNotEqual(
            caption.visible.splitlines()[0], "X"
        )

    def test_html_escaping(self):
        text = '<b>Test</b> & "quotes"'
        caption = self.build(
            text=text,
            author="<Admin>",
        )

        self.assertIn(text, caption.visible)
        self.assertIn("<Admin>", caption.visible)
        self.assertEqual(caption.tags, ["a", "a"])

    def test_unicode_preserved(self):
        caption = self.build(text="Hello 🌎 日本語")
        self.assertIn("Hello 🌎 日本語", caption.visible)

    def test_long_ascii_caption_limit(self):
        caption = self.build(text="A" * 5000)
        self.assertLessEqual(len(caption.visible), 1024)
        self.assertTrue(caption.visible.endswith("…”"))
        self.assertEqual(caption.links, [PROFILE, POST])

    def test_long_unicode_caption_limit(self):
        caption = self.build(text="🌎" * 5000)
        units = len(caption.visible.encode("utf-16-le")) // 2

        self.assertLessEqual(units, 1024)
        self.assertTrue(caption.visible.endswith("…”"))

    def test_long_author_name(self):
        caption = self.build(
            author="🌎" * 500,
            text="A" * 5000,
        )

        units = len(caption.visible.encode("utf-16-le")) // 2

        self.assertLessEqual(units, 1024)
        self.assertIn(f"(@{HANDLE})", caption.visible)

    def test_missing_author_name(self):
        caption = self.build(author=None)
        self.assertEqual(
            caption.visible.splitlines()[0],
            f"@{HANDLE}",
        )
        self.assertEqual(caption.links, [PROFILE, POST])

    def test_missing_author_and_handle(self):
        caption = self.build(
            author=None,
            handle=None,
            text="",
        )

        self.assertEqual(caption.visible, "🔗")
        self.assertEqual(
            caption.links,
            [f"https://x.com/i/web/status/{POST_ID}"],
        )

    def test_invalid_handle_not_linked(self):
        caption = self.build(
            handle='bad"><script>',
        )

        self.assertEqual(
            caption.links,
            [f"https://x.com/i/web/status/{POST_ID}"],
        )
        self.assertNotIn("script", caption.tags)

    def test_duplicate_author_handle_avoided(self):
        caption = self.build(author=HANDLE)
        self.assertEqual(
            caption.visible.splitlines()[0],
            f"@{HANDLE}",
        )

    def test_handle_prefix_normalized(self):
        caption = self.build(handle=f"@{HANDLE}")
        self.assertEqual(caption.links, [PROFILE, POST])

    def test_original_post_identity_preserved(self):
        caption = self.build(
            url=f"https://twitter.com/old_handle/status/{POST_ID}?s=20"
        )

        self.assertEqual(caption.links, [PROFILE, POST])

    def test_generic_status_url(self):
        caption = self.build(
            url=f"https://x.com/i/web/status/{POST_ID}"
        )

        self.assertEqual(caption.links, [PROFILE, POST])

    def test_non_x_caption_fallback(self):
        url = "https://example.com/article"

        self.assertEqual(
            g.build_x_caption("Example", None, "Article", url),
            g.build_post_caption("Example", "Article", url),
        )


if __name__ == "__main__":
    unittest.main()
