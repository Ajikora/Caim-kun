"""Domain allow/ignore lists, embed-fixer parsing, URL normalization, and SSRF validation."""

import asyncio
import ipaddress
import re
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlencode, urlparse

from media.state import CONFIG_DIR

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
TWITTER_HANDLE_STATUS_REGEX = re.compile(
    r"https?://(?:www\.)?(?:twitter|x)\.com/([^/]+)/status/(\d+)"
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
DOMAIN_TOKEN_REGEX = re.compile(
    r"(?:https?://)?([a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+)",
    re.IGNORECASE,
)

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
MEDIA_EXTS = IMAGE_EXTS | {".gif", ".mp4", ".mov", ".webm"}
VIDEO_EXTS = {".mp4", ".mov", ".webm", ".mkv", ".m4v"}

FIXERS_MD_URL = "https://raw.githubusercontent.com/Kyrela/FixTweetBot/main/FIXERS.md"
FIXERS_CACHE_FILE = CONFIG_DIR / "embed_fixers.json"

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

# Live map used by normalize_url(); mutate in place so all importers see updates
EMBED_FIXER_MAP: dict[str, str] = dict(BASE_EMBED_FIXER_MAP)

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

SUPPORTED_PLATFORMS: tuple[tuple[str, str], ...] = (
    ("twitter", "Twitter / X"),
    ("instagram", "Instagram"),
    ("tiktok", "TikTok"),
    ("pixiv", "Pixiv"),
    ("bilibili", "Bilibili"),
    ("xiaohongshu", "Xiaohongshu / RedNote"),
    ("bluesky", "Bluesky"),
    ("reddit", "Reddit"),
    ("threads", "Threads"),
    ("doujinshi", "Doujinshi Cards"),
    ("boorus", "Boorus & Art Sites"),
    ("other", "Other Supported Sites"),
)
PLATFORM_LABELS: dict[str, str] = dict(SUPPORTED_PLATFORMS)

PLATFORM_DOMAINS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("twitter", ("x.com", "twitter.com")),
    ("instagram", ("instagram.com", "instagr.am")),
    ("tiktok", ("tiktok.com",)),
    ("pixiv", ("pixiv.net", "pximg.net")),
    ("bilibili", ("bilibili.com", "b23.tv")),
    ("xiaohongshu", ("xiaohongshu.com", "xhslink.com", "rednote.com")),
    ("bluesky", ("bsky.app",)),
    ("reddit", ("reddit.com", "redd.it", "i.redd.it")),
    ("threads", ("threads.net", "threads.com")),
    (
        "doujinshi",
        (
            "e-hentai.org",
            "exhentai.org",
            "nhentai.net",
            "hitomi.la",
            "myreadingmanga.info",
            "hentainexus.com",
        ),
    ),
    (
        "boorus",
        (
            "danbooru.donmai.us",
            "gelbooru.com",
            "safebooru.org",
            "yande.re",
            "konachan.com",
            "konachan.net",
            "sankakucomplex.com",
            "nozomi.la",
            "rule34.xxx",
            "e621.net",
            "e926.net",
            "booru.allthefallen.moe",
            "skeb.jp",
            "poipiku.com",
            "furaffinity.net",
            "deviantart.com",
            "artstation.com",
            "newgrounds.com",
            "kemono.su",
            "kemono.party",
            "coomer.su",
            "lofter.com",
            "tumblr.com",
            "weibo.com",
            "pinterest.com",
            "imgur.com",
        ),
    ),
)


def classify_platform(normalized_url: str) -> str:
    """Maps a normalized URL (or embed-fixer URL) to its canonical platform toggle key."""
    for platform, domains in PLATFORM_DOMAINS:
        if host_matches(normalized_url, domains):
            return platform
    canon = normalize_url(normalized_url)
    if canon != normalized_url:
        for platform, domains in PLATFORM_DOMAINS:
            if host_matches(canon, domains):
                return platform
    return "other"


