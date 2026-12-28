"""Caption cleaning, link formatting, short-URL expansion, and translation helpers."""

import html
import json
import logging
import os
import re
import time
from pathlib import Path

import aiohttp

from media.network import SSRFBlockedError, safe_request
from media.urls import (
    HTML_LINK_REGEX,
    PIXIV_JUMP_REGEX,
    PLAIN_URL_REGEX,
    SHORT_URL_REGEX,
    is_preview_url,
    natural_sort_key,
    unwrap_pixiv_jump,
)

logger = logging.getLogger("caim.captions")

TRANSLATE_EMOJI = os.getenv("TRANSLATE_EMOJI") or "🌐"

EMOJI_REGEX = re.compile(
    "["
    "\U0001F1E0-\U0001F1FF"
    "\U0001F300-\U0001F5FF"
    "\U0001F600-\U0001F64F"
    "\U0001F680-\U0001F6FF"
    "\U0001F700-\U0001F77F"
    "\U0001F780-\U0001F7FF"
    "\U0001F800-\U0001F8FF"
    "\U0001F900-\U0001F9FF"
    "\U0001FA00-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0000FE0E-\U0000FE0F"
    "\U0000200D"
    "]+",
    flags=re.UNICODE,
)

# Unambiguously English function words / contractions (avoiding overlap with Spanish, French, German, Dutch, or romaji)
_ENGLISH_STOPWORDS = {
    "the", "and", "that", "this", "with", "from", "they", "have", "what",
    "there", "their", "would", "about", "which", "when", "make", "like",
    "just", "know", "your", "some", "could", "them", "than", "then",
    "look", "only", "into", "over", "think", "also", "back", "after",
    "work", "first", "well", "even", "want", "because", "these", "give",
    "most", "very", "much", "good", "really", "actually", "today", "here",
    "been", "were", "was", "are", "you", "for", "not", "but", "she", "his",
    "her", "its", "our", "out", "who", "how", "why", "all", "can", "had",
    "has", "did", "does", "will", "should", "going", "getting", "being",
    "i'm", "it's", "don't", "didn't", "can't", "won't", "you're", "they're",
    "we're", "isn't", "aren't", "wasn't", "that's", "there's", "i've",
    "i'll", "you'll", "he's", "she's",
}

_NON_ASCII_LETTER_REGEX = re.compile(r"[^\x00-\x7f]")
_TRANSLATE_BACKOFF_UNTIL = 0.0


def flatten_meta_text(value) -> str:
    """Flattens list-based captions (like Bilibili opus segments) into a normal string."""
    if value is None:
        return ""
    if isinstance(value, list):
        parts = []
        for item in value:
            if isinstance(item, dict):
                parts.append(str(item.get("text") or item.get("orig_text") or ""))
            elif item is not None:
                parts.append(str(item))
        return "".join(parts)
    return str(value)


def clean_caption_text(raw: str) -> str:
    """Strips Pixiv HTML markup and unwraps redirect links so URLs are readable."""
    if not raw:
        return ""

    text = re.sub(r"<br\s*/?>", "\n", raw, flags=re.IGNORECASE)

    def replace_anchor(match: re.Match) -> str:
        href = unwrap_pixiv_jump(html.unescape(match.group(1)))
        inner = re.sub(r"<[^>]+>", "", html.unescape(match.group(2))).strip()
        if not inner or inner.startswith(("http://", "https://")) or "..." in inner:
            return f" {href} "
        return f" {inner} {href} "

    text = HTML_LINK_REGEX.sub(replace_anchor, text)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    text = PIXIV_JUMP_REGEX.sub(lambda m: html.unescape(unwrap_pixiv_jump(m.group(0))), text)
    text = text.replace("\u200b", "")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def wrap_spoiler(text: str) -> str:
    """Wraps text in Discord spoiler tags while preventing embedded || from closing them early."""
    safe = text.replace("||", "|\u200b|")
    return f"||{safe}||"


