import asyncio
import os
from playwright.async_api import async_playwright

from src.utils import is_photo_url, normalize_nickname


FAVORITES_ITEM_SELECTOR = (
    'div[data-e2e="favorites-item"] a[href*="/video/"], '
    'div[data-e2e="favorites-item"] a[href*="/photo/"], '
    'div[data-e2e="favorites-item"] a[href*="/item/"]'
)
FAVORITES_LIST_FALLBACK_SELECTOR = (
    'div[data-e2e="favorites-list"] a[href*="/video/"], '
    'div[data-e2e="favorites-list"] a[href*="/photo/"], '
    'div[data-e2e="favorites-list"] a[href*="/item/"]'
)
SUPPORTED_PATH_MARKERS = ("/video/", "/photo/", "/item/")
FAVORITES_TAB_LABELS = ("Favorites", "Збережене", "Обране", "Избранное")

_EXTRACT_HREFS_JS = """(selectors) => {
    for (const sel of selectors) {
        const nodes = document.querySelectorAll(sel);
        if (nodes.length > 0) {
            return Array.from(nodes, a => a.getAttribute('href')).filter(Boolean);
        }
    }
    return [];
}"""

_WAIT_FOR_GROWTH_JS = """([selectors, prevCount]) => {
    for (const sel of selectors) {
        const len = document.querySelectorAll(sel).length;
        if (len > prevCount) return true;
        if (len > 0) return false;
    }
    return false;
}"""


