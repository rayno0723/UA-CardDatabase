import json
import os
import random
import re
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

BASE_URL = "https://www.unionarena-tcg.com"
LIST_BASE = f"{BASE_URL}/tc/cardlist/index.php"

OUTPUT_DIR = Path("output")
IMAGES_DIR = OUTPUT_DIR / "images"
JSON_PATH = OUTPUT_DIR / "cards.json"

LIST_WORKERS = 8
DETAIL_WORKERS = 10
IMAGE_WORKERS = 4

TARGET_KEYWORD = os.getenv("TARGET_KEYWORD", "").strip()
# 預設 false（網頁端直接使用 wsrv.nl 代理快取載圖，加快更新且不佔 Git 空間）
DOWNLOAD_IMAGES = os.getenv("DOWNLOAD_IMAGES", "false").lower() in ("1", "true", "yes")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": f"{BASE_URL}/tc/cardlist/?search=true",
    "Accept-Language": "zh-TW,zh;q=0.9,en-US;q=0.8",
    "Connection": "keep-alive",
}

COLOR_MAP = {"red": "紅", "blue": "藍", "yellow": "黃", "green": "綠", "purple": "紫"}



import hashlib
from datetime import datetime, timezone

def write_version_manifest(cards_count: int):
    h = "init"
    if JSON_PATH.exists():
        h = hashlib.sha256(JSON_PATH.read_bytes()).hexdigest()[:12]
    ver_obj = {
        "version": datetime.now(timezone.utc).strftime("%Y%m%d.%H%M%S"),
        "hash": h,
        "count": cards_count,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    for vpath in (OUTPUT_DIR / "version.json", Path("version.json")):
        try:
            with open(vpath, "w", encoding="utf-8") as vf:
                json.dump(ver_obj, vf, ensure_ascii=False, indent=2)
        except Exception:
            pass


def build_session(pool_size: int = 16) -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=4,
        connect=4,
        read=4,
        backoff_factor=0.8,
        status_forcelist=[408, 429, 500, 502, 503, 504],
        allowed_methods=["GET"],
    )
    adapter = HTTPAdapter(max_retries=retry, pool_connections=pool_size, pool_maxsize=pool_size)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update(HEADERS)
    return session