def looks_english(text: str) -> bool:
    """Heuristic check to skip Google Translate for clearly English ASCII captions."""
    if _NON_ASCII_LETTER_REGEX.search(text):
        return False

    stripped = re.sub(r"[@#]\S+", " ", text)
    tokens = re.findall(r"[A-Za-z]+(?:'[A-Za-z]+)?", stripped.lower())
    if not tokens:
        return True

    english_hits = sum(1 for tok in tokens if tok in _ENGLISH_STOPWORDS)
    if len(tokens) <= 4:
        return english_hits >= 1
    return english_hits >= 2 and (english_hits / len(tokens)) >= 0.15


async def expand_short_urls(text: str, session: aiohttp.ClientSession) -> str:
    """Expands t.co / bit.ly / tinyurl links in captions so Fanbox links in tweets are recognized."""
    short_links = list(dict.fromkeys(SHORT_URL_REGEX.findall(text)))
    if not short_links:
        return text

    timeout = aiohttp.ClientTimeout(total=6)
    for short_url in short_links:
        try:
            async with safe_request(
                session, "HEAD", short_url, timeout=timeout
            ) as resp:
                final_url = str(resp.url)
                if re.search(
                    r"https?://(?:www\.)?(?:twitter|x)\.com/.+/(?:photo|video)/\d+",
                    final_url,
                ):
                    text = text.replace(short_url, "").strip()
                else:
                    text = text.replace(short_url, final_url)
        except SSRFBlockedError as e:
            logger.warning(f"[Media] Blocked short-URL redirect for {short_url}: {e}")
            continue
        except Exception:
            continue

    return text


async def translate_to_english(
    text: str, session: aiohttp.ClientSession
) -> str | None:
    """Translates non-English caption text to English via Google Translate; returns None if already English."""
    global _TRANSLATE_BACKOFF_UNTIL

    cleaned = PLAIN_URL_REGEX.sub("", text)
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()

    word_chars = re.sub(r"[\W_0-9]+", "", cleaned)
    if len(word_chars) < 2:
        return None

    if looks_english(cleaned):
        return None

    now = time.monotonic()
    if now < _TRANSLATE_BACKOFF_UNTIL:
        return None

    if len(cleaned) > 1200:
        cleaned = cleaned[:1197] + "..."

    api_url = "https://translate.googleapis.com/translate_a/single"
    params = {
        "client": "gtx",
        "sl": "auto",
        "tl": "en",
        "dt": "t",
    }
    try:
        timeout = aiohttp.ClientTimeout(total=6)
        async with session.post(
            api_url, params=params, data={"q": cleaned}, timeout=timeout
        ) as resp:
            if resp.status in (429, 403):
                _TRANSLATE_BACKOFF_UNTIL = time.monotonic() + 300.0
                logger.warning(
                    f"[Media] Translation rate-limited (HTTP {resp.status}); backing off 5 minutes."
                )
                return None
            if resp.status != 200:
                return None
            data = await resp.json(content_type=None)
    except Exception as e:
        logger.info(f"[Media] Translation skipped ({type(e).__name__}: {e})")
        return None

    if not isinstance(data, list) or len(data) < 3 or not isinstance(data[0], list):
        return None

    detected_lang = data[2]
    if isinstance(detected_lang, str) and detected_lang.lower().startswith("en"):
        return None

    translated = "".join(
        chunk[0]
        for chunk in data[0]
        if isinstance(chunk, list) and chunk and isinstance(chunk[0], str)
    ).strip()

    if not translated or translated.lower() == cleaned.lower():
        return None

    return translated


