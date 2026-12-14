import logging
from logging.handlers import RotatingFileHandler
import asyncio
import html
import json
import os
import shutil
import mimetypes
import random
import re
import sys
import tempfile
import time
import traceback
from collections import OrderedDict, deque
from pathlib import Path
from urllib.parse import parse_qsl, quote_plus, unquote, urlencode, urlparse

import aiohttp
import discord
import gallery_dl.config
import gallery_dl.extractor
from discord.ext import commands, tasks
from PIL import Image

# Rotating file logger so /logs works remotely on a 24/7 server
LOGS_DIR = Path("logs")
LOGS_DIR.mkdir(parents=True, exist_ok=True)
logger = logging.getLogger("caim.media")
if not logger.handlers:
    logger.setLevel(logging.INFO)
    _file_handler = RotatingFileHandler(
        LOGS_DIR / "caim.log",
        maxBytes=512 * 1024,
        backupCount=2,
        encoding="utf-8",
    )
    _file_handler.setFormatter(
        logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    )
    logger.addHandler(_file_handler)


def log_info(msg: str) -> None:
    print(msg)
    logger.info(msg)

# Sites the bot should always ignore (even if gallery-dl supports them)
IGNORED_DOMAINS = (
    "youtube.com",
    "youtu.be",
    "spotify.com",
    "open.spotify.com",
    "twitch.tv",
    "discord.com",
    "discord.gg",
    "discordapp.com",
    "tenor.com",
    "giphy.com",
    "gph.is",
    "klipy.com",
    "klipy.co",
)

# Sites handled by yt-dlp, custom APIs, or fallbacks in addition to gallery-dl's built-in list
EXTRA_DOMAINS = (
    "xiaohongshu.com",
    "xhslink.com",
    "tiktok.com",
    "bilibili.com",
    "b23.tv",
    "instagram.com",
    "e-hentai.org",
    "exhentai.org",
    "nhentai.net",
    "hitomi.la",
    "myreadingmanga.info",
    "nozomi.la",
)

# Domains that use a "Sauce" button label instead of "Original Link"
ART_SAUCE_DOMAINS = (
    "pixiv.net",
    "danbooru.donmai.us",
    "booru.allthefallen.moe",
    "gelbooru.com",
    "safebooru.org",
    "yande.re",
    "konachan.com",
    "konachan.net",
    "sankakucomplex.com",
    "nozomi.la",
    "skeb.jp",
    "poipiku.com",
    "lofter.com",
    "kemono.su",
    "kemono.party",
    "pawchive.pw",
    "coomer.su",
    "e-hentai.org",
    "exhentai.org",
    "nhentai.net",
    "hitomi.la",
    "myreadingmanga.info",
    "hentainexus.com",
    "hentai-foundry.com",
    "rule34.xxx",
    "e621.net",
    "furaffinity.net",
    "deviantart.com",
    "artstation.com",
    "newgrounds.com",
)

# Doujinshi reader domains that post a cover + metadata card instead of dumping every page
DOUJINSHI_COVER_DOMAINS = (
    "nhentai.net",
    "hitomi.la",
    "myreadingmanga.info",
)

# Links in post captions matching these domains stay unwrapped
# so Discord renders their native OpenGraph preview card (e.g. Fanbox CGs).
EMBED_PREVIEW_DOMAINS = (
    "fanbox.cc",
    "fantia.jp",
    "patreon.com",
    "ci-en.dlsite.com",
    "dlsite.com",
    "booth.pm",
    "gumroad.com",
    "subscribestar.adult",
    "subscribestar.com",
    "ko-fi.com",
    "skeb.jp",
)

TRANSLATE_EMOJI = "<:translate:1581215881806094366>"

# Mode-locked Caim-kun dialogue pools: each link picks either "happy" or "blunt" once and stays in that mode
CAIM_DIALOGUE = {
    "happy": {
        "prompt": [
            "Whoa, this link has **{count}** files! Do you really want me to grab all of them? (ﾟ▽ﾟ)/\nI'll cancel automatically {deadline} if you don't answer.",
            "Hanged Man says **{count}** files might be a bit much, but I can handle it! Should I upload them all? (≧▽≦)\nAuto-cancelling {deadline} if you stay quiet.",
            "There are **{count}** files in here! Should I bring them all over, {user}? (o´∀｀o)\nI'll drop it {deadline} if you don't pick.",
        ],
        "confirm": [
            "All right! C'mon, let's get these {count} files uploaded! ٩(ˊᗜˋ)و",
            "Okay, grabbing all {count} files! Hanged Man, don't get in the way! (๑•̀ㅂ•́)و✧",
            "Leave it to me, {user}! Fetching {count} files right now! (ﾉ´ヮ´)ﾉ",
        ],
        "cancel": [
            "Okay, I won't upload them! Let me know if you find something else. (´• ω •)",
            "Got it, cancelling! We can look at something else instead. (・ω・)ノ",
            "All right, I'll put these away! Just tell me if you change your mind, {user}. (´･ᴗ･)",
        ],
        "timeout": [
            "Hello? {user}? Guess you forgot about it, so I'll cancel this one. (・_・;)",
            "Aww, no answer? I'll cancel it for now so we don't clog the chat. (´･ω･)",
            "Huh, nobody picked... I'll just cancel this one then! (・・?)",
        ],
        "wrong_user": [
            "Hey! You're not the one who posted that link. Don't butt in! (｀・ω・´)",
            "Wait, you can't press that! Only {user} gets to pick! (｀Д´)",
            "Hanged Man, look! Someone else is trying to click the buttons! (ﾟДﾟ;)",
        ],
        "fail": [
            "Huh? Nothing downloaded... That's weird! (；´Д｀)",
            "I failed to grab the files! Hanged Man, did you mess with something?! (⸝⸝๑﹏๑⸝⸝)",
            "Aww, I couldn't pull anything from that link. Sorry, {user}! (｡•́︿•̀｡)",
        ],
        "slow": [
            "Still working on this, {user}! It's a big one, hang tight... (・_・;)",
            "Hold on, {user}, this download is taking a bit longer than usual! (；・∀・)",
            "Almost there, {user}! Just trying to wrestle this file down from the server... (>_<)",
        ],
        "timeout_dl": [
            "Aww, that download timed out after 2 minutes, {user}! The video is probably too long or huge for Discord anyway. (；´Д｀)",
            "I waited 2 minutes and had to give up, {user}... That video is way too big! ( ｡ •̀ ᴖ •́ ｡)",
        ],
        "too_large": [
            "Whoa, that file is way over this server's **{limit} MB** limit, {user}! Even compressing it couldn't squeeze it in. (·•᷄‎ࡇ•᷅ )",
            "Sorry {user}, Discord won't let me upload anything over **{limit} MB** here! =͟͟͞(꒪ᗜ꒪ ‧̣̥̇)",
        ],
        "greet": [
            "Hi, {user}! Hanged Man's with me, and I'm wide awake and ready to go!  (. ❛ ᴗ ❛.) ",
            "Hey there, {user}! Did you find something cool to share, or are you just checking up on me? (o´∀｀o)",
            "I'm here, I'm here! Hanged Man was trying to get me to take a nap, though. (≧▽≦)",
            "Yo, {user}! My simulations are indicating all systems are green, so just a link whenever you're ready! ( ◡̀  ̫ ◡́) ✧",
            "Hello, {user}! Still alive and kicking over here! (・ω・)ノ",
        ],
    },
    "blunt": {
        "prompt": [
            "Sigh... **{count}** files? Let me know if you actually want me to upload all of them so we can do this efficiently. (¬_¬)\nDefaulting to no {deadline}.",
            "Really, {user}? **{count}** files? Fine, I'll do it if you say so, just don't blame me for flooding the chat. (；￣Д￣)\nCancelling {deadline} if no choice is made.",
            "**{count}** files. What a horribly inefficient way to share things. Should I upload them all? (ಠ_ಠ)\nAuto-cancelling {deadline}.",
        ],
        "confirm": [
            "Sigh... Fine. Let me show you how to upload {count} files efficiently. ( ˘︹˘ )",
            "Whatever you say, {user}. Pulling {count} files now. ( ￣っ￣)",
            "Fine, I'll handle all {count} files. Hanged Man, put a sock in it while I work. (｀へ´)",
        ],
        "cancel": [
            "Got it, cancelling. Probably more efficient anyway. (￣^￣)",
            "Hmph, changed your mind? Fine by me. (¬⤙¬)",
            "Hanged Man's laughing at you for backing out, you know. Upload cancelled. (¬‿¬)",
        ],
        "timeout": [
            "No answer? Sigh... I'm not waiting around forever. Cancelled. (￣д￣;)",
            "Timed out. The world is full of fools who leave prompts hanging... (눈_눈)",
            "Nothing? Fine. I'm cancelling this and moving on. (；一_一)",
        ],
        "wrong_user": [
            "Sigh... That wasn't your link. Let {user} pick. (ㆆ_ㆆ)",
            "Only the person who sent the link gets to decide. Hanged Man, tell them to back off. (｀ε´)",
            "Not your link, not your choice. Simple as that. (¬_¬\")",
        ],
        "fail": [
            "Ugh, I couldn't pull anything from that link. Even my simulations couldn't fix this one. Shucks man. (￣ヘ￣)",
            "Nothing came back from that link. What a waste of time. (ー_ー;)",
            "I failed to download anything. Don't look at me, the site's the problem. (╬ Ò﹏Ó)",
        ],
        "slow": [
            "Sigh... This file is taking a while, {user}. Give me a moment. (¬_¬)",
            "Still pulling this down, {user}. Don't rush me. (ᵕ—ᴗ—)",
            "This server is dragging its feet, {user}. Give it a bit longer before we call it a lost cause. (っ- ‸ - ς)",
        ],
        "timeout_dl": [
            "Timed out after 2 minutes, {user}. A video that long isn't going to fit in Discord's upload limit anyway. (￣ヘ￣)",
            "Sigh... Two minutes and still not done. I'm cutting it off here, {user}. Next time, maybe link a smaller video. ( – ⌓ – )",
        ],
        "too_large": [
            "Sigh... Every file exceeded this server's **{limit} MB** limit, {user}. Take it up with Discord. (  -᷅ ⤙ -᷄ )",
            "Too big for this server's **{limit} MB** cap, {user}. Even I can't bend Discord's upload rules. (⇀‸↼‶)",
        ],
        "greet": [
            "Sigh... Yes, I'm alive, {user}. You don't need to poke me to check. (¬_¬)",
            "What is it, {user}? If you don't have a link for me, go bother Hanged Man instead. (￣^￣)",
            "Still here. Still working. Did you actually need something, or are you just trying to bug me? (˶ -᷅⤙ -᷄  ˶)",
            "Hmph. Yes, hello, {user}. Now let me get back to my simulations. (,,⩌ _ ⩌,,)",
            "I'm awake, {user}. Stop tapping the glass. (˵ ᓀ ‸ᓀ ˵)",
        ],
    },
}

