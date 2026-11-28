"""Unit tests for the archiver's pure logic. No network access.

Run from the repo root:
    python3 -m unittest discover -s tests -v
"""

import contextlib
import io
import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import downloader


class ArchiverTestCase(unittest.TestCase):
    """Base class: builds archivers whose state files live in a temp dir."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base_dir = Path(self._tmp.name)
        # The console handler would otherwise interleave startup lines in the test output
        logging.getLogger('ArchivePipeline').disabled = True

    def tearDown(self):
        # setup_logging() configures the process-wide 'ArchivePipeline' logger
        # once; reset it so handlers never point at a deleted temp file
        logger = logging.getLogger('ArchivePipeline')
        logger.disabled = False
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()

    def make_archiver(self, profile, cookies=None):
        return downloader.ContentArchiver(
            profile, cookies, output_dir=str(self.base_dir / 'downloads'), base_dir=self.base_dir
        )


class DetectPlatformTests(unittest.TestCase):

    def test_youtube_urls(self):
        for url in (
            'https://www.youtube.com/@somechannel',
            'https://youtube.com/@somechannel/videos',
            'https://m.youtube.com/@somechannel',
            'https://WWW.YOUTUBE.COM:443/@somechannel',
            'https://www.youtube.com/channel/UCabcdefghij',
            'https://youtu.be/dQw4w9WgXcQ',
        ):
            with self.subTest(url=url):
                self.assertIs(downloader.detect_platform(url), downloader.YOUTUBE)

    def test_tiktok_urls(self):
        for url in (
            'https://www.tiktok.com/@someuser',
            'https://m.tiktok.com/@someuser',
            'https://tiktok.com/@someuser',
            'https://vm.tiktok.com/ZGeS1hPbR/',
            'https://www.tiktok.com/@someuser?lang=en',
        ):
            with self.subTest(url=url):
                self.assertIs(downloader.detect_platform(url), downloader.TIKTOK)

    def test_unknown_hosts(self):
        for url in (
            'https://vimeo.com/someuser',
            'https://example.com/',
            'https://notyoutube.com/@x',
            'https://youtube.com.evil.example/@x',
            'https://tiktok.commercial.example/@x',
            'ftp://www.youtube.com/@x',
            'not a url',
            '',
        ):
            with self.subTest(url=url):
                self.assertIsNone(downloader.detect_platform(url))

    def test_platforms_table(self):
        self.assertEqual(
            [p.key for p in downloader.PLATFORMS], ['youtube', 'tiktok']
        )
        # Hosts must be unique or detect_platform would be order-dependent
        hosts = [h for p in downloader.PLATFORMS for h in p.hosts]
        self.assertEqual(len(hosts), len(set(hosts)))
        self.assertTrue(all(p.archive_name == f'archive_{p.key}.log' for p in downloader.PLATFORMS))


class ResolveCookiesTests(unittest.TestCase):

    def test_no_cookies(self):
        self.assertEqual(downloader.resolve_cookies(env={}), {})

    def test_cookie_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'cookies.txt'
            path.write_text('# Netscape HTTP Cookie File\n', encoding='utf-8')
            self.assertEqual(downloader.resolve_cookies(cookies_file=str(path), env={}),
                             {'cookiefile': str(path)})

    def test_missing_cookie_file(self):
        with self.assertRaisesRegex(ValueError, 'Cookie file not found'):
            downloader.resolve_cookies(cookies_file='/nonexistent/cookies.txt', env={})

    def test_cookies_from_browser(self):
        self.assertEqual(
            downloader.resolve_cookies(cookies_from_browser='firefox', env={}),
            {'cookiesfrombrowser': 'firefox'}
        )

    def test_env_vars(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'cookies.txt'
            path.write_text('', encoding='utf-8')
            env = {downloader.COOKIES_ENV: str(path)}
            self.assertEqual(downloader.resolve_cookies(env=env), {'cookiefile': str(path)})
            env = {downloader.COOKIES_FROM_BROWSER_ENV: 'chrome:Default'}
            self.assertEqual(downloader.resolve_cookies(env=env),
                             {'cookiesfrombrowser': 'chrome:Default'})

    def test_cli_flag_overrides_env(self):
        # A flag wins over either env var, with no "not both" clash
        env = {
            downloader.COOKIES_ENV: '/tmp/from-env.txt',
            downloader.COOKIES_FROM_BROWSER_ENV: 'firefox',
        }
        self.assertEqual(
            downloader.resolve_cookies(cookies_from_browser='chrome', env=env),
            {'cookiesfrombrowser': 'chrome'}
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'cookies.txt'
            path.write_text('', encoding='utf-8')
            self.assertEqual(
                downloader.resolve_cookies(cookies_file=str(path), env=env),
                {'cookiefile': str(path)}
            )

    def test_file_and_browser_conflict(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'cookies.txt'
            path.write_text('', encoding='utf-8')
            # Both given as flags ...
            with self.assertRaisesRegex(ValueError, 'not both'):
                downloader.resolve_cookies(
                    cookies_file=str(path), cookies_from_browser='firefox', env={}
                )
            # ... or both set in the environment
            with self.assertRaisesRegex(ValueError, 'not both'):
                downloader.resolve_cookies(env={
                    downloader.COOKIES_ENV: str(path),
                    downloader.COOKIES_FROM_BROWSER_ENV: 'firefox',
                })


class YdlOptionsTests(ArchiverTestCase):

    def test_shared_base(self):
        for profile in downloader.PLATFORMS:
            with self.subTest(platform=profile.key):
                opts = self.make_archiver(profile).get_ydl_options()
                self.assertEqual(opts['download_archive'],
                                 str(self.base_dir / f'archive_{profile.key}.log'))
                self.assertEqual(opts['merge_output_format'], 'mp4')
                self.assertTrue(opts['ignoreerrors'])
                self.assertTrue(opts['writeinfojson'])
                self.assertEqual(opts['source_address'], '0.0.0.0')
                self.assertEqual(opts['sleep_interval'], profile.sleep_interval)
                self.assertEqual(opts['max_sleep_interval'], profile.max_sleep_interval)
                self.assertTrue(opts['outtmpl'].startswith(
                    str(self.base_dir / 'downloads' / profile.label) + os.sep
                ), opts['outtmpl'])
                self.assertNotIn('cookiefile', opts)
                self.assertNotIn('cookiesfrombrowser', opts)

    def test_youtube_overrides(self):
        opts = self.make_archiver(downloader.YOUTUBE).get_ydl_options()
        self.assertEqual(opts['format'], downloader.YOUTUBE.format)
        self.assertEqual(opts['js_runtimes'], downloader.JS_RUNTIMES)
        self.assertIn(opts['user_agent'], downloader.USER_AGENTS)

    def test_tiktok_overrides(self):
        opts = self.make_archiver(downloader.TIKTOK).get_ydl_options()
        self.assertEqual(opts['format'], 'bestvideo*+bestaudio/best')
        self.assertNotIn('js_runtimes', opts)
        self.assertNotIn('user_agent', opts)
        self.assertEqual(opts['sleep_interval'], 2)

    def test_cookies_are_merged(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'cookies.txt'
            path.write_text('', encoding='utf-8')
            archiver = self.make_archiver(
                downloader.TIKTOK, cookies={'cookiefile': str(path)}
            )
            self.assertEqual(archiver.get_ydl_options()['cookiefile'], str(path))

    def test_output_template_fallbacks(self):
        """yt-dlp renders the template offline; check each platform's typical fields."""
        import yt_dlp
        profile = downloader.TIKTOK
        template = self.make_archiver(profile).get_ydl_options()['outtmpl']
        root = str(self.base_dir / 'downloads' / profile.label)
        cases = (
            ({'id': 'v1', 'ext': 'mp4', 'uploader': '@user', 'upload_date': '20261127',
              'title': 'A clip'},
             f'{root}/@user/2026/A clip/A clip.mp4'),
            # TikTok sometimes fills channel/creator instead of uploader
            ({'id': 'v2', 'ext': 'mp4', 'channel': 'Display Name', 'title': 'Another'},
             f'{root}/Display Name/Unknown Year/Another/Another.mp4'),
            ({'id': 'v3', 'ext': 'mp4'},
             f'{root}/Unknown Channel/Unknown Year/NA/NA.mp4'),
        )
        with yt_dlp.YoutubeDL({'quiet': True}) as ydl:
            for info, expected in cases:
                with self.subTest(info=info):
                    self.assertEqual(ydl.evaluate_outtmpl(template, info), expected)