async def resolve_english_translation(
    text: str,
    session: aiohttp.ClientSession,
    preferred_translation: str | None = None,
    source_lang: str | None = None,
) -> str | None:
    """Uses a pre-fetched translation (e.g. FxTwitter/Grok) when valid, else falls back to Google Translate."""
    if not text:
        return None

    def strip_urls_ws(raw: str) -> str:
        val = PLAIN_URL_REGEX.sub("", raw)
        val = re.sub(r"[ \t]{2,}", " ", val)
        val = re.sub(r"[ \t]+\n", "\n", val)
        val = re.sub(r"\n{3,}", "\n\n", val)
        return val.strip()

    cleaned_orig = strip_urls_ws(text)

    if preferred_translation:
        cleaned_pref = strip_urls_ws(preferred_translation)
        if cleaned_pref and cleaned_pref.lower() != cleaned_orig.lower():
            return cleaned_pref

    if source_lang and source_lang.strip().lower().startswith("en") and looks_english(cleaned_orig):
        return None

    return await translate_to_english(text, session)


def format_caption_links(body: str) -> tuple[str, list[str]]:
    """Leaves preview-worthy domains (like Fanbox) bare and suppresses other links."""
    preview_urls: list[str] = []

    def handle_url(match: re.Match) -> str:
        raw_url = match.group(0)
        trimmed = raw_url.rstrip(".,!?:;)]}\"")
        trailing = raw_url[len(trimmed) :]

        if is_preview_url(trimmed):
            if trimmed not in preview_urls:
                preview_urls.append(trimmed)
            return f"{trimmed}{trailing}"

        return f"<{trimmed}>{trailing}"

    formatted = PLAIN_URL_REGEX.sub(handle_url, body)
    return formatted, preview_urls


def format_author_link(author: str | None, url: str) -> str:
    """Formats the clickable author link while keeping emojis outside Discord's masked link syntax."""
    label = str(author or "Original Post").replace("\n", " ").strip()
    if not label:
        label = "Original Post"

    if EMOJI_REGEX.search(label):
        handle_match = re.match(r"^(.+?)\s*\((@[^)]+)\)$", label)
        if handle_match:
            nick, handle = handle_match.groups()
            safe_handle = handle.replace("[", r"\[").replace("]", r"\]")
            return f"{nick.strip()} ([{safe_handle}](<{url}>))"

        stripped = EMOJI_REGEX.sub("", label).strip()
        if stripped:
            safe_stripped = stripped.replace("[", r"\[").replace("]", r"\]")
            return f"[{safe_stripped}](<{url}>)"
        return f"{label} ([Original Post](<{url}>))"

    safe_label = label.replace("[", r"\[").replace("]", r"\]")
    return f"[{safe_label}](<{url}>)"