class TikTokScraper:
    def __init__(self, nickname, cookies_path="tiktok_cookies.txt", user_data_dir=None):
        self.nickname = normalize_nickname(nickname)
        self.base_url = f"https://www.tiktok.com/@{self.nickname}"
        self.cookies_path = cookies_path
        self.user_data_dir = user_data_dir or os.path.join(os.getcwd(), "browser_profile")

    @staticmethod
    def _matches_media_type(url, media_type):
        if media_type == "photos":
            return is_photo_url(url)
        if media_type == "videos":
            return "/video/" in url
        return True

    async def _try_open_favorites_tab(self, page):
        """Attempt to locate and click the Favorites tab automatically."""
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=15000)

            try:
                tab = await page.wait_for_selector('[data-e2e="favorites-tab"]', timeout=5000)
            except Exception:
                tab = None

            if tab:
                print("[*] Found Favorites tab. Opening...")
                await tab.click()
                try:
                    await page.wait_for_selector(FAVORITES_ITEM_SELECTOR, timeout=5000)
                except Exception:
                    await asyncio.sleep(1)
                return True

            for label in FAVORITES_TAB_LABELS:
                locator = page.get_by_text(label, exact=True).first
                if await locator.count() > 0:
                    print(f"[*] Found '{label}' tab. Opening...")
                    await locator.click()
                    try:
                        await page.wait_for_selector(FAVORITES_ITEM_SELECTOR, timeout=5000)
                    except Exception:
                        await asyncio.sleep(1)
                    return True

            print("[!] Could not auto-detect the Favorites tab.")
            print("[!] Please click the 'Favorites' / 'Обране' tab manually in the browser window.")
            return False
        except Exception:
            print("[!] Please log in (if needed) and click the 'Favorites' / 'Обране' tab in the browser.")
            return False

    async def get_favorite_urls(self, count=100, media_type="all"):
        """
        Use Playwright to scrape favorite video and photo URLs in display order.
        Opens a visible browser so the user can log in if needed.
        """
        collected = []
        collected_set = set()
        seen_all = set()
        selectors = [FAVORITES_ITEM_SELECTOR, FAVORITES_LIST_FALLBACK_SELECTOR]

        async with async_playwright() as p:
            try:
                context = await p.chromium.launch_persistent_context(
                    self.user_data_dir,
                    headless=False,
                    args=["--disable-blink-features=AutomationControlled"],
                )
            except Exception as e:
                raise RuntimeError(
                    "Could not open the browser profile. Make sure no other Chrome/Playwright "
                    f"window from this tool is already running. Details: {e}"
                ) from e

            page = context.pages[0] if context.pages else await context.new_page()
            print(f"[*] Opening {self.base_url} in browser...")
            try:
                await page.goto(self.base_url, wait_until="domcontentloaded", timeout=30000)
            except Exception as e:
                print(f"[!] Navigation warning: {e}")

            print("[*] If you are not logged in, please log in inside the browser window.")
            await self._try_open_favorites_tab(page)

            timeout_limit = 180
            start_time = asyncio.get_running_loop().time()
            last_status_time = -15
            idle_scrolls = 0
            max_idle_scrolls = 4

            print(f"[*] Scanning Favorites (target: {count}, filter: {media_type})...")

            try:
                while len(collected) < count:
                    elapsed = asyncio.get_running_loop().time() - start_time
                    if elapsed > timeout_limit:
                        print("[-] Reached wait timeout (3 min). Proceeding with items collected so far.")
                        break

                    hrefs = await page.evaluate(_EXTRACT_HREFS_JS, selectors)

                    new_raw_on_pass = 0
                    for href in hrefs:
                        if not any(m in href for m in SUPPORTED_PATH_MARKERS):
                            continue

                        full_url = f"https://www.tiktok.com{href}" if href.startswith("/") else href
                        clean_url = full_url.split("?")[0]

                        if clean_url not in seen_all:
                            seen_all.add(clean_url)
                            new_raw_on_pass += 1

                        if clean_url not in collected_set and self._matches_media_type(clean_url, media_type):
                            collected_set.add(clean_url)
                            collected.append(clean_url)
                            kind = "photo" if is_photo_url(clean_url) else "video"
                            print(f"  [+] ({len(collected)}/{count}) [{kind}] {clean_url}")
                            if len(collected) >= count:
                                break

                    if len(collected) >= count:
                        break

                    if not seen_all:
                        if elapsed - last_status_time >= 15:
                            last_status_time = elapsed
                            print("[?] Waiting for Favorites items to appear... Ensure you are logged in and on the Favorites tab.")
                        await asyncio.sleep(1.5)
                        continue

                    if new_raw_on_pass == 0:
                        idle_scrolls += 1
                        if idle_scrolls >= max_idle_scrolls:
                            print("[*] Reached the end of the Favorites list.")
                            break
                    else:
                        idle_scrolls = 0

                    prev_dom_count = len(hrefs)
                    await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                    try:
                        await page.wait_for_function(
                            _WAIT_FOR_GROWTH_JS,
                            arg=[selectors, prev_dom_count],
                            timeout=2500,
                        )
                        # Brief settle for sibling items in the newly appended batch
                        await asyncio.sleep(0.25)
                    except Exception:
                        pass
            except Exception as e:
                print(f"[!] Browser stopped while scanning ({e}). Using {len(collected)} items collected so far.")
            finally:
                try:
                    cookies = await context.cookies()
                    self.save_cookies_netscape(cookies)
                except Exception:
                    pass
                try:
                    await context.close()
                except Exception:
                    pass

        print(f"[*] Collected {len(collected)} favorite item(s).")
        return collected[:count]

    def save_cookies_netscape(self, cookies):
        """Save Playwright cookies in Netscape format for yt-dlp."""
        with open(self.cookies_path, "w", encoding="utf-8") as f:
            f.write("# Netscape HTTP Cookie File\n")
            f.write("# http://curl.haxx.se/rfc/cookie_spec.html\n")
            f.write("# This is a generated file!  Do not edit.\n\n")

            for cookie in cookies:
                domain = cookie["domain"]
                flag = "TRUE" if domain.startswith(".") else "FALSE"
                path = cookie["path"]
                secure = "TRUE" if cookie["secure"] else "FALSE"
                expiry = int(cookie.get("expires", 0))
                if expiry <= 0:
                    expiry = 2147483647
                name = cookie["name"]
                value = cookie["value"]

                f.write(f"{domain}\t{flag}\t{path}\t{secure}\t{expiry}\t{name}\t{value}\n")
        print(f"[*] Session cookies saved to {self.cookies_path}.")
