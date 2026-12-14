import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlparse

import requests
import yt_dlp
from dotenv import load_dotenv
from yt_dlp.networking.impersonate import ImpersonateTarget
from yt_dlp.utils import sanitize_filename as ydl_sanitize_filename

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

_IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".gif")
_PHOTO_FILE_ID_RE = re.compile(r"_(\d{15,22})_\d+\.(?:jpg|jpeg|png|webp|gif)$", re.IGNORECASE)
_VIDEO_FILE_ID_RE = re.compile(r"[#_\[](\d{15,22})\]?\.[^.]+$")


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
        workers=3,
    ):
        self.nickname = normalize_nickname(nickname)
        self.browser = os.getenv("BROWSER_FOR_COOKIES", "chrome")
        self.download_path = download_path
        self.cookies_path = cookies_path
        self.overwrite = overwrite
        self.verbose = verbose
        self.with_photo_audio = with_photo_audio
        self.workers = max(1, int(workers))

        self._print_lock = threading.Lock()
        self._index_lock = threading.Lock()
        self._thread_local = threading.local()
        self._downloaded_index = {}
        self._index_dirty = False

    def _log(self, msg):
        with self._print_lock:
            print(msg)

    def _index_path(self):
        return os.path.join(self.download_path, ".downloaded_index.json")

    def _load_index(self):
        """Load cached post_id -> file list mapping and discover ID-tagged files on disk."""
        index = {}
        path = self._index_path()
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    for post_id, rel_paths in data.items():
                        if isinstance(rel_paths, list) and rel_paths:
                            index[str(post_id)] = rel_paths
            except Exception:
                pass

        if os.path.isdir(self.download_path):
            for root, _, files in os.walk(self.download_path):
                for fname in files:
                    if fname.startswith("."):
                        continue
                    full_path = os.path.join(root, fname)
                    if os.path.getsize(full_path) <= 0:
                        continue
                    match = _PHOTO_FILE_ID_RE.search(fname) or _VIDEO_FILE_ID_RE.search(fname)
                    if match:
                        post_id = match.group(1)
                        rel_path = os.path.relpath(full_path, self.download_path)
                        existing = index.setdefault(post_id, [])
                        if rel_path not in existing:
                            existing.append(rel_path)

        self._downloaded_index = index
        self._index_dirty = False

    def _save_index(self):
        if not self._index_dirty:
            return
        os.makedirs(self.download_path, exist_ok=True)
        path = self._index_path()
        tmp_path = f"{path}.tmp"
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(self._downloaded_index, f, ensure_ascii=False, indent=2)
            os.replace(tmp_path, path)
            self._index_dirty = False
        except Exception:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    def _get_cached_folders(self, post_id):
        """Return creator folder(s) if post_id is cached and all its files still exist."""
        if self.overwrite or not post_id:
            return None
        with self._index_lock:
            rel_paths = list(self._downloaded_index.get(str(post_id)) or [])
        if not rel_paths:
            return None

        folders = set()
        for rel in rel_paths:
            abs_path = os.path.join(self.download_path, rel)
            if not (os.path.exists(abs_path) and os.path.getsize(abs_path) > 0):
                return None
            parts = rel.replace("\\", "/").split("/")
            if len(parts) > 1:
                folders.add(parts[0])
        if self.with_photo_audio and all(rel.lower().endswith(_IMAGE_EXTS) for rel in rel_paths):
            return None
        return folders

    def _record_downloaded(self, post_id, file_paths):
        """Persist downloaded/existing file paths for post_id into the local index."""
        if not post_id or not file_paths:
            return
        rel_paths = [os.path.relpath(p, self.download_path) for p in file_paths if p]
        if not rel_paths:
            return
        with self._index_lock:
            self._downloaded_index[str(post_id)] = rel_paths
            self._index_dirty = True

    def _append_downloaded_file(self, post_id, file_path):
        """Append an additional file path (e.g. photo audio) to post_id's index entry."""
        if not post_id or not file_path:
            return
        rel_path = os.path.relpath(file_path, self.download_path)
        with self._index_lock:
            existing = self._downloaded_index.setdefault(str(post_id), [])
            if rel_path not in existing:
                existing.append(rel_path)
                self._index_dirty = True

    @staticmethod
    def _sanitize_folder_name(uploader, default="unknown"):
        """Sanitize a creator folder name consistently with yt-dlp's %(uploader)s."""
        if not uploader:
            return default
        cleaned = ydl_sanitize_filename(str(uploader)).lstrip(" ").rstrip(" .")
        if not cleaned or cleaned in (".", ".."):
            return default
        return cleaned

    def _find_owner_post_id(self, full_path):
        """Return the cached or filename-embedded post_id owning full_path, if known."""
        rel_target = os.path.normcase(os.path.relpath(full_path, self.download_path))
        with self._index_lock:
            for pid, rel_paths in self._downloaded_index.items():
                for rel in rel_paths:
                    if os.path.normcase(rel) == rel_target:
                        return str(pid)
        match = _PHOTO_FILE_ID_RE.search(os.path.basename(full_path)) or _VIDEO_FILE_ID_RE.search(
            os.path.basename(full_path)
        )
        return match.group(1) if match else None

    def _find_existing_media_file(self, expected_path, post_id=None):
        """
        Check whether expected_path (or a trailing-dot/ID-tagged variant) already exists.
        Returns ('match', path), ('collision', path) if claimed by another post_id, or ('none', None).
        """
        post_id_str = str(post_id) if post_id else None
        if os.path.exists(expected_path) and os.path.getsize(expected_path) > 0:
            owner_id = self._find_owner_post_id(expected_path)
            if owner_id and post_id_str and owner_id != post_id_str:
                return "collision", expected_path
            return "match", expected_path

        out_dir = os.path.dirname(expected_path)
        if not out_dir or not os.path.isdir(out_dir):
            return "none", None

        expected_base = os.path.basename(expected_path)
        exp_stem, exp_ext = os.path.splitext(expected_base)
        exp_stem_norm = exp_stem.rstrip(".")
        exp_ext_lower = exp_ext.lower()

        id_markers = (f"#{post_id_str}.", f"_{post_id_str}.", f"[{post_id_str}].") if post_id_str else ()

        for fname in sorted(os.listdir(out_dir)):
            if fname.startswith("."):
                continue
            full_path = os.path.join(out_dir, fname)
            if not os.path.isfile(full_path) or os.path.getsize(full_path) <= 0:
                continue
            if id_markers and any(marker in fname for marker in id_markers):
                if os.path.splitext(fname)[1].lower() == exp_ext_lower:
                    return "match", full_path
            f_stem, f_ext = os.path.splitext(fname)
            if f_ext.lower() == exp_ext_lower and f_stem.rstrip(".") == exp_stem_norm:
                owner_id = self._find_owner_post_id(full_path)
                if owner_id and post_id_str and owner_id != post_id_str:
                    continue
                return "match", full_path

        return "none", None

    def _get_http_session(self):
        session = getattr(self._thread_local, "http_session", None)
        if session is None:
            session = requests.Session()
            session.headers.update({"Referer": "https://www.tiktok.com/"})
            self._thread_local.http_session = session
        return session

    async def get_favorite_urls(self, count=100, media_type="all"):
        """Fetch favorite URLs (videos and photo posts) using Playwright Scraper."""
        scraper = TikTokScraper(self.nickname, cookies_path=self.cookies_path)
        return await scraper.get_favorite_urls(count=count, media_type=media_type)

    def _build_ydl_opts(self, use_cookies=False, audio_only=False, out_dir=None):
        if out_dir:
            escaped_dir = out_dir.replace("%", "%%")
            outtmpl = f"{escaped_dir}/%(title).100s.%(ext)s"
        else:
            escaped_base = self.download_path.replace("%", "%%")
            outtmpl = f"{escaped_base}/%(uploader)s/%(title).100s.%(ext)s"
        opts = {
            "format": "bestaudio/best" if audio_only else "bestvideo+bestaudio/best",
            "outtmpl": outtmpl,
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

    def _get_ydl_clients(self, audio_only=False, out_dir=None):
        """Return (label, YoutubeDL) instances, preferring cookies when available."""
        clients = []
        if os.path.exists(self.cookies_path):
            clients.append(
                (
                    "with cookies",
                    yt_dlp.YoutubeDL(self._build_ydl_opts(use_cookies=True, audio_only=audio_only, out_dir=out_dir)),
                )
            )
        clients.append(
            (
                "without cookies",
                yt_dlp.YoutubeDL(self._build_ydl_opts(use_cookies=False, audio_only=audio_only, out_dir=out_dir)),
            )
        )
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

        session = self._get_http_session()
        for img_url in url_candidates:
            try:
                with session.get(img_url, stream=True, timeout=30) as resp:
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
        """Download a sequence of image URLs (or urlList mirrors) to out_dir concurrently."""
        safe_title = sanitize_filename(title, max_length=60, default="photo")
        prefix = f"{safe_title}_{post_id}" if post_id else safe_title

        saved = 0
        skipped = 0
        failed = 0
        file_paths = []

        tasks = [(idx, entry, f"{prefix}_{idx:02d}") for idx, entry in enumerate(image_entries, start=1)]
        if len(tasks) > 1:
            with ThreadPoolExecutor(max_workers=min(4, len(tasks))) as pool:
                futures = [
                    pool.submit(self._download_image_candidates, entry, out_dir, base_name)
                    for _, entry, base_name in tasks
                ]
                for fut in as_completed(futures):
                    status, dest = fut.result()
                    if status == "saved":
                        saved += 1
                        if dest:
                            file_paths.append(dest)
                    elif status == "skipped":
                        skipped += 1
                        if dest:
                            file_paths.append(dest)
                    else:
                        failed += 1
        else:
            for _, entry, base_name in tasks:
                status, dest = self._download_image_candidates(entry, out_dir, base_name)
                if status == "saved":
                    saved += 1
                    if dest:
                        file_paths.append(dest)
                elif status == "skipped":
                    skipped += 1
                    if dest:
                        file_paths.append(dest)
                else:
                    failed += 1

        if post_id and failed == 0 and file_paths:
            self._record_downloaded(post_id, file_paths)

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

    def _extract_info_with_fallback(self, url, clients, extra_clients=None, audio_only=False, out_dir=None):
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
                    fresh_ydl = yt_dlp.YoutubeDL(
                        self._build_ydl_opts(use_cookies=True, audio_only=audio_only, out_dir=out_dir)
                    )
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

    def _handle_photo_post(self, url, clients, extra_clients=None):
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
                folder_name = self._sanitize_folder_name(uploader, default="unknown")
                out_dir = os.path.join(self.download_path, folder_name)
                saved, skipped, failed = self._download_images_from_list(
                    url_lists, out_dir, title, post_id=post_id
                )
                if self.with_photo_audio:
                    audio_path = self._download_photo_audio(video_url, out_dir=out_dir, post_id=post_id)
                    if audio_path:
                        self._append_downloaded_file(post_id, audio_path)
                return saved, skipped, failed, folder_name, ""

        # Fallback: extract via yt-dlp info on the /video/ URL and save thumbnails
        ydl, info, err = self._extract_info_with_fallback(video_url, clients, extra_clients=extra_clients)
        if info:
            uploader = info.get("uploader") or author_hint or "unknown"
            folder_name = self._sanitize_folder_name(uploader, default="unknown")
            out_dir = os.path.join(self.download_path, folder_name)
            saved, skipped, failed = self._download_images_from_info(info, out_dir)
            if self.with_photo_audio and ydl is not None:
                resolved_id = info.get("id") or post_id
                audio_path = self._download_photo_audio(video_url, out_dir=out_dir, post_id=resolved_id)
                if audio_path:
                    self._append_downloaded_file(resolved_id, audio_path)
            return saved, skipped, failed, folder_name, ""

        return 0, 0, 1, None, err or "Could not extract photo post data"

    def _download_photo_audio(self, video_url, out_dir=None, post_id=None):
        """Optionally download the background audio track for a photo post into out_dir."""
        clients = self._get_ydl_clients(audio_only=True, out_dir=out_dir)
        extra_clients = []
        try:
            ydl, info, _ = self._extract_info_with_fallback(
                video_url,
                clients,
                extra_clients=extra_clients,
                audio_only=True,
                out_dir=out_dir,
            )
            if not info or ydl is None:
                return None
            resolved_id = info.get("id") or post_id
            download_info = info
            expected_path = ydl.prepare_filename(download_info)
            if not self.overwrite:
                status, existing_path = self._find_existing_media_file(expected_path, post_id=resolved_id)
                if status == "match":
                    return existing_path
                if status == "collision" and resolved_id:
                    download_info = dict(info)
                    download_info["title"] = f"{info.get('title') or 'audio'} [{resolved_id}]"
                    expected_path = ydl.prepare_filename(download_info)
                    if os.path.exists(expected_path) and os.path.getsize(expected_path) > 0:
                        return expected_path
            ydl.process_ie_result(download_info, download=True)
            if os.path.exists(expected_path) and os.path.getsize(expected_path) > 0:
                return expected_path
            return None
        except Exception:
            return None
        finally:
            for _, ydl in clients:
                try:
                    ydl.close()
                except Exception:
                    pass
            for ydl in extra_clients:
                try:
                    ydl.close()
                except Exception:
                    pass

    def _handle_dict_photo_item(self, item):
        """Handle legacy/pre-scraped dict photo items."""
        page_url = item.get("page_url") or ""
        images = item.get("images") or []
        author_hint, post_id = extract_tiktok_id_and_author(page_url)
        uploader = item.get("uploader") or author_hint or "unknown"
        title = item.get("title") or f"photo_{post_id or 'post'}"
        folder_name = self._sanitize_folder_name(uploader, default="unknown")
        out_dir = os.path.join(self.download_path, folder_name)

        if images:
            saved, skipped, failed = self._download_images_from_list(
                images, out_dir, title, post_id=post_id
            )
            return saved, skipped, failed, folder_name, ""
        return 0, 0, 1, None, "No images provided in photo item"

    @staticmethod
    def _format_photo_outcome(label_url, saved, skipped, failed, folder, err):
        """Return (status_kind, downloaded_inc, skipped_inc, folder, failed_pair_or_None, log_line)."""
        if saved > 0:
            note = f", {skipped} skipped" if skipped else ""
            return "downloaded", 1, 0, folder, None, f"  [OK] Saved {saved} image(s){note}"
        if skipped > 0 and failed == 0:
            return "skipped", 0, 1, folder, None, f"  [SKIP] Already downloaded ({skipped} image(s))"
        reason = err or "Could not extract or download photo post"
        return "failed", 0, 0, None, (label_url, reason), f"  [ERR] Failed: {reason}"

    def _process_single_item(self, idx, total, item, clients, extra_clients):
        """Download one item (photo dict, photo URL, or video URL) and return its outcome dict."""
        if isinstance(item, dict) and item.get("type") == "photo":
            page_url = item.get("page_url") or f"photo_item_{idx}"
            saved, skipped, failed, folder, err = self._handle_dict_photo_item(item)
            _, dl_inc, sk_inc, out_folder, failed_pair, detail_line = self._format_photo_outcome(
                page_url, saved, skipped, failed, folder, err
            )
            self._log(f"[{idx}/{total}] [PHOTO] {page_url}\n{detail_line}")
            return dl_inc, sk_inc, out_folder, failed_pair

        url = str(item)
        if is_photo_url(url):
            saved, skipped, failed, folder, err = self._handle_photo_post(
                url, clients, extra_clients=extra_clients
            )
            _, dl_inc, sk_inc, out_folder, failed_pair, detail_line = self._format_photo_outcome(
                url, saved, skipped, failed, folder, err
            )
            self._log(f"[{idx}/{total}] [PHOTO] {url}\n{detail_line}")
            return dl_inc, sk_inc, out_folder, failed_pair

        # Regular video URL (or slideshow hosted under /video/)
        _, post_id = extract_tiktok_id_and_author(url)
        ydl, info, err = self._extract_info_with_fallback(url, clients, extra_clients=extra_clients)
        if not info or ydl is None:
            reason = err or "Extraction failed"
            self._log(f"[{idx}/{total}] [VIDEO] {url}\n  [ERR] Could not extract video info: {reason}")
            return 0, 0, None, (url, reason)

        uploader = info.get("uploader") or "unknown"
        formats = info.get("formats") or []
        has_video_stream = any(f.get("vcodec") not in (None, "none") for f in formats)
        resolved_id = info.get("id") or post_id

        if not has_video_stream:
            video_data, _, web_post_id = self._extract_web_data_for_photo(url, clients)
            folder_name = self._sanitize_folder_name(uploader, default="unknown")
            out_dir = os.path.join(self.download_path, folder_name)
            photo_post_id = web_post_id or resolved_id
            image_items = ((video_data or {}).get("imagePost") or {}).get("images") or []
            if image_items:
                url_lists = [
                    (img.get("imageURL") or {}).get("urlList") or []
                    for img in image_items
                    if (img.get("imageURL") or {}).get("urlList")
                ]
                saved, skipped, failed = self._download_images_from_list(
                    url_lists, out_dir, info.get("title") or "photo", post_id=photo_post_id
                )
            else:
                saved, skipped, failed = self._download_images_from_info(info, out_dir)

            if self.with_photo_audio and (saved > 0 or skipped > 0):
                audio_path = self._download_photo_audio(url, out_dir=out_dir, post_id=photo_post_id)
                if audio_path:
                    self._append_downloaded_file(photo_post_id, audio_path)

            _, dl_inc, sk_inc, out_folder, failed_pair, detail_line = self._format_photo_outcome(
                url, saved, skipped, failed, folder_name, "No video or image streams found"
            )
            self._log(f"[{idx}/{total}] [PHOTO] {url}\n{detail_line}")
            return dl_inc, sk_inc, out_folder, failed_pair

        download_info = info
        expected_path = ydl.prepare_filename(download_info)
        folder_name = os.path.basename(os.path.dirname(expected_path))
        if not self.overwrite:
            status, existing_path = self._find_existing_media_file(expected_path, post_id=resolved_id)
            if status == "match":
                self._record_downloaded(resolved_id, [existing_path])
                self._log(
                    f"[{idx}/{total}] [VIDEO] {url}\n  [SKIP] Already exists: {os.path.basename(existing_path)}"
                )
                return 0, 1, folder_name, None
            if status == "collision" and resolved_id:
                download_info = dict(info)
                download_info["title"] = f"{info.get('title') or 'video'} [{resolved_id}]"
                expected_path = ydl.prepare_filename(download_info)
                if os.path.exists(expected_path) and os.path.getsize(expected_path) > 0:
                    self._record_downloaded(resolved_id, [expected_path])
                    self._log(
                        f"[{idx}/{total}] [VIDEO] {url}\n  [SKIP] Already exists: {os.path.basename(expected_path)}"
                    )
                    return 0, 1, folder_name, None

        try:
            ydl.process_ie_result(download_info, download=True)
            if os.path.exists(expected_path) and os.path.getsize(expected_path) > 0:
                self._record_downloaded(resolved_id, [expected_path])
            self._log(f"[{idx}/{total}] [VIDEO] {url}\n  [OK] Saved: {os.path.basename(expected_path)}")
            return 1, 0, folder_name, None
        except Exception as e:
            self._log(f"[{idx}/{total}] [VIDEO] {url}\n  [ERR] Download failed: {e}")
            return 0, 0, None, (url, str(e))

    @staticmethod
    def _extract_item_post_id(item):
        if isinstance(item, dict):
            _, post_id = extract_tiktok_id_and_author(item.get("page_url") or "")
            return post_id
        _, post_id = extract_tiktok_id_and_author(str(item))
        return post_id

    def download_videos(self, urls):
        """Download videos and photo posts from a list of URLs (or photo item dicts)."""
        if not urls:
            print("[-] No URLs to download.")
            return {"downloaded": 0, "skipped": 0, "failed": 0}

        os.makedirs(self.download_path, exist_ok=True)
        self._load_index()

        downloaded_count = 0
        skipped_count = 0
        failed_items = []
        downloaded_folders = set()
        total = len(urls)

        # Phase 1: Instant local cache check (zero network calls)
        pending = []
        for idx, item in enumerate(urls, start=1):
            post_id = self._extract_item_post_id(item)
            cached_folders = self._get_cached_folders(post_id)
            if cached_folders is not None:
                skipped_count += 1
                downloaded_folders.update(cached_folders)
            else:
                pending.append((idx, item))

        if skipped_count:
            print(f"[*] Fast-skipped {skipped_count}/{total} already downloaded item(s) from local cache.")

        if not pending:
            print("\n===================================")
            print(f"[+] Done! Downloaded: 0 | Skipped: {skipped_count} | Failed: 0")
            print(f"[+] Saved to: {os.path.abspath(self.download_path)}")
            if downloaded_folders:
                print("[+] Creator folders touched:")
                for folder in sorted(downloaded_folders):
                    print(f"    - {folder}")
            print("===================================")
            return {"downloaded": 0, "skipped": skipped_count, "failed": 0}

        if not self._has_login_cookie():
            print("[!] Warning: No active TikTok login session cookie found in cookies file.")
            print("[!] Restricted or private posts may fail unless you are logged in inside the browser.")

        active_workers = min(self.workers, len(pending))
        print(f"[*] Downloading {len(pending)} remaining item(s) (workers: {active_workers})...")

        all_clients = []
        clients_lock = threading.Lock()

        def get_worker_clients():
            clients = getattr(self._thread_local, "ydl_clients", None)
            extra = getattr(self._thread_local, "ydl_extra_clients", None)
            if clients is None:
                clients = self._get_ydl_clients()
                extra = []
                self._thread_local.ydl_clients = clients
                self._thread_local.ydl_extra_clients = extra
                with clients_lock:
                    all_clients.append((clients, extra))
            return clients, extra

        try:
            if active_workers == 1:
                clients = self._get_ydl_clients()
                extra_clients = []
                all_clients.append((clients, extra_clients))
                for idx, item in pending:
                    dl_inc, sk_inc, folder, failed_pair = self._process_single_item(
                        idx, total, item, clients, extra_clients
                    )
                    downloaded_count += dl_inc
                    skipped_count += sk_inc
                    if folder:
                        downloaded_folders.add(folder)
                    if failed_pair:
                        failed_items.append(failed_pair)
            else:
                def worker_task(idx, item):
                    clients, extra_clients = get_worker_clients()
                    return self._process_single_item(idx, total, item, clients, extra_clients)

                with ThreadPoolExecutor(max_workers=active_workers) as pool:
                    futures = [pool.submit(worker_task, idx, item) for idx, item in pending]
                    for fut in as_completed(futures):
                        dl_inc, sk_inc, folder, failed_pair = fut.result()
                        downloaded_count += dl_inc
                        skipped_count += sk_inc
                        if folder:
                            downloaded_folders.add(folder)
                        if failed_pair:
                            failed_items.append(failed_pair)
        finally:
            self._save_index()
            for clients, extra_clients in all_clients:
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
            # Clear thread-local client references on main thread if any
            if hasattr(self._thread_local, "ydl_clients"):
                del self._thread_local.ydl_clients
            if hasattr(self._thread_local, "ydl_extra_clients"):
                del self._thread_local.ydl_extra_clients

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
    workers=3,
):
    downloader = TikTokDownloader(
        nickname=nickname,
        download_path=output_dir,
        overwrite=overwrite,
        verbose=verbose,
        with_photo_audio=with_photo_audio,
        workers=workers,
    )
    urls = await downloader.get_favorite_urls(count=count, media_type=media_type)
    if urls:
        return downloader.download_videos(urls)
    print("[-] Could not find any favorite items. Make sure you are logged in and on the Favorites tab.")
    return {"downloaded": 0, "skipped": 0, "failed": 0}
