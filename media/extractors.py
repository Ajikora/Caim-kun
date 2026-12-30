"""Platform-specific metadata & media extractors (fxtwitter, fxrednote, Bilibili, E-Hentai, OG)."""

import asyncio
import html
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin, urlparse

import aiohttp

from media.captions import clean_caption_text
from media.network import SSRFBlockedError, safe_request
from media.state import DEFAULT_USER_AGENT, load_cookies_for_host
from media.urls import (
    BILIBILI_DYNAMIC_REGEX,
    PLAIN_URL_REGEX,
    TWITTER_HANDLE_STATUS_REGEX,
    TWITTER_STATUS_REGEX,
    validate_public_url,
)

logger = logging.getLogger("caim.extractors")

COOKIE_ERROR_MARKERS = (
    "401",
    "403",
    "unauthorized",
    "login",
    "sign in",
    "logged in",
    "cookie",
    "cookies",
    "auth",
    "authentication",
    "nsfw",
    "age-restricted",
    "sensitive",
    "account suspended",
    "requires login",
)


def extract_fxtwitter_media(tweet_obj: dict | None) -> list[tuple[list[str], dict]]:
    """Extracts direct image/video URLs from an fxtwitter tweet or quote object."""
    if not isinstance(tweet_obj, dict):
        return []

    media = tweet_obj.get("media")
    if not isinstance(media, dict):
        return []

    entries: list[tuple[list[str], dict]] = []
    seen: set[str] = set()

    for item in media.get("videos") or []:
        if isinstance(item, dict) and isinstance(item.get("url"), str):
            u = item["url"]
            if u not in seen:
                seen.add(u)
                entries.append(([u], {}))

    for item in media.get("photos") or []:
        if isinstance(item, dict) and isinstance(item.get("url"), str):
            u = item["url"]
            if u not in seen:
                seen.add(u)
                entries.append(([u], {}))

    return entries


async def check_public_ehentai_mirror(
    session: aiohttp.ClientSession, gid: str, token: str
) -> str | None:
    """Checks if an ExHentai gallery is also publicly accessible on e-hentai.org without an account."""
    public_url = f"https://e-hentai.org/g/{gid}/{token}/"
    try:
        async with session.get(
            public_url,
            headers={"User-Agent": DEFAULT_USER_AGENT},
            timeout=aiohttp.ClientTimeout(total=10),
        ) as resp:
            if resp.status != 200:
                return None
            page = await resp.text(errors="ignore")
            blocked_markers = (
                "Gallery Not Available",
                "This gallery has been removed",
                "Key missing, or incorrect key provided",
            )
            if any(marker in page for marker in blocked_markers):
                return None
            return public_url
    except Exception:
        return None


@dataclass
class TwitterPostDetails:
    """Metadata, optional FxTwitter/Grok translation, and media entries for a Twitter/X post."""

    author: str | None = None
    body: str | None = None
    translation: str | None = None
    lang: str | None = None
    ref_author: str | None = None
    ref_body: str | None = None
    ref_translation: str | None = None
    ref_lang: str | None = None
    media_entries: list[tuple[list[str], dict]] = field(default_factory=list)
    ok: bool = False


