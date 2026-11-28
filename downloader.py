#!/usr/bin/env python3
"""
Autonomous Content Archiving Pipeline
======================================
A production-grade channel archiver for YouTube and TikTok using yt-dlp.

Features:
- One pipeline for any supported platform: the URL is auto-detected
- Structured directory organization: /Platform/ChannelName/Year/VideoTitle/
- Retry logic with exponential backoff (up to 3 attempts)
- Incremental backups via archive_<platform>.log
- Metadata extraction to .json files
- Optional cookies (file or browser) for platforms that require login
- Comprehensive logging
"""

import argparse
import json
import logging
import os
import random
import re
import shutil
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

import yt_dlp

# ============================================================================
# CONFIGURATION
# Anchor state files to the script directory so running from a different
# CWD can't silently create a fresh archive log / duplicate downloads.
# ============================================================================

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = str(BASE_DIR / "downloads")
LOG_FILE = str(BASE_DIR / "pipeline.log")
ERROR_LOG_FILE = str(BASE_DIR / "error.log")

MAX_RETRIES = 3
INITIAL_RETRY_DELAY = 5  # seconds

# Cookie settings: CLI flags take precedence over these environment variables
COOKIES_ENV = 'ARCHIVER_COOKIES'
COOKIES_FROM_BROWSER_ENV = 'ARCHIVER_COOKIES_FROM_BROWSER'

# Node is preferred because it is installed here; the Python API does not
# read the yt-dlp CLI user config (~/.config/yt-dlp/config), so this option
# must be supplied explicitly. Fall back to yt-dlp's default (deno).
NODE_EXE = shutil.which('node')
JS_RUNTIMES = {'node': {'path': NODE_EXE}} if NODE_EXE else {'deno': {}}

# Rotating desktop user agents are an anti-throttle measure for YouTube only;
# the other platforms get yt-dlp's own default.
USER_AGENTS = [
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15',
    'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
]

# Structured output: /Channel/Year/VideoTitle/VideoTitle.ext
# The channel folder falls back through uploader -> channel -> creator, since
# each platform populates a different field.
OUTTMPL = os.path.join(
    '%(uploader,channel,creator|Unknown Channel)s',
    '%(upload_date>%Y|Unknown Year)s',
    '%(fulltitle,title)s',
    '%(fulltitle,title)s.%(ext)s'
)


# ============================================================================
# PLATFORM PROFILES
# ============================================================================

@dataclass(frozen=True)
class PlatformProfile:
    """Everything that differs between platforms. Nothing else branches on platform."""
    key: str
    label: str
    hosts: tuple
    format: str
    needs_js: bool
    sleep_interval: int
    max_sleep_interval: int
    sleep_interval_requests: int
    user_agents: tuple = ()

    @property
    def archive_name(self):
        return f"archive_{self.key}.log"


YOUTUBE = PlatformProfile(
    key='youtube', label='YouTube',
    hosts=('youtube.com', 'youtu.be'),
    format='bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best',
    needs_js=True, sleep_interval=5, max_sleep_interval=15, sleep_interval_requests=1,
    user_agents=tuple(USER_AGENTS),
)

TIKTOK = PlatformProfile(
    key='tiktok', label='TikTok',
    hosts=('tiktok.com', 'vm.tiktok.com', 'vt.tiktok.com'),
    # '*' = merge only when both streams exist; never fall back to re-encoding
    format='bestvideo*+bestaudio/best',
    needs_js=False, sleep_interval=2, max_sleep_interval=4, sleep_interval_requests=1,
)


PLATFORMS = (YOUTUBE, TIKTOK)


def detect_platform(url):
    """Pick the PlatformProfile whose host matches the URL, or None if unknown.

    Normalizes scheme case, ports and the www. / m. mobile prefixes, so e.g.
    https://m.youtube.com/@name and https://www.tiktok.com/@name both resolve.
    """
    try:
        parsed = urlparse(url)
        host = parsed.hostname
    except ValueError:
        return None
    if parsed.scheme not in ('http', 'https') or not host:
        return None

    host = host.lower()
    for prefix in ('www.', 'm.'):
        if host.startswith(prefix):
            host = host[len(prefix):]
            break

    for profile in PLATFORMS:
        if host in profile.hosts:
            return profile
    return None


