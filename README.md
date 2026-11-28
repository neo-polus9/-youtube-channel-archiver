# Autonomous Content Archiving Pipeline

> v1.0.1 — Production-grade **full-channel archiver** for **YouTube and TikTok**, built on yt-dlp — one command, auto-detected platform, structured output, retries, incremental backups.

A **production-grade** channel archiver using yt-dlp. Paste a channel URL; the platform is detected from the URL and the same pipeline downloads every video the channel has.

---

## 🚀 Production Features

| Feature | Description |
|---------|-------------|
| **Multi-Platform** | YouTube and TikTok via one pipeline (auto-detected from the URL) |
| **Structured Directories** | `/Platform/ChannelName/Year/VideoTitle/` organization |
| **Retry Logic** | Exponential backoff: 3 attempts (5s → 10s between attempts) |
| **Incremental Backups** | `archive_<platform>.log` skips already-downloaded videos |
| **Metadata Extraction** | `.info.json`, `.description`, thumbnails |
| **Optional Cookies** | Cookie file or browser cookies for channels that require login |
| **Dual Logging** | `pipeline.log` + `error.log` |

---

## Prerequisites

These are **system dependencies** — they are not Python packages and are not installed by `requirements.txt`:

| Dependency | Why |
|------------|-----|
| **Python 3.10+** | Runtime for the archiver |
| **Node.js** (or **Deno**) | JavaScript runtime required by yt-dlp to solve YouTube's JS challenge. Node is preferred when both are present. Without either, some YouTube formats/streams may fail to resolve |
| **ffmpeg** | Merges video + audio streams into a single `.mp4` |

Verify:

```bash
python3 --version
node --version    # or: deno --version
ffmpeg -version
```

---

## First-Time Setup

```bash
git clone https://github.com/neo-polus9/-youtube-channel-archiver.git
cd ./-youtube-channel-archiver   # leading dash: prefix with ./ or cd misreads it as an option
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

`requirements.txt` requires **yt-dlp version 2026.11.23 or newer** (pinned as `yt-dlp[default]>=2026.11.23`; yt-dlp releases use date-style version numbers, so this is its latest version, not a calendar date). TikTok extraction fixes landed in that release, so older versions are not supported.

---

## Usage

One command, either platform:

```bash
source venv/bin/activate
python3 downloader.py                       # prompted for the URL
python3 downloader.py https://www.youtube.com/@somechannel
python3 downloader.py https://www.tiktok.com/@someuser
```

### Cookies (optional)

Public channels work without cookies. Pass them when a channel requires login:

| Method | Flag | Environment variable |
|--------|------|----------------------|
| Netscape-format cookie file | `--cookies cookies.txt` | `ARCHIVER_COOKIES=/path/cookies.txt` |
| Browser cookies | `--cookies-from-browser firefox` (also `chrome`, `edge`, `brave`, …; optional `:PROFILE` suffix) | `ARCHIVER_COOKIES_FROM_BROWSER=firefox` |

A flag overrides its environment variable; setting both a file and a browser is an error.

---

## Output Structure

Everything lands in the same normalized shape, under a per-platform folder:

```
downloads/
├── YouTube/
│   └── ChannelName/
│       └── 2024/
│           └── Video Title/
│               ├── Video Title.mp4
│               ├── Video Title.info.json
│               ├── Video Title.description
│               └── Video Title.jpg
└── TikTok/
    └── username/
        └── 2026/
            └── Video Title/ …
```

The channel folder uses the first available of `uploader` → `channel` → `creator` (each platform populates a different field).

State files live next to the script: `archive_youtube.log` / `archive_tiktok.log`, `pipeline.log`, `error.log`, and `failed_downloads_<platform>_<timestamp>.json`. All are local state, excluded from the repository via `.gitignore`.

---

## Troubleshooting

**403 Errors (YouTube):** Upgrade yt-dlp:
```bash
python3 -m pip install -U 'yt-dlp[default]'
```

**`ModuleNotFoundError: No module named 'yt_dlp.extractor.<something>'`:** the yt-dlp install is corrupted (files deleted, e.g. by an over-eager antivirus/content filter). Repair it:
```bash
python3 -m pip install --force-reinstall --no-deps yt-dlp
```

**`failed_downloads_*.json` report:** with `ignoreerrors` enabled, yt-dlp skips broken/unavailable videos instead of aborting the whole channel. Those failures are collected and written to `failed_downloads_<platform>_<timestamp>.json` (with per-video error messages) instead of silently reporting success.

**Hangs at `[youtube:tab] Downloading webpage`:** usually a broken or filtered IPv6 route. Current yt-dlp versions ignore the old `force_ipv4` option; this project uses `source_address: 0.0.0.0` to force IPv4.

**Skipped EJS challenge solver / missing formats:** `requirements.txt` declares `yt-dlp[default]`, which bundles the challenge-solver companion package instead of enabling runtime downloads of remote scripts from GitHub. Also make sure Node.js or Deno is on your `PATH` (see [Prerequisites](#prerequisites)) — the solver scripts still need a JS runtime to execute.

---

## Tests

Stdlib-only unit tests, no network access:

```bash
python3 -m unittest discover -s tests -v
```

They cover URL → platform detection, per-platform yt-dlp option building (including the output-template fallbacks), cookie resolution (flags, env vars, conflicts), and the CLI behaviour (exit codes, prompts).

---

## Portfolio Summary

This pipeline demonstrates:
- **Multi-Platform API Integration** - one yt-dlp pipeline across YouTube and TikTok via a platform config table
- **Error Resilience** - Exponential backoff retry patterns
- **Data Organization** - Structured file system architecture
- **Incremental Processing** - Efficient delta synchronization
- **Production Logging** - Audit trails and error tracking
