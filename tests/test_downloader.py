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


if __name__ == "__main__":
    unittest.main()