def resolve_cookies(cookies_file=None, cookies_from_browser=None, env=None):
    """Map the cookie flags (or environment variables) onto yt-dlp options.

    Returns {}, {'cookiefile': path} or {'cookiesfrombrowser': spec}.
    Raises ValueError with an actionable message on bad input. A cookie flag on
    the command line overrides both environment variables.
    """
    if env is None:
        env = os.environ
    if not (cookies_file or cookies_from_browser):
        cookies_file = env.get(COOKIES_ENV)
        cookies_from_browser = env.get(COOKIES_FROM_BROWSER_ENV)

    if cookies_file and cookies_from_browser:
        raise ValueError(
            "Use either a cookie file or a browser, not both "
            f"(--cookies / {COOKIES_ENV} vs --cookies-from-browser / {COOKIES_FROM_BROWSER_ENV})."
        )

    if cookies_file:
        if not Path(cookies_file).is_file():
            raise ValueError(f"Cookie file not found: {cookies_file}")
        return {'cookiefile': cookies_file}

    if cookies_from_browser:
        return {'cookiesfrombrowser': cookies_from_browser}

    return {}


# ============================================================================
# LOGGING SETUP
# ============================================================================

def setup_logging(log_file=LOG_FILE, error_log_file=ERROR_LOG_FILE):
    """Configure dual logging: file + console."""
    
    # Main logger
    logger = logging.getLogger('ArchivePipeline')
    if logger.handlers:
        # Already configured - avoid duplicate handlers on repeated instantiation
        return logger
    logger.setLevel(logging.DEBUG)
    
    # File handler - detailed logs
    file_handler = logging.FileHandler(log_file, encoding='utf-8')
    file_handler.setLevel(logging.DEBUG)
    file_format = logging.Formatter(
        '%(asctime)s | %(levelname)-8s | %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S'
    )
    file_handler.setFormatter(file_format)
    
    # Console handler - info and above
    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.INFO)
    console_format = logging.Formatter('[%(levelname)s] %(message)s')
    console_handler.setFormatter(console_format)
    
    # Error file handler
    error_handler = logging.FileHandler(error_log_file, encoding='utf-8')
    error_handler.setLevel(logging.ERROR)
    error_handler.setFormatter(file_format)
    
    logger.addHandler(file_handler)
    logger.addHandler(console_handler)
    logger.addHandler(error_handler)
    
    return logger


# ============================================================================
# ARCHIVING PIPELINE
# ============================================================================

class _ErrorCollector:
    """yt-dlp logger adapter: captures error lines per download attempt."""

    def __init__(self, log):
        self.messages = []
        self._log = log

    def debug(self, msg):
        msg = str(msg)
        # Progress updates are reported by _progress_hook at coarse intervals;
        # don't flood pipeline.log with one line per read chunk.
        if msg.startswith('[download]'):
            return
        self._log.debug(msg)

    def info(self, msg):
        pass  # progress is handled by hooks

    def warning(self, msg):
        self._log.warning(msg)

    def error(self, msg):
        self._log.error(msg)
        self.messages.append(str(msg))