def format_italic_quote(
    handle: str | None, text: str, as_blockquote: bool = False
) -> list[str]:
    """Formats a quoted or replied-to parent tweet with a clear indicator and italics."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return []

    if as_blockquote:
        header = f"-# ↳ 💬 @{handle}" if handle else "-# ↳ 💬 Quoted post"
    else:
        header = f"↳ 💬 @{handle}" if handle else "↳ 💬 Quoted post"

    formatted: list[str] = [header]
    for line in lines:
        safe_line = line.replace("*", r"\*")
        formatted.append(f"*{safe_line}*")

    if as_blockquote:
        return [f"> {ln}" for ln in formatted]
    return formatted


def parse_author_and_body(meta: dict) -> tuple[str | None, str | None]:
    """Extracts (author, body) separately so we do not stop early on an author-only entry."""
    if not isinstance(meta, dict):
        return None, None

    author = None
    user = meta.get("author") or meta.get("user")
    if isinstance(user, dict):
        nick = user.get("nick") or user.get("display_name") or user.get("name")
        handle = user.get("name") or user.get("account") or user.get("username")
        if nick and handle and nick.lower() != handle.lower():
            author = f"{nick} (@{handle})"
        else:
            author = nick or handle
    elif isinstance(user, str):
        author = user
    else:
        artist_tags = meta.get("tag_string_artist")
        if isinstance(artist_tags, str) and artist_tags.strip():
            author = ", ".join(artist_tags.split()).replace("_", " ")
        else:
            uploader = meta.get("uploader") or meta.get("username")
            uploader_id = meta.get("uploader_id")
            if uploader and uploader_id and str(uploader).lower() != str(uploader_id).lower():
                author = f"{uploader} (@{uploader_id})"
            elif uploader:
                author = str(uploader)
            elif uploader_id is not None:
                author = str(uploader_id)

    title = clean_caption_text(flatten_meta_text(meta.get("title")))
    raw_body = (
        meta.get("content")
        or meta.get("caption")
        or meta.get("description")
        or meta.get("text")
        or meta.get("full_text")
        or meta.get("comment")
        or ""
    )
    body = clean_caption_text(flatten_meta_text(raw_body))

    if title and body and title not in body:
        full_body = f"{title}\n{body}"
    elif body:
        full_body = body
    elif title:
        full_body = title
    else:
        full_body = None

    return author, full_body


def extract_metadata_from_dir(target_dir: Path) -> tuple[str | None, str | None]:
    """Scans fallback JSON files until both author and caption are found."""
    best_author = None
    best_body = None
    json_files = sorted(target_dir.glob("*.json"), key=natural_sort_key)

    for jf in json_files:
        try:
            data = json.loads(jf.read_text(encoding="utf-8"))
        except Exception:
            continue
        author, body = parse_author_and_body(data)
        if author and not best_author:
            best_author = author
        if body and not best_body:
            best_body = body
        if best_author and best_body:
            break

    return best_author, best_body


def format_post_header(
    author: str | None,
    body: str | None,
    url: str,
    translation: str | None = None,
    ref_author: str | None = None,
    ref_body: str | None = None,
    ref_translation: str | None = None,
    is_spoiler: bool = False,
) -> tuple[str, list[str]]:
    """Builds the author link, caption, optional italicized quote, and inline translations."""
    parts = [format_author_link(author, url)]

    preview_urls: list[str] = []
    block_lines: list[str] = []
    translate_emoji = os.getenv("TRANSLATE_EMOJI") or TRANSLATE_EMOJI

    has_ref = bool(ref_body)
    use_quote_card = has_ref and not is_spoiler

    tl_body = ""
    if translation:
        tl_body = re.sub(
            r"[ \t]+\n", "\n", PLAIN_URL_REGEX.sub("", translation)
        ).strip()
    tl_ref = ""
    if ref_translation:
        tl_ref = re.sub(
            r"[ \t]+\n", "\n", PLAIN_URL_REGEX.sub("", ref_translation)
        ).strip()

    if body:
        formatted_body, body_previews = format_caption_links(body)
        for u in body_previews:
            if u not in preview_urls:
                preview_urls.append(u)
        block_lines.extend(formatted_body.splitlines())

    if tl_body:
        block_lines.append(translate_emoji)
        block_lines.extend(tl_body.splitlines())

    if ref_body:
        clean_ref, ref_previews = format_caption_links(ref_body)
        for u in ref_previews:
            if u not in preview_urls:
                preview_urls.append(u)
        quote_lines = format_italic_quote(
            ref_author, clean_ref, as_blockquote=use_quote_card
        )
        if quote_lines:
            if is_spoiler and block_lines:
                block_lines.append("")
            block_lines.extend(quote_lines)

            if tl_ref:
                prefix = "> " if use_quote_card else ""
                block_lines.append(f"{prefix}{translate_emoji}")
                for line in (ln.strip() for ln in tl_ref.splitlines() if ln.strip()):
                    safe_line = line.replace("*", r"\*")
                    block_lines.append(f"{prefix}*{safe_line}*")

    if block_lines:
        body_text = "\n".join(block_lines).strip()
        if body_text:
            if is_spoiler or has_ref:
                parts.append(body_text)
            else:
                parts.append(f">>> {body_text}")

    text = "\n".join(parts)
    if len(text) > 1850:
        text = text[:1847] + "..."
        if preview_urls and preview_urls[0] not in text:
            text = f"{text}\n{preview_urls[0]}"

    return text, preview_urls
