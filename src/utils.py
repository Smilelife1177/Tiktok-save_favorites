import re
from urllib.parse import urlparse


def sanitize_filename(name, max_length=100, default="untitled"):
    """Sanitize a string into a safe Windows/POSIX filename."""
    if not name:
        return default
    cleaned = "".join(
        c for c in str(name) if c.isalpha() or c.isdigit() or c in " ._-()[]"
    )
    # Collapse repeated whitespace; strip leading spaces and trailing dots/spaces (invalid on Windows)
    cleaned = re.sub(r"\s+", " ", cleaned).lstrip(" ").rstrip(" .")
    if max_length and len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rstrip(" .")
    if cleaned in ("", ".", ".."):
        return default
    return cleaned


def normalize_nickname(raw):
    """Normalize a TikTok nickname from '@user', 'user', or a profile URL."""
    if not raw:
        return ""
    text = raw.strip()
    if text.startswith(("http://", "https://")):
        parsed = urlparse(text)
        for part in parsed.path.split("/"):
            if part.startswith("@") and len(part) > 1:
                return part[1:]
    return text.lstrip("@").strip("/").strip()


def extract_tiktok_id_and_author(url):
    """Extract (author, post_id) from a TikTok /video/, /photo/, or /item/ URL."""
    if not isinstance(url, str):
        return None, None
    parsed = urlparse(url)
    parts = [p for p in parsed.path.split("/") if p]
    author = None
    post_id = None
    for idx, part in enumerate(parts):
        if part.startswith("@") and len(part) > 1:
            author = part[1:]
        if part in ("video", "photo", "item") and idx + 1 < len(parts):
            candidate = parts[idx + 1]
            if candidate.isdigit():
                post_id = candidate
    return author, post_id


def is_photo_url(url):
    """Return True if the TikTok URL points to a photo or carousel item post."""
    if not isinstance(url, str):
        return False
    path = urlparse(url).path
    return "/photo/" in path or "/item/" in path


def to_video_url(url):
    """Convert a /photo/ or /item/ TikTok URL to its /video/ equivalent for yt-dlp."""
    if not isinstance(url, str):
        return url
    return re.sub(r"/(photo|item)/(\d+)", r"/video/\2", url)
