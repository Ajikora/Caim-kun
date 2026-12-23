# Caim-kun

A Discord media-embedding bot themed after [**Caim**](https://gbf.wiki/Caim) from *Granblue Fantasy* (The cutest boy in all the skies! ( ◡̀  ̫ ◡́) ✧). Built with `discord.py`, `gallery-dl`, `yt-dlp`, `ffmpeg`, and `shazamio`.

Inspired by BeatButton's [beattie](https://github.com/BeatButton/beattie) bot [In loving memory of a really good discord bot (｡•́︿•̀｡)].

## What It Does

* **Direct Media Uploads:** Automatically detects links from X/Twitter, Pixiv, Bilibili, Xiaohongshu, Instagram, TikTok, Bluesky, Reddit, Threads, boorus, and dozens of other `gallery-dl` / `yt-dlp` sites, downloading and uploading the actual images and videos straight into Discord.
* **Automatic Link Cleanup & Already-Fixed Links:** Rewrites third-party embed-fixer domains (`fixupx.com`, `fxtwitter.com`, `vxtwitter.com`, `vxtiktok.com`, `ddinstagram.com`, `phixiv.net`, etc.), strips tracking parameters, and handles trailing X/Twitter suffixes (`/photo/1`, `/video`, `/en`). Already-fixed links still get processed into native uploads normally unless you skip them or turn that platform off!
* **Per-User Platform Toggles (`/autoembed`):** Auto-embedding is **ON** by default for everyone, and every user can independently toggle sites on or off for their own links (like turning off Twitter/X while keeping Instagram or TikTok on) without messing with anyone else in the server.
* **On-Demand Embedding Anytime:** Turned a platform off—or just want Caim to grab one specific post? Ping `@Caim-kun` with a link (or ping him while replying to someone else's link), reply to Caim-kun with a link, run `/embed` (`!embed`), or right-click **Apps -> Embed Media**. All of those work even if you toggled that platform off!
* **Flexible Skip Tricks (`<url>` vs `!url`):** Wrap a link in `<https://...>` to make both Caim and Discord ignore it, or stick a `!` right in front like `!https://...` (or `||!https://...||`) so Caim skips just that link while leaving Discord's native or fixer embed intact.
* **Smart Compression & Galleries:** Converts heavy PNGs to WebP/JPEG, compresses oversized videos via `ffmpeg` to fit the server's upload cap, and asks for confirmation before uploading galleries larger than 10 files.
* **Captions, QRT Layout & Upgraded Translations:** Preserves post captions, quoted/replied tweets, and spoiler tags (`||link||`). Quote-tweets put the OP author link and OP commentary right at the top with the quoted post (`↳ 💬 @handle`) neatly underneath so the quote doesn't split the OP up—and if the quoted post needs a translation, it stays tucked inside the same quote block instead of repeating the arrow and handle. Server admins can also switch whether captions appear **above** or **below** uploaded media with `/captions`. Non-English captions use `fxtwitter`'s Grok/FxEmbed translations on Twitter/X when available and fall back to Google Translate otherwise.
* **Doujinshi Metadata Cards:** Posts clean cover and tag embeds (with mirror/search links) for E-Hentai, ExHentai, nhentai, Hitomi, and MyReadingManga (Gayyyy) instead of failing to embed, embedding a generic link preview, or flooding Discord channels with every page if you are using a standard link-embedder.
* **Sauce & Song Lookup:** Lost the artist behind a piece of fanart or heard a banger in a TikTok clip? Use `/sauce` / `!sauce` (or right-click `Apps -> Find Sauce`) for SauceNAO + reverse-search buttons, or `/song` / `!song` (`Apps -> Find Song`) to Shazam the track right from the video or audio clip.
* **Persistent Controls & Persona:** Includes a `🗑️` delete button that works even after bot restarts, plus Caim-themed status updates, quick on-demand ping/reply acks, toggle dialogue, greetings (`/hi` or pinging `@Caim-kun`—without hijacking normal replies to his attachments!), and admin controls (`/ignore`, `/captions`, `/serverembed`, `/status`).

## Link Tricks, Toggles & Commands

### Per-User Platform Toggles (`/autoembed` or `!autoembed`)
Auto-embedding starts **ON** for all users across every supported platform (`twitter`, `instagram`, `tiktok`, `pixiv`, `bilibili`, `xiaohongshu`, `bluesky`, `reddit`, `threads`, `doujinshi`, `boorus`, and `other`).
* Run `/autoembed` (or `!autoembed`) with no arguments to pop open an interactive menu with per-platform toggles plus **Turn All ON (Default)** / **Turn All OFF** buttons.
* Or set one directly: `/autoembed platform:twitter state:off` (or `all` to flip everything at once).
* Your preferences only apply to **your** messages—everyone else in the server keeps their own setup.

### On-Demand Embedding (Works Even When Toggled OFF!)
Even if you've turned auto-embedding off for a site, you can still make Caim grab a link whenever you want:
* **Ping `@Caim-kun`:** Drop `@Caim-kun https://...` or reply to someone else's link message with `@Caim-kun`.
* **Reply to Caim-kun:** Reply directly to any message from Caim-kun with a supported link.
* **`/embed` or `!embed`:** Run `/embed url:<link>` (with an optional `spoiler:True` toggle) or reply to a link message with `!embed`. Also works inside `/ignore`d channels!
* **Right-Click Menu (`Apps -> Embed Media`):** Right-click (or long-press on mobile) any message with a supported link and hit **Apps -> Embed Media** (also works in `/ignore`d channels!).

### Skipping a Link (`!url` vs `<url>`)
* **`!https://...` (or `!http://...`, plus `||!https://...||`):** Caim skips that link completely and leaves Discord's native or fixer embed (`fixupx.com`, `fxtwitter.com`, `vxtwitter.com`, etc.) untouched. Works per-link too, so you can mix normal links and `!` skipped links in the same message.
* **`<https://...>`:** Caim skips it *and* Discord hides the link preview.
* **No skip marker?** Already-fixed links like `fixupx.com`, `fxtwitter.com`, and `vxtwitter.com` are still normalized and uploaded directly by Caim unless you've toggled that platform off in `/autoembed`.

### Server Admin Commands
* **`/serverembed` or `!serverembed` (`respect` / `force_on` / `force_off`, default `respect`):** Requires **Manage Server**. Lets server admins override personal `/autoembed` settings if needed (`respect` follows everyone's personal toggles, `force_on` auto-embeds even if a user turned it off, and `force_off` switches the whole server to on-demand only).
* **`/captions` or `!captions` (`above` / `below`, default `below`):** Requires **Manage Server**. Lets each server choose whether Caim posts captions **above** or **below** the directly uploaded media files (run it blank to toggle).
* **`/ignore` or `!ignore`:** Requires **Manage Channels**. Turns auto-embedding on or off in the current channel (`/embed`, `Embed Media`, `/sauce`, and `/song` still work).
* **`/status` or `!status`:** Shows ping, uptime, maintenance mode, and loaded cogs.
* **Mod Cleanup (`🗑️`):** Anyone with **Manage Messages** can click `🗑️` on Caim's uploads to remove them.

## Why Self-Host Native Uploads Instead of Link-Swapping Fixers?

Public embed-fixer domains and link-rewriting bots are great for zero-setup convenience, but relying on third-party proxy embeds comes with trade-offs that Caim-kun avoids by uploading files directly to Discord:

* **No Proxy Outages or Rate Limits:** Media lives natively on Discord's CDN rather than depending on external proxy servers staying online or unblocked.
* **Complete Multi-Image Galleries:** Instead of squeezing multiple images into a single stitched preview or dropping pages after the fourth image, Caim uploads every file in order across clean batches.
* **Guaranteed File Size Compliance:** Oversized videos and high-res artworks are automatically compressed to match each server's boost tier limit rather than failing to embed.
* **One Workflow for Every Site:** All your discord buddies can paste raw links, already-fixed links, or spoilered links without remembering different domain prefixes for each platform.

## Self-Hosting Notes

This repository contains the bot's source code only; personal tokens, cookies, and runtime logs are (obviously) excluded via `.gitignore`. To run your own instance:

1. **System Requirements:** Python 3.11+ and `ffmpeg` / `ffprobe` installed on your system path.
2. **Discord Bot Setup:** In the [Discord Developer Portal](https://discord.com/developers/applications), enable the **Message Content Intent** under **Bot -> Privileged Gateway Intents** so Caim can detect links and `!` prefix commands.
3. **Environment Variables:** Copy `.env.example` to `.env` in the root directory and fill in your `DISCORD_TOKEN` (required), plus optional `SAUCENAO_API_KEY` and `TRANSLATE_EMOJI` (defaults to `🌐`).
4. **Optional Auth & Cookies:** Place a Netscape-format `cookies.txt` and/or `gallery-dl.json` inside `config/` if you want access to login-walled sites (such as Pixiv, Bilibili, ExHentai, or Xiaohongshu).
5. **Install & Run:**
   ```bash
   python3 -m venv venv
   source venv/bin/activate
   pip install -r requirements.txt
   python bot.py
   ```
