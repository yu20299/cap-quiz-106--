import asyncio
import re
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse, parse_qs
import gdown
from playwright.async_api import async_playwright

BASE_URL = "https://cap.rcpet.edu.tw/examination.html"
RAW_DIR = Path("raw_cap")
YEARS = [str(y) for y in range(106, 116)]  # 106 至 115 年，日後可自行加入 "116"

TARGET_KEYWORDS = [
    "國文",
    "英語（閱讀）",
    "英語(閱讀)",
    "數學",
    "社會",
    "自然",
    "參考答案",
    "疑義",
    "釋復",
    "答對題數對照表",
    "各題通過率",
]

EXCLUDE_KEYWORDS = [
    "大陸",
    "補考",
    "聽力",
    "寫作",
    "樣卷",
    "非選擇題",
]


def extract_gdrive_id(url: str):
    if "drive.google.com" not in url:
        return None
    m = re.search(r"/d/([a-zA-Z0-9_-]+)", url)
    if m:
        return m.group(1)
    m2 = re.search(r"[?&]id=([a-zA-Z0-9_-]+)", url)
    if m2:
        return m2.group(1)
    qs = parse_qs(urlparse(url).query)
    if "id" in qs:
        return qs["id"][0]
    return None


def safe_filename(text: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", text).strip()
    return cleaned[:80] or "file"


async def scrape_year_links(page, year: str):
    select = page.locator("select").first
    options = await select.locator("option").all()
    target_val = None
    for opt in options:
        txt = (await opt.inner_text()).strip()
        val = await opt.get_attribute("value")
        if txt.startswith(year) or f"{year}年" in txt:
            target_val = val
            break

    if not target_val:
        print(f"[{year}年] 找不到下拉選單選項，跳過。")
        return []

    await select.select_option(target_val)
    await page.wait_for_timeout(1500)

    anchors = await page.locator("a").all()
    results = []
    seen_urls = set()

    for a in anchors:
        href = await a.get_attribute("href")
        if not href:
            continue
        full_url = urljoin(BASE_URL, href)
        if full_url in seen_urls:
            continue
        text = re.sub(r"\s+", "", await a.inner_text())
        if not text:
            continue

        if any(ex in text for ex in EXCLUDE_KEYWORDS):
            continue
        if any(kw in text for kw in TARGET_KEYWORDS):
            seen_urls.add(full_url)
            results.append((text, full_url))

    return results


async def download_with_playwright(context, url: str, out_path: Path, retries: int = 2) -> bool:
    for attempt in range(1, retries + 1):
        page = await context.new_page()
        try:
            async with page.expect_download(timeout=15000) as dl_info:
                try:
                    await page.goto(url, wait_until="domcontentloaded", timeout=15000)
                except Exception:
                    pass
                dl_btn = page.locator('[aria-label*="下載"], [aria-label*="Download"], [data-tooltip*="下載"]').first
                if await dl_btn.count() > 0:
                    await dl_btn.click(timeout=4000)
                download = await dl_info.value
                await download.save_as(str(out_path))

            if out_path.exists() and out_path.stat().st_size > 1024:
                print(f"  [完成] {out_path.name}")
                return True
        except Exception as e:
            print(f"  [重試 {attempt}/{retries}] {out_path.name} 失敗: {e}")
            time.sleep(1.5 * attempt)
        finally:
            await page.close()
    return False


def download_file_with_gdown(gdrive_id: str, out_path: Path, retries: int = 2) -> bool:
    for attempt in range(1, retries + 1):
        try:
            dl_url = f"https://drive.google.com/uc?id={gdrive_id}"
            gdown.download(dl_url, str(out_path), quiet=True, fuzzy=True)
            if out_path.exists() and out_path.stat().st_size > 1024:
                print(f"  [完成] {out_path.name}")
                return True
        except Exception:
            time.sleep(1.5 * attempt)
    return False


async def main():
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=False)
        context = await browser.new_context(
            accept_downloads=True,
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        )
        page = await context.new_page()
        print(f"正在連線至心測中心歷屆試題頁面: {BASE_URL}")
        await page.goto(BASE_URL, wait_until="networkidle", timeout=60000)

        for year in YEARS:
            print(f"\n=== 正在擷取 {year} 年會考檔案清單 ===")
            year_dir = RAW_DIR / year
            year_dir.mkdir(parents=True, exist_ok=True)
            links = await scrape_year_links(page, year)
            print(f"找到 {len(links)} 個目標檔案")
            for label, url in links:
                out_path = year_dir / f"{year}_{safe_filename(label)}.pdf"
                if out_path.exists() and out_path.stat().st_size > 1024:
                    print(f"  [已存在] {out_path.name}")
                    continue

                gdrive_id = extract_gdrive_id(url)
                ok = False
                if gdrive_id:
                    ok = download_file_with_gdown(gdrive_id, out_path)
                if not ok:
                    ok = await download_with_playwright(context, url, out_path)
                if not ok:
                    print(f"  [略過] {out_path.name} 無法自動下載，可稍後手動放入 {year_dir}")

        await browser.close()
    print("\n下載階段結束！請接著執行 python build_cap.py 進行切圖與題庫轉檔。")


if __name__ == "__main__":
    asyncio.run(main())