class LegacyArchiveMigrationTests(ArchiverTestCase):

    def test_youtube_archive_log_is_renamed(self):
        (self.base_dir / 'archive.log').write_text('youtube id-1\n', encoding='utf-8')
        self.make_archiver(downloader.YOUTUBE)
        self.assertFalse((self.base_dir / 'archive.log').exists())
        self.assertEqual((self.base_dir / 'archive_youtube.log').read_text(encoding='utf-8'),
                         'youtube id-1\n')

    def test_existing_platform_archive_is_not_touched(self):
        (self.base_dir / 'archive.log').write_text('youtube old\n', encoding='utf-8')
        (self.base_dir / 'archive_youtube.log').write_text('youtube new\n', encoding='utf-8')
        self.make_archiver(downloader.YOUTUBE)
        # Both files stay exactly as they were: never merge or overwrite state
        self.assertEqual((self.base_dir / 'archive.log').read_text(encoding='utf-8'), 'youtube old\n')
        self.assertEqual((self.base_dir / 'archive_youtube.log').read_text(encoding='utf-8'), 'youtube new\n')

    def test_other_platforms_do_not_take_the_legacy_log(self):
        (self.base_dir / 'archive.log').write_text('youtube id-1\n', encoding='utf-8')
        self.make_archiver(downloader.TIKTOK)
        self.assertTrue((self.base_dir / 'archive.log').exists())
        self.assertFalse((self.base_dir / 'archive_tiktok.log').exists())

    def test_no_legacy_log_is_a_noop(self):
        archiver = self.make_archiver(downloader.YOUTUBE)
        self.assertEqual(archiver.archive_file, str(self.base_dir / 'archive_youtube.log'))
        # Nothing is written until a download actually records an entry
        self.assertFalse((self.base_dir / 'archive_youtube.log').exists())
        self.assertFalse((self.base_dir / 'archive.log').exists())


