import tempfile
import unittest
from pathlib import Path

from media import urls, state


class UrlTests(unittest.TestCase):
    def test_normalization(self):
        cases = [
            ("https://fxtwitter.com/example/status/42/photo/1?s=20",
             "https://x.com/example/status/42"),
            ("https://www.bilibili.com/ja/video/BV123?p=2&share_id=test",
             "https://www.bilibili.com/video/BV123?p=2"),
            ("https://t.bilibili.com/123", "https://www.bilibili.com/opus/123"),
            ("https://notfxtwitter.com/example", "https://notfxtwitter.com/example"),
        ]
        for original, expected in cases:
            with self.subTest(original=original):
                self.assertEqual(urls.normalize_url(original), expected)
                self.assertEqual(urls.normalize_url(expected), expected)

    def test_tracking_preserves_repeated_blank_and_encoded_values(self):
        self.assertEqual(
            urls.strip_tracking_params(
                "https://example.test/?q=a%26b&UTM_Source=test&q=&FBCLID=x#part"
            ),
            "https://example.test/?q=a%26b&q=#part",
        )

    def test_allowlist_requires_domain_boundary(self):
        for host, query in [
            ("www.instagram.com", "img_index=2"),
            ("notinstagram.com", "img_index=2&extra=keep"),
        ]:
            with self.subTest(host=host):
                base = f"https://{host}/p/post"
                self.assertEqual(
                    urls.strip_tracking_params(base + "?img_index=2&extra=keep"),
                    base + "?" + query,
                )


class CookieTests(unittest.TestCase):
    def test_cookie_selection(self):
        rows = [
            "# Netscape HTTP Cookie File",
            "incomplete\trow",
            ".Example.test\tTRUE\t/\tTRUE\t0\tparent\tone",
            "api.example.test\tFALSE\t/\tTRUE\t0\tlocal\ttwo",
            "other.test\tFALSE\t/\tTRUE\t0\tforeign\tthree",
        ]
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "cookies.txt"
        path.write_text("\n".join(rows), encoding="utf-8")
        for host, expected in [
            ("API.EXAMPLE.TEST", {"parent": "one", "local": "two"}),
            ("example.test", {"parent": "one"}),
            ("notexample.test", {}),
        ]:
            with self.subTest(host=host):
                self.assertEqual(state.load_cookies_for_host(path, host), expected)

    def test_missing_cookie_file(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "missing"
        self.assertEqual(state.load_cookies_for_host(path, "example.test"), {})
        self.assertFalse(path.exists())