class ContentArchiver:
    """Platform-agnostic channel archiver driven by a PlatformProfile."""

    def __init__(self, profile, cookies=None, output_dir=OUTPUT_DIR, base_dir=BASE_DIR):
        self.profile = profile
        self.cookies = dict(cookies or {})
        self.output_dir = output_dir
        self.base_dir = Path(base_dir)
        self.archive_file = str(self.base_dir / profile.archive_name)
        migrated = self._migrate_legacy_archive()
        self.logger = setup_logging(
            str(self.base_dir / "pipeline.log"),
            str(self.base_dir / "error.log"),
        )
        if migrated:
            self.logger.info(f"Renamed legacy archive.log -> {profile.archive_name} "
                             "so earlier downloads are still skipped")
        self.failed_downloads = []
        self._error_collector = _ErrorCollector(self.logger)
        self._progress_marks = {}
        
        # Ensure output directory exists
        Path(output_dir).mkdir(parents=True, exist_ok=True)
        
        self.logger.info("=" * 60)
        self.logger.info("AUTONOMOUS CONTENT ARCHIVING PIPELINE")
        self.logger.info("=" * 60)
    
    def _migrate_legacy_archive(self):
        """Carry the pre-multi-platform `archive.log` over to `archive_<platform>.log`.

        Older versions archived YouTube under `archive.log`. Without this, the
        first run after upgrading would see an empty archive log and
        re-download the whole channel. Returns True when a rename happened.
        """
        if self.profile.key != YOUTUBE.key:
            return False
        legacy = self.base_dir / 'archive.log'
        if legacy.is_file() and not Path(self.archive_file).exists():
            legacy.rename(self.archive_file)
            return True
        return False

    def get_ydl_options(self):
        """Build yt-dlp options: shared base + the profile's overrides."""
        profile = self.profile
        options = {
            # Format per platform (best quality; ffmpeg merge where applicable)
            'format': profile.format,
            'merge_output_format': 'mp4',
            
            # Structured output: /Platform/Channel/Year/VideoTitle/VideoTitle.ext
            'outtmpl': os.path.join(self.output_dir, profile.label, OUTTMPL),
            
            # Incremental backup - skip already downloaded
            'download_archive': self.archive_file,
            
            # Metadata extraction
            'writeinfojson': True,
            'writedescription': True,
            'writethumbnail': True,
            
            # Error handling.
            # NOTE: with ignoreerrors=True, yt-dlp never raises DownloadError;
            # failures are reported via the custom logger and a non-zero
            # retcode from ydl.download(). The retry logic below checks both.
            'ignoreerrors': True,
            'no_warnings': False,
            'logger': self._error_collector,
            
            # Anti-throttling measures
            'sleep_interval': profile.sleep_interval,
            'max_sleep_interval': profile.max_sleep_interval,
            'sleep_interval_requests': profile.sleep_interval_requests,
            # Make all connections via IPv4. yt-dlp >=2025 uses source_address
            # for this; the old 'force_ipv4' key is silently ignored, which
            # lets connections fall back to a broken/filtered IPv6 route.
            'source_address': '0.0.0.0',

            # Progress hooks
            'progress_hooks': [self._progress_hook],
            'postprocessor_hooks': [self._postprocessor_hook],
            
            # Quiet mode off for summary output; noprogress prevents one log
            # line per downloader read/write chunk.
            'quiet': False,
            'verbose': False,
            'noprogress': True,
        }

        if profile.user_agents:
            options['user_agent'] = random.choice(profile.user_agents)

        # JavaScript challenge solving (YouTube): enable Node when available.
        if profile.needs_js:
            options['js_runtimes'] = JS_RUNTIMES

        options.update(self.cookies)
        return options
    
    def _progress_hook(self, d):
        """Track download progress."""
        if d['status'] == 'downloading':
            downloaded = d.get('downloaded_bytes') or 0
            total = d.get('total_bytes') or d.get('total_bytes_estimate')
            if not total:
                return

            filename = d.get('filename') or d.get('tmpfilename') or 'Unknown'
            key = filename
            percent = downloaded * 100 / total

            for mark in (25, 50, 75, 90):
                if percent >= mark and self._progress_marks.get(key, -1) < mark:
                    self.logger.info(f"… {mark}% of {os.path.basename(filename)}")
                    self._progress_marks[key] = mark
        elif d['status'] == 'finished':
            filename = d.get('filename', 'Unknown')
            self.logger.info(f"✓ Downloaded: {os.path.basename(filename)}")
        elif d['status'] == 'error':
            filename = d.get('filename', 'Unknown')
            self.logger.error(f"✗ Download failed: {filename}")
            self._error_collector.messages.append(f"{filename}: download error reported by progress hook")
    
    def _postprocessor_hook(self, d):
        """Track post-processing (merging, etc.)."""
        if d['status'] == 'finished':
            self.logger.debug(f"Post-processing complete: {d.get('postprocessor')}")
    
    def download_with_retry(self, url):
        """
        Download with exponential backoff retry logic.

        Up to MAX_RETRIES attempts; delays 5s → 10s between attempts.
        """
        for attempt in range(1, MAX_RETRIES + 1):
            self._error_collector.messages.clear()
            try:
                self.logger.info(f"Attempt {attempt}/{MAX_RETRIES}: {url}")

                opts = self.get_ydl_options()
                with yt_dlp.YoutubeDL(opts) as ydl:
                    retcode = ydl.download([url])

                if retcode == 0:
                    self.logger.info("Download completed successfully.")
                    return True

                # yt-dlp finished but reported errors (ignoreerrors=True swallows
                # DownloadError, so the retcode is the source of truth)
                errors = list(self._error_collector.messages)
                detail = errors[-1] if errors else f"yt-dlp exited with code {retcode}"
                self.logger.warning(f"Attempt {attempt} finished with errors: {detail}")

                if attempt < MAX_RETRIES:
                    delay = INITIAL_RETRY_DELAY * (2 ** (attempt - 1))
                    self.logger.info(f"Retrying in {delay} seconds...")
                    time.sleep(delay)
                    continue

                self.logger.error(f"Failed after {MAX_RETRIES} attempts: {url}")
                self.failed_downloads.append({
                    'url': url,
                    'error': detail,
                    'errors': errors,
                    'timestamp': datetime.now().isoformat()
                })
                return False

            except yt_dlp.utils.DownloadError as e:
                delay = INITIAL_RETRY_DELAY * (2 ** (attempt - 1))
                self.logger.warning(f"Download error: {e}")
                
                if attempt < MAX_RETRIES:
                    self.logger.info(f"Retrying in {delay} seconds...")
                    time.sleep(delay)
                else:
                    self.logger.error(f"Failed after {MAX_RETRIES} attempts: {url}")
                    self.failed_downloads.append({
                        'url': url,
                        'error': str(e),
                        'timestamp': datetime.now().isoformat()
                    })
                    return False
                    
            except Exception as e:
                self.logger.error(f"Unexpected error: {e}")
                self.failed_downloads.append({
                    'url': url,
                    'error': str(e),
                    'timestamp': datetime.now().isoformat()
                })
                return False
        
        return False
    
    def archive_channel(self, channel_url):
        """
        Archive all videos from a channel on the archiver's platform.
        
        Uses incremental backup to skip already-downloaded videos.
        """
        self.logger.info("-" * 60)
        self.logger.info(f"PLATFORM: {self.profile.label}")
        self.logger.info(f"TARGET: {channel_url}")
        self.logger.info("-" * 60)
        
        start_time = datetime.now()
        success = self.download_with_retry(channel_url)
        end_time = datetime.now()
        
        # Generate summary
        duration = end_time - start_time
        self.logger.info("=" * 60)
        self.logger.info("ARCHIVE SUMMARY")
        self.logger.info("=" * 60)
        self.logger.info(f"Duration: {duration}")
        self.logger.info(f"Archive file: {self.archive_file}")
        self.logger.info(f"Output directory: {self.output_dir}")
        
        if self.failed_downloads:
            self.logger.warning(f"Failed downloads: {len(self.failed_downloads)}")
            self._save_failed_report()
        else:
            self.logger.info("All downloads completed successfully!")
        
        return success
    
    def _save_failed_report(self):
        """Save failed downloads to a JSON report."""
        report_file = str(self.base_dir / (
            f"failed_downloads_{self.profile.key}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
        ))
        with open(report_file, 'w', encoding='utf-8') as f:
            json.dump(self.failed_downloads, f, indent=2, ensure_ascii=False)
        self.logger.info(f"Failed downloads report: {report_file}")