def load_existing() -> dict:
    for candidate in (JSON_PATH, Path("cards.json")):
        if candidate.exists():
            try:
                with open(candidate, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    arr = data if isinstance(data, list) else data.get("cards", [])
                    return {item["uid"]: item for item in arr if isinstance(item, dict) and "uid" in item}
            except Exception:
                pass
    return {}


def save_cards(cards_map: dict):
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    with open(JSON_PATH, "w", encoding="utf-8") as f:
        json.dump(list(cards_map.values()), f, ensure_ascii=False, indent=2)


def sanitize_uid(card_no: str) -> str:
    return re.sub(r'[\\/*?:"<>|]', "_", card_no).strip()


def extract_icon_value(el) -> str:
    if not el:
        return ""
    txt = el.get_text(" ", strip=True)
    if txt and txt != "-":
        return txt
    tokens = []
    for img in el.find_all("img"):
        src = (img.get("src") or img.get("data-src") or "").lower()
        alt = (img.get("alt") or "").strip()
        if alt:
            tokens.append(alt)
            continue
        color_zh = next((zh for en, zh in COLOR_MAP.items() if en in src), "")
        num_m = re.search(r"(\d+)", os.path.basename(src))
        num = num_m.group(1) if num_m else ""
        if color_zh or num:
            tokens.append(f"{color_zh}{num}")
    return " ".join(tokens)


def parse_list_page(session: requests.Session, prod_val: str, prod_label: str, page_num: int):
    url = f"{LIST_BASE}?search=true&series={prod_val}" + (f"&page={page_num}" if page_num > 1 else "")
    r = session.get(url, timeout=20)
    r.raise_for_status()
    psoup = BeautifulSoup(r.text, "html.parser")

    seen = set()
    items = []
    for a in psoup.find_all("a", href=True):
        if "detail_iframe.php" not in a["href"]:
            continue
        d_url = urllib.parse.urljoin(f"{BASE_URL}/tc/cardlist/", a["href"])
        cno = (urllib.parse.parse_qs(urllib.parse.urlparse(d_url).query).get("card_no") or [""])[0].strip()
        if not cno or cno in seen:
            continue
        seen.add(cno)
        img = a.find("img")
        raw_img = (img.get("data-src") or img.get("src") or "") if img else ""
        items.append({
            "card_no": cno,
            "name": (img.get("alt") or "").strip() if img else "",
            "product": prod_label,
            "detail_url": d_url,
            "image_url": urllib.parse.urljoin(f"{BASE_URL}/tc/cardlist/", raw_img) if raw_img else "",
        })

    max_page = page_num
    for a in psoup.select(".pager a, .pagination a"):
        m = re.search(r"[?&]page=(\d+)", a.get("href") or "")
        if m:
            max_page = max(max_page, int(m.group(1)))
        elif a.get_text(strip=True).isdigit():
            max_page = max(max_page, int(a.get_text(strip=True)))

    return items, max_page


def fetch_detail_only(session: requests.Session, item: dict) -> dict:
    detail_url = item["detail_url"]
    card_no = item["card_no"]
    uid = sanitize_uid(card_no)
    img_url = item["image_url"]
    card_name = item["name"]
    specs = {}
    detail_ok = True

    for attempt in range(1, 4):
        try:
            time.sleep(random.uniform(0.03, 0.12))
            resp = session.get(detail_url, timeout=(8, 20))
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "html.parser")

            for img in soup.find_all("img"):
                src = img.get("data-src") or img.get("src") or ""
                if "/cardlist/card/" in src:
                    img_url = urllib.parse.urljoin(detail_url, src)
                    break

            for dt in soup.find_all("dt"):
                dd = dt.find_next_sibling("dd")
                if dd:
                    k = dt.get_text(" ", strip=True)
                    v = extract_icon_value(dd)
                    if k:
                        specs[k] = v

            for th in soup.find_all("th"):
                td = th.find_next_sibling("td")
                if td:
                    k = th.get_text(" ", strip=True)
                    v = extract_icon_value(td)
                    if k:
                        specs[k] = v

            title_el = soup.select_one(".cardName, .cardname, h2, h3")
            if title_el and title_el.get_text(strip=True):
                card_name = title_el.get_text(" ", strip=True)
            detail_ok = True
            break
        except Exception as e:
            detail_ok = False
            if attempt < 3:
                time.sleep(0.8 * attempt)
            else:
                print(f"  [詳情失敗] {card_no}: {e}")

    ext = os.path.splitext(urllib.parse.urlparse(img_url).path)[1] or ".png"
    local_img_rel = f"images/{uid}{ext}"

    color = specs.get("卡牌顏色") or specs.get("顏色") or ""
    if not color:
        probe = f"{specs.get('能源 需求', '')} {specs.get('產生 能源', '')} {specs.get('效果', '')} {specs.get('觸發器', '')}"
        for zh in ("紅", "藍", "黃", "綠", "紫"):
            if zh in probe:
                color = zh
                break

    return {
        "uid": uid,
        "card_no": card_no,
        "name": specs.get("卡牌名稱") or card_name,
        "product": item["product"],
        "color": color,
        "specs": specs,
        "effect_text": specs.get("效果", ""),
        "detail_url": detail_url,
        "image_url": img_url,
        "local_image": local_img_rel,
        "_detail_ok": detail_ok,
        "_image_ok": False,
    }


def download_image_worker(session: requests.Session, card: dict) -> tuple[str, bool]:
    save_path = OUTPUT_DIR / card["local_image"]
    if save_path.exists() and save_path.stat().st_size > 1024:
        return card["uid"], True

    img_url = card.get("image_url")
    if not img_url:
        return card["uid"], False

    tmp_path = save_path.with_suffix(save_path.suffix + ".tmp")
    for attempt in range(1, 5):
        try:
            time.sleep(random.uniform(0.05, 0.2))
            with session.get(img_url, timeout=(10, 45), stream=True) as r:
                r.raise_for_status()
                expected_len = int(r.headers.get("Content-Length") or 0)
                downloaded = 0
                with open(tmp_path, "wb") as f:
                    for chunk in r.iter_content(chunk_size=16384):
                        if chunk:
                            f.write(chunk)
                            downloaded += len(chunk)

                if expected_len > 0 and downloaded < expected_len:
                    raise IOError(f"下載不完整 ({downloaded}/{expected_len} bytes)")
                if downloaded < 1024:
                    raise IOError(f"檔案過小 ({downloaded} bytes)")

                os.replace(tmp_path, save_path)
                return card["uid"], True
        except Exception as e:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            if attempt < 4:
                time.sleep(1.2 * attempt)
            else:
                print(f"  [圖片失敗] {card['card_no']}: {e}")
                return card["uid"], False
    return card["uid"], False