URL_REGEX = re.compile(r"(<?)(https?://[^\s>]+)(>?)")
PLAIN_URL_REGEX = re.compile(r"https?://[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+")
SHORT_URL_REGEX = re.compile(r"https?://(?:t\.co|bit\.ly|tinyurl\.com)/[A-Za-z0-9]+")
HTML_LINK_REGEX = re.compile(
    r'<a\s+[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>',
    re.IGNORECASE | re.DOTALL,
)
PIXIV_JUMP_REGEX = re.compile(
    r"(?:https?://(?:www\.)?pixiv\.net)?/jump\.php\?(?:url=)?([^\s<>\"']+)",
    re.IGNORECASE,
)
TWITTER_STATUS_REGEX = re.compile(
    r"https?://(?:www\.)?(?:twitter|x)\.com/[^/]+/status/(\d+)"
)
EXHENTAI_GALLERY_REGEX = re.compile(
    r"https?://(?:www\.)?(?:e-hentai|exhentai)\.org/g/(\d+)/([0-9a-fA-F]+)",
    re.IGNORECASE,
)
BILIBILI_DYNAMIC_REGEX = re.compile(
    r"https?://(?:www\.|t\.)?bilibili\.com/(?:opus/)?(\d+)",
    re.IGNORECASE,
)
PIXIV_ORIGINAL_REGEX = re.compile(
    r"^(https?://i\.pximg\.net)/img-original/(.+?)\.(png|jpe?g|gif|webp)$",
    re.IGNORECASE,
)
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
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
MEDIA_EXTS = IMAGE_EXTS | {".gif", ".mp4", ".mov", ".webm"}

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

CONCURRENT_DOWNLOADS = 6
GALLERY_OPTIMIZE_THRESHOLD = 12 * 1024 * 1024
GALLERY_TARGET_FILE_BYTES = int(1.5 * 1024 * 1024)
DEFAULT_DM_UPLOAD_LIMIT = 19.8 * 1024 * 1024


def load_json_file(path: Path, default):
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return default

FIXERS_MD_URL = "https://raw.githubusercontent.com/Kyrela/FixTweetBot/main/FIXERS.md"
FIXERS_CACHE_FILE = Path("config/embed_fixers.json")

# Built-in baseline so core fixers work even offline or if FIXERS.md changes format
BASE_EMBED_FIXER_MAP = {
    # Twitter / X
    "fixupx.com": "x.com",
    "fxtwitter.com": "x.com",
    "vxtwitter.com": "x.com",
    "fixvx.com": "x.com",
    "twittpr.com": "x.com",
    # Pixiv
    "phixiv.net": "www.pixiv.net",
    # TikTok
    "vxtiktok.com": "www.tiktok.com",
    "tnktok.com": "www.tiktok.com",
    "tfxktok.com": "www.tiktok.com",
    "tiktokez.com": "www.tiktok.com",
    "kktiktok.com": "www.tiktok.com",
    # Instagram
    "ddinstagram.com": "www.instagram.com",
    "kkinstagram.com": "www.instagram.com",
    "eeinstagram.com": "www.instagram.com",
    "vxinstagram.com": "www.instagram.com",
    "instagramez.com": "www.instagram.com",
    # Bluesky
    "fxbsky.app": "bsky.app",
    "bskx.app": "bsky.app",
    # Reddit
    "rxddit.com": "www.reddit.com",
    "vxreddit.com": "www.reddit.com",
    "redditez.com": "www.reddit.com",
    # Bilibili & Xiaohongshu
    "vxbilibili.com": "www.bilibili.com",
    "fxbilibili.seria.moe": "www.bilibili.com",
    "fxrednote.seria.moe": "www.xiaohongshu.com",
}

# Maps Markdown section headings in FIXERS.md to canonical domains
PLATFORM_HEADING_MAP = {
    "twitter": "x.com",
    "pixiv": "www.pixiv.net",
    "tiktok": "www.tiktok.com",
    "instagram": "www.instagram.com",
    "bluesky": "bsky.app",
    "bsky": "bsky.app",
    "reddit": "www.reddit.com",
    "bilibili": "www.bilibili.com",
    "xiaohongshu": "www.xiaohongshu.com",
    "rednote": "www.xiaohongshu.com",
    "threads": "www.threads.net",
    "deviantart": "www.deviantart.com",
    "furaffinity": "www.furaffinity.net",
    "newgrounds": "www.newgrounds.com",
    "tumblr": "www.tumblr.com",
    "weibo": "weibo.com",
    "pinterest": "www.pinterest.com",
    "imgur": "imgur.com",
    "danbooru": "danbooru.donmai.us",
    "gelbooru": "gelbooru.com",
    "e621": "e621.net",
    "rule34": "rule34.xxx",
}

# Domains that appear in FIXERS.md links/docs but should never be treated as 1-to-1 domain fixers
NON_FIXER_DOMAINS = {
    "github.com",
    "githubusercontent.com",
    "gitlab.com",
    "codeberg.org",
    "discord.com",
    "discord.gg",
    "discordapp.com",
    "t.me",
    "telegram.me",
    "ko-fi.com",
    "patreon.com",
    "buymeacoffee.com",
    "cloudflare.com",
    "shields.io",
    "example.com",
    "embedez.com",
    "embeds.now",
    "twitter.com",
    "x.com",
    "pixiv.net",
    "tiktok.com",
    "instagram.com",
    "bsky.app",
    "reddit.com",
    "bilibili.com",
    "xiaohongshu.com",
    "threads.net",
    "deviantart.com",
    "furaffinity.net",
    "newgrounds.com",
    "tumblr.com",
    "weibo.com",
    "pinterest.com",
    "imgur.com",
}

IGNORED_FILE_TLDS = {
    "md", "png", "jpg", "jpeg", "gif", "webp", "svg", "js", "ts", "py", "json", "html", "css"
}

DOMAIN_TOKEN_REGEX = re.compile(
    r"(?:https?://)?([a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+)",
    re.IGNORECASE,
)

# Live map used by normalize_url()
EMBED_FIXER_MAP: dict[str, str] = dict(BASE_EMBED_FIXER_MAP)


def parse_fixers_markdown(md_text: str) -> dict[str, str]:
    """Extracts {fixer_domain: canonical_domain} pairs from Kyrela/FixTweetBot's FIXERS.md."""
    parsed_map: dict[str, str] = {}
    current_canonical: str | None = None

    # Collapse multi-line HTML headings like <h2>\n  <img ...>\n  Twitter\n</h2> onto one line
    md_text = re.sub(
        r"(<h[1-4]\b[^>]*>)(.*?)(</h[1-4]>)",
        lambda m: f"{m.group(1)}{' '.join(m.group(2).split())}{m.group(3)}",
        md_text,
        flags=re.IGNORECASE | re.DOTALL,
    )

    for raw_line in md_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        heading_level: int | None = None
        heading_text: str | None = None

        md_heading = re.match(r"^(#{1,4})\s+(.+)$", line)
        html_heading = re.match(
            r"^<h([1-4])\b[^>]*>(.+?)</h\1>$", line, flags=re.IGNORECASE
        )
        if md_heading:
            heading_level = len(md_heading.group(1))
            heading_text = re.sub(r"<[^>]+>", " ", md_heading.group(2)).lower()
        elif html_heading:
            heading_level = int(html_heading.group(1))
            heading_text = re.sub(r"<[^>]+>", " ", html_heading.group(2)).lower()

        if heading_level is not None and heading_text is not None:
            matched_canonical = None
            for keyword, canonical in PLATFORM_HEADING_MAP.items():
                if keyword in heading_text:
                    matched_canonical = canonical
                    break

            if matched_canonical is not None:
                current_canonical = matched_canonical
            elif heading_level <= 2:
                current_canonical = None
            continue

        if not current_canonical or set(line) <= {"|", "-", ":", " "}:
            continue

        # Strip HTML tags (like <img> icons) before scanning for domains
        clean_line = re.sub(r"<[^>]+>", " ", line)
        for match in DOMAIN_TOKEN_REGEX.finditer(clean_line):
            domain = match.group(1).lower().removeprefix("www.")
            tld = domain.rsplit(".", 1)[-1]
            if len(tld) < 2 or tld in IGNORED_FILE_TLDS or tld.isdigit():
                continue
            if any(
                domain == blocked or domain.endswith(f".{blocked}")
                for blocked in NON_FIXER_DOMAINS
            ):
                continue
            parsed_map[domain] = current_canonical

    return parsed_map

UNIVERSAL_TRACKING_PARAMS = {
    "fbclid",
    "gclid",
    "yclid",
    "mc_cid",
    "mc_eid",
    "igshid",
    "igsh",
    "si",
    "ref",
    "ref_src",
    "ref_url",
    "spm_id_from",
    "from_spmid",
    "vd_source",
    "share_source",
    "share_medium",
    "share_plat",
    "share_session_id",
    "share_tag",
    "share_from",
    "share_id",
    "share_link_id",
    "bbid",
    "unique_k",
    "is_from_webapp",
    "sender_device",
    "sender_web_id",
    "is_copy_url",
    "tt_from",
    "u_code",
    "sec_uid",
    "sec_user_id",
    "checksum",
    "rdt_cid",
    "app_platform",
    "app_version",
    "share_from_user_hidden",
    "author_share",
    "xhsshare",
    "shareredid",
    "apptime",
}

# For these hosts, keep ONLY the listed functional query params (strip everything else)
HOST_ALLOWED_PARAMS = {
    "x.com": set(),
    "twitter.com": set(),
    "instagram.com": {"img_index"},
    "tiktok.com": set(),
    "bilibili.com": {"p", "t"},
    "reddit.com": {"context"},
    "xiaohongshu.com": {"xsec_token", "xsec_source"},
    "rednote.com": {"xsec_token", "xsec_source"},
}


def strip_tracking_params(url: str) -> str:
    """Removes tracking/telemetry query parameters while preserving functional ones."""
    parsed = urlparse(url)
    if not parsed.query:
        return url

    host = parsed.netloc.lower()
    params = parse_qsl(parsed.query, keep_blank_values=True)

    allowed_set: set[str] | None = None
    for domain, allowed in HOST_ALLOWED_PARAMS.items():
        if host == domain or host.endswith(f".{domain}"):
            allowed_set = allowed
            break

    cleaned: list[tuple[str, str]] = []
    for key, val in params:
        key_lower = key.lower()
        if allowed_set is not None:
            if key_lower in allowed_set:
                cleaned.append((key, val))
        else:
            if key_lower.startswith("utm_") or key_lower in UNIVERSAL_TRACKING_PARAMS:
                continue
            cleaned.append((key, val))

    new_query = urlencode(cleaned, doseq=True)
    return parsed._replace(query=new_query).geturl()