# ============================================================================
# MAIN ENTRY POINT
# ============================================================================

# ANSI / terminal control sequences (e.g. bracketed-paste markers like
# \x1b[201~) get pasted into the URL when copying from a terminal
ANSI_RE = re.compile(r'\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])')
CTRL_RE = re.compile(r'[\x00-\x1f\x7f]')


def sanitize_url(raw):
    """Strip ANSI/control sequences from pasted input and validate the URL."""
    url = CTRL_RE.sub('', ANSI_RE.sub('', raw)).strip()
    try:
        parsed = urlparse(url)
    except ValueError:
        return None
    if parsed.scheme in ('http', 'https') and parsed.netloc:
        return url
    return None


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Archive a YouTube or TikTok channel. The platform is detected from the URL."
    )
    parser.add_argument('url', nargs='?', help="Channel URL (prompted for if omitted)")
    parser.add_argument('--cookies', help=f"Netscape-format cookie file (or set {COOKIES_ENV})")
    parser.add_argument(
        '--cookies-from-browser', metavar='BROWSER[+KEYRING][:PROFILE]',
        help=f"Read cookies from a browser, e.g. firefox or chrome:Default (or set {COOKIES_FROM_BROWSER_ENV})",
    )
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    
    print("""
╔══════════════════════════════════════════════════════════════╗
║     AUTONOMOUS CONTENT ARCHIVING PIPELINE v2.0               ║
║     YouTube · TikTok Channel Archiver                        ║
╠══════════════════════════════════════════════════════════════╣
║  Features:                                                   ║
║  • One pipeline for any supported platform (auto-detected)   ║
║  • Structured directories: /Platform/Channel/Year/VideoTitle/║
║  • Retry logic with exponential backoff                      ║
║  • Incremental backups (archive_<platform>.log)              ║
║  • Metadata extraction (.json, .description, .jpg)           ║
╚══════════════════════════════════════════════════════════════╝
    """)
    
    raw_url = args.url or input("Enter channel URL (YouTube or TikTok): ")
    url = sanitize_url(raw_url)

    if not url:
        print("[ERROR] No valid URL provided (expected an http(s) URL).")
        return 1

    profile = detect_platform(url)
    if profile is None:
        hosts = ', '.join(sorted({h for p in PLATFORMS for h in p.hosts if not h.startswith(('vm.', 'vt.'))}))
        print(f"[ERROR] Unsupported platform for: {url}")
        print(f"        Supported hosts: {hosts}")
        return 1
    print(f"Detected platform: {profile.label}")

    try:
        cookies = resolve_cookies(args.cookies, args.cookies_from_browser)
    except ValueError as e:
        print(f"[ERROR] {e}")
        return 1

    archiver = ContentArchiver(profile, cookies)
    success = archiver.archive_channel(url)
    return 0 if success else 1


if __name__ == "__main__":
    raise SystemExit(main())