def run_fast_scraper(target_keyword: str = ""):
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    if DOWNLOAD_IMAGES:
        IMAGES_DIR.mkdir(parents=True, exist_ok=True)
        for tmp in IMAGES_DIR.glob("*.tmp"):
            try:
                tmp.unlink()
            except OSError:
                pass

    t0 = time.time()
    cards_map = load_existing()
    session = build_session(pool_size=16)

    print("1/3 正在併發掃描所有彈別卡表清單...")
    resp = session.get(f"{LIST_BASE}?search=true", timeout=20)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    products = []
    for opt in soup.select("select#series option"):
        val = (opt.get("value") or "").strip()
        label = opt.get_text(" ", strip=True)
        if not val or "不指定" in label or "選擇" in label:
            continue
        if target_keyword and target_keyword not in label and target_keyword not in val:
            continue
        products.append((val, label))

    all_discovered = {}
    extra_pages = []

    with ThreadPoolExecutor(max_workers=LIST_WORKERS) as pool:
        futs = {pool.submit(parse_list_page, session, pv, pl, 1): (pv, pl) for pv, pl in products}
        for fut in as_completed(futs):
            pv, pl = futs[fut]
            try:
                items, max_p = fut.result()
                for it in items:
                    all_discovered[sanitize_uid(it["card_no"])] = it
                for p in range(2, max_p + 1):
                    extra_pages.append((pv, pl, p))
            except Exception as e:
                print(f"  [列表第1頁失敗] {pl}: {e}")

    if extra_pages:
        with ThreadPoolExecutor(max_workers=LIST_WORKERS) as pool:
            futs = [pool.submit(parse_list_page, session, pv, pl, p) for pv, pl, p in extra_pages]
            for fut in as_completed(futs):
                try:
                    items, _ = fut.result()
                    for it in items:
                        all_discovered[sanitize_uid(it["card_no"])] = it
                except Exception as e:
                    print(f"  [列表分頁失敗]: {e}")

    print(f"  -> 清單掃描完成（耗時 {time.time() - t0:.1f}s），官網共 {len(all_discovered)} 張卡片")

    need_detail = [it for uid, it in all_discovered.items() if not cards_map.get(uid) or not cards_map[uid].get("_detail_ok")]
    print(f"2/3 正在抓取卡片規格文字（待抓：{len(need_detail)} 張，{DETAIL_WORKERS} 線程）...")
    if need_detail:
        with ThreadPoolExecutor(max_workers=DETAIL_WORKERS) as pool:
            futs = [pool.submit(fetch_detail_only, session, it) for it in need_detail]
            for idx, fut in enumerate(as_completed(futs), 1):
                res = fut.result()
                cards_map[res["uid"]] = res
                if idx % 200 == 0:
                    save_cards(cards_map)
                    print(f"  -> 文字進度：{idx}/{len(need_detail)}")
        save_cards(cards_map)

    if DOWNLOAD_IMAGES:
        need_images = []
        for card in cards_map.values():
            img_file = OUTPUT_DIR / card.get("local_image", "")
            if not (img_file.exists() and img_file.stat().st_size > 1024):
                need_images.append(card)
            else:
                card["_image_ok"] = True

        print(f"3/3 正在穩定下載卡片圖片（待抓：{len(need_images)} 張，{IMAGE_WORKERS} 線程）...")
        if need_images:
            with ThreadPoolExecutor(max_workers=IMAGE_WORKERS) as pool:
                futs = [pool.submit(download_image_worker, session, c) for c in need_images]
                for idx, fut in enumerate(as_completed(futs), 1):
                    uid, ok = fut.result()
                    cards_map[uid]["_image_ok"] = ok
                    if idx % 100 == 0:
                        save_cards(cards_map)
                        print(f"  -> 圖片進度：{idx}/{len(need_images)}")
            save_cards(cards_map)
    else:
        print("3/3 已略過本機圖片下載（網頁端預設透過 wsrv.nl 代理快取載圖）")

    write_version_manifest(len(cards_map))
    print(f"\n全部完成！總計 {len(cards_map)} 張，總耗時 {time.time() - t0:.1f} 秒")


if __name__ == "__main__":
    run_fast_scraper(target_keyword=TARGET_KEYWORD)
