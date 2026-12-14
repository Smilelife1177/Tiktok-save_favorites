import os
import time
from urllib.parse import urlparse

import requests
import yt_dlp
from dotenv import load_dotenv
from yt_dlp.networking.impersonate import ImpersonateTarget

from src.scraper import TikTokScraper
from src.utils import (
    extract_tiktok_id_and_author,
    is_photo_url,
    normalize_nickname,
    sanitize_filename,
    to_video_url,
)

load_dotenv()

CONTENT_TYPE_EXT = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
}


class _YdlLogger:
    """Quiet logger that records yt-dlp errors without flooding the console."""

    def __init__(self):
        self.last_error = ""

    def debug(self, msg):
        pass

    def warning(self, msg):
        pass

    def error(self, msg):
        self.last_error = str(msg)


def _guess_image_ext(url, content_type=None):
    """Determine an image file extension from URL path or Content-Type header."""
    if content_type:
        ct = content_type.split(";")[0].strip().lower()
        if ct in CONTENT_TYPE_EXT:
            return CONTENT_TYPE_EXT[ct]
    path = urlparse(url).path
    ext = os.path.splitext(path)[1].lower()
    if ext in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
        return ".jpg" if ext == ".jpeg" else ext
    return ".jpg"


class TikTokDownloader:
    def __init__(
        self,
        nickname,
        download_path="downloads",
        cookies_path="tiktok_cookies.txt",
        overwrite=False,
        verbose=False,
        with_photo_audio=False,
    ):
        self.nickname = normalize_nickname(nickname)
        self.browser = os.getenv("BROWSER_FOR_COOKIES", "chrome")
        self.download_path = download_path
        self.cookies_path = cookies_path
        self.overwrite = overwrite
        self.verbose = verbose
        self.with_photo_audio = with_photo_audio

    async def get_favorite_urls(self, count=100, media_type="all"):
        """Fetch favorite URLs (videos and photo posts) using Playwright Scraper."""
        scraper = TikTokScraper(self.nickname, cookies_path=self.cookies_path)
        return await scraper.get_favorite_urls(count=count, media_type=media_type)

    def _build_ydl_opts(self, use_cookies=False, audio_only=False):
        opts = {
            "format": "bestaudio/best" if audio_only else "bestvideo+bestaudio/best",
            "outtmpl": f"{self.download_path}/%(uploader)s/%(title)s.%(ext)s",
            "trim_file_name": 120,
            "overwrites": self.overwrite,
            "retries": 3,
            "extractor_retries": 3,
            "quiet": not self.verbose,
            "no_warnings": not self.verbose,
            "ignoreerrors": False,
            "impersonate": ImpersonateTarget.from_str("chrome"),
        }
        if not self.verbose:
            opts["logger"] = _YdlLogger()
        if use_cookies and os.path.exists(self.cookies_path):
            opts["cookiefile"] = self.cookies_path
        return opts

    def _has_login_cookie(self):
        """Return True if cookies_path exists and appears to contain an active TikTok session."""
        if not os.path.exists(self.cookies_path):
            return False
        try:
            with open(self.cookies_path, "r", encoding="utf-8") as f:
                for line in f:
                    if not line or line.startswith("#"):
                        continue
                    parts = line.rstrip("\n").split("\t")
                    if len(parts) >= 7 and parts[5] in ("sessionid", "sessionid_ss", "sid_tt"):
                        return True
        except Exception:
            return False
        return False

    def _get_ydl_clients(self, audio_only=False):
        """Yield (label, YoutubeDL) instances, preferring cookies when available."""
        clients = []
        if os.path.exists(self.cookies_path):
            clients.append(("with cookies", yt_dlp.YoutubeDL(self._build_ydl_opts(use_cookies=True, audio_only=audio_only))))
        clients.append(("without cookies", yt_dlp.YoutubeDL(self._build_ydl_opts(use_cookies=False, audio_only=audio_only))))
        return clients

    def _download_image_candidates(self, url_candidates, out_dir, base_name):
        """Download the first working candidate URL into out_dir, returning ('saved'|'skipped'|'failed', dest)."""
        if isinstance(url_candidates, str):
            url_candidates = [url_candidates]
        url_candidates = [u for u in url_candidates if u]
        if not url_candidates:
            return "failed", None

        os.makedirs(out_dir, exist_ok=True)
        initial_ext = _guess_image_ext(url_candidates[0])
        initial_dest = os.path.join(out_dir, f"{base_name}{initial_ext}")

        if not self.overwrite and os.path.exists(initial_dest) and os.path.getsize(initial_dest) > 0:
            return "skipped", initial_dest

        for img_url in url_candidates:
            try:
                with requests.get(
                    img_url,
                    stream=True,
                    timeout=30,
                    headers={"Referer": "https://www.tiktok.com/"},
                ) as resp:
                    resp.raise_for_status()
                    ext = _guess_image_ext(img_url, resp.headers.get("content-type"))
                    dest = os.path.join(out_dir, f"{base_name}{ext}")
                    if not self.overwrite and os.path.exists(dest) and os.path.getsize(dest) > 0:
                        return "skipped", dest
                    with open(dest, "wb") as f:
                        for chunk in resp.iter_content(8192):
                            if chunk:
                                f.write(chunk)
                    return "saved", dest
            except Exception:
                continue

        return "failed", None

    def _download_images_from_list(self, image_entries, out_dir, title, post_id=None):
        """Download a sequence of image URLs (or urlList mirrors) to out_dir."""
        safe_title = sanitize_filename(title, max_length=60, default="photo")
        prefix = f"{safe_title}_{post_id}" if post_id else safe_title

        saved = 0
        skipped = 0
        failed = 0
        for idx, entry in enumerate(image_entries, start=1):
            base_name = f"{prefix}_{idx:02d}"
            status, _ = self._download_image_candidates(entry, out_dir, base_name)
            if status == "saved":
                saved += 1
            elif status == "skipped":
                skipped += 1
            else:
                failed += 1
        return saved, skipped, failed

    def _download_images_from_info(self, info, out_dir):
        """Download unique image thumbnails found in a yt-dlp info dict (preserving query signatures)."""
        thumbnails = info.get("thumbnails") or []
        if not thumbnails:
            return 0, 0, 0

        seen_paths = set()
        unique_urls = []
        for thumb in thumbnails:
            img_url = thumb.get("url")
            if not img_url:
                continue
            path_key = urlparse(img_url).path
            if path_key in seen_paths:
                continue
            seen_paths.add(path_key)
            unique_urls.append(img_url)

        title = info.get("title") or "photo"
        post_id = info.get("id")
        return self._download_images_from_list(unique_urls, out_dir, title, post_id=post_id)

    def _extract_web_data_for_photo(self, url, clients):
        """Use yt-dlp's TikTok extractor to retrieve raw itemStruct (with imagePost) for a photo URL."""
        author_hint, post_id = extract_tiktok_id_and_author(url)
        video_url = to_video_url(url)
        if not post_id:
            return None, author_hint, None

        for label, ydl in clients:
            try:
                ie = ydl.get_info_extractor("TikTok")
                if hasattr(ie, "_extract_web_data_and_status"):
                    video_data, _ = ie._extract_web_data_and_status(video_url, post_id)
                    if video_data:
                        return video_data, author_hint, post_id
            except Exception:
                if label == "with cookies":
                    time.sleep(1.5)
                    fresh_ydl = yt_dlp.YoutubeDL(self._build_ydl_opts(use_cookies=True))
                    try:
                        ie = fresh_ydl.get_info_extractor("TikTok")
                        if hasattr(ie, "_extract_web_data_and_status"):
                            video_data, _ = ie._extract_web_data_and_status(video_url, post_id)
                            if video_data:
                                return video_data, author_hint, post_id
                    except Exception:
                        pass
                    finally:
                        try:
                            fresh_ydl.close()
                        except Exception:
                            pass
        return None, author_hint, post_id

    @staticmethod
    def _is_login_required_error(err_msg):
        lowered = err_msg.lower()
        return "log in for access" in lowered or "requiring login" in lowered

    def _extract_info_with_fallback(self, url, clients, extra_clients=None):
        """Try extracting yt-dlp info across available clients with a fresh cookie retry."""
        cookie_err = ""
        last_err = ""
        for label, ydl in clients:
            try:
                info = ydl.extract_info(url, download=False)
                if info:
                    return ydl, info, ""
            except Exception as e:
                err_str = str(e)
                last_err = err_str
                if label == "with cookies":
                    cookie_err = err_str
                    time.sleep(1.5)
                    fresh_ydl = yt_dlp.YoutubeDL(self._build_ydl_opts(use_cookies=True))
                    try:
                        info = fresh_ydl.extract_info(url, download=False)
                        if info:
                            if extra_clients is not None:
                                extra_clients.append(fresh_ydl)
                            return fresh_ydl, info, ""
                    except Exception as retry_e:
                        cookie_err = str(retry_e)
                        last_err = cookie_err
                    try:
                        fresh_ydl.close()
                    except Exception:
                        pass

        # Avoid masking an authenticated failure with a misleading "Log in for access" from the no-cookie fallback
        if cookie_err and self._is_login_required_error(last_err) and not self._is_login_required_error(cookie_err):
            return None, None, cookie_err
        return None, None, last_err

    def _handle_photo_post(self, url, clients):
        """Download all carousel images for a TikTok /photo/ or /item/ post."""
        video_data, author_hint, post_id = self._extract_web_data_for_photo(url, clients)
        video_url = to_video_url(url)

        if video_data:
            uploader = (video_data.get("author") or {}).get("uniqueId") or author_hint or "unknown"
            title = video_data.get("desc") or f"photo_{post_id}"
            image_items = (video_data.get("imagePost") or {}).get("images") or []
            url_lists = [
                (img.get("imageURL") or {}).get("urlList") or []
                for img in image_items
                if (img.get("imageURL") or {}).get("urlList")
            ]
            if url_lists:
                folder_name = sanitize_filename(uploader, default="unknown")
                out_dir = os.path.join(self.download_path, folder_name)
                saved, skipped, failed = self._download_images_from_list(
                    url_lists, out_dir, title, post_id=post_id
                )
                if self.with_photo_audio:
                    self._download_photo_audio(video_url)
                return saved, skipped, failed, folder_name, ""

        # Fallback: extract via yt-dlp info on the /video/ URL and save thumbnails
        ydl, info, err = self._extract_info_with_fallback(video_url, clients)
        if info:
            uploader = info.get("uploader") or author_hint or "unknown"
            folder_name = sanitize_filename(uploader, default="unknown")
            out_dir = os.path.join(self.download_path, folder_name)
            saved, skipped, failed = self._download_images_from_info(info, out_dir)
            if self.with_photo_audio and ydl is not None:
                self._download_photo_audio(video_url)
            return saved, skipped, failed, folder_name, ""

        return 0, 0, 1, None, err or "Could not extract photo post data"

    def _download_photo_audio(self, video_url):
        """Optionally download the background audio track for a photo post."""
        for _, ydl in self._get_ydl_clients(audio_only=True):
            try:
                ydl.download([video_url])
                return True
            except Exception:
                continue
        return False

    def _handle_dict_photo_item(self, item):
        """Handle legacy/pre-scraped dict photo items."""
        page_url = item.get("page_url") or ""
        images = item.get("images") or []
        author_hint, post_id = extract_tiktok_id_and_author(page_url)
        uploader = item.get("uploader") or author_hint or "unknown"
        title = item.get("title") or f"photo_{post_id or 'post'}"
        folder_name = sanitize_filename(uploader, default="unknown")
        out_dir = os.path.join(self.download_path, folder_name)

        if images:
            saved, skipped, failed = self._download_images_from_list(
                images, out_dir, title, post_id=post_id
            )
            return saved, skipped, failed, folder_name, ""
        return 0, 0, 1, None, "No images provided in photo item"

    @staticmethod
    def _tally_photo_outcome(label_url, saved, skipped, failed, folder, err, downloaded_folders, failed_items):
        """Log and tally the outcome of a photo/slideshow post download."""
        if saved > 0:
            if folder:
                downloaded_folders.add(folder)
            note = f", {skipped} skipped" if skipped else ""
            print(f"  [OK] Saved {saved} image(s){note}")
            return 1, 0
        if skipped > 0 and failed == 0:
            if folder:
                downloaded_folders.add(folder)
            print(f"  [SKIP] Already downloaded ({skipped} image(s))")
            return 0, 1
        reason = err or "Could not extract or download photo post"
        failed_items.append((label_url, reason))
        print(f"  [ERR] Failed: {reason}")
        return 0, 0

    def download_videos(self, urls):
        """Download videos and photo posts from a list of URLs (or photo item dicts)."""
        if not urls:
            print("[-] No URLs to download.")
            return {"downloaded": 0, "skipped": 0, "failed": 0}

        os.makedirs(self.download_path, exist_ok=True)
        clients = self._get_ydl_clients()
        extra_clients = []

        if not self._has_login_cookie():
            print("[!] Warning: No active TikTok login session cookie found in cookies file.")
            print("[!] Restricted or private posts may fail unless you are logged in inside the browser.")

        downloaded_count = 0
        skipped_count = 0
        failed_items = []
        downloaded_folders = set()
        total = len(urls)

        print(f"[*] Processing {total} item(s)...")

        try:
            for idx, item in enumerate(urls, start=1):
                if isinstance(item, dict) and item.get("type") == "photo":
                    page_url = item.get("page_url") or f"photo_item_{idx}"
                    print(f"[{idx}/{total}] [PHOTO] {page_url}")
                    saved, skipped, failed, folder, err = self._handle_dict_photo_item(item)
                    dl_inc, sk_inc = self._tally_photo_outcome(
                        page_url, saved, skipped, failed, folder, err, downloaded_folders, failed_items
                    )
                    downloaded_count += dl_inc
                    skipped_count += sk_inc
                    continue

                url = str(item)
                if is_photo_url(url):
                    print(f"[{idx}/{total}] [PHOTO] {url}")
                    saved, skipped, failed, folder, err = self._handle_photo_post(url, clients)
                    dl_inc, sk_inc = self._tally_photo_outcome(
                        url, saved, skipped, failed, folder, err, downloaded_folders, failed_items
                    )
                    downloaded_count += dl_inc
                    skipped_count += sk_inc
                    continue

                # Regular video URL (or slideshow hosted under /video/)
                print(f"[{idx}/{total}] [VIDEO] {url}")
                ydl, info, err = self._extract_info_with_fallback(url, clients, extra_clients=extra_clients)
                if not info or ydl is None:
                    failed_items.append((url, err or "Extraction failed"))
                    print(f"  [ERR] Could not extract video info: {err}")
                    continue

                uploader = info.get("uploader") or "unknown"
                formats = info.get("formats") or []
                has_video_stream = any(f.get("vcodec") not in (None, "none") for f in formats)

                # If /video/ URL actually has no video stream (photo slideshow), download images
                if not has_video_stream:
                    video_data, _, post_id = self._extract_web_data_for_photo(url, clients)
                    folder_name = sanitize_filename(uploader, default="unknown")
                    out_dir = os.path.join(self.download_path, folder_name)
                    image_items = ((video_data or {}).get("imagePost") or {}).get("images") or []
                    if image_items:
                        url_lists = [
                            (img.get("imageURL") or {}).get("urlList") or []
                            for img in image_items
                            if (img.get("imageURL") or {}).get("urlList")
                        ]
                        saved, skipped, failed = self._download_images_from_list(
                            url_lists, out_dir, info.get("title") or "photo", post_id=post_id
                        )
                    else:
                        saved, skipped, failed = self._download_images_from_info(info, out_dir)

                    dl_inc, sk_inc = self._tally_photo_outcome(
                        url, saved, skipped, failed, folder_name,
                        "No video or image streams found", downloaded_folders, failed_items
                    )
                    downloaded_count += dl_inc
                    skipped_count += sk_inc
                    continue

                expected_path = ydl.prepare_filename(info)
                already_exists = (
                    not self.overwrite
                    and os.path.exists(expected_path)
                    and os.path.getsize(expected_path) > 0
                )
                if already_exists:
                    skipped_count += 1
                    downloaded_folders.add(os.path.basename(os.path.dirname(expected_path)))
                    print(f"  [SKIP] Already exists: {os.path.basename(expected_path)}")
                    continue

                try:
                    ydl.process_ie_result(info, download=True)
                    downloaded_count += 1
                    downloaded_folders.add(os.path.basename(os.path.dirname(expected_path)))
                    print(f"  [OK] Saved: {os.path.basename(expected_path)}")
                except Exception as e:
                    failed_items.append((url, str(e)))
                    print(f"  [ERR] Download failed: {e}")
        finally:
            for _, client in clients:
                try:
                    client.close()
                except Exception:
                    pass
            for client in extra_clients:
                try:
                    client.close()
                except Exception:
                    pass

        print("\n===================================")
        print(f"[+] Done! Downloaded: {downloaded_count} | Skipped: {skipped_count} | Failed: {len(failed_items)}")
        print(f"[+] Saved to: {os.path.abspath(self.download_path)}")
        if downloaded_folders:
            print("[+] Creator folders touched:")
            for folder in sorted(downloaded_folders):
                print(f"    - {folder}")
        if failed_items:
            print("[!] Failed items:")
            for failed_url, reason in failed_items:
                print(f"    - {failed_url}: {reason}")
        print("===================================")

        return {
            "downloaded": downloaded_count,
            "skipped": skipped_count,
            "failed": len(failed_items),
        }


async def run_downloader(
    nickname,
    count=100,
    output_dir="downloads",
    media_type="all",
    with_photo_audio=False,
    overwrite=False,
    verbose=False,
):
    downloader = TikTokDownloader(
        nickname=nickname,
        download_path=output_dir,
        overwrite=overwrite,
        verbose=verbose,
        with_photo_audio=with_photo_audio,
    )
    urls = await downloader.get_favorite_urls(count=count, media_type=media_type)
    if urls:
        return downloader.download_videos(urls)
    print("[-] Could not find any favorite items. Make sure you are logged in and on the Favorites tab.")
    return {"downloaded": 0, "skipped": 0, "failed": 0}