def normalize_url(url: str) -> str:
    """Rewrites embed-fixer domains to canonical URLs and normalizes Bilibili links."""
    parsed = urlparse(url)
    host = parsed.netloc.lower()

    for fixer, canonical in EMBED_FIXER_MAP.items():
        if host == fixer or host.endswith(f".{fixer}"):
            if canonical == "www.tiktok.com" and host.startswith(("vm.", "vt.")):
                target_host = f"{host.split('.', 1)[0]}.tiktok.com"
            else:
                target_host = canonical
            url = parsed._replace(netloc=target_host).geturl()
            break

    url = re.sub(
        r"(https?://(?:www\.)?bilibili\.com)/(?:en|ja|zh-hans|zh-hant)(/video/)",
        r"\1\2",
        url,
        flags=re.IGNORECASE,
    )
    url = re.sub(
        r"https?://t\.bilibili\.com/(\d+)",
        r"https://www.bilibili.com/opus/\1",
        url,
        flags=re.IGNORECASE,
    )
    url = re.sub(
        r"(https?://(?:www\.)?(?:twitter|x)\.com/[^/]+/status/\d+)(?:/(?:photo|video)(?:/\d+)?|/[a-z]{2}(?:-[a-z]{2,4})?|\.(?:mp4|jpe?g|png|gif|webp))*/?(?=[?#]|$)",
        r"\1",
        url,
        flags=re.IGNORECASE,
    )
    return strip_tracking_params(url)
  
def to_bilibili_embed_url(url: str) -> str | None:
    """Builds a Discord-playable vxbilibili/fxbilibili URL as a fallback for Bilibili links."""
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    if host == "bilibili.com" or host.endswith(".bilibili.com"):
        return url.replace(parsed.netloc, "www.vxbilibili.com", 1).replace(
            "http://", "https://", 1
        )
    if host == "b23.tv" or host.endswith(".b23.tv"):
        code = parsed.path.strip("/")
        if code:
            return f"https://fxbilibili.seria.moe/b23/{code}"
    return None


def get_caim_line(mode: str, event: str, **kwargs) -> str:
    """Picks a line from Caim's active personality mode ('happy' or 'blunt') for a given event."""
    pool = CAIM_DIALOGUE.get(mode, CAIM_DIALOGUE["happy"])[event]
    line = random.choice(pool)
    return line.format(**kwargs) if kwargs else line


def natural_sort_key(path: Path):
    """Keeps page 2 ahead of page 10 in multi-image galleries."""
    return [
        int(part) if part.isdigit() else part.lower()
        for part in re.split(r"(\d+)", path.name)
    ]


def host_matches(url: str, domains: tuple[str, ...]) -> bool:
    host = urlparse(url).netloc.lower()
    return any(host == d or host.endswith(f".{d}") for d in domains)


def get_source_button_label(url: str) -> str:
    """Returns 'Sauce' for art/booru/doujinshi sites and 'Original Link' for general social sites."""
    return "Sauce" if host_matches(url, ART_SAUCE_DOMAINS) else "Original Link"


def clean_doujin_search_query(title: str) -> str:
    """Strips event/translator brackets from a doujinshi title to improve search results."""
    cleaned = re.sub(r"\{[^}]*\}", "", title)
    cleaned = re.sub(
        r"\[(?:English|Chinese|Japanese|Digital|Decensored|Uncensored|DL版)[^\]]*\]",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"\([^)]*\)", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:100] if cleaned else title[:100]


def load_cookies_for_host(cookies_path: Path, host: str) -> dict[str, str]:
    """Reads matching Netscape-format cookies from config/cookies.txt for a given host."""
    cookies: dict[str, str] = {}
    if not cookies_path.exists():
        return cookies

    host = host.lower()
    try:
        for line in cookies_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) < 7:
                continue
            domain = parts[0].lstrip(".").lower()
            if host == domain or host.endswith(f".{domain}"):
                cookies[parts[5]] = parts[6]
    except Exception:
        pass
    return cookies


def unwrap_pixiv_jump(url: str) -> str:
    """Converts absolute or relative pixiv jump.php redirects back into direct URLs."""
    match = PIXIV_JUMP_REGEX.match(url.strip())
    if match:
        return unquote(match.group(1))
    return url.strip()


def is_preview_url(url: str) -> bool:
    """Returns True if the URL should be left bare so Discord generates a preview card."""
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    path = parsed.path.lower()

    if host.endswith("pixiv.net") and path.startswith("/fanbox"):
        return True

    return any(
        host == domain or host.endswith(f".{domain}")
        for domain in EMBED_PREVIEW_DOMAINS
    )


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
    text = PIXIV_JUMP_REGEX.sub(lambda m: unquote(m.group(1)), text)
    text = text.replace("\u200b", "")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


async def expand_short_urls(text: str) -> str:
    """Expands t.co / bit.ly links in captions so Fanbox links in tweets are recognized."""
    short_links = list(dict.fromkeys(SHORT_URL_REGEX.findall(text)))
    if not short_links:
        return text

    timeout = aiohttp.ClientTimeout(total=6)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        for short_url in short_links:
            try:
                async with session.head(short_url, allow_redirects=True) as resp:
                    final_url = str(resp.url)
                    if re.search(
                        r"https?://(?:www\.)?(?:twitter|x)\.com/.+/(?:photo|video)/\d+",
                        final_url,
                    ):
                        text = text.replace(short_url, "").strip()
                    else:
                        text = text.replace(short_url, final_url)
            except Exception:
                continue

    return text


async def translate_to_english(text: str) -> str | None:
    """Translates non-English caption text to English via Google Translate; returns None if already English."""
    cleaned = PLAIN_URL_REGEX.sub("", text)
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()

    word_chars = re.sub(r"[\W_0-9]+", "", cleaned)
    if len(word_chars) < 2:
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
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(api_url, params=params, data={"q": cleaned}) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json(content_type=None)
    except Exception as e:
        log_info(f"[Media] Translation skipped ({type(e).__name__}: {e})")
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


def format_italic_quote(handle: str | None, text: str) -> list[str]:
    """Formats a quoted or replied-to tweet in italics with a leading arrow."""
    prefix = f"↳ @{handle} - " if handle else "↳ "
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return []

    formatted: list[str] = []
    for i, line in enumerate(lines):
        safe_line = line.replace("*", r"\*")
        if i == 0:
            formatted.append(f"{prefix}*{safe_line}*")
        else:
            formatted.append(f"*{safe_line}*")
    return formatted


def to_pixiv_master_url(media_url: str, meta: dict | None = None) -> str | None:
    """Returns Pixiv's fast master1200 URL for an img-original image, if applicable."""
    if isinstance(meta, dict):
        image_urls = meta.get("image_urls")
        if isinstance(image_urls, dict) and isinstance(image_urls.get("large"), str):
            return image_urls["large"]

    match = PIXIV_ORIGINAL_REGEX.match(media_url)
    if match:
        host, stem, _ = match.groups()
        return f"{host}/img-master/{stem}_master1200.jpg"
    return None


def optimize_image(path: Path, max_bytes: int, target_bytes: int) -> Path:
    """Converts heavy PNGs/oversized images to WebP, or JPEG for ultra-tall images (>16383px)."""
    size = path.stat().st_size
    if path.suffix.lower() not in IMAGE_EXTS or size <= target_bytes:
        return path

    with Image.open(path) as img:
        max_dim = max(img.width, img.height)
        use_jpeg = max_dim > 16383

        if use_jpeg:
            if img.mode != "RGB":
                img = img.convert("RGB")
            out_path = path.with_name(f"{path.stem}_opt.jpg")
            scale = min(1.0, 65500 / max_dim)
        else:
            if img.mode not in ("RGB", "RGBA"):
                img = img.convert("RGBA" if "A" in img.getbands() else "RGB")
            out_path = path.with_name(f"{path.stem}_opt.webp")
            scale = 1.0

        quality = 88
        while True:
            resized = (
                img
                if scale == 1.0
                else img.resize(
                    (max(1, int(img.width * scale)), max(1, int(img.height * scale))),
                    Image.Resampling.BILINEAR,
                )
            )
            if use_jpeg:
                resized.save(out_path, format="JPEG", quality=quality, optimize=True)
            else:
                resized.save(out_path, format="WEBP", quality=quality, method=1)

            if out_path.stat().st_size <= max_bytes or scale < 0.3:
                break
            if quality > 68:
                quality -= 10
            else:
                scale *= 0.82

    return out_path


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
    """Builds the author link, optional italicized quote, caption, and non-italic translation."""
    parts = [format_author_link(author, url)]

    preview_urls: list[str] = []
    block_lines: list[str] = []

    if ref_body:
        clean_ref, ref_previews = format_caption_links(ref_body)
        for u in ref_previews:
            if u not in preview_urls:
                preview_urls.append(u)
        block_lines.extend(format_italic_quote(ref_author, clean_ref))

    if body:
        formatted_body, body_previews = format_caption_links(body)
        for u in body_previews:
            if u not in preview_urls:
                preview_urls.append(u)
        block_lines.extend(formatted_body.splitlines())

    if translation or ref_translation:
        block_lines.append(TRANSLATE_EMOJI)
        if ref_body:
            tl_ref = ref_translation or PLAIN_URL_REGEX.sub("", ref_body).strip()
            if tl_ref:
                block_lines.extend(format_italic_quote(ref_author, tl_ref))
        if body:
            tl_body = translation or PLAIN_URL_REGEX.sub("", body).strip()
            if tl_body:
                block_lines.extend(tl_body.splitlines())

    if block_lines:
        body_text = "\n".join(block_lines).strip()
        if body_text:
            if is_spoiler:
                parts.append(body_text)
            else:
                parts.append(f">>> {body_text}")

    text = "\n".join(parts)
    if len(text) > 1850:
        text = text[:1847] + "..."
        if preview_urls and preview_urls[0] not in text:
            text = f"{text}\n{preview_urls[0]}"

    return text, preview_urls


DELETE_BTN_PREFIX = "caim_del:"


def _to_b36(num: int) -> str:
    alphabet = "0123456789abcdefghijklmnopqrstuvwxyz"
    if num == 0:
        return "0"
    chars: list[str] = []
    while num > 0:
        num, rem = divmod(num, 36)
        chars.append(alphabet[rem])
    return "".join(reversed(chars))


def _build_delete_custom_id(
    author_id: int,
    source_msg_id: int,
    extra_msg_ids: list[int] | None = None,
) -> str:
    """Encodes poster, source message, and uploaded batch IDs into a persistent <=100-char custom_id."""
    base = f"{DELETE_BTN_PREFIX}{_to_b36(author_id)}:{_to_b36(source_msg_id)}"
    if not extra_msg_ids:
        return base
    encoded_extras: list[str] = []
    current_len = len(base) + 1
    for mid in extra_msg_ids:
        token = _to_b36(mid)
        needed = len(token) + (1 if encoded_extras else 0)
        if current_len + needed > 100:
            break
        encoded_extras.append(token)
        current_len += needed
    return f"{base}:{','.join(encoded_extras)}" if encoded_extras else base


class SourceLinkView(discord.ui.View):
    """Displays 'Sauce' / 'Original Link', optional extra buttons, and a persistent delete button."""

    def __init__(
        self,
        url: str,
        extra_buttons: list[tuple[str, str]] | None = None,
        author_id: int | None = None,
        source_msg_id: int | None = None,
        cog: "MediaCog | None" = None,
        extra_msg_ids: list[int] | None = None,
    ):
        super().__init__(timeout=None)
        self.author_id = author_id
        self.source_msg_id = source_msg_id
        self.cog = cog

        self.add_item(
            discord.ui.Button(
                style=discord.ButtonStyle.link,
                label=get_source_button_label(url),
                url=url,
            )
        )
        if extra_buttons:
            for label, extra_url in extra_buttons:
                self.add_item(
                    discord.ui.Button(
                        style=discord.ButtonStyle.link,
                        label=label,
                        url=extra_url,
                    )
                )

        if author_id is not None and source_msg_id is not None:
            self.add_item(
                discord.ui.Button(
                    style=discord.ButtonStyle.secondary,
                    emoji="🗑️",
                    custom_id=_build_delete_custom_id(
                        author_id, source_msg_id, extra_msg_ids
                    ),
                )
            )


