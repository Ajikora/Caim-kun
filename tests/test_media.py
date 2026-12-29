import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from discord.ext import commands

from bot import PersonalBot
from cogs.admin import AdminCog, build_help_embed
from cogs.media import MediaCog
from cogs.song import parse_shazam_result
from media.captions import (
    clean_caption_text,
    expand_short_urls,
    format_author_link,
    format_post_header,
    looks_english,
    resolve_english_translation,
    wrap_spoiler,
)
from media.dialogue import CAIM_DIALOGUE, DIALOGUE_POOLS, SONG_DIALOGUE
from media.extractors import (
    fetch_og_image_from_url,
    fetch_twitter_details,
    fetch_twitter_post,
)
from media.network import (
    LocalSSRFProxy,
    SSRFBlockedError,
    SafePublicTCPConnector,
    YTDLP_SAFE_ARGS,
    safe_request,
)
from media.state import (
    get_guild_autoembed_policy,
    get_guild_caption_position,
    is_user_platform_enabled,
    load_cookies_for_host,
    load_guild_settings,
    load_user_prefs,
    save_guild_settings,
    save_user_prefs,
    set_guild_autoembed_policy,
    set_guild_caption_position,
    set_user_platform_enabled,
)
from media.transcode import DEFAULT_DM_UPLOAD_LIMIT
from media.ui import (
    DELETE_BTN_PREFIX,
    StatusTracker,
    _build_delete_custom_id,
    _to_b36,
    build_embed_prefs_embed,
)
from media.urls import (
    PLATFORM_LABELS,
    SUPPORTED_PLATFORMS,
    classify_platform,
    clean_doujin_search_query,
    clean_extracted_url,
    extract_url_matches,
    is_public_ip,
    is_safe_public_url,
    natural_sort_key,
    normalize_url,
    parse_fixers_markdown,
    strip_tracking_params,
    unwrap_pixiv_jump,
)


