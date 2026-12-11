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

    @patch("src.downloader.requests.get")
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

    @patch("src.downloader.requests.get")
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


if __name__ == "__main__":
    unittest.main()