def extract_url_matches(content: str) -> list[tuple[str, bool]]:
    """Extracts non-skipped (clean_url, is_spoiler) pairs, honoring <url>, !url, and ||!url|| skips."""
    if not content:
        return []

    results: list[tuple[str, bool]] = []
    for match in URL_REGEX.finditer(content):
        left_bracket, raw_url, right_bracket = match.groups()
        if left_bracket == "<" and right_bracket == ">":
            continue

        start = match.start()
        if (
            left_bracket == ""
            and start > 0
            and content[start - 1] == "!"
            and (
                start == 1
                or content[start - 2].isspace()
                or content[start - 2] in "|([{\"'<"
            )
        ):
            continue

        clean_url = clean_extracted_url(raw_url)
        if not clean_url:
            continue

        before = content[:start]
        after = content[start + len(left_bracket) + len(clean_url) :]
        is_spoiler = before.count("||") % 2 == 1 and "||" in after
        results.append((clean_url, is_spoiler))
    return results


def clean_extracted_url(raw_url: str) -> str:
    """Strips trailing spoiler bars, punctuation, and unbalanced closing brackets from an extracted URL."""
    url = raw_url.rstrip("|.,!?;\"'")
    while url.endswith(")") and url.count(")") > url.count("("):
        url = url[:-1].rstrip("|.,!?;\"'")
    while url.endswith("]") and url.count("]") > url.count("["):
        url = url[:-1].rstrip("|.,!?;\"'")
    return url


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
    """Rewrites embed-fixer domains to canonical URLs and normalizes Bilibili/X links."""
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


def unwrap_pixiv_jump(url: str) -> str:
    """Converts absolute or relative pixiv jump.php redirects back into direct URLs."""
    match = PIXIV_JUMP_REGEX.match(url.strip())
    if match:
        return unquote(match.group(1))
    return url.strip()


def host_matches(url: str, domains: tuple[str, ...]) -> bool:
    """Returns True if url's hostname matches or is a subdomain of any domain in domains."""
    host = urlparse(url).netloc.lower()
    return any(host == d or host.endswith(f".{d}") for d in domains)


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


def natural_sort_key(path: Path):
    """Keeps page 2 ahead of page 10 in multi-image galleries."""
    return [
        int(part) if part.isdigit() else part.lower()
        for part in re.split(r"(\d+)", path.name)
    ]


BLOCKED_HOST_SUFFIXES = (".local", ".internal", ".localhost", ".home.arpa", ".lan")


def is_public_ip(ip_str: str) -> bool:
    """Returns True only if ip_str is a valid globally routable public IP address."""
    try:
        ip_obj = ipaddress.ip_address(ip_str.split("%", 1)[0])
    except ValueError:
        return False

    if isinstance(ip_obj, ipaddress.IPv6Address):
        if ip_obj.ipv4_mapped is not None:
            ip_obj = ip_obj.ipv4_mapped
        elif ip_obj.sixtofour is not None and not is_public_ip(str(ip_obj.sixtofour)):
            return False
        elif ip_obj.teredo is not None:
            server_ip, client_ip = ip_obj.teredo
            if not (is_public_ip(str(server_ip)) and is_public_ip(str(client_ip))):
                return False

    return bool(
        ip_obj.is_global
        and not (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        )
    )


def is_safe_public_url(url: str) -> bool:
    """Synchronous check blocking non-HTTP(S) schemes, userinfo, local hostnames, and private IP literals."""
    try:
        parsed = urlparse(url)
    except ValueError:
        return False

    if parsed.scheme not in ("http", "https"):
        return False

    if parsed.username is not None or parsed.password is not None:
        return False

    try:
        _ = parsed.port
    except ValueError:
        return False

    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        return False
    if host == "localhost" or host.endswith(BLOCKED_HOST_SUFFIXES):
        return False

    try:
        ipaddress.ip_address(host.split("%", 1)[0])
        return is_public_ip(host)
    except ValueError:
        return True


async def validate_public_url(url: str) -> bool:
    """Validates URL scheme, hostname, and DNS resolution to guard against SSRF."""
    if not is_safe_public_url(url):
        return False

    host = (urlparse(url).hostname or "").strip().rstrip(".")
    if not host:
        return False

    try:
        ipaddress.ip_address(host)
        return is_public_ip(host)
    except ValueError:
        pass

    try:
        loop = asyncio.get_running_loop()
        infos = await loop.getaddrinfo(host, None)
    except OSError:
        return False

    resolved_ips = [info[4][0] for info in infos if info and info[4]]
    if not resolved_ips:
        return False
    return all(is_public_ip(ip) for ip in resolved_ips)
