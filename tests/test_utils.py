import unittest

from src.utils import (
    extract_tiktok_id_and_author,
    is_photo_url,
    normalize_nickname,
    sanitize_filename,
    to_video_url,
)


class TestUtils(unittest.TestCase):
    def test_normalize_nickname(self):
        self.assertEqual(normalize_nickname("smilelife17s"), "smilelife17s")
        self.assertEqual(normalize_nickname("@smilelife17s"), "smilelife17s")
        self.assertEqual(
            normalize_nickname("https://www.tiktok.com/@smilelife17s"),
            "smilelife17s",
        )
        self.assertEqual(
            normalize_nickname("https://www.tiktok.com/@smilelife17s/video/123"),
            "smilelife17s",
        )
        self.assertEqual(normalize_nickname("  @user_1/ "), "user_1")

    def test_sanitize_filename(self):
        self.assertEqual(sanitize_filename("hello<>:\"/\\|?*world"), "helloworld")
        self.assertEqual(sanitize_filename("Привіт світ... "), "Привіт світ")
        self.assertEqual(sanitize_filename(".suuizu"), ".suuizu")
        self.assertEqual(sanitize_filename("  .suuizu... "), ".suuizu")
        self.assertEqual(sanitize_filename("."), "untitled")
        self.assertEqual(sanitize_filename(".."), "untitled")
        self.assertEqual(sanitize_filename(""), "untitled")
        self.assertEqual(len(sanitize_filename("a" * 200, max_length=50)), 50)

    def test_extract_tiktok_id_and_author(self):
        self.assertEqual(
            extract_tiktok_id_and_author(
                "https://www.tiktok.com/@t.h.e.o_o.ll.i.i/photo/7652248997893197077"
            ),
            ("t.h.e.o_o.ll.i.i", "7652248997893197077"),
        )
        self.assertEqual(
            extract_tiktok_id_and_author(
                "https://www.tiktok.com/@naosvv/video/7652830898039262484"
            ),
            ("naosvv", "7652830898039262484"),
        )
        self.assertEqual(extract_tiktok_id_and_author("invalid"), (None, None))

    def test_is_photo_url_and_to_video_url(self):
        photo_url = "https://www.tiktok.com/@user/photo/123456"
        item_url = "https://www.tiktok.com/@user/item/123456"
        video_url = "https://www.tiktok.com/@user/video/123456"

        self.assertTrue(is_photo_url(photo_url))
        self.assertTrue(is_photo_url(item_url))
        self.assertFalse(is_photo_url(video_url))

        self.assertEqual(to_video_url(photo_url), video_url)
        self.assertEqual(to_video_url(item_url), video_url)
        self.assertEqual(to_video_url(video_url), video_url)


if __name__ == "__main__":
    unittest.main()