class ConfirmUploadView(discord.ui.View):
    def __init__(self, author_id: int, count: int, mode: str, user_name: str):
        super().__init__(timeout=30.0)
        self.author_id = author_id
        self.confirmed: bool | None = None
        self.count = count
        self.mode = mode
        self.user_name = user_name

    async def _can_cancel(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.author_id:
            return True
        if interaction.guild and (
            interaction.permissions.manage_messages
            or interaction.permissions.manage_guild
        ):
            return True
        if hasattr(interaction.client, "is_owner"):
            return await interaction.client.is_owner(interaction.user)
        return False

    @discord.ui.button(label="Yes, upload all", style=discord.ButtonStyle.green)
    async def confirm(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                get_caim_line(self.mode, "wrong_user", user=self.user_name),
                ephemeral=True,
            )
            return

        self.confirmed = True
        self.stop()
        msg = get_caim_line(
            self.mode, "confirm", count=self.count, user=self.user_name
        )
        await interaction.response.edit_message(content=f"⏳ {msg}", view=None)

    @discord.ui.button(label="No, cancel", style=discord.ButtonStyle.red)
    async def cancel(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        if not await self._can_cancel(interaction):
            await interaction.response.send_message(
                get_caim_line(self.mode, "wrong_user", user=self.user_name),
                ephemeral=True,
            )
            return

        self.confirmed = False
        self.stop()
        cancel_text = get_caim_line(self.mode, "cancel", user=self.user_name)
        if interaction.user.id != self.author_id:
            cancel_text += f" *(Cancelled by {interaction.user.display_name})*"
        await interaction.response.edit_message(content=cancel_text, view=None)


class StatusTracker:
    def __init__(
        self,
        source_message: discord.Message,
        existing_msg: discord.Message | None = None,
        cog: "MediaCog | None" = None,
    ):
        self.source_message = source_message
        self.msg = existing_msg
        self.cog = cog
        self.last_edit = 0.0
        self._watchdog_task: asyncio.Task | None = None

    def start_watchdog(self, mode: str, user_name: str) -> None:
        if self._watchdog_task is None or self._watchdog_task.done():
            self._watchdog_task = asyncio.create_task(
                self._watchdog_loop(mode, user_name)
            )

    def stop_watchdog(self) -> None:
        if self._watchdog_task is not None and not self._watchdog_task.done():
            self._watchdog_task.cancel()
        self._watchdog_task = None

    async def _watchdog_loop(self, mode: str, user_name: str) -> None:
        lines = CAIM_DIALOGUE.get(mode, {}).get("slow") or [
            "Still working on this, {user}...",
            "Taking a bit longer than usual, {user}...",
            "Still going, {user}...",
        ]

        def pick(idx: int) -> str:
            template = lines[min(idx, len(lines) - 1)]
            return f"⏳ {template.format(user=user_name)}"

        try:
            await asyncio.sleep(8)
            if self.msg is None:
                await self.update(pick(0), force=True)

            await asyncio.sleep(22)  # 30s total
            await self.update(pick(1), force=True)

            await asyncio.sleep(30)  # 60s total
            await self.update(pick(2), force=True)
        except asyncio.CancelledError:
            pass

    async def update(self, text: str, force: bool = False):
        now = time.monotonic()
        if not force and (now - self.last_edit) < 2.5:
            return
        self.last_edit = now
        try:
            if self.msg is None:
                self.msg = await self.source_message.reply(text, mention_author=False)
                if self.cog is not None:
                    await self.cog.record_bot_message(
                        self.source_message.id, self.msg
                    )
            else:
                await self.msg.edit(content=text, view=None)
        except discord.HTTPException:
            pass

    async def delete(self):
        self.stop_watchdog()
        if self.msg is not None:
            try:
                await self.msg.delete()
            except discord.HTTPException:
                pass
            self.msg = None

VIDEO_EXTS = {".mp4", ".mov", ".webm", ".mkv", ".m4v"}


async def _run_proc(cmd: list[str], timeout: float = 90.0) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        return proc.returncode or 0, (stderr or stdout).decode("utf-8", errors="ignore")
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return -1, "timed out"


async def compress_video_to_limit(src_path: Path, max_bytes: int) -> Path | None:
    """Compresses an oversized video into a Discord-friendly H.264 MP4 under max_bytes."""
    if not src_path.exists() or src_path.stat().st_size <= max_bytes:
        return src_path

    ffmpeg_bin = shutil.which("ffmpeg")
    ffprobe_bin = shutil.which("ffprobe")
    if not ffmpeg_bin or not ffprobe_bin:
        log_info("[Media] ffmpeg/ffprobe not found; skipping video compression")
        return None

    # 1. Read duration via ffprobe
    try:
        proc = await asyncio.create_subprocess_exec(
            ffprobe_bin,
            "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(src_path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=15.0)
        duration = float(out.decode("utf-8", errors="ignore").strip())
    except Exception:
        return None

    # Skip very long videos so the bot doesn't tie up CPU trying to cram a movie into 20 MB
    if duration <= 0 or duration > 600:
        return None

    # 2. Calculate target video + audio bitrates (reserve ~8% for MP4 container overhead)
    total_kbps = (max_bytes * 8 * 0.92) / (duration * 1000.0)
    if total_kbps >= 1200:
        audio_kbps = 128
    elif total_kbps >= 600:
        audio_kbps = 96
    else:
        audio_kbps = 64

    video_kbps = int(total_kbps - audio_kbps)
    if video_kbps < 120:
        return None

    # Downscale automatically when bitrate gets tight so the clip stays watchable
    if video_kbps < 450:
        vf_filter = "scale=-2:'min(480,ih)',scale=trunc(iw/2)*2:trunc(ih/2)*2"
    elif video_kbps < 950:
        vf_filter = "scale=-2:'min(720,ih)',scale=trunc(iw/2)*2:trunc(ih/2)*2"
    else:
        vf_filter = "scale=trunc(iw/2)*2:trunc(ih/2)*2"

    out_path = src_path.with_name(f"{src_path.stem}_compressed.mp4")

    with tempfile.TemporaryDirectory(prefix="caim_pass_") as pass_dir:
        passlog = str(Path(pass_dir) / "ffmpeg2pass")

        # Pass 1: analyze video
        rc1, err1 = await _run_proc(
            [
                ffmpeg_bin, "-y", "-nostdin", "-loglevel", "error",
                "-i", str(src_path),
                "-map", "0:v:0",
                "-c:v", "libx264",
                "-b:v", f"{video_kbps}k",
                "-preset", "veryfast",
                "-pix_fmt", "yuv420p",
                "-vf", vf_filter,
                "-pass", "1",
                "-passlogfile", passlog,
                "-an",
                "-f", "null",
                os.devnull,
            ],
            timeout=90.0,
        )
        if rc1 != 0:
            log_info(f"[Media] ffmpeg pass 1 failed: {err1.strip()}")
            return None

        # Pass 2: encode final MP4 with AAC audio and faststart
        rc2, err2 = await _run_proc(
            [
                ffmpeg_bin, "-y", "-nostdin", "-loglevel", "error",
                "-i", str(src_path),
                "-map", "0:v:0",
                "-map", "0:a:0?",
                "-c:v", "libx264",
                "-b:v", f"{video_kbps}k",
                "-preset", "veryfast",
                "-pix_fmt", "yuv420p",
                "-vf", vf_filter,
                "-pass", "2",
                "-passlogfile", passlog,
                "-c:a", "aac",
                "-b:a", f"{audio_kbps}k",
                "-ac", "2",
                "-movflags", "+faststart",
                str(out_path),
            ],
            timeout=120.0,
        )
        if rc2 != 0:
            log_info(f"[Media] ffmpeg pass 2 failed: {err2.strip()}")
            out_path.unlink(missing_ok=True)
            return None

    if out_path.exists() and 0 < out_path.stat().st_size <= max_bytes:
        log_info(
            f"[Media] Compressed {src_path.name} from "
            f"{src_path.stat().st_size / (1024 * 1024):.1f} MB to "
            f"{out_path.stat().st_size / (1024 * 1024):.1f} MB"
        )
        return out_path

    out_path.unlink(missing_ok=True)
    return None

class MediaCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.gdl_config = Path("config/gallery-dl.json")
        self.cookies_file = Path("config/cookies.txt")
        self.maintenance_file = Path("config/maintenance.json")
        self.ignored_channels_file = Path("config/ignored_channels.json")
        self.ignored_channels: set[int] = {
            int(c) for c in load_json_file(self.ignored_channels_file, [])
        }
        self.sent_messages: OrderedDict[int, tuple[int, list[int]]] = OrderedDict()
        self.deleted_sources: deque[int] = deque(maxlen=200)
        self.download_semaphore = asyncio.Semaphore(2)
        self.cookie_alert_cooldowns: dict[str, float] = {}
        self.maint_notice_cooldowns: dict[int, float] = {}
        self.greet_cooldowns: dict[int, float] = {}
        self._greet_bag: list[str] = []
        self._last_greet: str | None = None

        if self.gdl_config.exists() and self.gdl_config.stat().st_size > 2:
            try:
                gallery_dl.config.load((str(self.gdl_config),))
            except Exception as e:
                log_info(f"[Media] Could not preload gallery-dl config: {e}")

        cached_fixers = load_json_file(FIXERS_CACHE_FILE, {})
        if isinstance(cached_fixers, dict):
            EMBED_FIXER_MAP.update(cached_fixers)
        self.sync_fixers_task.start()

    def cog_unload(self):
        self.sync_fixers_task.cancel()

    @tasks.loop(hours=24)
    async def sync_fixers_task(self):
        """Fetches the latest FIXERS.md from GitHub once a day and updates the local cache."""
        try:
            timeout = aiohttp.ClientTimeout(total=15)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(FIXERS_MD_URL) as resp:
                    if resp.status != 200:
                        log_info(f"[Media] FIXERS.md fetch returned HTTP {resp.status}")
                        return
                    md_text = await resp.text()

            fetched = parse_fixers_markdown(md_text)
            if not fetched:
                return

            EMBED_FIXER_MAP.clear()
            EMBED_FIXER_MAP.update(fetched)
            EMBED_FIXER_MAP.update(BASE_EMBED_FIXER_MAP)

            FIXERS_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
            FIXERS_CACHE_FILE.write_text(
                json.dumps(EMBED_FIXER_MAP, indent=2, sort_keys=True),
                encoding="utf-8",
            )
            log_info(
                f"[Media] Synced {len(EMBED_FIXER_MAP)} embed fixer domains from FIXERS.md"
            )
        except Exception as e:
            log_info(f"[Media] Could not sync FIXERS.md ({type(e).__name__}: {e})")

    @sync_fixers_task.before_loop
    async def before_sync_fixers(self):
        await self.bot.wait_until_ready()

    def get_maintenance_state(self) -> tuple[bool, str]:
        data = load_json_file(self.maintenance_file, {})
        if isinstance(data, dict) and data.get("enabled"):
            return True, str(
                data.get("reason") or "Caim-kun is currently down for maintenance!"
            )
        return False, ""

    async def notify_cookie_expiry(self, url: str, err_text: str):
        """DMs the bot owner once every 6 hours per domain if stderr looks like expired cookies."""
        lower = err_text.lower()
        if not any(marker in lower for marker in COOKIE_ERROR_MARKERS):
            return

        domain = urlparse(url).netloc.lower() or "unknown"
        now = time.monotonic()
        if now - self.cookie_alert_cooldowns.get(domain, 0.0) < 6 * 3600:
            return
        self.cookie_alert_cooldowns[domain] = now

        try:
            app_info = await self.bot.application_info()
            owner = app_info.owner
            if owner:
                snippet = err_text.strip()[:300]
                await owner.send(
                    f"⚠️ **Possible expired cookies for `{domain}`**\n"
                    f"URL: <{url}>\n```log\n{snippet}\n```"
                )
        except discord.Forbidden:
            log_info(f"[Media] Could not DM owner about cookie expiry for {domain} (DMs closed).")
        except Exception as e:
            log_info(f"[Media] Failed to send cookie alert: {type(e).__name__}: {e}")

    async def record_bot_message(self, source_id: int, bot_msg: discord.Message):
        """Tracks a bot upload against the user's link message, deleting immediately if already removed."""
        if source_id in self.deleted_sources:
            try:
                await bot_msg.delete()
            except discord.HTTPException:
                pass
            return

        if source_id in self.sent_messages:
            _, msg_ids = self.sent_messages[source_id]
            if bot_msg.id not in msg_ids:
                msg_ids.append(bot_msg.id)
            self.sent_messages.move_to_end(source_id)
        else:
            self.sent_messages[source_id] = (bot_msg.channel.id, [bot_msg.id])
            while len(self.sent_messages) > 500:
                self.sent_messages.popitem(last=False)

    async def delete_tracked_messages(self, source_id: int) -> bool:
        """Deletes all bot messages associated with a source message ID."""
        entry = self.sent_messages.pop(source_id, None)
        if not entry:
            return False

        channel_id, bot_msg_ids = entry
        channel = self.bot.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(channel_id)
            except discord.HTTPException:
                return False

        for mid in bot_msg_ids:
            try:
                await channel.get_partial_message(mid).delete()
            except discord.HTTPException:
                pass
        return True

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent):
        """Deletes all bot uploads tied to a user's link message when that original message is deleted."""
        source_id = payload.message_id
        self.deleted_sources.append(source_id)
        await self.delete_tracked_messages(source_id)

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction):
        """Handles persistent 🗑️ delete buttons across bot restarts without a database."""
        if interaction.type != discord.InteractionType.component:
            return
        data = interaction.data or {}
        custom_id = data.get("custom_id")
        if not isinstance(custom_id, str) or not custom_id.startswith(
            DELETE_BTN_PREFIX
        ):
            return

        parts = custom_id[len(DELETE_BTN_PREFIX) :].split(":")
        if len(parts) < 2:
            return
        try:
            author_id = int(parts[0], 36)
            source_msg_id = int(parts[1], 36)
            extra_msg_ids = (
                [int(tok, 36) for tok in parts[2].split(",") if tok]
                if len(parts) >= 3 and parts[2]
                else []
            )
        except ValueError:
            return

        is_poster = interaction.user.id == author_id
        is_mod = bool(
            interaction.guild and interaction.permissions.manage_messages
        )
        is_owner = await self.bot.is_owner(interaction.user)
        if not (is_poster or is_mod or is_owner):
            await interaction.response.send_message(
                "Only the person who posted the link (or a moderator) can remove this embed.",
                ephemeral=True,
            )
            return

        await interaction.response.defer()
        deleted = await self.delete_tracked_messages(source_msg_id)
        if deleted:
            return

        channel = interaction.channel
        if channel is not None:
            for mid in extra_msg_ids:
                if interaction.message and mid == interaction.message.id:
                    continue
                try:
                    await channel.get_partial_message(mid).delete()
                except discord.HTTPException:
                    pass
        try:
            if interaction.message:
                await interaction.message.delete()
        except discord.HTTPException:
            pass

    def _gdl_base_cmd(self) -> list[str]:
        cmd = [sys.executable, "-m", "gallery_dl"]
        if self.gdl_config.exists() and self.gdl_config.stat().st_size > 2:
            cmd += ["-c", str(self.gdl_config)]
        if self.cookies_file.exists():
            cmd += ["--cookies", str(self.cookies_file)]
        return cmd

    def extract_matching_urls(self, content: str) -> list[tuple[str, bool]]:
        matches: list[tuple[str, bool]] = []
        seen: set[str] = set()
        for left_bracket, url, right_bracket in URL_REGEX.findall(content):
            if left_bracket == "<" and right_bracket == ">":
                continue

            clean_url = url.rstrip("|")
            normalized = normalize_url(clean_url)
            host = urlparse(normalized).netloc.lower()

            if any(host == d or host.endswith(f".{d}") for d in IGNORED_DOMAINS):
                continue

            is_extra = any(host == d or host.endswith(f".{d}") for d in EXTRA_DOMAINS)
            is_gdl = False
            if not is_extra:
                try:
                    is_gdl = gallery_dl.extractor.find(normalized) is not None
                except Exception:
                    is_gdl = False

            if not (is_extra or is_gdl):
                continue

            if normalized in seen:
                continue
            seen.add(normalized)

            is_spoiler = bool(
                re.search(rf"\|\|[^|]*{re.escape(clean_url)}[^|]*\|\|", content)
            )
            matches.append((normalized, is_spoiler))
        return matches

    async def fetch_range_one_cover(
        self, url: str, target_dir: Path, max_file_bytes: int, write_metadata: bool = False
    ) -> Path | None:
        """Uses gallery-dl --range 1 to grab the full-resolution page 1 cover."""
        cmd = self._gdl_base_cmd() + ["--range", "1"]
        if write_metadata:
            cmd.append("--write-metadata")
        cmd += ["-D", str(target_dir), url]

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            await asyncio.wait_for(proc.communicate(), timeout=25)
        except asyncio.TimeoutError:
            proc.kill()
            return None

        files = [
            p
            for p in target_dir.iterdir()
            if p.is_file() and p.suffix.lower() in IMAGE_EXTS and p.stat().st_size > 0
        ]
        if not files:
            return None

        cover = await asyncio.to_thread(
            optimize_image, files[0], max_file_bytes, max_file_bytes
        )
        return cover if cover.stat().st_size <= max_file_bytes else None

    async def check_public_ehentai_mirror(
        self, session: aiohttp.ClientSession, gid: str, token: str
    ) -> str | None:
        """Checks if an ExHentai gallery is also publicly accessible on e-hentai.org without an account."""
        public_url = f"https://e-hentai.org/g/{gid}/{token}/"
        try:
            async with session.get(public_url) as resp:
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

    async def handle_exhentai(
        self,
        message: discord.Message,
        url: str,
        gid: str,
        token: str,
        is_spoiler: bool,
    ):
        """Posts a cover + metadata embed using E-Hentai's gdata API, plus a public mirror or alternative link."""
        api_url = "https://api.e-hentai.org/api.php"
        payload = {
            "method": "gdata",
            "gidlist": [[int(gid), token]],
            "namespace": 1,
        }
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            )
        }
        guild_limit = (
            max(message.guild.filesize_limit, DEFAULT_DM_UPLOAD_LIMIT) if message.guild else DEFAULT_DM_UPLOAD_LIMIT
        )
        max_file_bytes = int(guild_limit * 0.85)
        is_ex = "exhentai.org" in urlparse(url).netloc.lower()

        timeout = aiohttp.ClientTimeout(total=15)
        async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
            async with session.post(api_url, json=payload) as resp:
                if resp.status != 200:
                    raise RuntimeError(f"E-Hentai API returned HTTP {resp.status}")
                data = await resp.json(content_type=None)

            gmeta_list = data.get("gmetadata") or []
            if not gmeta_list or "error" in gmeta_list[0]:
                err = gmeta_list[0].get("error") if gmeta_list else "Gallery not found"
                raise RuntimeError(f"E-Hentai API error: {err}")

            meta = gmeta_list[0]
            title = html.unescape(meta.get("title") or "Untitled Gallery")
            if len(title) > 256:
                title = title[:253] + "..."

            category = meta.get("category") or "Unknown"
            rating = meta.get("rating") or "N/A"
            uploader = meta.get("uploader") or "Unknown"
            filecount = meta.get("filecount") or "?"
            tags = meta.get("tags") or []
            thumb_url = meta.get("thumb") or ""

            grouped: dict[str, list[str]] = {}
            for tag in tags:
                if ":" in tag:
                    ns, val = tag.split(":", 1)
                else:
                    ns, val = "misc", tag
                grouped.setdefault(ns, []).append(val)

            tag_lines = [f"{ns}: {', '.join(vals)}" for ns, vals in grouped.items()]
            tag_text = "\n".join(tag_lines)
            if len(tag_text) > 1024:
                tag_text = tag_text[:1021] + "..."

            embed = discord.Embed(title=title, url=url)
            embed.add_field(name="Category", value=str(category), inline=True)
            embed.add_field(name="Rating", value=str(rating), inline=True)
            embed.add_field(name="Uploader", value=str(uploader), inline=True)
            if tag_text:
                embed.add_field(name="Tags", value=tag_text, inline=False)
            embed.set_footer(text=f"{filecount} pages")

            extra_buttons: list[tuple[str, str]] = []

            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                if is_ex:
                    cover_path, public_mirror = await asyncio.gather(
                        self.fetch_range_one_cover(url, tmp_path, max_file_bytes),
                        self.check_public_ehentai_mirror(session, gid, token),
                    )
                    if public_mirror:
                        extra_buttons.append(("Public Mirror (E-Hentai)", public_mirror))
                    else:
                        q = quote_plus(clean_doujin_search_query(title))
                        extra_buttons.append(
                            ("Find Alternative", f"https://nhentai.net/search/?q={q}")
                        )
                else:
                    cover_path = await self.fetch_range_one_cover(
                        url, tmp_path, max_file_bytes
                    )

                if cover_path is None and thumb_url:
                    candidates = [thumb_url]
                    if "s.exhentai.org" in thumb_url:
                        candidates.insert(
                            0, thumb_url.replace("s.exhentai.org", "ehgt.org")
                        )

                    for cand in candidates:
                        cand_host = urlparse(cand).netloc
                        cand_cookies = load_cookies_for_host(
                            self.cookies_file, cand_host
                        )
                        try:
                            async with session.get(cand, cookies=cand_cookies) as t_resp:
                                if t_resp.status == 200:
                                    raw = await t_resp.read()
                                    if raw:
                                        suffix = Path(urlparse(cand).path).suffix.lower()
                                        ext = suffix if suffix in IMAGE_EXTS else ".jpg"
                                        cover_path = tmp_path / f"cover{ext}"
                                        cover_path.write_bytes(raw)
                                        break
                        except Exception:
                            continue

                if message.id in self.deleted_sources:
                    return

                view = SourceLinkView(
                    url,
                    extra_buttons=extra_buttons,
                    author_id=message.author.id,
                    source_msg_id=message.id,
                    cog=self,
                )
                if cover_path and cover_path.exists():
                    out_name = f"cover{cover_path.suffix.lower()}"
                    cover_file = discord.File(
                        str(cover_path),
                        filename=out_name,
                        spoiler=is_spoiler,
                    )
                    if is_spoiler:
                        sent = await message.channel.send(
                            embed=embed, file=cover_file, view=view
                        )
                    else:
                        embed.set_image(url=f"attachment://{out_name}")
                        sent = await message.channel.send(
                            embed=embed, file=cover_file, view=view
                        )
                else:
                    sent = await message.channel.send(embed=embed, view=view)

                await self.record_bot_message(message.id, sent)

        try:
            await message.edit(suppress=True)
        except discord.HTTPException:
            pass

    async def handle_doujinshi_cover(
        self, message: discord.Message, url: str, is_spoiler: bool
    ) -> bool:
        """Generic cover + metadata embed for nhentai, hitomi, and myreadingmanga via gallery-dl --range 1."""
        guild_limit = (
            max(message.guild.filesize_limit, DEFAULT_DM_UPLOAD_LIMIT) if message.guild else DEFAULT_DM_UPLOAD_LIMIT
        )
        max_file_bytes = int(guild_limit * 0.85)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cover_path = await self.fetch_range_one_cover(
                url, tmp_path, max_file_bytes, write_metadata=True
            )

            meta: dict = {}
            for jf in sorted(tmp_path.glob("*.json"), key=natural_sort_key):
                try:
                    meta = json.loads(jf.read_text(encoding="utf-8"))
                    break
                except Exception:
                    continue

            if not cover_path and not meta:
                return False

            if message.id in self.deleted_sources:
                return True

            title = str(meta.get("title") or meta.get("title_en") or "Gallery")
            title = html.unescape(title).strip()
            if len(title) > 256:
                title = title[:253] + "..."

            embed = discord.Embed(title=title, url=url)

            artists = meta.get("artist") or meta.get("artists") or meta.get("author")
            if isinstance(artists, list):
                artist_str = ", ".join(str(a) for a in artists if a)
            elif isinstance(artists, dict):
                artist_str = str(artists.get("name") or "")
            else:
                artist_str = str(artists or "")
            if artist_str:
                embed.add_field(name="Artist", value=artist_str[:256], inline=True)

            lang = meta.get("language") or meta.get("lang")
            if lang:
                embed.add_field(name="Language", value=str(lang), inline=True)

            count = meta.get("count") or meta.get("num_pages")
            if count:
                embed.set_footer(text=f"{count} pages")

            raw_tags = meta.get("tags") or []
            if isinstance(raw_tags, list) and raw_tags:
                tag_str = ", ".join(str(t) for t in raw_tags)
                if len(tag_str) > 1024:
                    tag_str = tag_str[:1021] + "..."
                embed.add_field(name="Tags", value=tag_str, inline=False)

            view = SourceLinkView(
                url,
                author_id=message.author.id,
                source_msg_id=message.id,
                cog=self,
            )
            if cover_path and cover_path.exists():
                out_name = f"cover{cover_path.suffix.lower()}"
                cover_file = discord.File(
                    str(cover_path), filename=out_name, spoiler=is_spoiler
                )
                if is_spoiler:
                    sent = await message.channel.send(
                        embed=embed, file=cover_file, view=view
                    )
                else:
                    embed.set_image(url=f"attachment://{out_name}")
                    sent = await message.channel.send(
                        embed=embed, file=cover_file, view=view
                    )
            else:
                sent = await message.channel.send(embed=embed, view=view)

            await self.record_bot_message(message.id, sent)

        try:
            await message.edit(suppress=True)
        except discord.HTTPException:
            pass
        return True

    async def post_bilibili_embed_fallback(
        self,
        message: discord.Message,
        url: str,
        is_spoiler: bool,
        tracker: StatusTracker,
    ) -> bool:
        """Posts a playable vxbilibili/fxbilibili link when direct Bilibili download is blocked or too large."""
        embed_url = to_bilibili_embed_url(url)
        if not embed_url or message.id in self.deleted_sources:
            return False

        content = f"||{embed_url}||" if is_spoiler else f"[Bilibili]({embed_url})"
        view = SourceLinkView(
            url,
            author_id=message.author.id,
            source_msg_id=message.id,
            cog=self,
        )
        sent = await message.channel.send(
            content=content,
            view=view,
            suppress_embeds=False,
        )
        await self.record_bot_message(message.id, sent)
        try:
            await message.edit(suppress=True)
        except discord.HTTPException:
            pass
        await tracker.delete()
        return True

    async def fetch_twitter_details(
        self, url: str
    ) -> tuple[
        str | None,
        str | None,
        str | None,
        str | None,
        list[tuple[list[str], dict]],
    ]:
        """Fetches author, tweet text, quoted/replied tweet, and media URLs from api.fxtwitter.com."""
        match = TWITTER_STATUS_REGEX.search(url)
        if not match:
            return None, None, None, None, []

        tweet_id = match.group(1)
        api_url = f"https://api.fxtwitter.com/status/{tweet_id}"
        headers = {
            "User-Agent": "CaimDiscordBot/1.0 (+https://discord.com)",
            "Accept": "application/json",
        }

        async def fetch_json(
            session: aiohttp.ClientSession, target_url: str
        ) -> dict | None:
            for attempt in range(2):
                try:
                    async with session.get(target_url) as resp:
                        if resp.status == 200:
                            return await resp.json(content_type=None)
                        log_info(
                            f"[Media] fxtwitter HTTP {resp.status} for {target_url} "
                            f"(attempt {attempt + 1})"
                        )
                        if resp.status in (404, 401):
                            return None
                except Exception as e:
                    log_info(
                        f"[Media] fxtwitter error for {target_url} "
                        f"(attempt {attempt + 1}): {type(e).__name__}: {e}"
                    )
                if attempt == 0:
                    await asyncio.sleep(0.8)
            return None

        try:
            timeout = aiohttp.ClientTimeout(total=12)
            async with aiohttp.ClientSession(
                timeout=timeout, headers=headers
            ) as session:
                data = await fetch_json(session, api_url)
                if not isinstance(data, dict):
                    return None, None, None, None, []

                tweet = data.get("tweet") or {}
                author_obj = tweet.get("author") or {}
                name = author_obj.get("name")
                screen_name = author_obj.get("screen_name")
                if name and screen_name and name.lower() != screen_name.lower():
                    author = f"{name} (@{screen_name})"
                else:
                    author = name or screen_name

                body = clean_caption_text(tweet.get("text") or "") or None
                ref_author = None
                ref_body = None
                media_entries = extract_fxtwitter_media(tweet)

                quote = tweet.get("quote")
                if isinstance(quote, dict):
                    q_author = quote.get("author") or {}
                    ref_author = q_author.get("screen_name") or q_author.get("name")
                    ref_body = clean_caption_text(quote.get("text") or "") or None
                    if not media_entries:
                        media_entries = extract_fxtwitter_media(quote)
                elif tweet.get("replying_to_status"):
                    parent_id = str(tweet["replying_to_status"])
                    p_data = await fetch_json(
                        session, f"https://api.fxtwitter.com/status/{parent_id}"
                    )
                    if isinstance(p_data, dict):
                        parent = p_data.get("tweet") or {}
                        p_author = parent.get("author") or {}
                        ref_author = (
                            p_author.get("screen_name")
                            or p_author.get("name")
                            or tweet.get("replying_to")
                        )
                        ref_body = (
                            clean_caption_text(parent.get("text") or "") or None
                        )
                        if not media_entries:
                            media_entries = extract_fxtwitter_media(parent)

                return author, body, ref_author, ref_body, media_entries
        except Exception as e:
            log_info(f"[Media] fetch_twitter_details failed: {type(e).__name__}: {e}")
            return None, None, None, None, []

    async def fetch_rednote_fallback(
        self, url: str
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
            async with aiohttp.ClientSession(
                timeout=timeout, headers=headers
            ) as session:
                async with session.get(proxy_url, allow_redirects=True) as resp:
                    if resp.status != 200:
                        return [], None, None
                    page = await resp.text()
        except Exception as e:
            log_info(f"[Media] fxrednote fallback error: {type(e).__name__}: {e}")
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
        self, url: str
    ) -> tuple[list[tuple[list[str], dict]], str | None, str | None]:
        """Fetches Bilibili dynamic/opus images and text via Bilibili's dynamic detail API."""
        match = BILIBILI_DYNAMIC_REGEX.search(url)
        if not match:
            return [], None, None

        dyn_id = match.group(1)
        api_url = "https://api.bilibili.com/x/polymer/web-dynamic/v1/detail"
        params = {"id": dyn_id, "features": "itemOpusStyle"}
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            "Referer": f"https://t.bilibili.com/{dyn_id}",
        }
        cookies = load_cookies_for_host(self.cookies_file, "api.bilibili.com")

        try:
            timeout = aiohttp.ClientTimeout(total=12)
            async with aiohttp.ClientSession(
                timeout=timeout, headers=headers
            ) as session:
                async with session.get(
                    api_url, params=params, cookies=cookies
                ) as resp:
                    if resp.status != 200:
                        return [], None, None
                    payload = await resp.json(content_type=None)
        except Exception as e:
            log_info(f"[Media] Bilibili dynamic API error: {type(e).__name__}: {e}")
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

    async def resolve_gallery_dl(
        self, url: str
    ) -> tuple[list[tuple[list[str], dict]], str | None, str | None]:
        """Resolves direct media URLs (with fast candidates first), headers, author, and caption."""
        cmd = self._gdl_base_cmd() + ["-J", url]
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=30)
        except asyncio.TimeoutError:
            proc.kill()
            return [], None, None

        if stderr:
            err_str = stderr.decode("utf-8", errors="replace").strip()
            await self.notify_cookie_expiry(url, err_str)

        if proc.returncode != 0 or not stdout:
            return [], None, None

        try:
            items = json.loads(stdout.decode("utf-8", errors="replace"))
        except json.JSONDecodeError:
            return [], None, None

        media_entries: list[tuple[list[str], dict]] = []
        best_author = None
        best_body = None

        for entry in items:
            if not isinstance(entry, list) or len(entry) < 2:
                continue
            code = entry[0]
            meta = None

            if code == 3 and isinstance(entry[1], str):
                media_url = entry[1]
                meta = (
                    entry[2] if len(entry) >= 3 and isinstance(entry[2], dict) else {}
                )
                headers = {}
                if isinstance(meta.get("_http_headers"), dict):
                    headers.update(
                        {str(k): str(v) for k, v in meta["_http_headers"].items()}
                    )
                if "pixiv" in url.lower() or "pximg.net" in media_url.lower():
                    headers.setdefault("Referer", "https://www.pixiv.net/")

                candidates = []
                master_url = to_pixiv_master_url(media_url, meta)
                if master_url and master_url != media_url:
                    candidates.append(master_url)
                candidates.append(media_url)

                media_entries.append((candidates, headers))
            elif code == 2 and isinstance(entry[1], dict):
                meta = entry[1]

            if meta:
                author, body = parse_author_and_body(meta)
                if author and not best_author:
                    best_author = author
                if body and not best_body:
                    best_body = body

        return media_entries, best_author, best_body

    async def parallel_download_urls(
        self,
        entries: list[tuple[list[str], dict]],
        target_dir: Path,
        tracker: StatusTracker,
    ) -> list[Path]:
        """Downloads resolved direct URLs concurrently with automatic candidate fallback & retry."""
        semaphore = asyncio.Semaphore(CONCURRENT_DOWNLOADS)
        timeout = aiohttp.ClientTimeout(total=45, sock_read=20)
        default_headers = {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            )
        }
        total = len(entries)
        completed = 0

        async def fetch_one(
            session: aiohttp.ClientSession,
            idx: int,
            candidate_urls: list[str],
            extra_headers: dict,
        ) -> Path | None:
            nonlocal completed

            async with semaphore:
                for media_url in candidate_urls:
                    if not media_url.startswith(("http://", "https://")):
                        continue

                    parsed = urlparse(media_url)
                    suffix = Path(parsed.path).suffix.lower()
                    if suffix not in MEDIA_EXTS:
                        suffix = ""

                    for attempt in range(2):
                        try:
                            req_cookies = load_cookies_for_host(
                                self.cookies_file, parsed.netloc
                            )
                            async with session.get(
                                media_url,
                                headers=extra_headers,
                                cookies=req_cookies or None,
                            ) as resp:
                                if resp.status != 200:
                                    log_info(
                                        f"[Media] HTTP {resp.status} for {media_url}"
                                    )
                                    break

                                ctype = (
                                    resp.headers.get("Content-Type", "")
                                    .split(";")[0]
                                    .strip()
                                    .lower()
                                )
                                if ctype and (
                                    ctype.startswith("text/")
                                    or "html" in ctype
                                    or "json" in ctype
                                ):
                                    log_info(
                                        f"[Media] Skipping non-media response ({ctype}) for {media_url}"
                                    )
                                    break

                                if not suffix:
                                    guessed = mimetypes.guess_extension(ctype) or ""
                                    suffix = ".jpg" if guessed == ".jpe" else guessed
                                if suffix.lower() not in MEDIA_EXTS:
                                    break

                                out_path = target_dir / f"{idx:04d}{suffix.lower()}"
                                bytes_written = 0
                                with out_path.open("wb") as fp:
                                    async for chunk in resp.content.iter_chunked(65536):
                                        fp.write(chunk)
                                        bytes_written += len(chunk)

                                if bytes_written == 0:
                                    out_path.unlink(missing_ok=True)
                                    log_info(
                                        f"[Media] Empty 0-byte response for {media_url}"
                                    )
                                    break

                                completed += 1
                                if total > 4:
                                    await tracker.update(
                                        f"⏳ Downloading files... ({completed}/{total})"
                                    )
                                return out_path
                        except Exception as e:
                            log_info(
                                f"[Media] Fetch attempt {attempt + 1} failed for {media_url}: "
                                f"{type(e).__name__}: {e}"
                            )
                            if attempt == 0:
                                await asyncio.sleep(0.5)

            return None

        async with aiohttp.ClientSession(
            timeout=timeout, headers=default_headers
        ) as session:
            tasks = [
                fetch_one(session, i, candidates, hdrs)
                for i, (candidates, hdrs) in enumerate(entries)
            ]
            results = await asyncio.gather(*tasks)

        downloaded = [
            p for p in results if p is not None and p.exists() and p.stat().st_size > 0
        ]
        return sorted(downloaded, key=natural_sort_key)

    async def fallback_cli_download(
        self, url: str, target_dir: Path, max_file_mb: int
    ) -> tuple[list[Path], str | None, str | None]:
        """Fallback for complex extractors (ugoira, m3u8 streams, yt-dlp videos)."""
        gdl_cmd = self._gdl_base_cmd() + [
            "--write-metadata",
            "-D",
            str(target_dir),
            url,
        ]
        proc = await asyncio.create_subprocess_exec(
            *gdl_cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, gdl_err = await asyncio.wait_for(proc.communicate(), timeout=120)
        except asyncio.TimeoutError:
            proc.kill()
            raise RuntimeError("Download timed out after 2 minutes.")

        files = [
            p
            for p in target_dir.iterdir()
            if p.is_file() and p.suffix.lower() in MEDIA_EXTS and p.stat().st_size > 0
        ]

        if not files:
            if gdl_err:
                gdl_err_str = gdl_err.decode("utf-8", errors="replace").strip()
                log_info(f"[gallery-dl stderr] {gdl_err_str}")
                await self.notify_cookie_expiry(url, gdl_err_str)

            vid_cap = max(1, max_file_mb - 1)
            fmt = (
                f"bv*[filesize_approx<{vid_cap}M]+ba[filesize_approx<2M]/"
                f"b[filesize_approx<{max_file_mb}M]/"
                f"bv*[height<=480]+ba/b[height<=480]/"
                f"bv*[height<=360]+ba/b[height<=360]/b"
            )
            yt_cmd = [
                sys.executable,
                "-m",
                "yt_dlp",
                "--write-info-json",
                "--no-playlist",
                "-f",
                fmt,
                "--merge-output-format",
                "mp4",
                "-o",
                str(target_dir / "%(id)s.%(ext)s"),
            ]
            if host_matches(url, ("bilibili.com", "b23.tv")):
                yt_cmd += [
                    "--http-chunk-size",
                    "10M",
                    "--add-headers",
                    "Referer:https://www.bilibili.com/",
                    "--user-agent",
                    (
                        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                    ),
                ]
            if self.cookies_file.exists():
                yt_cmd += ["--cookies", str(self.cookies_file)]
            yt_cmd.append(url)

            proc = await asyncio.create_subprocess_exec(
                *yt_cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                _, yt_err = await asyncio.wait_for(proc.communicate(), timeout=120)
            except asyncio.TimeoutError:
                proc.kill()
                raise RuntimeError("Video download timed out after 2 minutes.")

            if yt_err:
                yt_err_str = yt_err.decode("utf-8", errors="replace").strip()
                log_info(f"[yt-dlp stderr] {yt_err_str}")
                await self.notify_cookie_expiry(url, yt_err_str)

            files = [
                p
                for p in target_dir.iterdir()
                if p.is_file() and p.suffix.lower() in MEDIA_EXTS and p.stat().st_size > 0
            ]

        author, body = extract_metadata_from_dir(target_dir)
        return sorted(files, key=natural_sort_key), author, body

    async def prompt_large_upload(
        self, message: discord.Message, count: int, mode: str, user_name: str
    ) -> tuple[bool, discord.Message]:
        deadline_ts = int(time.time()) + 30
        deadline_str = f"<t:{deadline_ts}:R>"
        view = ConfirmUploadView(message.author.id, count, mode, user_name)
        prompt_text = get_caim_line(
            mode, "prompt", count=count, deadline=deadline_str, user=user_name
        )
        prompt_msg = await message.reply(
            prompt_text, view=view, mention_author=False
        )
        await self.record_bot_message(message.id, prompt_msg)
        await view.wait()
        if not view.confirmed:
            if view.confirmed is None:
                try:
                    await prompt_msg.edit(
                        content=get_caim_line(mode, "timeout", user=user_name),
                        view=None,
                    )
                except discord.HTTPException:
                    pass
            return False, prompt_msg
        return True, prompt_msg
      
    async def process_message_targets(
        self, message: discord.Message, targets: list[tuple[str, bool]]
    ):
        if not targets:
            return

        in_maint, maint_reason = self.get_maintenance_state()
        if in_maint:
            now = time.monotonic()
            last_sent = self.maint_notice_cooldowns.get(message.channel.id, 0.0)
            if now - last_sent >= 60.0:
                self.maint_notice_cooldowns[message.channel.id] = now
                try:
                    sent = await message.reply(
                        f"🔧 **{maint_reason}** (Auto-embedding is paused until I'm back!)",
                        mention_author=False,
                    )
                    await self.record_bot_message(message.id, sent)
                except discord.HTTPException:
                    pass
            return

        for url, is_spoiler in targets:
            if message.id in self.deleted_sources:
                break
            async with self.download_semaphore:
                await self.handle_url(message, url, is_spoiler)

    def next_greeting(self, user_name: str) -> str:
        """Cycles through Caim's greeting lines in shuffled order without back-to-back repeats."""
        if not self._greet_bag:
            pool = (
                list(CAIM_DIALOGUE["happy"]["greet"])
                + list(CAIM_DIALOGUE["blunt"]["greet"])
            )
            random.shuffle(pool)
            if len(pool) > 1 and pool[-1] == self._last_greet:
                pool[0], pool[-1] = pool[-1], pool[0]
            self._greet_bag = pool
        template = self._greet_bag.pop()
        self._last_greet = template
        return template.format(user=user_name)

    @commands.hybrid_command(
        name="hi",
        aliases=["hello", "hey", "yo"],
        description="Say hi to Caim! (or check if he's awake).",
    )
    async def greet_command(self, ctx: commands.Context):
        """Quick alive-check / in-character greeting from Caim."""
        await ctx.reply(
            self.next_greeting(ctx.author.display_name),
            mention_author=False,
        )

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot or not message.content:
            return

        if message.channel.id in self.ignored_channels:
            return

        targets = self.extract_matching_urls(message.content)
        if targets:
            await self.process_message_targets(message, targets)
            return

        if self.bot.user is not None:
            uid = self.bot.user.id
            is_direct_mention = (
                f"<@{uid}>" in message.content or f"<@!{uid}>" in message.content
            )
            if is_direct_mention and not message.content.lstrip().startswith("!"):
                now = time.monotonic()
                if now - self.greet_cooldowns.get(message.channel.id, 0.0) >= 3.0:
                    self.greet_cooldowns[message.channel.id] = now
                    try:
                        await message.reply(
                            self.next_greeting(message.author.display_name),
                            mention_author=False,
                        )
                    except discord.HTTPException:
                        pass

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message):
        if after.author.bot or not after.content:
            return

        if before.content == after.content:
            return

        if after.channel.id in self.ignored_channels:
            return

        before_urls = {url for url, _ in self.extract_matching_urls(before.content or "")}
        after_targets = self.extract_matching_urls(after.content)
        new_targets = [
            (url, is_spoiler)
            for url, is_spoiler in after_targets
            if url not in before_urls
        ]
        await self.process_message_targets(after, new_targets)

    async def handle_url(self, message: discord.Message, url: str, is_spoiler: bool):
        try:
            await message.add_reaction("⏳")
        except discord.HTTPException:
            pass

        mode = random.choice(("happy", "blunt"))
        user_name = message.author.display_name
        tracker = StatusTracker(message, cog=self)
        tracker.start_watchdog(mode, user_name)
        prompted = False

        guild_limit = (
            max(message.guild.filesize_limit, DEFAULT_DM_UPLOAD_LIMIT) if message.guild else DEFAULT_DM_UPLOAD_LIMIT
        )
        max_batch_bytes = int(guild_limit * 0.90)
        max_file_bytes = int(guild_limit * 0.85)
        max_file_mb = max(1, int(guild_limit / (1024 * 1024)))
        is_bilibili = host_matches(url, ("bilibili.com", "b23.tv"))

        try:
            eh_match = EXHENTAI_GALLERY_REGEX.search(url)
            if eh_match:
                gid, token = eh_match.groups()
                await self.handle_exhentai(message, url, gid, token, is_spoiler)
                await tracker.delete()
                return

            if host_matches(url, DOUJINSHI_COVER_DOMAINS):
                handled = await self.handle_doujinshi_cover(message, url, is_spoiler)
                if handled:
                    await tracker.delete()
                    return

            is_twitter = bool(TWITTER_STATUS_REGEX.search(url))
            fx_author = None
            fx_body = None
            ref_author = None
            ref_body = None
            fx_media_entries: list[tuple[list[str], dict]] = []

            t0 = time.monotonic()
            if is_twitter:
                (media_entries, pre_author, pre_body), (
                    fx_author,
                    fx_body,
                    ref_author,
                    ref_body,
                    fx_media_entries,
                ) = await asyncio.gather(
                    self.resolve_gallery_dl(url),
                    self.fetch_twitter_details(url),
                )
                if not media_entries and fx_media_entries:
                    log_info(
                        f"[Media] Using fxtwitter media fallback ({len(fx_media_entries)} URLs)"
                    )
                    media_entries = fx_media_entries
            else:
                media_entries, pre_author, pre_body = await self.resolve_gallery_dl(url)

            log_info(
                f"[Media] Resolved {len(media_entries)} URLs in {time.monotonic() - t0:.1f}s"
            )

            if message.id in self.deleted_sources:
                return

            if len(media_entries) > 10:
                prompted = True
                await tracker.delete()
                confirmed, prompt_msg = await self.prompt_large_upload(
                    message, len(media_entries), mode, user_name
                )
                tracker.msg = prompt_msg
                if not confirmed or message.id in self.deleted_sources:
                    return
                tracker.start_watchdog(mode, user_name)

            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                files: list[Path] = []
                dl_author = None
                dl_body = None

                t1 = time.monotonic()
                if media_entries:
                    files = await self.parallel_download_urls(
                        media_entries, tmp_path, tracker
                    )
                    log_info(
                        f"[Media] Parallel downloaded {len(files)}/{len(media_entries)} "
                        f"in {time.monotonic() - t1:.1f}s"
                    )

                if message.id in self.deleted_sources:
                    return

                if not files and not (is_twitter and not fx_media_entries):
                    log_info("[Media] Falling back to CLI downloader...")
                    t_fb = time.monotonic()
                    files, dl_author, dl_body = await self.fallback_cli_download(
                        url, tmp_path, max_file_mb
                    )

                if not files and (
                    "xhslink.com" in url.lower() or "xiaohongshu.com" in url.lower()
                ):
                    log_info("[Media] Trying fxrednote fallback...")
                    xhs_entries, xhs_author, xhs_body = (
                        await self.fetch_rednote_fallback(url)
                    )
                    if xhs_entries:
                        files = await self.parallel_download_urls(
                            xhs_entries, tmp_path, tracker
                        )
                        dl_author = dl_author or xhs_author
                        dl_body = dl_body or xhs_body

                if not files and BILIBILI_DYNAMIC_REGEX.search(url):
                    log_info("[Media] Trying Bilibili dynamic API fallback...")
                    bili_entries, bili_author, bili_body = (
                        await self.fetch_bilibili_dynamic_fallback(url)
                    )
                    if bili_entries:
                        files = await self.parallel_download_urls(
                            bili_entries, tmp_path, tracker
                        )
                    dl_author = dl_author or bili_author
                    dl_body = dl_body or bili_body

                if message.id in self.deleted_sources:
                    return

                author = dl_author or pre_author or fx_author
                body = dl_body or pre_body or fx_body

                if body:
                    body = await expand_short_urls(body)
                if ref_body:
                    ref_body = await expand_short_urls(ref_body)

                translation = None
                ref_translation = None
                tl_tasks = []
                if body:
                    tl_tasks.append(translate_to_english(body))
                if ref_body:
                    tl_tasks.append(translate_to_english(ref_body))

                if tl_tasks:
                    tl_results = await asyncio.gather(*tl_tasks)
                    idx_tl = 0
                    if body:
                        translation = tl_results[idx_tl]
                        idx_tl += 1
                    if ref_body:
                        ref_translation = tl_results[idx_tl]

                header, preview_urls = format_post_header(
                    author,
                    body,
                    url,
                    translation=translation,
                    ref_author=ref_author,
                    ref_body=ref_body,
                    ref_translation=ref_translation,
                    is_spoiler=is_spoiler,
                )
                if is_spoiler:
                    header = f"||{header}||"

                link_view = SourceLinkView(
                    url,
                    author_id=message.author.id,
                    source_msg_id=message.id,
                    cog=self,
                )

                if not files:
                    if is_bilibili and await self.post_bilibili_embed_fallback(
                        message, url, is_spoiler, tracker
                    ):
                        return
                    if is_twitter and (translation or ref_translation or ref_body):
                        allow_embed = bool(preview_urls) and not is_spoiler
                        sent = await message.channel.send(
                            content=header,
                            view=link_view,
                            suppress_embeds=not allow_embed,
                        )
                        await self.record_bot_message(message.id, sent)
                        try:
                            await message.edit(suppress=True)
                        except discord.HTTPException:
                            pass
                        await tracker.delete()
                    elif not is_twitter or fx_media_entries or tracker.msg:
                        await tracker.update(
                            get_caim_line(mode, "fail", user=user_name), force=True
                        )
                    return

                if not prompted and len(files) > 10:
                    await tracker.delete()
                    confirmed, prompt_msg = await self.prompt_large_upload(
                        message, len(files), mode, user_name
                    )
                    tracker.msg = prompt_msg
                    if not confirmed or message.id in self.deleted_sources:
                        return
                    tracker.start_watchdog(mode, user_name)

                raw_total_bytes = sum(f.stat().st_size for f in files)
                raw_mb = raw_total_bytes / (1024 * 1024)

                if len(files) > 3 and raw_total_bytes > GALLERY_OPTIMIZE_THRESHOLD:
                    target_bytes = min(max_file_bytes, GALLERY_TARGET_FILE_BYTES)
                else:
                    target_bytes = max_file_bytes

                has_oversized_video = any(
                    f.suffix.lower() in VIDEO_EXTS
                    and f.stat().st_size > max_file_bytes
                    for f in files
                )
                if tracker.msg is not None or raw_mb > 15 or has_oversized_video:
                    status_label = (
                        f"⏳ Compressing video ({raw_mb:.1f} MB)..."
                        if has_oversized_video and len(files) == 1
                        else f"⏳ Optimizing {len(files)} files ({raw_mb:.1f} MB total)..."
                    )
                    await tracker.update(status_label, force=True)

                async def _optimize_one(f: Path) -> Path:
                    if (
                        f.suffix.lower() in VIDEO_EXTS
                        and f.stat().st_size > max_file_bytes
                    ):
                        shrunk = await compress_video_to_limit(f, max_file_bytes)
                        return shrunk if shrunk is not None else f
                    return await asyncio.to_thread(
                        optimize_image, f, max_file_bytes, target_bytes
                    )

                t2 = time.monotonic()
                compressed = await asyncio.gather(
                    *(_optimize_one(f) for f in files)
                )
                processed_files = [
                    p for p in compressed if p.stat().st_size <= max_file_bytes
                ]
                final_mb = sum(p.stat().st_size for p in processed_files) / (
                    1024 * 1024
                )
                log_info(
                    f"[Media] Optimized {raw_mb:.1f} MB -> {final_mb:.1f} MB "
                    f"in {time.monotonic() - t2:.1f}s"
                )

                if not processed_files:
                    if is_bilibili and await self.post_bilibili_embed_fallback(
                        message, url, is_spoiler, tracker
                    ):
                        return
                    await tracker.update(
                        get_caim_line(
                            mode, "too_large", user=user_name, limit=max_file_mb
                        ),
                        force=True,
                    )
                    return

                batches: list[list[Path]] = []
                current_batch: list[Path] = []
                current_size = 0

                for path in processed_files:
                    size = path.stat().st_size
                    if current_batch and (
                        len(current_batch) >= 10
                        or current_size + size > max_batch_bytes
                    ):
                        batches.append(current_batch)
                        current_batch = []
                        current_size = 0
                    current_batch.append(path)
                    current_size += size

                if current_batch:
                    batches.append(current_batch)

                uploaded_any = False
                batch_msg_ids: list[int] = []
                for idx, batch in enumerate(batches):
                    if message.id in self.deleted_sources:
                        break
                    if tracker.msg is not None or len(batches) > 1:
                        await tracker.update(
                            f"⏳ Uploading batch {idx + 1}/{len(batches)} to Discord "
                            f"({len(batch)} files)...",
                            force=True,
                        )
                    t_up = time.monotonic()
                    discord_files = [
                        discord.File(str(path), spoiler=is_spoiler) for path in batch
                    ]
                    sent = await message.channel.send(
                        files=discord_files,
                        suppress_embeds=True,
                    )
                    await self.record_bot_message(message.id, sent)
                    batch_msg_ids.append(sent.id)
                    log_info(
                        f"[Media] Uploaded batch {idx + 1}/{len(batches)} "
                        f"in {time.monotonic() - t_up:.1f}s"
                    )
                    uploaded_any = True

                if uploaded_any and message.id not in self.deleted_sources:
                    allow_embed = bool(preview_urls) and not is_spoiler
                    header_view = SourceLinkView(
                        url,
                        author_id=message.author.id,
                        source_msg_id=message.id,
                        cog=self,
                        extra_msg_ids=batch_msg_ids,
                    )
                    sent_header = await message.channel.send(
                        content=header,
                        view=header_view,
                        suppress_embeds=not allow_embed,
                    )
                    await self.record_bot_message(message.id, sent_header)
                    try:
                        await message.edit(suppress=True)
                    except discord.HTTPException:
                        pass
                    await tracker.delete()

        except discord.Forbidden:
            log_info(
                f"[Media] Missing channel permissions in #{getattr(message.channel, 'name', message.channel.id)}"
            )
            try:
                await message.add_reaction("🚫")
            except discord.HTTPException:
                pass
        except Exception as e:
            traceback.print_exc()
            logger.error(f"Error handling {url}: {type(e).__name__}: {e}")
            if message.id not in self.deleted_sources:
                if "timed out" in str(e).lower():
                    await tracker.update(
                        get_caim_line(mode, "timeout_dl", user=user_name), force=True
                    )
                else:
                    await tracker.update(
                        f"{get_caim_line(mode, 'fail', user=user_name)}\n(`{type(e).__name__}: {e}`)",
                        force=True,
                    )
        finally:
            tracker.stop_watchdog()
            try:
                await message.remove_reaction("⏳", self.bot.user)
            except discord.HTTPException:
                pass


async def setup(bot: commands.Bot):
    await bot.add_cog(MediaCog(bot))