class SanitizeUrlTests(unittest.TestCase):

    def test_strips_control_sequences(self):
        self.assertEqual(downloader.sanitize_url('\x1b[200~https://www.youtube.com/@x\x1b[201~'),
                         'https://www.youtube.com/@x')
        self.assertEqual(downloader.sanitize_url('  https://www.tiktok.com/@x\n'),
                         'https://www.tiktok.com/@x')

    def test_rejects_non_http(self):
        for raw in ('', 'youtube.com/@x', 'ftp://www.youtube.com/@x', 'javascript:alert(1)'):
            with self.subTest(raw=raw):
                self.assertIsNone(downloader.sanitize_url(raw))


class MainTests(unittest.TestCase):

    def run_main(self, argv, stdin=''):
        out = io.StringIO()
        with mock.patch('builtins.input', return_value=stdin), contextlib.redirect_stdout(out):
            code = downloader.main(argv)
        return code, out.getvalue()

    def test_url_argument(self):
        with mock.patch.object(downloader, 'ContentArchiver') as archiver:
            archiver.return_value.archive_channel.return_value = True
            code, out = self.run_main(['https://www.youtube.com/@somechannel'])
        self.assertEqual(code, 0)
        self.assertIn('Detected platform: YouTube', out)
        archiver.assert_called_once_with(downloader.YOUTUBE, {})

    def test_prompts_when_no_argument(self):
        with mock.patch.object(downloader, 'ContentArchiver') as archiver:
            archiver.return_value.archive_channel.return_value = True
            code, out = self.run_main([], stdin='https://www.tiktok.com/@someuser')
        self.assertEqual(code, 0)
        self.assertIn('Detected platform: TikTok', out)
        archiver.assert_called_once_with(downloader.TIKTOK, {})

    def test_invalid_url(self):
        with mock.patch.object(downloader, 'ContentArchiver') as archiver:
            code, out = self.run_main(['nonsense'])
        self.assertEqual(code, 1)
        self.assertIn('[ERROR] No valid URL', out)
        archiver.assert_not_called()

    def test_unknown_platform(self):
        with mock.patch.object(downloader, 'ContentArchiver') as archiver:
            code, out = self.run_main(['https://vimeo.com/someuser'])
        self.assertEqual(code, 1)
        self.assertIn('Unsupported platform', out)
        archiver.assert_not_called()

    def test_bad_cookies(self):
        with mock.patch.object(downloader, 'ContentArchiver') as archiver:
            code, out = self.run_main(['https://www.youtube.com/@x', '--cookies', '/nonexistent.txt'])
        self.assertEqual(code, 1)
        self.assertIn('Cookie file not found', out)
        archiver.assert_not_called()

    def test_failure_exit_code(self):
        with mock.patch.object(downloader, 'ContentArchiver') as archiver:
            archiver.return_value.archive_channel.return_value = False
            code, _ = self.run_main(['https://www.youtube.com/@x'])
        self.assertEqual(code, 1)


if __name__ == '__main__':
    unittest.main()