class _FakeResponse:
    def __init__(self, status: int = 200, json_data=None):
        self.status = status
        self._json_data = json_data

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def json(self, content_type=None):
        return self._json_data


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

    def test_classify_platform_raw_and_fixers(self):
        self.assertLessEqual(len(SUPPORTED_PLATFORMS), 25)
        self.assertEqual(len(SUPPORTED_PLATFORMS), len(PLATFORM_LABELS))

        cases = [
            ("https://x.com/user/status/1", "twitter"),
            ("https://twitter.com/user/status/1", "twitter"),
            ("https://fixupx.com/user/status/1", "twitter"),
            ("https://fxtwitter.com/user/status/1", "twitter"),
            ("https://vxtwitter.com/user/status/1", "twitter"),
            ("https://www.instagram.com/p/ABC/", "instagram"),
            ("https://ddinstagram.com/p/ABC/", "instagram"),
            ("https://www.tiktok.com/@u/video/1", "tiktok"),
            ("https://vxtiktok.com/@u/video/1", "tiktok"),
            ("https://www.pixiv.net/artworks/123", "pixiv"),
            ("https://phixiv.net/artworks/123", "pixiv"),
            ("https://www.bilibili.com/video/BV1xx", "bilibili"),
            ("https://www.vxbilibili.com/video/BV1xx", "bilibili"),
            ("https://www.xiaohongshu.com/explore/123", "xiaohongshu"),
            ("https://fxrednote.seria.moe/explore/123", "xiaohongshu"),
            ("https://bsky.app/profile/a/post/1", "bluesky"),
            ("https://fxbsky.app/profile/a/post/1", "bluesky"),
            ("https://www.reddit.com/r/art/comments/1/x/", "reddit"),
            ("https://rxddit.com/r/art/comments/1/x/", "reddit"),
            ("https://www.threads.net/@u/post/1", "threads"),
            ("https://nhentai.net/g/123456/", "doujinshi"),
            ("https://danbooru.donmai.us/posts/1", "boorus"),
            ("https://some-unknown-site.example/post/1", "other"),
        ]
        for raw_url, expected in cases:
            with self.subTest(raw_url=raw_url):
                self.assertEqual(classify_platform(normalize_url(raw_url)), expected)
                self.assertEqual(classify_platform(raw_url), expected)

    def test_extract_url_matches_skip_markers_and_spoilers(self):
        self.assertEqual(extract_url_matches("<https://x.com/a/status/1>"), [])
        self.assertEqual(extract_url_matches("!https://x.com/a/status/1"), [])
        self.assertEqual(extract_url_matches("!http://x.com/a/status/1"), [])
        self.assertEqual(extract_url_matches("||!https://x.com/a/status/1||"), [])
        self.assertEqual(
            extract_url_matches("skip this !https://fixupx.com/a/status/1 please"),
            [],
        )
        self.assertEqual(
            extract_url_matches(
                "keep https://x.com/a/status/1 and skip !https://fixupx.com/b/status/2"
            ),
            [("https://x.com/a/status/1", False)],
        )
        self.assertEqual(
            extract_url_matches("||https://x.com/a/status/1||"),
            [("https://x.com/a/status/1", True)],
        )
        self.assertEqual(
            extract_url_matches("check https://example.com/path!123"),
            [("https://example.com/path!123", False)],
        )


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
        self.assertEqual(
            header,
            "[MainUser (@main)](<https://x.com/main/status/2>)\n"
            "Main tweet commentary\n"
            "> -# ↳ 💬 @lizkimtweets\n"
            "> *Quoted parent text*",
        )
        self.assertNotIn(">>> ", header)
        self.assertNotIn("↳ Main tweet commentary", header)

        spoiler_header, _ = format_post_header(
            author="MainUser (@main)",
            body="Main tweet commentary",
            url="https://x.com/main/status/2",
            ref_author="lizkimtweets",
            ref_body="Quoted parent text",
            is_spoiler=True,
        )
        self.assertEqual(
            spoiler_header,
            "[MainUser (@main)](<https://x.com/main/status/2>)\n"
            "Main tweet commentary\n\n"
            "↳ 💬 @lizkimtweets\n"
            "*Quoted parent text*",
        )

    def test_format_qrt_with_translations_and_no_duplication(self):
        with patch.dict(os.environ, {"TRANSLATE_EMOJI": "🌐"}):
            both_header, _ = format_post_header(
                author="MainUser (@main)",
                body="メインの投稿",
                url="https://x.com/main/status/2",
                translation="Main English translation",
                ref_author="lizkimtweets",
                ref_body="引用元テキスト",
                ref_translation="Quoted English translation",
            )
            self.assertEqual(
                both_header,
                "[MainUser (@main)](<https://x.com/main/status/2>)\n"
                "メインの投稿\n"
                "🌐\n"
                "Main English translation\n"
                "> -# ↳ 💬 @lizkimtweets\n"
                "> *引用元テキスト*\n"
                "> 🌐\n"
                "> *Quoted English translation*",
            )

            # Only OOP needed translation: OP English text must NOT be duplicated under 🌐
            quote_only_tl, _ = format_post_header(
                author="MainUser (@main)",
                body="Look at this comic",
                url="https://x.com/main/status/3",
                translation=None,
                ref_author="artist_jp",
                ref_body="新作です",
                ref_translation="It is a new work",
            )
            self.assertEqual(quote_only_tl.count("Look at this comic"), 1)
            self.assertEqual(quote_only_tl.count("@artist_jp"), 1)
            self.assertIn(
                "> -# ↳ 💬 @artist_jp\n> *新作です*\n> 🌐\n> *It is a new work*",
                quote_only_tl,
            )

            spoiler_tl, _ = format_post_header(
                author="MainUser (@main)",
                body="メインの投稿",
                url="https://x.com/main/status/2",
                translation="Main English translation",
                ref_author="lizkimtweets",
                ref_body="引用元テキスト",
                ref_translation="Quoted English translation",
                is_spoiler=True,
            )
            self.assertIn(
                "メインの投稿\n🌐\nMain English translation\n\n"
                "↳ 💬 @lizkimtweets\n*引用元テキスト*\n🌐\n*Quoted English translation*",
                spoiler_tl,
            )

    def test_help_embeds_cover_new_features(self):
        for mode in ("happy", "blunt"):
            media_embed = build_help_embed("media", mode)
            media_text = "\n".join(
                f"{f.name}\n{f.value}" for f in media_embed.fields
            )
            for expected in ("!https://", "<https://", "/autoembed", "/embed", "Embed Media", "@Caim-kun"):
                self.assertIn(expected, media_text, f"media/{mode} missing {expected}")

            admin_embed = build_help_embed("admin", mode)
            admin_text = "\n".join(
                f"{f.name}\n{f.value}" for f in admin_embed.fields
            )
            for expected in ("/captions", "!captions", "/serverembed", "!serverembed", "/ignore", "above", "below", "force_on", "force_off"):
                self.assertIn(expected, admin_text, f"admin/{mode} missing {expected}")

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
            self.assertEqual(len(CAIM_DIALOGUE[mode]["on_demand"]), 3, f"media/{mode}/on_demand")
            for event, lines in SONG_DIALOGUE[mode].items():
                self.assertEqual(len(lines), 3, f"song/{mode}/{event}")
        self.assertIn(
            "Sigh. . . you want me to embed that for you? What, did I really fail the first time? Whatever. . . here you go (눈ヘ눈)",
            CAIM_DIALOGUE["blunt"]["on_demand"],
        )
        for cog_name, modes in DIALOGUE_POOLS.items():
            self.assertIn("happy", modes, cog_name)
            self.assertIn("blunt", modes, cog_name)
            self.assertEqual(set(modes["happy"].keys()), set(modes["blunt"].keys()))

    def test_embed_prefs_embed_dual_modes(self):
        user = SimpleNamespace(display_name="Tester")
        happy_embed = build_embed_prefs_embed(user, {}, 1001, mode="happy")
        blunt_embed = build_embed_prefs_embed(user, {}, 1001, mode="blunt")
        self.assertNotEqual(happy_embed.description, blunt_embed.description)
        self.assertNotEqual(happy_embed.footer.text, blunt_embed.footer.text)
        for emb in (happy_embed, blunt_embed):
            self.assertIn("/embed", emb.description)
            self.assertIn("!https://...", emb.description)
            self.assertIn("@Caim-kun", emb.description)

        force_on_embed = build_embed_prefs_embed(
            user, {}, 1001, mode="happy", server_policy="force_on"
        )
        self.assertTrue(
            any("force_on" in f.name for f in force_on_embed.fields)
        )
        force_off_embed = build_embed_prefs_embed(
            user, {}, 1001, mode="blunt", server_policy="force_off"
        )
        self.assertTrue(
            any("force_off" in f.name for f in force_off_embed.fields)
        )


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

    def test_user_prefs_persistence_and_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            prefs_file = Path(tmp) / "user_prefs.json"
            prefs = load_user_prefs(prefs_file)
            self.assertEqual(prefs, {})
            # Default ON for all users and platforms
            self.assertTrue(is_user_platform_enabled(prefs, 1001, "twitter"))
            self.assertTrue(is_user_platform_enabled(prefs, 1001, "instagram"))

            # Disable twitter only for user 1001
            set_user_platform_enabled(prefs, 1001, "twitter", False, path=prefs_file)
            self.assertFalse(is_user_platform_enabled(prefs, 1001, "twitter"))
            self.assertTrue(is_user_platform_enabled(prefs, 1001, "instagram"))
            self.assertTrue(is_user_platform_enabled(prefs, 2002, "twitter"))

            # Reload and verify unknown keys in JSON are safely ignored
            raw = json.loads(prefs_file.read_text(encoding="utf-8"))
            raw["1001"]["disabled_platforms"].append("legacy_unknown_platform")
            prefs_file.write_text(json.dumps(raw), encoding="utf-8")

            reloaded = load_user_prefs(prefs_file)
            self.assertEqual(reloaded, {1001: {"twitter"}})

            # Re-enabling drops empty user entry from JSON
            set_user_platform_enabled(reloaded, 1001, "twitter", True, path=prefs_file)
            self.assertTrue(is_user_platform_enabled(reloaded, 1001, "twitter"))
            self.assertEqual(json.loads(prefs_file.read_text(encoding="utf-8")), {})

            with self.assertRaises(ValueError):
                set_user_platform_enabled(reloaded, 1001, "nonexistent", False, path=prefs_file)

    def test_guild_settings_caption_position(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings_file = Path(tmp) / "guild_settings.json"
            settings = load_guild_settings(settings_file)
            self.assertEqual(settings, {})
            self.assertEqual(get_guild_caption_position(settings, None), "below")
            self.assertEqual(get_guild_caption_position(settings, 42), "below")

            set_guild_caption_position(settings, 42, "above", path=settings_file)
            reloaded = load_guild_settings(settings_file)
            self.assertEqual(get_guild_caption_position(reloaded, 42), "above")
            self.assertEqual(get_guild_caption_position(reloaded, 99), "below")
            self.assertEqual(get_guild_caption_position(reloaded, None), "below")

            save_guild_settings({42: {"caption_position": "below"}}, path=settings_file)
            self.assertEqual(
                get_guild_caption_position(load_guild_settings(settings_file), 42),
                "below",
            )

            with self.assertRaises(ValueError):
                set_guild_caption_position(reloaded, 42, "sideways", path=settings_file)

    def test_guild_settings_autoembed_policy_coexists_with_caption_position(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings_file = Path(tmp) / "guild_settings.json"
            settings = load_guild_settings(settings_file)
            self.assertEqual(get_guild_autoembed_policy(settings, None), "respect")
            self.assertEqual(get_guild_autoembed_policy(settings, 42), "respect")

            set_guild_caption_position(settings, 42, "above", path=settings_file)
            set_guild_autoembed_policy(settings, 42, "force_on", path=settings_file)
            reloaded = load_guild_settings(settings_file)
            self.assertEqual(get_guild_caption_position(reloaded, 42), "above")
            self.assertEqual(get_guild_autoembed_policy(reloaded, 42), "force_on")

            set_guild_caption_position(reloaded, 42, "below", path=settings_file)
            reloaded2 = load_guild_settings(settings_file)
            self.assertEqual(get_guild_caption_position(reloaded2, 42), "below")
            self.assertEqual(get_guild_autoembed_policy(reloaded2, 42), "force_on")

            with self.assertRaises(ValueError):
                set_guild_autoembed_policy(reloaded2, 42, "maybe", path=settings_file)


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

    async def test_delete_waits_for_inflight_watchdog_reply_and_deletes_it(self):
        reply_entered = asyncio.Event()
        release_reply = asyncio.Event()
        reply_completed = False

        reply_msg = MagicMock()
        reply_msg.id = 556
        reply_msg.channel.id = 777
        reply_msg.delete = AsyncMock()

        async def inflight_reply(*args, **kwargs):
            nonlocal reply_completed
            reply_entered.set()
            await release_reply.wait()
            reply_completed = True
            return reply_msg

        source_msg = MagicMock()
        source_msg.id = 112
        source_msg.reply = AsyncMock(side_effect=inflight_reply)

        tracker = StatusTracker(source_msg)
        watchdog_task = asyncio.create_task(
            tracker.update("⏳ Still working...", force=True, from_watchdog=True)
        )
        tracker._watchdog_task = watchdog_task

        await reply_entered.wait()
        delete_task = asyncio.create_task(tracker.delete())
        await asyncio.sleep(0.01)
        self.assertFalse(delete_task.done())
        self.assertFalse(watchdog_task.cancelled())

        release_reply.set()
        await asyncio.gather(watchdog_task, delete_task)

        self.assertTrue(reply_completed)
        reply_msg.delete.assert_awaited_once()
        self.assertIsNone(tracker.msg)

        # Subsequent watchdog updates after delete() must be no-ops
        source_msg.reply.reset_mock()
        await tracker.update("⏳ Too late...", force=True, from_watchdog=True)
        source_msg.reply.assert_not_awaited()


class TestTranslationPipeline(unittest.IsolatedAsyncioTestCase):
    async def test_fetch_twitter_post_en_grok_translation_and_quote(self):
        requested_urls: list[str] = []
        payload = {
            "tweet": {
                "text": "新作イラストです！ https://t.co/abc123",
                "lang": "ja",
                "author": {"name": "Artist", "screen_name": "artist_jp"},
                "translation": {
                    "text": "It is a new illustration! https://t.co/abc123",
                    "source_lang": "ja",
                    "target_lang": "en",
                    "provider": "grok",
                },
                "quote": {
                    "text": "お題はこちら",
                    "lang": "ja",
                    "author": {"name": "Prompt", "screen_name": "prompt_jp"},
                    "translation": {
                        "text": "Here is the prompt",
                        "source_lang": "ja",
                        "target_lang": "en",
                        "provider": "grok",
                    },
                },
                "media": {"photos": [{"url": "https://pbs.twimg.com/media/abc.jpg"}]},
            }
        }

        session = MagicMock()
        session.get = MagicMock(
            side_effect=lambda u, **kw: requested_urls.append(u) or _FakeResponse(200, payload)
        )

        post = await fetch_twitter_post("https://x.com/artist_jp/status/12345", session)
        self.assertTrue(post.ok)
        self.assertEqual(
            requested_urls, ["https://api.fxtwitter.com/artist_jp/status/12345/en"]
        )
        self.assertEqual(post.author, "Artist (@artist_jp)")
        self.assertEqual(post.lang, "ja")
        self.assertEqual(post.translation, "It is a new illustration!")
        self.assertEqual(post.ref_author, "prompt_jp")
        self.assertEqual(post.ref_lang, "ja")
        self.assertEqual(post.ref_translation, "Here is the prompt")
        self.assertEqual(
            post.media_entries, [(["https://pbs.twimg.com/media/abc.jpg"], {})]
        )

    async def test_fetch_twitter_post_ignores_english_source_and_falls_back_on_error(self):
        requested_urls: list[str] = []

        def fake_get(url, **kw):
            requested_urls.append(url)
            if "/status/999" in url:
                return _FakeResponse(
                    200,
                    {
                        "tweet": {
                            "text": "Parent JP",
                            "lang": "ja",
                            "author": {"screen_name": "parent_user"},
                            "translation": {
                                "text": "Parent EN",
                                "source_lang": "ja",
                            },
                        }
                    },
                )
            if url.endswith("/en"):
                return _FakeResponse(404, None)
            return _FakeResponse(
                200,
                {
                    "tweet": {
                        "text": "Already English post",
                        "lang": "en",
                        "author": {"name": "Eng", "screen_name": "eng_user"},
                        "translation": {
                            "text": "Already English post",
                            "source_lang": "en",
                        },
                        "replying_to_status": "999",
                    }
                },
            )

        session = MagicMock()
        session.get = MagicMock(side_effect=fake_get)

        post = await fetch_twitter_post("https://x.com/i/status/12345", session)
        self.assertTrue(post.ok)
        self.assertEqual(
            requested_urls,
            [
                "https://api.fxtwitter.com/status/12345/en",
                "https://api.fxtwitter.com/status/12345",
                "https://api.fxtwitter.com/status/999/en",
            ],
        )
        self.assertIsNone(post.translation)
        self.assertEqual(post.ref_author, "parent_user")
        self.assertEqual(post.ref_translation, "Parent EN")

        # 6-tuple compatibility for cogs/sauce.py
        requested_urls.clear()
        details = await fetch_twitter_details("https://x.com/eng_user/status/12345", session)
        self.assertEqual(len(details), 6)
        author, body, ref_author, ref_body, media_entries, ok = details
        self.assertTrue(ok)
        self.assertEqual(author, "Eng (@eng_user)")
        self.assertEqual(body, "Already English post")
        self.assertEqual(ref_author, "parent_user")
        self.assertEqual(ref_body, "Parent JP")
        self.assertEqual(media_entries, [])
        self.assertEqual(requested_urls[0], "https://api.fxtwitter.com/status/12345")

    async def test_resolve_english_translation_prefers_fxtwitter_and_falls_back_to_google(self):
        session = MagicMock()
        session.post = MagicMock(
            return_value=_FakeResponse(
                200, [[["Google fallback translation", "元の文"]], None, "ja"]
            )
        )

        # Prefers FxTwitter translation without hitting Google Translate
        preferred = await resolve_english_translation(
            "元の文",
            session,
            preferred_translation="Grok translation here",
            source_lang="ja",
        )
        self.assertEqual(preferred, "Grok translation here")
        session.post.assert_not_called()

        # English source skips Google Translate
        english_none = await resolve_english_translation(
            "I am drawing this character today!",
            session,
            preferred_translation=None,
            source_lang="en",
        )
        self.assertIsNone(english_none)
        session.post.assert_not_called()

        # Missing preferred translation falls back to Google Translate
        fallback = await resolve_english_translation(
            "元の文",
            session,
            preferred_translation=None,
            source_lang="ja",
        )
        self.assertEqual(fallback, "Google fallback translation")
        session.post.assert_called_once()


class TestMediaCogAndBotIntegration(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp_dir.name)
        self.bot = MagicMock(spec=commands.Bot)
        self.bot.user = SimpleNamespace(id=999999, name="Caim-kun")
        self.bot.tree = MagicMock()
        self.bot.is_owner = AsyncMock(return_value=False)
        self.bot.get_context = AsyncMock(return_value=SimpleNamespace(valid=False))
        self.bot.http_session = None
        self.bot.wait_until_ready = lambda: asyncio.Event().wait()

        with (
            patch("cogs.media.load_ignored_channels", return_value=set()),
            patch("cogs.media.load_user_prefs", return_value={}),
            patch("cogs.media.load_guild_settings", return_value={}),
            patch("cogs.media.load_json_file", return_value={}),
            patch("cogs.media.GDL_CONFIG_FILE", self.tmp_path / "gdl.json"),
        ):
            self.cog = MediaCog(self.bot)

        self.cog.user_prefs_file = self.tmp_path / "user_prefs.json"
        self.cog.guild_settings_file = self.tmp_path / "guild_settings.json"
        self.cog.maintenance_file = self.tmp_path / "maintenance.json"
        self.cog.ignored_channels_file = self.tmp_path / "ignored.json"
        self.cog.cookies_file = self.tmp_path / "cookies.txt"
        self.cog.gdl_config = self.tmp_path / "gdl.json"
        self.cog._is_supported_normalized_url = MagicMock(return_value=True)

    async def asyncTearDown(self):
        await self.cog.cog_unload()
        self._tmp_dir.cleanup()

    def _make_message(
        self,
        content: str,
        *,
        author_id: int = 1001,
        msg_id: int = 5001,
        channel_id: int = 3001,
        guild_id: int | None = 4001,
        reference=None,
        mentions=(),
    ) -> MagicMock:
        msg = MagicMock(spec=discord.Message)
        msg.id = msg_id
        msg.content = content
        msg.author = SimpleNamespace(
            id=author_id, bot=False, display_name=f"User{author_id}"
        )
        msg.channel = MagicMock()
        msg.channel.id = channel_id
        msg.channel.send = AsyncMock(side_effect=lambda *a, **kw: SimpleNamespace(id=777, channel=msg.channel))
        msg.guild = (
            SimpleNamespace(id=guild_id, filesize_limit=8 * 1024 * 1024)
            if guild_id is not None
            else None
        )
        msg.reference = reference
        msg.mentions = list(mentions)
        msg.reply = AsyncMock(side_effect=lambda *a, **kw: SimpleNamespace(id=778, channel=msg.channel))
        msg.edit = AsyncMock()
        msg.add_reaction = AsyncMock()
        msg.remove_reaction = AsyncMock()
        return msg

    async def test_extract_matching_urls_user_prefs_and_fixers(self):
        set_user_platform_enabled(
            self.cog.user_prefs, 1001, "twitter", False, path=self.cog.user_prefs_file
        )
        content = (
            "https://fixupx.com/a/status/1 "
            "https://ddinstagram.com/p/ABC/ "
            "!https://vxtwitter.com/b/status/2"
        )

        # Backwards-compatible 1-arg call includes enabled/all non-skipped URLs
        self.assertEqual(
            self.cog.extract_matching_urls(content),
            [
                ("https://x.com/a/status/1", False),
                ("https://www.instagram.com/p/ABC/", False),
            ],
        )
        # User 1001 has twitter OFF, instagram ON
        self.assertEqual(
            self.cog.extract_matching_urls(content, user_id=1001),
            [("https://www.instagram.com/p/ABC/", False)],
        )
        # User 2002 still has twitter ON (already-fixed fixupx processed normally)
        self.assertEqual(
            self.cog.extract_matching_urls(content, user_id=2002),
            [
                ("https://x.com/a/status/1", False),
                ("https://www.instagram.com/p/ABC/", False),
            ],
        )
        # On-demand bypass ignores OFF preference while still honoring !url skip
        self.assertEqual(
            self.cog.extract_matching_urls(content, user_id=1001, bypass_user_prefs=True),
            [
                ("https://x.com/a/status/1", False),
                ("https://www.instagram.com/p/ABC/", False),
            ],
        )

    async def test_on_message_and_edit_auto_vs_on_demand_and_skip(self):
        set_user_platform_enabled(
            self.cog.user_prefs, 1001, "twitter", False, path=self.cog.user_prefs_file
        )
        self.cog.handle_url = AsyncMock(return_value="ok")

        # 1. Auto-embed gated OFF for user 1001 -> untouched
        off_msg = self._make_message("https://x.com/a/status/1", author_id=1001)
        await self.cog.on_message(off_msg)
        self.cog.handle_url.assert_not_awaited()
        off_msg.edit.assert_not_awaited()

        # 2. !https://... skip syntax -> untouched even when platform is ON
        skip_msg = self._make_message("!https://fxtwitter.com/a/status/1", author_id=2002)
        await self.cog.on_message(skip_msg)
        self.cog.handle_url.assert_not_awaited()
        skip_msg.edit.assert_not_awaited()

        # 3. @Caim-kun ping with link bypasses user 1001's OFF toggle (and sends immediate ack line, not greet)
        ping_msg = self._make_message(
            "<@999999> https://fixupx.com/a/status/2",
            author_id=1001,
            mentions=[self.bot.user],
        )
        await self.cog.on_message(ping_msg)
        self.cog.handle_url.assert_awaited_once()
        args, kwargs = self.cog.handle_url.await_args
        self.assertEqual(args, (ping_msg, "https://x.com/a/status/2", False))
        self.assertIsNone(kwargs["delete_user_id"])
        self.assertIn(kwargs["mode"], ("happy", "blunt"))
        self.assertTrue(kwargs["ack_line"])
        ping_msg.reply.assert_not_awaited()

        # 4. Replying to Caim-kun with link bypasses user 1001's OFF toggle (via resolved discord.Message)
        self.cog.handle_url.reset_mock()
        resolved_bot_msg = MagicMock(spec=discord.Message)
        resolved_bot_msg.author = SimpleNamespace(id=999999)
        bot_ref = SimpleNamespace(resolved=resolved_bot_msg, message_id=888)
        reply_bot_msg = self._make_message(
            "https://x.com/a/status/3", author_id=1001, reference=bot_ref
        )
        await self.cog.on_message(reply_bot_msg)
        self.cog.handle_url.assert_awaited_once()
        args, kwargs = self.cog.handle_url.await_args
        self.assertEqual(args, (reply_bot_msg, "https://x.com/a/status/3", False))
        self.assertIsNone(kwargs["delete_user_id"])
        self.assertIn(kwargs["mode"], ("happy", "blunt"))
        self.assertTrue(kwargs["ack_line"])

        # 5. Ping replying to another user's link passes delete_user_id=requester (via fetch_message fallback)
        self.cog.handle_url.reset_mock()
        other_msg = self._make_message(
            "https://x.com/other/status/4", author_id=2002, msg_id=6001
        )
        ping_ref = SimpleNamespace(resolved=None, message_id=6001)
        ping_reply_msg = self._make_message(
            "<@999999>",
            author_id=1001,
            reference=ping_ref,
            mentions=[self.bot.user],
        )
        ping_reply_msg.channel.fetch_message = AsyncMock(return_value=other_msg)
        await self.cog.on_message(ping_reply_msg)
        self.cog.handle_url.assert_awaited_once()
        args, kwargs = self.cog.handle_url.await_args
        self.assertEqual(args, (other_msg, "https://x.com/other/status/4", False))
        self.assertEqual(kwargs["delete_user_id"], 1001)
        self.assertIn(kwargs["mode"], ("happy", "blunt"))
        self.assertTrue(kwargs["ack_line"])
        ping_reply_msg.reply.assert_not_awaited()

        # 6. on_message_edit: respects OFF toggle, embeds when pinged or when '!' removed
        self.cog.handle_url.reset_mock()
        b_off = self._make_message("hello", author_id=1001)
        a_off = self._make_message("hello https://x.com/a/status/5", author_id=1001)
        await self.cog.on_message_edit(b_off, a_off)
        self.cog.handle_url.assert_not_awaited()

        b_skip = self._make_message("!https://x.com/a/status/6", author_id=2002)
        a_unskip = self._make_message("https://x.com/a/status/6", author_id=2002)
        await self.cog.on_message_edit(b_skip, a_unskip)
        self.cog.handle_url.assert_awaited_once_with(
            a_unskip, "https://x.com/a/status/6", False, delete_user_id=None
        )

    async def test_embed_command_and_context_menu_override_prefs_and_ignore(self):
        set_user_platform_enabled(
            self.cog.user_prefs, 1001, "twitter", False, path=self.cog.user_prefs_file
        )
        self.cog.ignored_channels.add(3001)
        self.cog.handle_url = AsyncMock(return_value="ok")

        # Slash /embed in an /ignore'd channel with twitter OFF
        slash_ctx = MagicMock()
        slash_ctx.interaction = MagicMock()
        slash_ctx.author = SimpleNamespace(id=1001, display_name="User1001")
        slash_ctx.channel = SimpleNamespace(id=3001)
        slash_ctx.message = self._make_message("", author_id=1001, channel_id=3001)
        slash_ctx.defer = AsyncMock()
        slash_ctx.send = AsyncMock()
        slash_ctx.reply = AsyncMock()

        await self.cog.embed_command.callback(
            self.cog, slash_ctx, url="https://fixupx.com/a/status/10", spoiler=True
        )
        slash_ctx.defer.assert_awaited_once_with(ephemeral=True)
        self.cog.handle_url.assert_awaited_once_with(
            slash_ctx.message,
            "https://x.com/a/status/10",
            True,
            synthetic_source=True,
            delete_user_id=1001,
        )
        slash_ctx.send.assert_awaited_once()
        self.assertTrue(slash_ctx.send.await_args.kwargs.get("ephemeral"))

        # Prefix !embed replying to another message in an /ignore'd channel
        self.cog.handle_url.reset_mock()
        ref_msg = self._make_message("https://x.com/a/status/11", author_id=2002, msg_id=6010)
        prefix_ctx = MagicMock()
        prefix_ctx.interaction = None
        prefix_ctx.author = SimpleNamespace(id=1001, display_name="User1001")
        prefix_ctx.channel = SimpleNamespace(id=3001)
        prefix_ctx.message = self._make_message(
            "!embed",
            author_id=1001,
            channel_id=3001,
            reference=SimpleNamespace(resolved=ref_msg, message_id=6010),
        )
        await self.cog.embed_command.callback(self.cog, prefix_ctx, url=None, spoiler=False)
        self.cog.handle_url.assert_awaited_once_with(
            prefix_ctx.message,
            "https://x.com/a/status/11",
            False,
            synthetic_source=False,
        )

        # Context menu "Embed Media" on a message in /ignore'd channel with twitter OFF
        self.cog.handle_url.reset_mock()
        target_msg = self._make_message(
            "https://x.com/a/status/12", author_id=1001, channel_id=3001
        )
        interaction = MagicMock()
        interaction.user = SimpleNamespace(id=1001, display_name="User1001")
        interaction.response.defer = AsyncMock()
        interaction.followup.send = AsyncMock()
        await self.cog.embed_media_context(interaction, target_msg)
        interaction.response.defer.assert_awaited_once_with(ephemeral=True)
        self.cog.handle_url.assert_awaited_once_with(
            target_msg,
            "https://x.com/a/status/12",
            False,
            synthetic_source=False,
            delete_user_id=1001,
        )
        interaction.followup.send.assert_awaited_once()
        self.assertTrue(interaction.followup.send.await_args.kwargs.get("ephemeral"))

    async def test_next_on_demand_cycles_without_repeat_and_acks_immediately(self):
        # Cycle through 2 full bags (12 picks) and confirm each bag hits all 6 lines with no back-to-back repeats
        picks = [self.cog.next_on_demand("Alice") for _ in range(12)]
        self.assertEqual(len(set(picks[:6])), 6)
        self.assertEqual(len(set(picks[6:])), 6)
        for prev, curr in zip(picks, picks[1:]):
            self.assertNotEqual(prev, curr)

        # Confirm handle_url immediately replies with the ⏳ ack line before downloading finishes
        msg = self._make_message("https://x.com/artist/status/99", author_id=1001, msg_id=5201)
        ack_msg = MagicMock()
        ack_msg.id = 8888
        ack_msg.channel = msg.channel
        ack_msg.edit = AsyncMock()
        ack_msg.delete = AsyncMock()
        msg.reply = AsyncMock(return_value=ack_msg)

        with (
            patch("cogs.media.validate_public_url", AsyncMock(return_value=True)),
            patch(
                "cogs.media.fetch_twitter_post",
                AsyncMock(side_effect=RuntimeError("boom")),
            ),
            patch.object(
                self.cog,
                "resolve_gallery_dl",
                AsyncMock(return_value=([], None, None)),
            ),
        ):
            await self.cog.handle_url(
                msg,
                "https://x.com/artist/status/99",
                False,
                ack_line="On it, Alice!",
                mode="happy",
            )

        msg.reply.assert_awaited_once_with("⏳ On it, Alice!", mention_author=False)

    async def test_handle_url_caption_position_and_upload_limit_invariant(self):
        # Bot Upload Limit invariant: ~20 MB independent of unboosted 8 MB guild limit
        self.assertEqual(DEFAULT_DM_UPLOAD_LIMIT, 19.8 * 1024 * 1024)

        async def run_handle(
            files_spec: list[tuple[str, int]],
            *,
            caption_pos: str,
            synthetic: bool = False,
            msg_id: int = 5100,
        ):
            guild_id = 4001
            self.cog.guild_settings = {guild_id: {"caption_position": caption_pos}}
            sent_calls: list[dict] = []
            next_id = [8000]

            async def fake_send(*args, **kwargs):
                next_id[0] += 1
                files_arg = kwargs.get("files") or []
                for f in files_arg:
                    f.close()
                sent_calls.append(
                    {
                        "content": kwargs.get("content"),
                        "file_count": len(files_arg),
                        "all_discord_files": all(isinstance(f, discord.File) for f in files_arg),
                        "view": kwargs.get("view"),
                        "suppress_embeds": kwargs.get("suppress_embeds"),
                        "id": next_id[0],
                    }
                )
                return SimpleNamespace(id=next_id[0], channel=msg.channel)

            msg = self._make_message(
                "https://x.com/artist/status/1", msg_id=msg_id, guild_id=guild_id
            )
            msg.channel.send = AsyncMock(side_effect=fake_send)

            def fake_download(entries, target_dir, tracker):
                out = []
                for name, size in files_spec:
                    p = target_dir / name
                    with p.open("wb") as fp:
                        if size > 0:
                            fp.seek(size - 1)
                            fp.write(b"\0")
                    out.append(p)
                return out

            post = SimpleNamespace(
                author="Artist (@artist)",
                body="Caption text",
                translation=None,
                lang="en",
                ref_author=None,
                ref_body=None,
                ref_translation=None,
                ref_lang=None,
                media_entries=[(["https://pbs.twimg.com/media/1.mp4"], {})],
                ok=True,
            )

            with (
                patch("cogs.media.validate_public_url", AsyncMock(return_value=True)),
                patch("cogs.media.fetch_twitter_post", AsyncMock(return_value=post)),
                patch.object(
                    self.cog,
                    "resolve_gallery_dl",
                    AsyncMock(return_value=([(["https://pbs.twimg.com/media/1.mp4"], {})], None, None)),
                ),
                patch.object(
                    self.cog,
                    "parallel_download_urls",
                    AsyncMock(side_effect=fake_download),
                ),
                patch("cogs.media.resolve_english_translation", AsyncMock(return_value=None)),
            ):
                status = await self.cog.handle_url(
                    msg,
                    "https://x.com/artist/status/1",
                    False,
                    synthetic_source=synthetic,
                )
            return status, msg, sent_calls

        # 1. Unboosted 8 MB guild still uploads a 12 MB video (proves max(guild.filesize_limit, DEFAULT_DM_UPLOAD_LIMIT))
        status_below, msg_below, calls_below = await run_handle(
            [("clip.mp4", 12 * 1024 * 1024)], caption_pos="below", msg_id=5101
        )
        self.assertEqual(status_below, "ok")
        self.assertEqual(len(calls_below), 2)
        self.assertIsNone(calls_below[0]["content"])
        self.assertEqual(calls_below[0]["file_count"], 1)
        self.assertTrue(calls_below[0]["all_discord_files"])
        self.assertIn("Caption text", calls_below[1]["content"])
        self.assertIsNotNone(calls_below[1]["view"])
        msg_below.edit.assert_awaited_once_with(suppress=True)

        # 2. "above" single-batch + synthetic_source=True: ONE combined message + skips reactions/edit/record
        status_above_1, msg_above_1, calls_above_1 = await run_handle(
            [("clip.mp4", 1024)], caption_pos="above", synthetic=True, msg_id=5102
        )
        self.assertEqual(status_above_1, "ok")
        self.assertEqual(len(calls_above_1), 1)
        self.assertIn("Caption text", calls_above_1[0]["content"])
        self.assertEqual(calls_above_1[0]["file_count"], 1)
        self.assertTrue(calls_above_1[0]["all_discord_files"])
        self.assertIsNotNone(calls_above_1[0]["view"])
        msg_above_1.add_reaction.assert_not_awaited()
        msg_above_1.remove_reaction.assert_not_awaited()
        msg_above_1.edit.assert_not_awaited()
        self.assertEqual(self.cog.get_uploaded_message_ids(msg_above_1.id), [])

        # 3. "above" multi-batch (11 files -> 10 + 1): header on batch 1, view with batch 1 ID on final batch
        eleven_files = [(f"{i:02d}.mp4", 1024) for i in range(11)]
        with patch.object(
            self.cog,
            "prompt_large_upload",
            AsyncMock(return_value=(True, MagicMock(edit=AsyncMock(), delete=AsyncMock()))),
        ):
            status_above_multi, _, calls_above_multi = await run_handle(
                eleven_files, caption_pos="above", msg_id=5103
            )
        self.assertEqual(status_above_multi, "ok")
        self.assertEqual(len(calls_above_multi), 2)
        self.assertIn("Caption text", calls_above_multi[0]["content"])
        self.assertEqual(calls_above_multi[0]["file_count"], 10)
        self.assertIsNone(calls_above_multi[0]["view"])
        self.assertIsNone(calls_above_multi[1]["content"])
        self.assertEqual(calls_above_multi[1]["file_count"], 1)
        self.assertIsNotNone(calls_above_multi[1]["view"])
        delete_btn = [
            c for c in calls_above_multi[1]["view"].children if getattr(c, "custom_id", None)
        ][0]
        self.assertTrue(delete_btn.custom_id.endswith(f":{_to_b36(calls_above_multi[0]['id'])}"))

    async def test_admin_captions_command_and_bot_command_error(self):
        # /captions command toggles and syncs to MediaCog.guild_settings
        admin_cog = AdminCog(self.bot)
        self.bot.get_cog = MagicMock(return_value=self.cog)
        ctx = MagicMock()
        ctx.guild = SimpleNamespace(id=4001)
        ctx.author = SimpleNamespace(
            id=5555, guild_permissions=SimpleNamespace(manage_guild=True)
        )
        ctx.reply = AsyncMock()

        settings_file = self.tmp_path / "admin_guild_settings.json"
        with (
            patch(
                "cogs.admin.load_guild_settings",
                side_effect=lambda: load_guild_settings(settings_file),
            ),
            patch(
                "cogs.admin.set_guild_caption_position",
                side_effect=lambda s, gid, pos: set_guild_caption_position(
                    s, gid, pos, path=settings_file
                ),
            ),
        ):
            await admin_cog.toggle_captions.callback(admin_cog, ctx, position=None)
            self.assertEqual(get_guild_caption_position(self.cog.guild_settings, 4001), "above")
            await admin_cog.toggle_captions.callback(admin_cog, ctx, position=None)
            self.assertEqual(get_guild_caption_position(self.cog.guild_settings, 4001), "below")
            await admin_cog.toggle_captions.callback(admin_cog, ctx, position="above")
            self.assertEqual(get_guild_caption_position(self.cog.guild_settings, 4001), "above")

        # PersonalBot.on_command_error ignores CommandNotFound for !https://... and delegates others
        pbot = PersonalBot()
        with patch.object(commands.Bot, "on_command_error", AsyncMock()) as super_err:
            url_ctx = MagicMock()
            url_ctx.invoked_with = "https://x.com/a/status/1"
            await pbot.on_command_error(url_ctx, commands.CommandNotFound())
            super_err.assert_not_awaited()

            http_ctx = MagicMock()
            http_ctx.invoked_with = "http://x.com/a/status/1"
            await pbot.on_command_error(http_ctx, commands.CommandNotFound())
            super_err.assert_not_awaited()

            other_ctx = MagicMock()
            other_ctx.invoked_with = "unknowncmd"
            other_err = commands.CommandNotFound()
            await pbot.on_command_error(other_ctx, other_err)
            super_err.assert_awaited_once_with(other_ctx, other_err)

    async def test_serverembed_command_and_enforcement(self):
        admin_cog = AdminCog(self.bot)
        self.bot.get_cog = MagicMock(return_value=self.cog)
        settings_file = self.tmp_path / "server_policy_settings.json"

        # Non-admin rejected
        non_admin_ctx = MagicMock()
        non_admin_ctx.guild = SimpleNamespace(id=4001)
        non_admin_ctx.author = SimpleNamespace(
            id=1111, guild_permissions=SimpleNamespace(manage_guild=False)
        )
        non_admin_ctx.reply = AsyncMock()
        await admin_cog.server_autoembed_policy.callback(
            admin_cog, non_admin_ctx, policy="force_on"
        )
        self.assertIn("Manage Server", non_admin_ctx.reply.await_args.args[0])

        # Admin sets policies & syncs to MediaCog.guild_settings
        admin_ctx = MagicMock()
        admin_ctx.guild = SimpleNamespace(id=4001)
        admin_ctx.author = SimpleNamespace(
            id=5555, guild_permissions=SimpleNamespace(manage_guild=True)
        )
        admin_ctx.reply = AsyncMock()

        with (
            patch(
                "cogs.admin.load_guild_settings",
                side_effect=lambda: load_guild_settings(settings_file),
            ),
            patch(
                "cogs.admin.set_guild_autoembed_policy",
                side_effect=lambda s, gid, pol: set_guild_autoembed_policy(
                    s, gid, pol, path=settings_file
                ),
            ),
        ):
            # View current default policy
            await admin_cog.server_autoembed_policy.callback(
                admin_cog, admin_ctx, policy=None
            )
            self.assertIn("respect", admin_ctx.reply.await_args.args[0])

            # force_on overrides user 1001's OFF toggle (still honors !url skip)
            set_user_platform_enabled(
                self.cog.user_prefs, 1001, "twitter", False, path=self.cog.user_prefs_file
            )
            await admin_cog.server_autoembed_policy.callback(
                admin_cog, admin_ctx, policy="force_on"
            )
            self.assertEqual(get_guild_autoembed_policy(self.cog.guild_settings, 4001), "force_on")

            self.cog.handle_url = AsyncMock(return_value="ok")
            msg_off_user = self._make_message("https://x.com/a/status/10", author_id=1001, guild_id=4001)
            await self.cog.on_message(msg_off_user)
            self.cog.handle_url.assert_awaited_once()

            self.cog.handle_url.reset_mock()
            msg_skip = self._make_message("!https://x.com/a/status/11", author_id=1001, guild_id=4001)
            await self.cog.on_message(msg_skip)
            self.cog.handle_url.assert_not_awaited()

            # Edit under force_on also overrides user OFF toggle
            self.cog.handle_url.reset_mock()
            b_edit = self._make_message("hi", author_id=1001, guild_id=4001)
            a_edit = self._make_message("hi https://x.com/a/status/12", author_id=1001, guild_id=4001)
            await self.cog.on_message_edit(b_edit, a_edit)
            self.cog.handle_url.assert_awaited_once()

            # force_off pauses auto-embed even for user 2002 (default ON), while @Caim-kun ping still works
            await admin_cog.server_autoembed_policy.callback(
                admin_cog, admin_ctx, policy="force_off"
            )
            self.assertEqual(get_guild_autoembed_policy(self.cog.guild_settings, 4001), "force_off")

            self.cog.handle_url.reset_mock()
            msg_on_user = self._make_message("https://x.com/a/status/13", author_id=2002, guild_id=4001)
            await self.cog.on_message(msg_on_user)
            self.cog.handle_url.assert_not_awaited()

            # Edit under force_off does not auto-embed
            b_edit2 = self._make_message("hi", author_id=2002, guild_id=4001)
            a_edit2 = self._make_message("hi https://x.com/a/status/14", author_id=2002, guild_id=4001)
            await self.cog.on_message_edit(b_edit2, a_edit2)
            self.cog.handle_url.assert_not_awaited()

            # Pinging @Caim-kun still embeds on demand under force_off
            ping_msg = self._make_message(
                "<@999999> https://x.com/a/status/15",
                author_id=2002,
                guild_id=4001,
                mentions=[self.bot.user],
            )
            await self.cog.on_message(ping_msg)
            self.cog.handle_url.assert_awaited_once()

            # Reset to respect
            await admin_cog.server_autoembed_policy.callback(
                admin_cog, admin_ctx, policy="respect"
            )
            self.assertEqual(get_guild_autoembed_policy(self.cog.guild_settings, 4001), "respect")

    async def test_reply_to_bot_attachment_does_not_greet(self):
        def make_bot_ref(attachments=(), embeds=(), components=()):
            ref_msg = MagicMock(spec=discord.Message)
            ref_msg.author = SimpleNamespace(id=999999)
            ref_msg.attachments = list(attachments)
            ref_msg.embeds = list(embeds)
            ref_msg.components = list(components)
            return SimpleNamespace(resolved=ref_msg, message_id=9001)

        # 1. Replying to Caim's attachment (with Discord's automatic reply ping) -> NO greeting
        att_reply = self._make_message(
            "that's an adult man the fuck????",
            reference=make_bot_ref(attachments=[object()]),
            mentions=[self.bot.user],
        )
        await self.cog.on_message(att_reply)
        att_reply.reply.assert_not_awaited()

        # 2. Replying to Caim's caption/button message -> NO greeting
        btn_reply = self._make_message(
            "lol",
            reference=make_bot_ref(components=[object()]),
            mentions=[self.bot.user],
        )
        await self.cog.on_message(btn_reply)
        btn_reply.reply.assert_not_awaited()

        # 3. Replying to Caim's embed message -> NO greeting
        emb_reply = self._make_message(
            "nice",
            reference=make_bot_ref(embeds=[object()]),
            mentions=[self.bot.user],
        )
        await self.cog.on_message(emb_reply)
        emb_reply.reply.assert_not_awaited()

        # 4. Replying to a standalone text-only Caim message -> DOES greet
        self.cog.greet_cooldowns.clear()
        text_reply = self._make_message(
            "hi caim",
            reference=make_bot_ref(),
            mentions=[self.bot.user],
        )
        await self.cog.on_message(text_reply)
        text_reply.reply.assert_awaited_once()

        # 5. Explicitly typing <@999999> still greets even on a reply to an attachment
        self.cog.greet_cooldowns.clear()
        explicit_ping = self._make_message(
            "<@999999> hi",
            reference=make_bot_ref(attachments=[object()]),
            mentions=[self.bot.user],
        )
        await self.cog.on_message(explicit_ping)
        explicit_ping.reply.assert_awaited_once()


class _FakeByteStream:
    def __init__(self, payload: bytes):
        self._payload = payload

    async def iter_chunked(self, size: int):
        yield self._payload


class _FakeRedirectResponse:
    def __init__(
        self,
        status: int = 200,
        *,
        url: str = "",
        headers: dict | None = None,
        body: bytes = b"",
    ):
        self.status = status
        self.url = url
        self.headers = headers or {}
        self.content = _FakeByteStream(body)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class TestSSRFProtection(unittest.IsolatedAsyncioTestCase):
    def test_is_public_ip_and_is_safe_public_url_edge_cases(self):
        blocked_ips = (
            "127.0.0.1",
            "::1",
            "10.0.0.1",
            "172.16.0.1",
            "192.168.1.1",
            "169.254.169.254",
            "100.64.0.1",
            "::ffff:127.0.0.1",
            "::ffff:192.168.1.1",
        )
        for ip in blocked_ips:
            with self.subTest(blocked_ip=ip):
                self.assertFalse(is_public_ip(ip))

        allowed_ips = ("1.1.1.1", "2606:4700:4700::1111")
        for ip in allowed_ips:
            with self.subTest(allowed_ip=ip):
                self.assertTrue(is_public_ip(ip))

        blocked_urls = (
            "http://127.0.0.1/secret",
            "http://[::1]/secret",
            "http://[::ffff:127.0.0.1]/secret",
            "http://[::ffff:192.168.1.1]/cam.jpg",
            "http://100.64.0.1/internal",
            "http://router.home.arpa/",
            "http://nas.lan/",
            "https://x.com@127.0.0.1/",
        )
        for bad_url in blocked_urls:
            with self.subTest(blocked_url=bad_url):
                self.assertFalse(is_safe_public_url(bad_url))

        self.assertTrue(is_safe_public_url("https://x.com/user/status/1"))

    async def test_safe_request_blocks_redirect_to_localhost_before_dialing(self):
        calls: list[str] = []

        def fake_get(url, **kwargs):
            calls.append(url)
            self.assertFalse(kwargs.get("allow_redirects"))
            return _FakeRedirectResponse(
                302,
                url=url,
                headers={"Location": "http://127.0.0.1:8080/secret"},
            )

        session = MagicMock()
        session.get = MagicMock(side_effect=fake_get)

        async def fake_validate(url: str) -> bool:
            return url.startswith("https://public.example/")

        with patch("media.network.validate_public_url", side_effect=fake_validate):
            with self.assertRaises(SSRFBlockedError):
                async with safe_request(session, "GET", "https://public.example/go"):
                    pass

        self.assertEqual(calls, ["https://public.example/go"])

    async def test_safe_request_follows_public_redirect_and_strips_cross_host_auth(self):
        seen: list[dict] = []

        def fake_get(url, **kwargs):
            seen.append({"url": url, "headers": kwargs.get("headers"), "cookies": kwargs.get("cookies")})
            if url == "https://a.example/start":
                return _FakeRedirectResponse(
                    302,
                    url=url,
                    headers={"Location": "https://b.example/final"},
                )
            return _FakeRedirectResponse(200, url=url, body=b"ok")

        session = MagicMock()
        session.get = MagicMock(side_effect=fake_get)

        with patch("media.network.validate_public_url", AsyncMock(return_value=True)):
            async with safe_request(
                session,
                "GET",
                "https://a.example/start",
                headers={"Authorization": "Bearer secret", "Cookie": "sid=1", "Accept": "*/*"},
                cookies={"sid": "1"},
            ) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.url, "https://b.example/final")

        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[0]["cookies"], {"sid": "1"})
        self.assertIn("Authorization", seen[0]["headers"])
        self.assertIsNone(seen[1]["cookies"])
        self.assertEqual(seen[1]["headers"], {"Accept": "*/*"})

    async def test_safe_public_connector_blocks_literals_and_private_dns(self):
        connector = SafePublicTCPConnector()
        try:
            for literal in ("127.0.0.1", "::ffff:127.0.0.1"):
                with self.subTest(literal=literal):
                    with self.assertRaises(SSRFBlockedError):
                        await connector._resolve_host(literal, 80)

            private_dns = [{"hostname": "rebind.example", "host": "192.168.1.50", "port": 80, "family": 2, "proto": 6, "flags": 0}]
            with patch.object(connector._resolver, "resolve", AsyncMock(return_value=private_dns)):
                with self.assertRaises(SSRFBlockedError):
                    await connector._resolve_host("rebind.example", 80)
        finally:
            await connector.close()

    async def test_expand_short_urls_blocks_lan_redirect(self):
        calls: list[str] = []

        def fake_head(url, **kwargs):
            calls.append(url)
            return _FakeRedirectResponse(
                302,
                url=url,
                headers={"Location": "http://192.168.1.1/admin"},
            )

        session = MagicMock()
        session.head = MagicMock(side_effect=fake_head)

        async def fake_validate(url: str) -> bool:
            return url.startswith("https://bit.ly/")

        text = "check https://bit.ly/abc123"
        with patch("media.network.validate_public_url", side_effect=fake_validate):
            result = await expand_short_urls(text, session)

        self.assertEqual(result, text)
        self.assertEqual(calls, ["https://bit.ly/abc123"])

    async def test_fetch_og_image_blocks_redirect_and_private_meta_image(self):
        def redirect_get(url, **kwargs):
            return _FakeRedirectResponse(
                302,
                url=url,
                headers={"Location": "http://127.0.0.1/cam.jpg"},
            )

        async def only_public_example(url: str) -> bool:
            return url.startswith("https://public.example/")

        session = MagicMock()
        session.get = MagicMock(side_effect=redirect_get)
        with (
            patch("media.extractors.validate_public_url", side_effect=only_public_example),
            patch("media.network.validate_public_url", side_effect=only_public_example),
        ):
            self.assertIsNone(
                await fetch_og_image_from_url("https://public.example/page", session)
            )
        self.assertEqual(session.get.call_count, 1)

        html_body = b'<meta property="og:image" content="http://127.0.0.1/cam.jpg">'
        session.get = MagicMock(
            return_value=_FakeRedirectResponse(
                200,
                url="https://public.example/page",
                headers={"Content-Type": "text/html"},
                body=html_body,
            )
        )
        with (
            patch("media.extractors.validate_public_url", side_effect=only_public_example),
            patch("media.network.validate_public_url", side_effect=only_public_example),
        ):
            self.assertIsNone(
                await fetch_og_image_from_url("https://public.example/page", session)
            )

    def test_is_supported_normalized_url_blocks_directlink_and_private(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bot = MagicMock(spec=commands.Bot)
            bot.user = SimpleNamespace(id=999999, name="Caim-kun")
            bot.tree = MagicMock()
            bot.wait_until_ready = lambda: asyncio.Event().wait()

            with (
                patch("cogs.media.load_ignored_channels", return_value=set()),
                patch("cogs.media.load_user_prefs", return_value={}),
                patch("cogs.media.load_guild_settings", return_value={}),
                patch("cogs.media.load_json_file", return_value={}),
                patch("cogs.media.GDL_CONFIG_FILE", tmp_path / "gdl.json"),
                patch.object(MediaCog, "sync_fixers_task", MagicMock()),
            ):
                cog = MediaCog(bot)

            self.assertFalse(cog._is_supported_normalized_url("https://evil.example/cam.jpg"))
            self.assertFalse(cog._is_supported_normalized_url("http://192.168.1.50/cam.jpg"))
            self.assertTrue(cog._is_supported_normalized_url("https://x.com/a/status/1"))
            self.assertTrue(cog._is_supported_normalized_url("https://www.pixiv.net/artworks/123"))

    async def test_local_ssrf_proxy_blocks_private_connect_and_http(self):
        proxy = LocalSSRFProxy(port=0)
        await proxy.start()
        try:
            self.assertIsNotNone(proxy.port)
            for req in (
                b"CONNECT 127.0.0.1:80 HTTP/1.1\r\nHost: 127.0.0.1:80\r\n\r\n",
                b"GET http://192.168.1.1/admin HTTP/1.1\r\nHost: 192.168.1.1\r\n\r\n",
            ):
                with self.subTest(req=req.splitlines()[0]):
                    reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
                    writer.write(req)
                    await writer.drain()
                    status_line = await asyncio.wait_for(reader.readline(), timeout=5.0)
                    writer.close()
                    await writer.wait_closed()
                    self.assertIn(b"403 Forbidden", status_line)
        finally:
            await proxy.close()

    def test_ytdlp_safe_args_and_gdl_base_cmd(self):
        import yt_dlp

        opts = yt_dlp.parse_options(list(YTDLP_SAFE_ARGS))
        self.assertEqual(opts.ydl_opts.get("allowed_extractors"), ["default", "-generic"])

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bot = MagicMock(spec=commands.Bot)
            bot.user = SimpleNamespace(id=999999, name="Caim-kun")
            bot.tree = MagicMock()
            bot.wait_until_ready = lambda: asyncio.Event().wait()

            with (
                patch("cogs.media.load_ignored_channels", return_value=set()),
                patch("cogs.media.load_user_prefs", return_value={}),
                patch("cogs.media.load_guild_settings", return_value={}),
                patch("cogs.media.load_json_file", return_value={}),
                patch("cogs.media.GDL_CONFIG_FILE", tmp_path / "gdl.json"),
                patch.object(MediaCog, "sync_fixers_task", MagicMock()),
            ):
                cog = MediaCog(bot)

            cmd = cog._gdl_base_cmd("http://127.0.0.1:9999")
            self.assertIn("--blacklist", cmd)
            self.assertEqual(cmd[cmd.index("--blacklist") + 1], "directlink")
            self.assertIn("--proxy", cmd)
            self.assertEqual(cmd[cmd.index("--proxy") + 1], "http://127.0.0.1:9999")


if __name__ == "__main__":
    unittest.main()
