import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from src.downloader import TikTokDownloader, _guess_image_ext
from src.scraper import TikTokScraper


class _FakeResponse:
    def __init__(self, content=b"imgdata", content_type="image/jpeg"):
        self.content = content
        self.headers = {"content-type": content_type}

    def raise_for_status(self):
        pass

    def iter_content(self, chunk_size=8192):
        yield self.content

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class TestDownloader(unittest.TestCase):
    def test_guess_image_ext(self):
        self.assertEqual(
            _guess_image_ext("https://cdn.example.com/a.webp?x-signature=abc"),
            ".webp",
        )
        self.assertEqual(
            _guess_image_ext("https://cdn.example.com/noext?x=1", "image/png"),
            ".png",
        )
        self.assertEqual(
            _guess_image_ext("https://cdn.example.com/img.jpeg?sig=123", "image/jpeg"),
            ".jpg",
        )

    @patch("src.downloader.requests.Session.get")
    def test_download_image_preserves_query_signature_and_skips_existing(self, mock_get):
        requested_urls = []

        def fake_get(url, **kwargs):
            requested_urls.append(url)
            return _FakeResponse(b"jpeg-bytes", "image/jpeg")

        mock_get.side_effect = fake_get

        with tempfile.TemporaryDirectory() as tmpdir:
            dl = TikTokDownloader("smilelife17s", download_path=tmpdir, cookies_path=os.path.join(tmpdir, "missing.txt"))
            signed_url = "https://p16-common-sign.tiktokcdn.com/tos/123~tplv.jpeg?x-expires=999&x-signature=SECRET"
            item = {
                "type": "photo",
                "page_url": "https://www.tiktok.com/@author1/photo/777",
                "title": "My Art",
                "images": [signed_url],
            }

            summary1 = dl.download_videos([item])
            self.assertEqual(summary1, {"downloaded": 1, "skipped": 0, "failed": 0})
            self.assertEqual(requested_urls, [signed_url])
            expected_file = os.path.join(tmpdir, "author1", "My Art_777_01.jpg")
            self.assertTrue(os.path.exists(expected_file))

            # Second run should skip without making HTTP requests
            summary2 = dl.download_videos([item])
            self.assertEqual(summary2, {"downloaded": 0, "skipped": 1, "failed": 0})
            self.assertEqual(len(requested_urls), 1)

    @patch("src.downloader.requests.Session.get")
    @patch("src.downloader.yt_dlp.YoutubeDL")
    def test_photo_url_extracts_image_post_via_video_url(self, mock_ydl_cls, mock_get):
        mock_get.return_value = _FakeResponse(b"photo-bytes", "image/jpeg")

        mock_ie = MagicMock()
        mock_ie._extract_web_data_and_status.return_value = (
            {
                "author": {"uniqueId": "artist_ua"},
                "desc": "Frieren art",
                "imagePost": {
                    "images": [
                        {"imageURL": {"urlList": ["https://cdn.example.com/1.jpeg?x-signature=1"]}},
                        {"imageURL": {"urlList": ["https://cdn.example.com/2.jpeg?x-signature=2"]}},
                    ]
                },
            },
            0,
        )
        mock_ydl = MagicMock()
        mock_ydl.get_info_extractor.return_value = mock_ie
        mock_ydl_cls.return_value = mock_ydl

        with tempfile.TemporaryDirectory() as tmpdir:
            dl = TikTokDownloader("smilelife17s", download_path=tmpdir, cookies_path=os.path.join(tmpdir, "no.txt"))
            summary = dl.download_videos(["https://www.tiktok.com/@artist_ua/photo/123456789"])

            self.assertEqual(summary, {"downloaded": 1, "skipped": 0, "failed": 0})
            mock_ie._extract_web_data_and_status.assert_called_once_with(
                "https://www.tiktok.com/@artist_ua/video/123456789",
                "123456789",
            )
            self.assertTrue(os.path.exists(os.path.join(tmpdir, "artist_ua", "Frieren art_123456789_01.jpg")))
            self.assertTrue(os.path.exists(os.path.join(tmpdir, "artist_ua", "Frieren art_123456789_02.jpg")))

    @patch("src.downloader.yt_dlp.YoutubeDL")
    def test_video_download_runs_single_extraction(self, mock_ydl_cls):
        with tempfile.TemporaryDirectory() as tmpdir:
            expected_path = os.path.join(tmpdir, "creator", "Clip.mp4")
            mock_ydl = MagicMock()
            mock_ydl.extract_info.return_value = {
                "id": "999",
                "uploader": "creator",
                "title": "Clip",
                "formats": [{"vcodec": "h264", "acodec": "aac"}],
            }
            mock_ydl.prepare_filename.return_value = expected_path
            mock_ydl_cls.return_value = mock_ydl

            dl = TikTokDownloader("smilelife17s", download_path=tmpdir, cookies_path=os.path.join(tmpdir, "no.txt"))
            summary = dl.download_videos(["https://www.tiktok.com/@creator/video/999"])

            self.assertEqual(summary, {"downloaded": 1, "skipped": 0, "failed": 0})
            mock_ydl.extract_info.assert_called_once_with("https://www.tiktok.com/@creator/video/999", download=False)
            mock_ydl.process_ie_result.assert_called_once()

    def test_scraper_media_type_filter(self):
        self.assertTrue(TikTokScraper._matches_media_type("https://www.tiktok.com/@u/photo/1", "all"))
        self.assertTrue(TikTokScraper._matches_media_type("https://www.tiktok.com/@u/photo/1", "photos"))
        self.assertFalse(TikTokScraper._matches_media_type("https://www.tiktok.com/@u/photo/1", "videos"))
        self.assertTrue(TikTokScraper._matches_media_type("https://www.tiktok.com/@u/video/1", "videos"))
        self.assertFalse(TikTokScraper._matches_media_type("https://www.tiktok.com/@u/video/1", "photos"))

    @patch("src.downloader.time.sleep")
    @patch("src.downloader.yt_dlp.YoutubeDL")
    def test_cookie_client_retries_with_fresh_instance_before_no_cookie_fallback(self, mock_ydl_cls, mock_sleep):
        with tempfile.TemporaryDirectory() as tmpdir:
            cookies_file = os.path.join(tmpdir, "cookies.txt")
            with open(cookies_file, "w", encoding="utf-8") as f:
                f.write(".tiktok.com\tTRUE\t/\tTRUE\t2147483647\tsessionid\tabc123\n")

            primary_cookie_ydl = MagicMock()
            primary_cookie_ydl.extract_info.side_effect = RuntimeError("transient glitch")

            fresh_cookie_ydl = MagicMock()
            fresh_cookie_ydl.extract_info.return_value = {
                "id": "7665691852967841038",
                "uploader": "gh0stlynatsuki",
                "title": "Sloth if",
                "formats": [{"vcodec": "h264", "acodec": "aac"}],
            }
            fresh_cookie_ydl.prepare_filename.return_value = os.path.join(tmpdir, "gh0stlynatsuki", "Sloth if.mp4")

            no_cookie_ydl = MagicMock()
            no_cookie_ydl.extract_info.side_effect = RuntimeError("Log in for access")

            mock_ydl_cls.side_effect = [primary_cookie_ydl, no_cookie_ydl, fresh_cookie_ydl]

            dl = TikTokDownloader("smilelife17s", download_path=tmpdir, cookies_path=cookies_file)
            self.assertTrue(dl._has_login_cookie())
            summary = dl.download_videos(["https://www.tiktok.com/@gh0stlynatsuki/video/7665691852967841038"])

            self.assertEqual(summary, {"downloaded": 1, "skipped": 0, "failed": 0})
            no_cookie_ydl.extract_info.assert_not_called()
            fresh_cookie_ydl.process_ie_result.assert_called_once()
            mock_sleep.assert_called_once_with(1.5)

    @patch("src.downloader.time.sleep")
    @patch("src.downloader.yt_dlp.YoutubeDL")
    def test_no_cookie_login_error_does_not_mask_cookie_error(self, mock_ydl_cls, mock_sleep):
        with tempfile.TemporaryDirectory() as tmpdir:
            cookies_file = os.path.join(tmpdir, "cookies.txt")
            with open(cookies_file, "w", encoding="utf-8") as f:
                f.write(".tiktok.com\tTRUE\t/\tTRUE\t2147483647\tsessionid\tabc123\n")

            primary_cookie_ydl = MagicMock()
            primary_cookie_ydl.extract_info.side_effect = RuntimeError("rate limited")
            fresh_cookie_ydl = MagicMock()
            fresh_cookie_ydl.extract_info.side_effect = RuntimeError("still rate limited")
            no_cookie_ydl = MagicMock()
            no_cookie_ydl.extract_info.side_effect = RuntimeError(
                "This post may not be comfortable for some audiences. Log in for access."
            )

            mock_ydl_cls.side_effect = [primary_cookie_ydl, no_cookie_ydl, fresh_cookie_ydl]

            dl = TikTokDownloader("smilelife17s", download_path=tmpdir, cookies_path=cookies_file)
            clients = dl._get_ydl_clients()
            ydl, info, err = dl._extract_info_with_fallback("https://www.tiktok.com/@u/video/1", clients)

            self.assertIsNone(ydl)
            self.assertIsNone(info)
            self.assertEqual(err, "still rate limited")

    @patch("src.downloader.yt_dlp.YoutubeDL")
    def test_video_fast_skip_index_and_redownload_if_deleted(self, mock_ydl_cls):
        with tempfile.TemporaryDirectory() as tmpdir:
            creator_dir = os.path.join(tmpdir, "creator")
            os.makedirs(creator_dir, exist_ok=True)
            expected_path = os.path.join(creator_dir, "Clip.mp4")

            def fake_process(info, download=True):
                with open(expected_path, "wb") as f:
                    f.write(b"video-bytes")

            mock_ydl = MagicMock()
            mock_ydl.extract_info.return_value = {
                "id": "1234567890123456789",
                "uploader": "creator",
                "title": "Clip",
                "formats": [{"vcodec": "h264", "acodec": "aac"}],
            }
            mock_ydl.prepare_filename.return_value = expected_path
            mock_ydl.process_ie_result.side_effect = fake_process
            mock_ydl_cls.return_value = mock_ydl

            dl = TikTokDownloader("smilelife17s", download_path=tmpdir, cookies_path=os.path.join(tmpdir, "no.txt"))
            url = "https://www.tiktok.com/@creator/video/1234567890123456789"

            summary1 = dl.download_videos([url])
            self.assertEqual(summary1, {"downloaded": 1, "skipped": 0, "failed": 0})
            self.assertEqual(mock_ydl.extract_info.call_count, 1)

            # Second run must skip from local index WITHOUT calling YoutubeDL at all
            mock_ydl_cls.reset_mock()
            mock_ydl.extract_info.reset_mock()
            summary2 = dl.download_videos([url])
            self.assertEqual(summary2, {"downloaded": 0, "skipped": 1, "failed": 0})
            mock_ydl_cls.assert_not_called()
            mock_ydl.extract_info.assert_not_called()

            # Deleting the file from disk must invalidate cache and re-download
            os.remove(expected_path)
            summary3 = dl.download_videos([url])
            self.assertEqual(summary3, {"downloaded": 1, "skipped": 0, "failed": 0})
            self.assertTrue(os.path.exists(expected_path))

    @patch("src.downloader.yt_dlp.YoutubeDL")
    def test_parallel_workers_download_multiple_videos(self, mock_ydl_cls):
        with tempfile.TemporaryDirectory() as tmpdir:
            def make_ydl(*args, **kwargs):
                m = MagicMock()
                def fake_extract(url, download=False):
                    vid = url.rsplit("/", 1)[-1]
                    return {
                        "id": vid,
                        "uploader": "creator",
                        "title": f"vid_{vid}",
                        "formats": [{"vcodec": "h264", "acodec": "aac"}],
                    }
                m.extract_info.side_effect = fake_extract
                m.prepare_filename.side_effect = lambda info: os.path.join(tmpdir, "creator", f"{info['title']}.mp4")
                def fake_proc(info, download=True):
                    p = os.path.join(tmpdir, "creator", f"{info['title']}.mp4")
                    os.makedirs(os.path.dirname(p), exist_ok=True)
                    with open(p, "wb") as f:
                        f.write(b"mp4")
                m.process_ie_result.side_effect = fake_proc
                return m

            mock_ydl_cls.side_effect = make_ydl

            dl = TikTokDownloader("smilelife17s", download_path=tmpdir, cookies_path=os.path.join(tmpdir, "no.txt"), workers=2)
            urls = [
                "https://www.tiktok.com/@creator/video/1111111111111111111",
                "https://www.tiktok.com/@creator/video/2222222222222222222",
                "https://www.tiktok.com/@creator/video/3333333333333333333",
            ]
            summary = dl.download_videos(urls)
            self.assertEqual(summary, {"downloaded": 3, "skipped": 0, "failed": 0})

            # Second run skips all 3 from local cache with zero YoutubeDL creation
            mock_ydl_cls.reset_mock()
            summary2 = dl.download_videos(urls)
            self.assertEqual(summary2, {"downloaded": 0, "skipped": 3, "failed": 0})
            mock_ydl_cls.assert_not_called()

    def test_build_ydl_opts_avoids_trim_file_name_and_uses_out_dir(self):
        dl = TikTokDownloader("smilelife17s", download_path="downloads")
        opts = dl._build_ydl_opts()
        self.assertNotIn("trim_file_name", opts)
        self.assertEqual(opts["outtmpl"], "downloads/%(uploader)s/%(title).100s.%(ext)s")

        audio_opts = dl._build_ydl_opts(audio_only=True, out_dir=os.path.join("downloads", ".suuizu"))
        self.assertEqual(audio_opts["format"], "bestaudio/best")
        self.assertTrue(audio_opts["outtmpl"].endswith("%(title).100s.%(ext)s"))
        self.assertNotIn("%(uploader)s", audio_opts["outtmpl"])

    @patch("src.downloader.requests.Session.get")
    @patch("src.downloader.yt_dlp.YoutubeDL")
    def test_photo_with_audio_for_leading_dot_creator_uses_same_folder(self, mock_ydl_cls, mock_get):
        mock_get.return_value = _FakeResponse(b"photo-bytes", "image/jpeg")

        with tempfile.TemporaryDirectory() as tmpdir:
            expected_audio = os.path.join(tmpdir, ".suuizu", "Ain't that real.mp3")

            def make_ydl(opts=None, *args, **kwargs):
                m = MagicMock()
                mock_ie = MagicMock()
                mock_ie._extract_web_data_and_status.return_value = (
                    {
                        "author": {"uniqueId": ".suuizu"},
                        "desc": "Ain't that real?",
                        "imagePost": {
                            "images": [
                                {"imageURL": {"urlList": ["https://cdn.example.com/1.jpeg?x-signature=1"]}},
                            ]
                        },
                    },
                    0,
                )
                m.get_info_extractor.return_value = mock_ie
                m.extract_info.return_value = {
                    "id": "7577710422711749910",
                    "uploader": ".suuizu",
                    "title": "Ain't that real",
                    "ext": "mp3",
                }
                m.prepare_filename.return_value = expected_audio

                def fake_proc(info, download=True):
                    os.makedirs(os.path.dirname(expected_audio), exist_ok=True)
                    with open(expected_audio, "wb") as f:
                        f.write(b"mp3-bytes")

                m.process_ie_result.side_effect = fake_proc
                return m

            mock_ydl_cls.side_effect = make_ydl

            dl = TikTokDownloader(
                "smilelife17s",
                download_path=tmpdir,
                cookies_path=os.path.join(tmpdir, "no.txt"),
                with_photo_audio=True,
            )
            url = "https://www.tiktok.com/@.suuizu/photo/7577710422711749910"
            summary = dl.download_videos([url])

            self.assertEqual(summary, {"downloaded": 1, "skipped": 0, "failed": 0})
            self.assertFalse(os.path.exists(os.path.join(tmpdir, "suuizu")))
            self.assertTrue(os.path.exists(os.path.join(tmpdir, ".suuizu", "Aint that real_7577710422711749910_01.jpg")))
            self.assertTrue(os.path.exists(expected_audio))

            # Second run with_photo_audio=True skips from local index without touching YoutubeDL
            mock_ydl_cls.reset_mock()
            summary2 = dl.download_videos([url])
            self.assertEqual(summary2, {"downloaded": 0, "skipped": 1, "failed": 0})
            mock_ydl_cls.assert_not_called()

    @patch("src.downloader.requests.Session.get")
    @patch("src.downloader.yt_dlp.YoutubeDL")
    def test_photo_rerun_with_photo_audio_downloads_missing_audio_only(self, mock_ydl_cls, mock_get):
        mock_get.return_value = _FakeResponse(b"photo-bytes", "image/jpeg")

        with tempfile.TemporaryDirectory() as tmpdir:
            expected_audio = os.path.join(tmpdir, ".suuizu", "Track.mp3")

            def make_ydl(opts=None, *args, **kwargs):
                m = MagicMock()
                mock_ie = MagicMock()
                mock_ie._extract_web_data_and_status.return_value = (
                    {
                        "author": {"uniqueId": ".suuizu"},
                        "desc": "Post",
                        "imagePost": {
                            "images": [
                                {"imageURL": {"urlList": ["https://cdn.example.com/1.jpeg?sig=1"]}},
                            ]
                        },
                    },
                    0,
                )
                m.get_info_extractor.return_value = mock_ie
                m.extract_info.return_value = {
                    "id": "111222333444555666",
                    "uploader": ".suuizu",
                    "title": "Track",
                    "ext": "mp3",
                }
                m.prepare_filename.return_value = expected_audio

                def fake_proc(info, download=True):
                    os.makedirs(os.path.dirname(expected_audio), exist_ok=True)
                    with open(expected_audio, "wb") as f:
                        f.write(b"mp3-bytes")

                m.process_ie_result.side_effect = fake_proc
                return m

            mock_ydl_cls.side_effect = make_ydl

            url = "https://www.tiktok.com/@.suuizu/photo/111222333444555666"
            dl1 = TikTokDownloader(
                "smilelife17s",
                download_path=tmpdir,
                cookies_path=os.path.join(tmpdir, "no.txt"),
                with_photo_audio=False,
            )
            self.assertEqual(dl1.download_videos([url]), {"downloaded": 1, "skipped": 0, "failed": 0})
            self.assertFalse(os.path.exists(expected_audio))
            self.assertEqual(mock_get.call_count, 1)

            # Re-run with --photo-audio: images skipped locally, missing audio downloaded
            dl2 = TikTokDownloader(
                "smilelife17s",
                download_path=tmpdir,
                cookies_path=os.path.join(tmpdir, "no.txt"),
                with_photo_audio=True,
            )
            self.assertEqual(dl2.download_videos([url]), {"downloaded": 0, "skipped": 1, "failed": 0})
            self.assertTrue(os.path.exists(expected_audio))
            self.assertEqual(mock_get.call_count, 1)

    @patch("src.downloader.yt_dlp.YoutubeDL")
    def test_video_skips_trailing_dot_variant_without_duplicate(self, mock_ydl_cls):
        with tempfile.TemporaryDirectory() as tmpdir:
            creator_dir = os.path.join(tmpdir, "alone.fixer")
            os.makedirs(creator_dir, exist_ok=True)
            legacy_file = os.path.join(creator_dir, "My long truncated title....mp4")
            with open(legacy_file, "wb") as f:
                f.write(b"existing-video")

            mock_ydl = MagicMock()
            mock_ydl.extract_info.return_value = {
                "id": "7472034540308024582",
                "uploader": "alone.fixer",
                "title": "My long truncated title...",
                "ext": "mp4",
                "formats": [{"vcodec": "h264", "acodec": "aac"}],
            }
            mock_ydl.prepare_filename.return_value = os.path.join(creator_dir, "My long truncated title...mp4")
            mock_ydl_cls.return_value = mock_ydl

            dl = TikTokDownloader("smilelife17s", download_path=tmpdir, cookies_path=os.path.join(tmpdir, "no.txt"))
            summary = dl.download_videos(["https://www.tiktok.com/@alone.fixer/video/7472034540308024582"])

            self.assertEqual(summary, {"downloaded": 0, "skipped": 1, "failed": 0})
            mock_ydl.process_ie_result.assert_not_called()
            self.assertEqual(os.listdir(creator_dir), ["My long truncated title....mp4"])

    @patch("src.downloader.yt_dlp.YoutubeDL")
    def test_video_title_collision_with_different_post_id_saves_separate_file(self, mock_ydl_cls):
        with tempfile.TemporaryDirectory() as tmpdir:
            creator_dir = os.path.join(tmpdir, "creator")
            os.makedirs(creator_dir, exist_ok=True)
            first_file = os.path.join(creator_dir, "Same Title....mp4")
            with open(first_file, "wb") as f:
                f.write(b"video-1")

            mock_ydl = MagicMock()
            mock_ydl.extract_info.return_value = {
                "id": "2222222222222222222",
                "uploader": "creator",
                "title": "Same Title...",
                "ext": "mp4",
                "formats": [{"vcodec": "h264", "acodec": "aac"}],
            }
            mock_ydl.prepare_filename.side_effect = lambda info: os.path.join(
                creator_dir,
                f"{info['title']}.mp4" if "[" in info["title"] else "Same Title....mp4",
            )

            def fake_proc(info, download=True):
                p = os.path.join(creator_dir, f"{info['title']}.mp4")
                with open(p, "wb") as f:
                    f.write(b"video-2")

            mock_ydl.process_ie_result.side_effect = fake_proc
            mock_ydl_cls.return_value = mock_ydl

            dl = TikTokDownloader("smilelife17s", download_path=tmpdir, cookies_path=os.path.join(tmpdir, "no.txt"))
            dl._load_index()
            dl._record_downloaded("1111111111111111111", [first_file])
            dl._save_index()

            summary = dl.download_videos(["https://www.tiktok.com/@creator/video/2222222222222222222"])
            self.assertEqual(summary, {"downloaded": 1, "skipped": 0, "failed": 0})
            self.assertEqual(
                sorted(os.listdir(creator_dir)),
                ["Same Title... [2222222222222222222].mp4", "Same Title....mp4"],
            )


if __name__ == "__main__":
    unittest.main()