def _normalize_translation_text(raw: str) -> str:
    cleaned = clean_caption_text(raw)
    cleaned = PLAIN_URL_REGEX.sub("", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def extract_fxtwitter_translation(
    tweet_obj: dict | None,
    body_text: str | None,
    target_lang: str = "en",
) -> str | None:
    """Extracts and cleans an FxTwitter translation payload when it differs from the source text."""
    if not target_lang or not isinstance(tweet_obj, dict):
        return None

    tl = tweet_obj.get("translation")
    if not isinstance(tl, dict) or not isinstance(tl.get("text"), str):
        return None

    source_lang = str(tl.get("source_lang") or tweet_obj.get("lang") or "").strip().lower()
    if source_lang and source_lang.startswith(target_lang.strip().lower()):
        return None

    cleaned = _normalize_translation_text(tl["text"])
    word_chars = re.sub(r"[\W_0-9]+", "", cleaned)
    if len(word_chars) < 2:
        return None

    if body_text:
        orig_clean = _normalize_translation_text(body_text)
        if cleaned.lower() == orig_clean.lower():
            return None

    return cleaned


async def fetch_twitter_post(
    url: str,
    session: aiohttp.ClientSession,
    target_lang: str = "en",
) -> TwitterPostDetails:
    """Fetches tweet metadata, optional FxTwitter/Grok translation, quote/reply context, and media."""
    handle_match = TWITTER_HANDLE_STATUS_REGEX.search(url)
    if handle_match:
        screen_name, tweet_id = handle_match.group(1), handle_match.group(2)
    else:
        status_match = TWITTER_STATUS_REGEX.search(url)
        if not status_match:
            return TwitterPostDetails(ok=False)
        screen_name, tweet_id = None, status_match.group(1)

    lang_suffix = target_lang.strip("/") if target_lang else ""
    fallback_url = f"https://api.fxtwitter.com/status/{tweet_id}"
    if lang_suffix:
        if screen_name and screen_name.lower() != "i":
            primary_url = (
                f"https://api.fxtwitter.com/{screen_name}/status/{tweet_id}/{lang_suffix}"
            )
        else:
            primary_url = f"https://api.fxtwitter.com/status/{tweet_id}/{lang_suffix}"
    else:
        primary_url = fallback_url

    headers = {
        "User-Agent": "CaimDiscordBot/1.0 (+https://discord.com)",
        "Accept": "application/json",
    }
    timeout = aiohttp.ClientTimeout(total=12)

    async def fetch_json(target_url: str) -> dict | None:
        for attempt in range(2):
            try:
                async with session.get(
                    target_url, headers=headers, timeout=timeout
                ) as resp:
                    if resp.status == 200:
                        return await resp.json(content_type=None)
                    logger.info(
                        f"[Media] fxtwitter HTTP {resp.status} for {target_url} "
                        f"(attempt {attempt + 1})"
                    )
                    if resp.status in (400, 401, 404):
                        return None
            except Exception as e:
                logger.info(
                    f"[Media] fxtwitter error for {target_url} "
                    f"(attempt {attempt + 1}): {type(e).__name__}: {e}"
                )
            if attempt == 0:
                await asyncio.sleep(0.8)
        return None

    async def fetch_tweet_data(target_url: str, alt_url: str | None = None) -> dict | None:
        data = await fetch_json(target_url)
        if isinstance(data, dict) and isinstance(data.get("tweet"), dict) and data["tweet"]:
            return data
        if alt_url and alt_url != target_url:
            data = await fetch_json(alt_url)
            if (
                isinstance(data, dict)
                and isinstance(data.get("tweet"), dict)
                and data["tweet"]
            ):
                return data
        return None

    try:
        data = await fetch_tweet_data(primary_url, fallback_url)
        if data is None:
            return TwitterPostDetails(ok=False)

        tweet = data["tweet"]
        author_obj = tweet.get("author") or {}
        name = author_obj.get("name")
        author_handle = author_obj.get("screen_name")
        if name and author_handle and name.lower() != author_handle.lower():
            author = f"{name} (@{author_handle})"
        else:
            author = name or author_handle

        body = clean_caption_text(tweet.get("text") or "") or None
        lang = str(tweet.get("lang") or "").strip().lower() or None
        translation = (
            extract_fxtwitter_translation(tweet, body, target_lang=lang_suffix)
            if lang_suffix
            else None
        )
        ref_author = None
        ref_body = None
        ref_lang = None
        ref_translation = None
        media_entries = extract_fxtwitter_media(tweet)

        quote = tweet.get("quote")
        if isinstance(quote, dict):
            q_author = quote.get("author") or {}
            ref_author = q_author.get("screen_name") or q_author.get("name")
            ref_body = clean_caption_text(quote.get("text") or "") or None
            ref_lang = str(quote.get("lang") or "").strip().lower() or None
            if lang_suffix:
                ref_translation = extract_fxtwitter_translation(
                    quote, ref_body, target_lang=lang_suffix
                )
            if not media_entries:
                media_entries = extract_fxtwitter_media(quote)
        elif tweet.get("replying_to_status"):
            parent_id = str(tweet["replying_to_status"])
            p_fallback = f"https://api.fxtwitter.com/status/{parent_id}"
            p_primary = (
                f"https://api.fxtwitter.com/status/{parent_id}/{lang_suffix}"
                if lang_suffix
                else p_fallback
            )
            p_data = await fetch_tweet_data(p_primary, p_fallback)
            if p_data is not None:
                parent = p_data["tweet"]
                p_author = parent.get("author") or {}
                ref_author = (
                    p_author.get("screen_name")
                    or p_author.get("name")
                    or tweet.get("replying_to")
                )
                ref_body = clean_caption_text(parent.get("text") or "") or None
                ref_lang = str(parent.get("lang") or "").strip().lower() or None
                if lang_suffix:
                    ref_translation = extract_fxtwitter_translation(
                        parent, ref_body, target_lang=lang_suffix
                    )
                if not media_entries:
                    media_entries = extract_fxtwitter_media(parent)

        return TwitterPostDetails(
            author=author,
            body=body,
            translation=translation,
            lang=lang,
            ref_author=ref_author,
            ref_body=ref_body,
            ref_translation=ref_translation,
            ref_lang=ref_lang,
            media_entries=media_entries,
            ok=True,
        )
    except Exception as e:
        logger.info(f"[Media] fetch_twitter_post failed: {type(e).__name__}: {e}")
        return TwitterPostDetails(ok=False)


async def fetch_twitter_details(
    url: str, session: aiohttp.ClientSession
) -> tuple[
    str | None,
    str | None,
    str | None,
    str | None,
    list[tuple[list[str], dict]],
    bool,
]:
    """Fetches author, tweet text, quoted/replied tweet, media URLs, and ok flag from api.fxtwitter.com."""
    post = await fetch_twitter_post(url, session, target_lang="")
    return (
        post.author,
        post.body,
        post.ref_author,
        post.ref_body,
        post.media_entries,
        post.ok,
    )


async def fetch_rednote_fallback(
    url: str, session: aiohttp.ClientSession
) -> tuple[list[tuple[list[str], dict]], str | None, str | None]:
    """Fetches Xiaohongshu author, caption, and direct media URLs via fxrednote when cookies are absent."""
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    if "xhslink.com" not in host and "xiaohongshu.com" not in host:
        return [], None, None

    proxy_url = url.replace(parsed.netloc, "fxrednote.seria.moe", 1)
    proxy_url = proxy_url.replace("http://", "https://", 1)
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; Discordbot/2.0; +https://discordapp.com)"
    }
    try:
        timeout = aiohttp.ClientTimeout(total=12)
        async with safe_request(
            session, "GET", proxy_url, headers=headers, timeout=timeout
        ) as resp:
            if resp.status != 200:
                return [], None, None
            page = await resp.text(errors="ignore")
    except SSRFBlockedError as e:
        logger.warning(f"[Media] Blocked fxrednote redirect: {e}")
        return [], None, None
    except Exception as e:
        logger.info(f"[Media] fxrednote fallback error: {type(e).__name__}: {e}")
        return [], None, None

    def get_meta(prop: str) -> str | None:
        m = re.search(
            rf'<meta[^>]+(?:property|name)=["\']{re.escape(prop)}["\'][^>]+content=["\']([^"\']+)["\']',
            page,
            re.IGNORECASE,
        )
        if not m:
            m = re.search(
                rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\']{re.escape(prop)}["\']',
                page,
                re.IGNORECASE,
            )
        return html.unescape(m.group(1)).strip() if m else None

    author = get_meta("og:title") or get_meta("twitter:title")
    body = get_meta("og:description") or get_meta("description")

    media_urls: list[str] = []
    video_url = get_meta("og:video:secure_url") or get_meta("og:video")
    if video_url:
        media_urls.append(video_url)
    else:
        for m in re.finditer(
            r'<meta[^>]+(?:property|name)=["\']og:image(?::secure_url)?["\'][^>]+content=["\']([^"\']+)["\']',
            page,
            re.IGNORECASE,
        ):
            img_url = html.unescape(m.group(1)).strip()
            if img_url and img_url not in media_urls:
                media_urls.append(img_url)

    entries = [([u], {}) for u in media_urls]
    return entries, author, body


