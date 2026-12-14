import argparse
import asyncio
import os
import sys

from src.utils import normalize_nickname


def _check_dependencies():
    """Verify required third-party packages are importable and print a helpful hint if not."""
    missing = []
    for pkg, import_name in (
        ("yt-dlp", "yt_dlp"),
        ("playwright", "playwright"),
        ("requests", "requests"),
        ("python-dotenv", "dotenv"),
    ):
        try:
            __import__(import_name)
        except ImportError:
            missing.append(pkg)
    if missing:
        print(f"[!] Missing required packages: {', '.join(missing)}")
        print("[!] Activate your virtual environment or run setup:")
        print("    .\\venv\\Scripts\\activate")
        print("    pip install -r requirements.txt")
        return False
    return True


def build_parser():
    parser = argparse.ArgumentParser(
        description="TikTok Favorites Downloader — download your saved TikTok videos and photos."
    )
    parser.add_argument(
        "nickname",
        nargs="?",
        help="Your TikTok nickname (with or without @) or profile URL",
    )
    parser.add_argument(
        "-c",
        "--count",
        type=int,
        default=100,
        help="Maximum number of favorite items to fetch (default: 100)",
    )
    parser.add_argument(
        "-o",
        "--output",
        default="downloads",
        help="Directory to save downloaded media (default: downloads)",
    )
    parser.add_argument(
        "-t",
        "--type",
        dest="media_type",
        choices=("all", "videos", "photos"),
        default="all",
        help="Type of favorites to download: all, videos, or photos (default: all)",
    )
    parser.add_argument(
        "--photo-audio",
        action="store_true",
        help="Also download background audio (.mp3) for photo posts",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Re-download files even if they already exist locally",
    )
    parser.add_argument(
        "-w",
        "--workers",
        type=int,
        default=3,
        help="Number of concurrent download workers (default: 3)",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Show detailed yt-dlp logs (helpful for troubleshooting)",
    )
    return parser


def main(argv=None):
    # Ensure UTF-8 output on Windows consoles when possible
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    parser = build_parser()
    args = parser.parse_args(argv)

    if not _check_dependencies():
        sys.exit(1)

    raw_nickname = args.nickname
    if not raw_nickname:
        try:
            raw_nickname = input("Enter your TikTok nickname (or profile URL): ").strip()
        except EOFError:
            raw_nickname = ""

    nickname = normalize_nickname(raw_nickname)
    if not nickname:
        print("[!] A valid TikTok nickname is required (e.g., python main.py smilelife17s --count 20).")
        sys.exit(1)

    if args.count <= 0:
        print("[!] --count must be a positive integer.")
        sys.exit(1)

    if args.workers <= 0:
        print("[!] --workers must be a positive integer.")
        sys.exit(1)

    from src.downloader import run_downloader

    print("=== TikTok Favorites Downloader ===")
    print(f"User      : @{nickname}")
    print(f"Limit     : {args.count}")
    print(f"Media     : {args.media_type}")
    print(f"Workers   : {args.workers}")
    print(f"Output    : {os.path.abspath(args.output)}")
    print("===================================")

    try:
        asyncio.run(
            run_downloader(
                nickname=nickname,
                count=args.count,
                output_dir=args.output,
                media_type=args.media_type,
                with_photo_audio=args.photo_audio,
                overwrite=args.overwrite,
                verbose=args.verbose,
                workers=args.workers,
            )
        )
    except KeyboardInterrupt:
        print("\n[!] Process interrupted by user.")
    except Exception as e:
        print(f"\n[!] Error: {e}")
        if args.verbose:
            import traceback
            traceback.print_exc()
        else:
            print("[!] Tip: re-run with --verbose to see full diagnostic details.")


if __name__ == "__main__":
    main()
