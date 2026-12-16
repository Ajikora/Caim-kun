import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from cogs.song import parse_shazam_result
from media.captions import (
    clean_caption_text,
    format_author_link,
    format_post_header,
    looks_english,
    wrap_spoiler,
)
from media.dialogue import CAIM_DIALOGUE, DIALOGUE_POOLS, SONG_DIALOGUE
from media.state import load_cookies_for_host
from media.ui import DELETE_BTN_PREFIX, StatusTracker, _build_delete_custom_id, _to_b36
from media.urls import (
    clean_doujin_search_query,
    clean_extracted_url,
    is_safe_public_url,
    natural_sort_key,
    normalize_url,
    parse_fixers_markdown,
    strip_tracking_params,
    unwrap_pixiv_jump,
)


class TestUrlsAndFixers(unittest.TestCase):
    def test_parse_fixers_markdown(self):
        sample_md = """
## Twitter
- [fxtwitter.com](https://fxtwitter.com)
- fixupx.com

<h2>
  Pixiv
</h2>
| phixiv.net | https://github.com/example/phixiv |
"""
        parsed = parse_fixers_markdown(sample_md)
        self.assertEqual(parsed.get("fxtwitter.com"), "x.com")
        self.assertEqual(parsed.get("fixupx.com"), "x.com")
        self.assertEqual(parsed.get("phixiv.net"), "www.pixiv.net")
        self.assertNotIn("github.com", parsed)

    def test_strip_tracking_params(self):
        self.assertEqual(
            strip_tracking_params("https://x.com/user/status/123?s=20&t=abc"),
            "https://x.com/user/status/123",
        )
        self.assertEqual(
            strip_tracking_params("https://www.instagram.com/p/ABC/?img_index=2&igsh=xyz"),
            "https://www.instagram.com/p/ABC/?img_index=2",
        )
        self.assertEqual(
            strip_tracking_params("https://example.com/art?id=42&utm_source=x&fbclid=9"),
            "https://example.com/art?id=42",
        )

    def test_normalize_url(self):
        self.assertEqual(
            normalize_url("https://fxtwitter.com/artist/status/999/photo/1?s=20"),
            "https://x.com/artist/status/999",
        )
        self.assertEqual(
            normalize_url("https://t.bilibili.com/123456789?spm_id_from=333"),
            "https://www.bilibili.com/opus/123456789",
        )
        self.assertEqual(
            normalize_url("https://vm.vxtiktok.com/ZMr123/?_t=123"),
            "https://vm.tiktok.com/ZMr123/",
        )

    def test_clean_extracted_url(self):
        self.assertEqual(
            clean_extracted_url("https://x.com/user/status/123)."),
            "https://x.com/user/status/123",
        )
        self.assertEqual(
            clean_extracted_url("https://en.wikipedia.org/wiki/Caim_(Granblue)"),
            "https://en.wikipedia.org/wiki/Caim_(Granblue)",
        )
        self.assertEqual(
            clean_extracted_url("https://pixiv.net/artworks/123||"),
            "https://pixiv.net/artworks/123",
        )

    def test_clean_doujin_search_query_and_natural_sort(self):
        self.assertEqual(
            clean_doujin_search_query("{C100} [Circle (Author)] Title [English] (Digital)"),
            "[Circle ] Title",
        )
        paths = [Path("page_10.png"), Path("page_2.png"), Path("page_1.png")]
        self.assertEqual(
            [p.name for p in sorted(paths, key=natural_sort_key)],
            ["page_1.png", "page_2.png", "page_10.png"],
        )

    def test_is_safe_public_url(self):
        self.assertTrue(is_safe_public_url("https://pbs.twimg.com/media/abc.jpg"))
        self.assertFalse(is_safe_public_url("http://127.0.0.1/admin"))
        self.assertFalse(is_safe_public_url("http://169.254.169.254/latest/meta-data"))
        self.assertFalse(is_safe_public_url("http://localhost:8080/"))
        self.assertFalse(is_safe_public_url("http://192.168.1.10/test.png"))
        self.assertFalse(is_safe_public_url("file:///etc/passwd"))