async def fetch_bilibili_dynamic_fallback(
    url: str, session: aiohttp.ClientSession, cookies_file: Path
) -> tuple[list[tuple[list[str], dict]], str | None, str | None]:
    """Fetches Bilibili dynamic/opus images and text via Bilibili's dynamic detail API."""
    match = BILIBILI_DYNAMIC_REGEX.search(url)
    if not match:
        return [], None, None

    dyn_id = match.group(1)
    api_url = "https://api.bilibili.com/x/polymer/web-dynamic/v1/detail"
    params = {"id": dyn_id, "features": "itemOpusStyle"}
    headers = {
        "User-Agent": DEFAULT_USER_AGENT,
        "Referer": f"https://t.bilibili.com/{dyn_id}",
    }
    cookies = load_cookies_for_host(cookies_file, "api.bilibili.com")

    try:
        timeout = aiohttp.ClientTimeout(total=12)
        async with session.get(
            api_url,
            params=params,
            headers=headers,
            cookies=cookies or None,
            timeout=timeout,
        ) as resp:
            if resp.status != 200:
                return [], None, None
            payload = await resp.json(content_type=None)
    except Exception as e:
        logger.info(f"[Media] Bilibili dynamic API error: {type(e).__name__}: {e}")
        return [], None, None

    item = (payload.get("data") or {}).get("item")
    if not isinstance(item, dict):
        return [], None, None

    def extract_item_parts(node: dict) -> tuple[str | None, str | None, list[str]]:
        modules = node.get("modules") or {}
        author_name = (modules.get("module_author") or {}).get("name")
        mod_dyn = modules.get("module_dynamic") or {}
        major = mod_dyn.get("major") or {}

        text_parts = []
        desc_text = (mod_dyn.get("desc") or {}).get("text")
        if desc_text:
            text_parts.append(desc_text)

        opus = major.get("opus") or {}
        if opus.get("title"):
            text_parts.append(opus["title"])
        opus_summary = (opus.get("summary") or {}).get("text")
        if opus_summary and opus_summary not in "\n".join(text_parts):
            text_parts.append(opus_summary)

        img_urls: list[str] = []
        for pic in opus.get("pics") or []:
            if isinstance(pic, dict) and pic.get("url"):
                img_urls.append(pic["url"])
        for draw_item in (major.get("draw") or {}).get("items") or []:
            if isinstance(draw_item, dict) and draw_item.get("src"):
                img_urls.append(draw_item["src"])

        body_text = clean_caption_text("\n".join(text_parts)) or None
        return author_name, body_text, img_urls

    author, body, img_urls = extract_item_parts(item)
    orig = item.get("orig")
    if isinstance(orig, dict):
        orig_author, orig_body, orig_imgs = extract_item_parts(orig)
        if not img_urls:
            img_urls = orig_imgs
        if orig_body:
            prefix = f"↳ {orig_author}: " if orig_author else "↳ "
            body = f"{body}\n{prefix}{orig_body}" if body else f"{prefix}{orig_body}"

    img_headers = {"Referer": "https://www.bilibili.com/"}
    entries = [([u], img_headers) for u in dict.fromkeys(img_urls)]
    return entries, author, body


