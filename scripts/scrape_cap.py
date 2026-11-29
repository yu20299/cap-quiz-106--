"""Download CAP exam files for years 106-115 from the official site.

Uses pathlib relative to this file so folder names that contain parentheses
do not need to be parsed by the shell.
"""

from __future__ import annotations

import json
import re
import time
import urllib.parse
from pathlib import Path

import gdown
import requests
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "raw_cap"
BASE = "https://cap.rcpet.edu.tw/"
EXAM_URL = urllib.parse.urljoin(BASE, "examination.html")
YEARS = [str(y) for y in range(106, 116)]
RETRIES = 4

# Order matters: more specific labels first.
LABEL_RULES = [
    ("english", ("英語（閱讀）", "英語(閱讀)", "英語閱讀")),
    ("chinese", ("國文科",)),
    ("math", ("數學科",)),
    ("social", ("社會科",)),
    ("science", ("自然科",)),
    ("answers", ("參考答案",)),
    ("doubt", ("疑義", "釋復", "釋覆")),
    ("cutoffs", ("答對題數對照表",)),
    ("passrate", ("各題通過率", "通過率")),
]

SKIP_HINTS = ("補考", "聽力", "寫作", "鑑別度", "樣卷", "人數百分比", "試題分析", "計分與閱卷", "非選")

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def classify(text: str) -> str | None:
    compact = re.sub(r"\s+", "", text or "")
    if not compact:
        return None
    if any(h in compact for h in SKIP_HINTS):
        return None
    for key, needles in LABEL_RULES:
        if any(n in compact for n in needles):
            return key
    return None


def drive_id(url: str) -> str | None:
    m = re.search(r"/file/d/([^/]+)", url) or re.search(r"[?&]id=([^&]+)", url)
    return m.group(1) if m else None


def is_valid_file(path: Path, kind: str) -> bool:
    if not path.exists() or path.stat().st_size < 800:
        return False
    head = path.read_bytes()[:800]
    if b"<!DOCTYPE html" in head or b"<html" in head.lower():
        if kind == "doubt" and path.suffix == ".html":
            return "疑義".encode("utf-8") in head or path.stat().st_size > 2000
        return False
    if path.suffix == ".pdf":
        return head.startswith(b"%PDF")
    return True


def download_bytes(url: str, dest: Path, kind: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if is_valid_file(dest, kind):
        print(f"  skip existing {dest.relative_to(ROOT)}")
        return
    last = None
    for attempt in range(1, RETRIES + 1):
        try:
            fid = drive_id(url)
            if fid and "drive.google.com" in url:
                tmp = dest.with_suffix(dest.suffix + ".part")
                if tmp.exists():
                    tmp.unlink()
                gdown.download(id=fid, output=str(tmp), quiet=True, fuzzy=True)
                if tmp.exists():
                    tmp.replace(dest)
            else:
                resp = requests.get(url, headers={"User-Agent": UA}, timeout=90)
                resp.raise_for_status()
                dest.write_bytes(resp.content)
            if is_valid_file(dest, kind):
                print(f"  ok {dest.relative_to(ROOT)} ({dest.stat().st_size} bytes)")
                return
            last = f"downloaded but invalid ({dest.stat().st_size if dest.exists() else 0} bytes)"
        except Exception as exc:  # noqa: BLE001 - retry loop
            last = str(exc)
        print(f"  retry {attempt}/{RETRIES} {dest.name}: {last}")
        time.sleep(1.5 * attempt)
    raise RuntimeError(f"failed {url} -> {dest}: {last}")


def collect_links(page) -> list[dict]:
    page.goto(EXAM_URL, wait_until="domcontentloaded", timeout=90000)
    page.wait_for_selector("#exam", timeout=30000)
    found: dict[str, dict] = {}
    for year in YEARS:
        value = page.locator("#exam option").evaluate_all(
            """(opts, year) => {
                const hit = opts.find(o => (o.textContent || '').includes(year + '年') && (o.value || '').includes(year));
                return hit ? hit.value : null;
            }""",
            year,
        )
        if not value:
            raise RuntimeError(f"dropdown has no entry for {year}")
        page.select_option("#exam", value)
        page.evaluate(
            """(v) => {
                const iframe = document.querySelector('#iframe');
                const url = new URL(v, window.location.href).href;
                iframe.src = url;
            }""",
            value,
        )
        frame = page.frame(name="iframe") or page.frames[-1]
        frame.wait_for_load_state("domcontentloaded", timeout=60000)
        frame.wait_for_selector("a", timeout=30000)
        anchors = frame.eval_on_selector_all(
            "a",
            """els => els.map(a => ({href: a.href, text: (a.innerText || a.textContent || '').trim()}))""",
        )
        year_bucket = found.setdefault(year, {})
        for item in anchors:
            key = classify(item["text"])
            if not key or key in year_bucket:
                continue
            year_bucket[key] = {"text": item["text"], "url": item["href"]}
        print(year, sorted(year_bucket))
    return [{"year": y, "files": found.get(y, {})} for y in YEARS]


def main() -> None:
    RAW.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(user_agent=UA)
        catalog = collect_links(page)
        browser.close()

    manifest_path = RAW / "manifest.json"
    manifest_path.write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", manifest_path.relative_to(ROOT))

    suffix = {
        "chinese": "chinese.pdf",
        "english": "english.pdf",
        "math": "math.pdf",
        "social": "social.pdf",
        "science": "science.pdf",
        "answers": "answers.pdf",
        "cutoffs": "cutoffs.pdf",
        "passrate": "passrate.pdf",
        "doubt": "doubt.html",
    }
    for entry in catalog:
        year = entry["year"]
        print("download", year)
        for key, meta in entry["files"].items():
            dest = RAW / year / suffix[key]
            download_bytes(meta["url"], dest, key)


if __name__ == "__main__":
    main()