class TestCaptionsAndDialogue(unittest.TestCase):
    def test_unwrap_pixiv_jump_and_clean_caption(self):
        self.assertEqual(
            unwrap_pixiv_jump("/jump.php?https%3A%2F%2Ffanbox.cc%2F%40artist"),
            "https://fanbox.cc/@artist",
        )
        raw = 'Hello!<br><a href="/jump.php?https%3A%2F%2Fartist.fanbox.cc%2Fposts%2F1">Fanbox</a>'
        cleaned = clean_caption_text(raw)
        self.assertIn("Hello!\n", cleaned)
        self.assertIn("https://artist.fanbox.cc/posts/1", cleaned)

    def test_format_author_link_and_header(self):
        self.assertEqual(
            format_author_link("🎨 Artist (@art_handle)", "https://x.com/art_handle/status/1"),
            "🎨 Artist ([@art_handle](<https://x.com/art_handle/status/1>))",
        )
        header, previews = format_post_header(
            author="Artist",
            body="Full set on https://artist.fanbox.cc/posts/5 and https://example.com/other",
            url="https://x.com/a/status/1",
            translation="Translated line",
        )
        self.assertIn("https://artist.fanbox.cc/posts/5", previews)
        self.assertIn("<https://example.com/other>", header)
        self.assertIn("Translated line", header)

    def test_wrap_spoiler_escapes_internal_bars(self):
        wrapped = wrap_spoiler("Hello ||secret|| world")
        self.assertTrue(wrapped.startswith("||"))
        self.assertTrue(wrapped.endswith("||"))
        self.assertNotIn("||", wrapped[2:-2])

    def test_looks_english(self):
        self.assertTrue(looks_english("I'm working on this commission today! #art @friend"))
        self.assertFalse(looks_english("新作イラストを描きました！"))
        self.assertFalse(looks_english("Muchas gracias por el apoyo hoy"))

    def test_format_qrt_blockquote_separation(self):
        header, _ = format_post_header(
            author="MainUser (@main)",
            body="Main tweet commentary",
            url="https://x.com/main/status/2",
            ref_author="lizkimtweets",
            ref_body="Quoted parent text",
        )
        self.assertIn("> -# 💬 @lizkimtweets\n> *Quoted parent text*\n↳ Main tweet commentary", header)
        self.assertNotIn(">>> ", header)

        spoiler_header, _ = format_post_header(
            author="MainUser (@main)",
            body="Main tweet commentary",
            url="https://x.com/main/status/2",
            ref_author="lizkimtweets",
            ref_body="Quoted parent text",
            is_spoiler=True,
        )
        self.assertIn("💬 @lizkimtweets\n*Quoted parent text*\n\n↳ Main tweet commentary", spoiler_header)

    def test_parse_shazam_result(self):
        sample = {
            "track": {
                "title": "Test Song",
                "subtitle": "Test Artist",
                "url": "https://www.shazam.com/track/123",
                "images": {"coverart": "https://example.com/cover.jpg"},
                "genres": {"primary": "J-Pop"},
                "sections": [
                    {
                        "type": "SONG",
                        "metadata": [
                            {"title": "Album", "text": "Test Album"},
                            {"title": "Released", "text": "2026"},
                        ],
                    }
                ],
            }
        }
        parsed = parse_shazam_result(sample)
        self.assertEqual(parsed["title"], "Test Song")
        self.assertEqual(parsed["artist"], "Test Artist")
        self.assertEqual(parsed["album"], "Test Album")
        self.assertEqual(parsed["released"], "2026")
        self.assertEqual(parsed["genre"], "J-Pop")
        self.assertIsNone(parse_shazam_result({}))

    def test_dialogue_pools_and_typo_fix(self):
        self.assertIn("just drop a link whenever you're ready!", CAIM_DIALOGUE["happy"]["greet"][3])
        self.assertIn("song", DIALOGUE_POOLS)
        for mode in ("happy", "blunt"):
            for event, lines in SONG_DIALOGUE[mode].items():
                self.assertEqual(len(lines), 3, f"song/{mode}/{event}")
        for cog_name, modes in DIALOGUE_POOLS.items():
            self.assertIn("happy", modes, cog_name)
            self.assertIn("blunt", modes, cog_name)
            self.assertEqual(set(modes["happy"].keys()), set(modes["blunt"].keys()))


class TestUiAndState(unittest.TestCase):
    def test_delete_custom_id_roundtrip_and_cap(self):
        author_id = 123456789012345678
        source_id = 987654321098765432
        extras = [111111111111111111 + i for i in range(15)]
        cid = _build_delete_custom_id(author_id, source_id, extras)
        self.assertLessEqual(len(cid), 100)
        self.assertTrue(cid.startswith(DELETE_BTN_PREFIX))
        parts = cid[len(DELETE_BTN_PREFIX):].split(":")
        self.assertEqual(int(parts[0], 36), author_id)
        self.assertEqual(int(parts[1], 36), source_id)
        self.assertEqual(_to_b36(0), "0")

    def test_cookie_loader_and_mtime_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            cookie_file = Path(tmp) / "cookies.txt"
            cookie_file.write_text(
                "# Netscape HTTP Cookie File\n"
                ".pixiv.net\tTRUE\t/\tTRUE\t0\tPHPSESSID\tabc123\n",
                encoding="utf-8",
            )
            self.assertEqual(
                load_cookies_for_host(cookie_file, "www.pixiv.net"),
                {"PHPSESSID": "abc123"},
            )
            # Update file and bump mtime explicitly so cache invalidates
            cookie_file.write_text(
                ".pixiv.net\tTRUE\t/\tTRUE\t0\tPHPSESSID\txyz999\n",
                encoding="utf-8",
            )
            stat = cookie_file.stat()
            os.utime(cookie_file, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
            self.assertEqual(
                load_cookies_for_host(cookie_file, "www.pixiv.net"),
                {"PHPSESSID": "xyz999"},
            )


class TestStatusTrackerConcurrency(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_updates_do_not_duplicate_reply(self):
        reply_msg = MagicMock()
        reply_msg.id = 555
        reply_msg.channel.id = 777
        reply_msg.edit = AsyncMock()

        async def slow_reply(*args, **kwargs):
            await asyncio.sleep(0.02)
            return reply_msg

        source_msg = MagicMock()
        source_msg.id = 111
        source_msg.reply = AsyncMock(side_effect=slow_reply)

        tracker = StatusTracker(source_msg)
        await asyncio.gather(
            tracker.update("first", force=True),
            tracker.update("second", force=True),
        )

        self.assertEqual(source_msg.reply.await_count, 1)
        self.assertEqual(reply_msg.edit.await_count, 1)


if __name__ == "__main__":
    unittest.main()