async def fetch_og_image_from_url(
    url: str,
    session: aiohttp.ClientSession,
    max_html_bytes: int = 512 * 1024,
) -> str | None:
    """Safely fetches a public webpage (SSRF-validated) and extracts its OG/Twitter image URL."""
    if not await validate_public_url(url):
        return None

    headers = {"User-Agent": DEFAULT_USER_AGENT}
    timeout = aiohttp.ClientTimeout(total=8)
    try:
        async with safe_request(
            session, "GET", url, headers=headers, timeout=timeout
        ) as resp:
            if resp.status != 200:
                return None
            final_url = str(resp.url)
            if not await validate_public_url(final_url):
                return None

            ctype = resp.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
            if ctype.startswith("image/"):
                return final_url

            chunks: list[bytes] = []
            read_bytes = 0
            async for chunk in resp.content.iter_chunked(16384):
                chunks.append(chunk)
                read_bytes += len(chunk)
                if read_bytes >= max_html_bytes:
                    break
            page = b"".join(chunks).decode("utf-8", errors="ignore")
    except Exception:
        return None

    for prop in ("og:image:secure_url", "og:image", "twitter:image"):
        m = re.search(
            rf'<meta[^>]+(?:property|name)=["\']{re.escape(prop)}["\'][^>]+content=["\']([^"\']+)["\']',
            page,
            re.IGNORECASE,
        )
        if not m:
            m = re.search(
                rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\']{re.escape(prop)}["\']',
                page,
                re.IGNORECASE,
            )
        if m:
            candidate = urljoin(final_url, html.unescape(m.group(1)).strip())
            if await validate_public_url(candidate):
                return candidate
            return None

    return None
