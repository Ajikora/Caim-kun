# Caim-kun

A Discord media-embedding bot themed after [**Caim**](https://gbf.wiki/Caim) from *Granblue Fantasy* (The cutest boy in all the skies! ( ◡̀  ̫ ◡́) ✧). Built with `discord.py`, `gallery-dl`, `yt-dlp`, `ffmpeg`, and `shazamio`.

Inspired by BeatButton's [beattie](https://github.com/BeatButton/beattie) bot [In loving memory of a really good discord bot (｡•́︿•̀｡)].

## What It Does

* **Direct Media Uploads:** Automatically detects links from X/Twitter, Pixiv, Bilibili, Xiaohongshu, Instagram, TikTok, boorus, and dozens of other `gallery-dl` / `yt-dlp` sites, downloading and uploading the actual images and videos straight into Discord.
* **Automatic Link Cleanup:** Rewrites third-party embed-fixer domains (`fxtwitter`, `vxtwitter`, `phixiv`, `vxtiktok`, etc.), strips tracking parameters, and handles trailing X/Twitter suffixes (`/photo/1`, `/video`, `/en`).
* **Smart Compression & Galleries:** Converts heavy PNGs to WebP/JPEG, compresses oversized videos via `ffmpeg` to fit the server's upload cap, and asks for confirmation before uploading galleries larger than 10 files.
* **Captions, Quotes & Translations:** Preserves post captions, quoted/replied tweets, and spoiler tags (`||link||`), and automatically translates non-English captions to English.
* **Doujinshi Metadata Cards:** Posts clean cover and tag embeds (with mirror/search links) for E-Hentai, ExHentai, nhentai, Hitomi, and MyReadingManga (Gayyyy) instead of failing to embed, embedding a generic link preview, or flooding Discord channels with every page if you are using a standard link-embedder.
* **Sauce & Song Lookup:** Lost the artist behind a piece of fanart or heard a banger in a TikTok clip? Use `/sauce` / `!sauce` (or right-click `Apps -> Find Sauce`) for SauceNAO + reverse-search buttons, or `/song` / `!song` (`Apps -> Find Song`) to Shazam the track right from the video or audio clip.
* **Persistent Controls & Persona:** Includes a `🗑️` delete button that works even after bot restarts, plus fun little Caim-themed status updates, greetings (`/hi` or `@Caim-kun`), and admin controls.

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
