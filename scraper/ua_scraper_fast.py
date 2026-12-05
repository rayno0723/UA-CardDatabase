import hashlib
import json
import os
import random
import re
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup, Comment, NavigableString
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from jp_translator import JPTranslator, TODO_GLOSSARY_FILE, strip_reading, unify_official, apply_manual_overrides

BASE_URL = "https://www.unionarena-tcg.com"

OUTPUT_DIR = Path("output")
IMAGES_DIR = OUTPUT_DIR / "images"
JSON_PATH = OUTPUT_DIR / "cards.json"
ROOT_JSON_PATH = Path("cards.json")

LIST_WORKERS = 8
DETAIL_WORKERS = 10
IMAGE_WORKERS = 4

TARGET_KEYWORD = os.getenv("TARGET_KEYWORD", "").strip()
# tc: 繁中官網, jp: 日本官網, all: 繁中 + 日本官網（預設 all，繁中沒有的自動由日文補齊）
REGION_MODE = os.getenv("REGION", "all").strip().lower()
# 預設 true：每次執行時對已存在的日文補抓卡片重新套用最新 glossary.json 與句型翻譯
RETRANSLATE_EXISTING = os.getenv("RETRANSLATE_EXISTING", "true").lower() in ("1", "true", "yes")
# 預設 false（網頁端直接使用 wsrv.nl 代理快取載圖，加快更新且不佔 Git 空間）
DOWNLOAD_IMAGES = os.getenv("DOWNLOAD_IMAGES", "false").lower() in ("1", "true", "yes")
# 解析格式版本：爬蟲解析邏輯有重大修正時 +1，版本較舊的日文先行卡會自動重抓一次
#   v2：圖示依文件順序輸出（不再全部堆到句首）、關鍵字不再多包一層【】、卡名去除讀音
PARSER_VERSION = 3   # 3: 新增稀有度擷取
# FORCE_REFETCH=jp 只重抓日文先行卡；=all 全部重抓（官方改字 / 勘誤時使用）
FORCE_REFETCH = os.getenv("FORCE_REFETCH", "").strip().lower()

COLOR_MAP = {
    "red": "紅",
    "blue": "藍",
    "yellow": "黃",
    "green": "綠",
    "purple": "紫",
}

# 日本官網欄位名稱（去除所有空白後比對）-> 統一繁中鍵名對照
JP_SPEC_KEY_MAP = {
    "カードNo.": "卡號",
    "レアリティ": "稀有度",
    "種類": "卡牌種類",
    "カード種類": "卡牌種類",
    "必要エナジー": "能源 需求",
    "発生エナジー": "產生 能源",
    "BP": "BP",
    "AP消費": "消費 AP",
    "消費AP": "消費 AP",
    "特徴": "特徵",
    "テキスト": "效果",
    "効果": "效果",
    "トリガー": "觸發器",
    "収録": "收錄系列",
    "タイトル": "收錄系列",
}

# 常見日文效果／技能圖示檔名關鍵字 -> 中文關鍵詞對照（僅用於非觸發器欄位）
JP_EFFECT_ICON_MAP = {
    # 注意順序：先比對較具體的名稱（impact / raid / step），避免被 attack、block 這類短字誤吃
    # 值不含【】，由 _effect_icon_token() 統一加一次括號（舊版會變成【【突襲／Raid】】）
    "impact": "衝擊／Impact",
    "raid": "突襲／Raid",
    "step": "踏步／Step",
    "activate_main": "啟動主階段",
    "activate_battle": "啟動戰鬥",
    "appearance": "登場時",
    "attack": "攻擊時",
    "block": "防禦時",
    "draw": "抽牌",
    "trigger": "觸發器",
}

# 觸發器欄位專用對照（路徑 / 檔名 / alt -> 統一中文觸發器標籤）
TRIGGER_ICON_RULES = [
    ("最終", ("/trigger/ico_final", "ico_final_trigger", "final", "ファイナル")),
    ("顏色", ("/trigger/ico_color", "ico_color_trigger", "color", "カラー")),
    ("特別", ("/trigger/ico_special", "ico_special_trigger", "special", "スペシャル")),
    ("獲得", ("/trigger/ico_get", "ico_get_trigger", "get", "ゲット")),
    ("抽卡", ("/trigger/ico_draw", "ico_draw_trigger", "draw", "ドロー")),
    ("活動", ("/trigger/ico_active", "ico_active_trigger", "active", "アクティブ")),
    ("突襲", ("/trigger/ico_raid", "ico_raid_trigger", "raid", "レイド")),
]

VALID_TRIGGER_TAGS = ("[最終]", "[顏色]", "[特別]", "[獲得]", "[抽卡]", "[活動]", "[突襲]")


RARITY_VALUES = ["PcSR", "PcR", "PcC", "SR", "UR", "SP", "PR", "OBC", "R", "U", "C"]
_RARITY_RE = re.compile(r"(?<![A-Za-z0-9])(" + "|".join(RARITY_VALUES) + r")(?![A-Za-z0-9])")


def find_rarity(soup) -> str:
    """盡力從詳情頁找稀有度（官網欄位位置未經驗證，找不到就回傳空字串）。
    1) class 含 rare / rarity 的元素；2) 圖片檔名或 alt 含 rarity；3) 文字「レアリティ/稀有度」後面的值。"""
    for el in soup.select('[class*="rare" i], [class*="rarity" i], [id*="rare" i]'):
        t = el.get_text(" ", strip=True)
        m = _RARITY_RE.fullmatch(t) or _RARITY_RE.search(t)
        if m:
            return m.group(1)
    for img in soup.find_all("img"):
        blob = " ".join([img.get("alt") or "", img.get("src") or "", img.get("data-src") or ""])
        if re.search(r"rare|rarity|rank", blob, re.I):
            m = _RARITY_RE.search(re.sub(r"[_./-]", " ", blob))
            if m:
                return m.group(1)
    text = soup.get_text(" ", strip=True)
    m = re.search(r"(?:レアリティ|稀有度|Rarity)\s*[:：]?\s*(" + "|".join(RARITY_VALUES) + r")(?![A-Za-z0-9])", text)
    return m.group(1) if m else ""



def map_jp_spec_key(raw_key: str) -> str:
    """去除日文規格鍵名中的半形／全形空白後對應為統一中文鍵名。"""
    clean_k = re.sub(r"\s+", "", str(raw_key or ""))
    return JP_SPEC_KEY_MAP.get(clean_k, JP_SPEC_KEY_MAP.get(raw_key, raw_key))

def normalize_card_type_value(raw_type: str) -> str:
    """統一將卡片種類（角色／場域／事件／AP卡）正規化為繁中官網標準名詞。"""
    t = str(raw_type or "").strip()
    if not t:
        return ""
    if t in ("行動值", "AP", "AP卡") or "行動值" in t or "ap" in t.lower():
        return "AP卡"
    if "角色" in t or "キャラクター" in t:
        return "角色"
    if "場域" in t or "場地" in t or "フィールド" in t:
        return "場域"
    if "事件" in t or "イベント" in t:
        return "事件"
    return t

def detect_card_color(specs: dict) -> str:
    """從規格欄位判斷卡片顏色（紅／藍／黃／綠／紫）。

    舊版把所有欄位串成一個字串再依「紅藍黃綠紫」順序找，會被效果文裡的
    「紅月」「紫苑」之類的字誤判（例如紫5 的卡被判成紅）。
    現在依欄位優先序，只要某個欄位恰好出現一種顏色就採用；效果文最後才參考。
    """
    colors = ("紅", "藍", "黃", "綠", "紫")

    def only_color(text: str) -> str:
        hit = [c for c in colors if c in text]
        return hit[0] if len(hit) == 1 else ""

    direct = str(specs.get("卡牌顏色") or specs.get("顏色") or "")
    if only_color(direct):
        return only_color(direct)

    priority_keys = (
        "能源 需求", "能源需求", "必要 エナジー", "必要エナジー",
        "產生 能源", "產生能源", "発生 エナジー", "発生エナジー",
    )
    for key in priority_keys:
        c = only_color(str(specs.get(key) or ""))
        if c:
            return c

    # 最後手段：效果／觸發器文字（可能含人名，準確度較低）
    for key in ("效果", "觸發器"):
        c = only_color(str(specs.get(key) or ""))
        if c:
            return c
    return ""


def init_translator() -> JPTranslator | None:
    try:
        tr = JPTranslator()
        tr.reload()
        return tr
    except Exception as e:
        print(f"  [警告] 載入 JPTranslator 失敗，將以原文保留：{e}")
        return None


TRANSLATOR = init_translator()


def safe_translate(text: str, collect_unknown: bool = True, title: bool = False) -> str:
    """title=True 用於卡名 / 系列名：不做「の→的」與標點轉換。"""
    if not isinstance(text, str) or not text:
        return text or ""
    if TRANSLATOR is None:
        return text
    try:
        return TRANSLATOR.translate(text, collect_unknown=collect_unknown, title=title)
    except Exception as e:
        print(f"  [警告] 翻譯片段失敗（已保留原文）：{e}")
        return text


def atomic_write_json(target: Path, payload):
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_file = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    serialized = json.dumps(payload, ensure_ascii=False, indent=2)
    with open(tmp_file, "w", encoding="utf-8") as f:
        f.write(serialized)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_file, target)


def get_region_urls(region: str) -> tuple[str, str]:
    if region == "jp":
        return f"{BASE_URL}/jp/cardlist/index.php", f"{BASE_URL}/jp/cardlist/?search=true"
    return f"{BASE_URL}/tc/cardlist/index.php", f"{BASE_URL}/tc/cardlist/?search=true"


def build_headers(region: str) -> dict:
    _, referer = get_region_urls(region)
    lang = (
        "ja-JP,ja;q=0.9,zh-TW;q=0.8,en-US;q=0.7"
        if region == "jp"
        else "zh-TW,zh;q=0.9,en-US;q=0.8"
    )
    return {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
        "Referer": referer,
        "Accept-Language": lang,
        "Connection": "keep-alive",
    }


def write_version_manifest(cards_count: int):
    h = "init"
    source_json = JSON_PATH if JSON_PATH.exists() else (ROOT_JSON_PATH if ROOT_JSON_PATH.exists() else None)
    if source_json:
        try:
            h = hashlib.sha256(source_json.read_bytes()).hexdigest()[:12]
        except Exception:
            h = "init"

    ver_obj = {
        "version": datetime.now(timezone.utc).strftime("%Y%m%d.%H%M%S"),
        "hash": h,
        "count": cards_count,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    for vpath in (OUTPUT_DIR / "version.json", Path("version.json")):
        try:
            atomic_write_json(vpath, ver_obj)
        except Exception as e:
            print(f"  [警告] 寫入 {vpath} 失敗：{e}")


def build_session(region: str = "tc", pool_size: int = 16) -> requests.Session:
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
    session.headers.update(build_headers(region))
    return session


def load_existing() -> dict:
    for candidate in (JSON_PATH, ROOT_JSON_PATH):
        if candidate.exists():
            try:
                with open(candidate, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    arr = data if isinstance(data, list) else data.get("cards", [])
                    loaded = {
                        item["uid"]: item
                        for item in arr
                        if isinstance(item, dict) and item.get("uid")
                    }
                    if loaded:
                        return loaded
            except Exception as e:
                print(f"  [警告] 讀取 {candidate} 失敗，改試下一個來源：{e}")
    return {}


def save_cards(cards_map: dict):
    cards_list = list(cards_map.values())
    for target in (JSON_PATH, ROOT_JSON_PATH):
        try:
            atomic_write_json(target, cards_list)
        except Exception as e:
            print(f"  [警告] 儲存 {target} 失敗：{e}")


def sanitize_uid(card_no: str) -> str:
    return re.sub(r'[\\/*?:"<>|]', "_", card_no).strip()


def _trigger_icon_token(src: str, alt_lower: str) -> str:
    probe = f"{src} {alt_lower}"
    for zh_kind, patterns in TRIGGER_ICON_RULES:
        if any(pat in probe for pat in patterns):
            return f"[{zh_kind}]"
    return ""


def _effect_icon_token(src: str, alt: str) -> str:
    basename = os.path.basename(src)
    for key, zh_kw in JP_EFFECT_ICON_MAP.items():
        if key in basename:
            if key == "impact":
                # 衝擊數字（インパクト❶❷❸）若編在檔名（如 ico_impact_2.png）就帶出來
                m = re.search(r"impact\D*?(\d+)", basename)
                if m:
                    return f"【衝擊（{m.group(1)}）】"
            return f"【{zh_kw}】"
    if alt:
        return alt
    color_zh = next((zh for en, zh in COLOR_MAP.items() if en in src), "")
    num_m = re.search(r"(\d+)", basename)
    num = num_m.group(1) if num_m else ""
    return f"{color_zh}{num}" if (color_zh or num) else ""


def extract_icon_value(el, is_trigger: bool = False) -> str:
    """依「文件順序」把文字與圖示轉成一段文字。

    舊版先收集所有圖示、再整串放到文字最前面，導致卡面上位於句中的關鍵字
    （例如「獲得［衝擊❶］（…）」）全部跑到最前面。現在逐節點走訪，圖示留在原位。
    """
    if not el:
        return ""
    parts = []
    last_icon = None
    for node in el.descendants:
        if isinstance(node, Comment):
            continue
        if isinstance(node, NavigableString):
            t = str(node).strip()
            if t:
                parts.append(t)
                last_icon = None
            continue
        if getattr(node, "name", None) != "img":
            continue
        src = (node.get("src") or node.get("data-src") or "").strip().lower()
        alt = (node.get("alt") or "").strip()
        if is_trigger:
            tok = _trigger_icon_token(src, alt.lower()) or alt
        else:
            tok = _effect_icon_token(src, alt)
        if not tok:
            continue
        if is_trigger and tok == last_icon:  # 觸發器欄位：連續重複的同一個標籤只留一個
            continue
        parts.append(tok)
        last_icon = tok

    text = re.sub(r"\s+", " ", " ".join(parts)).strip()
    return "" if text == "-" else text


def parse_list_page(session: requests.Session, region: str, prod_val: str, prod_label: str, page_num: int):
    list_base, _ = get_region_urls(region)
    url = f"{list_base}?search=true&series={urllib.parse.quote(prod_val)}" + (
        f"&page={page_num}" if page_num > 1 else ""
    )
    r = session.get(url, timeout=20)
    r.raise_for_status()
    psoup = BeautifulSoup(r.text, "html.parser")

    seen = set()
    items = []
    for a in psoup.find_all("a", href=True):
        if "detail_iframe.php" not in a["href"]:
            continue
        d_url = urllib.parse.urljoin(list_base, a["href"])
        cno = (urllib.parse.parse_qs(urllib.parse.urlparse(d_url).query).get("card_no") or [""])[0].strip()
        if not cno or cno in seen:
            continue
        seen.add(cno)
        img = a.find("img")
        raw_img = (img.get("data-src") or img.get("src") or "") if img else ""
        items.append({
            "region": region,
            "card_no": cno,
            "name": (img.get("alt") or "").strip() if img else "",
            "product": prod_label,
            "detail_url": d_url,
            "image_url": urllib.parse.urljoin(list_base, raw_img) if raw_img else "",
        })

    max_page = page_num
    for a in psoup.select(".pager a, .pagination a"):
        m = re.search(r"[?&]page=(\d+)", a.get("href") or "")
        if m:
            max_page = max(max_page, int(m.group(1)))
        elif a.get_text(strip=True).isdigit():
            max_page = max(max_page, int(a.get_text(strip=True)))

    return items, max_page


def refresh_jp_card_translation(card: dict, collect_unknown: bool = True) -> dict:
    """重新翻譯既有日文補抓卡片的欄位，並套用去空白後的統一鍵名。"""
    raw_specs = card.get("specs_jp")
    raw_name = card.get("name_jp")
    raw_product = card.get("product_jp")

    if isinstance(raw_specs, dict) and raw_specs:
        specs = {}
        for k, v in raw_specs.items():
            mapped_k = map_jp_spec_key(k)
            specs[mapped_k] = safe_translate(v, collect_unknown=collect_unknown)
        if "卡牌種類" in specs:
            specs["卡牌種類"] = normalize_card_type_value(specs["卡牌種類"])
        card["specs"] = specs
        card["effect_text"] = specs.get("效果", "")
        card["color"] = detect_card_color(specs) or card.get("color", "")

    if isinstance(raw_name, str) and raw_name:
        raw_name = strip_reading(raw_name)          # 日本官網卡名後面會附讀音
        card["name_jp"] = raw_name
        card["name"] = safe_translate(raw_name, collect_unknown=collect_unknown, title=True)
    elif isinstance(card.get("name"), str):
        card["name"] = safe_translate(strip_reading(card["name"]), collect_unknown=False, title=True)

    if isinstance(raw_product, str) and raw_product:
        card["product"] = safe_translate(raw_product, collect_unknown=collect_unknown, title=True)
    elif isinstance(card.get("product"), str):
        card["product"] = safe_translate(card["product"], collect_unknown=False, title=True)

    if isinstance(card.get("effect_text"), str):
        card["effect_text"] = re.sub(r"\[每回合1(?:次)?\]", "[一回合1次]", card["effect_text"])

    card["is_jp_only"] = True
    card["source_region"] = "jp"
    return apply_manual_overrides(card)


def fetch_detail_only(session: requests.Session, item: dict) -> dict:
    region = item.get("region", "tc")
    detail_url = item["detail_url"]
    card_no = item["card_no"]
    uid = sanitize_uid(card_no)
    img_url = item["image_url"]
    card_name = item["name"]
    raw_specs = {}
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
                    clean_k = re.sub(r"\s+", "", k)
                    is_trig = any(t in clean_k.lower() for t in ("トリガー", "觸發器", "trigger"))
                    v = extract_icon_value(dd, is_trigger=is_trig)
                    if k:
                        raw_specs[k] = v

            for th in soup.find_all("th"):
                td = th.find_next_sibling("td")
                if td:
                    k = th.get_text(" ", strip=True)
                    clean_k = re.sub(r"\s+", "", k)
                    is_trig = any(t in clean_k.lower() for t in ("トリガー", "觸發器", "trigger"))
                    v = extract_icon_value(td, is_trigger=is_trig)
                    if k:
                        raw_specs[k] = v

            if not any(re.sub(r"\s+", "", k) in ("レアリティ", "稀有度", "Rarity", "rarity") for k in raw_specs):
                _r = find_rarity(soup)
                if _r:
                    raw_specs["レアリティ" if region == "jp" else "稀有度"] = _r

            title_el = soup.select_one(".cardName, .cardname, h2, h3")
            if title_el and title_el.get_text(strip=True):
                for rt in title_el.select("rt, rp"):   # <ruby> 讀音
                    rt.decompose()
                card_name = strip_reading(title_el.get_text(" ", strip=True))
            detail_ok = True
            break
        except Exception as e:
            detail_ok = False
            if attempt < 3:
                time.sleep(0.8 * attempt)
            else:
                print(f"  [詳情失敗] ({region}) {card_no}: {e}")

    specs = {}
    if region == "jp":
        for k, v in raw_specs.items():
            mapped_k = map_jp_spec_key(k)
            specs[mapped_k] = safe_translate(v, collect_unknown=True)
        translated_name = safe_translate(card_name, collect_unknown=True, title=True)
        translated_product = safe_translate(item["product"], collect_unknown=True, title=True)
    else:
        for k, v in raw_specs.items():
            specs[k] = unify_official(re.sub(r"\[每回合1(?:次)?\]", "[一回合1次]", v))
        raw_name = specs.get("卡牌名稱") or card_name
        translated_name = re.sub(r"\[每回合1(?:次)?\]", "[一回合1次]", raw_name)
        translated_product = re.sub(r"\[每回合1(?:次)?\]", "[一回合1次]", item["product"])

    if "卡牌種類" in specs:
        specs["卡牌種類"] = normalize_card_type_value(specs["卡牌種類"])

    ext = os.path.splitext(urllib.parse.urlparse(img_url).path)[1] or ".png"
    local_img_rel = f"images/{uid}{ext}"

    color = detect_card_color(specs)
    effect_text = re.sub(r"\[每回合1(?:次)?\]", "[一回合1次]", specs.get("效果", ""))

    record = {
        "uid": uid,
        "region": region,
        "source_region": region,
        "is_jp_only": region == "jp",
        "card_no": card_no,
        "name": translated_name,
        "product": translated_product,
        "color": color,
        "specs": specs,
        "effect_text": effect_text,
        "detail_url": detail_url,
        "image_url": img_url,
        "local_image": local_img_rel,
        "_detail_ok": detail_ok,
        "_image_ok": False,
        "_parser_ver": PARSER_VERSION,
    }

    if region == "jp":
        record["name_jp"] = card_name
        record["product_jp"] = item["product"]
        record["effect_jp"] = raw_specs.get("効果") or raw_specs.get("テキスト") or ""
        record["specs_jp"] = raw_specs

    return apply_manual_overrides(record)


def is_legacy_jp_card_needing_refetch(existing: dict) -> bool:
    """檢查既有日文卡是否為舊解析格式（含帶空白舊鍵名、缺顏色、或觸發器未轉換成 [最終] 等標籤）。"""
    if not existing or existing.get("region") != "jp":
        return False

    specs = existing.get("specs") or {}
    specs_jp = existing.get("specs_jp") or {}

    # 0. 解析版本較舊（圖示被堆到句首 / 雙層【【】】 / 卡名帶讀音）
    if int(existing.get("_parser_ver") or 0) < PARSER_VERSION:
        return True

    # 1. 舊鍵名含有空白（例如 "カード 種類"、"必要 エナジー"）或缺少 "卡牌種類"
    if any(k in specs for k in ("カード 種類", "必要 エナジー", "発生 エナジー", "消費 AP")):
        return True
    if not specs.get("卡牌種類"):
        return True

    # 2. 有效果內容但 effect_jp 缺失
    if not existing.get("effect_jp") and specs_jp.get("効果") not in (None, "", "-"):
        return True

    # 3. 觸發器欄位含有舊版錯誤標籤或尚未轉成 [最終]/[顏色]/[特別] 等標準標籤
    trig_zh = str(specs.get("觸發器") or "").strip()
    trig_jp = str(specs_jp.get("トリガー") or "").strip()
    if "【[" in trig_jp or "【[" in trig_zh:
        return True
    if trig_zh.startswith("【觸發器】") or trig_jp.startswith("【觸發器】"):
        return True
    if trig_zh and trig_zh != "-" and not any(tag in trig_zh for tag in VALID_TRIGGER_TAGS):
        return True

    return False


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
                print(f"  圖片失敗: {e}")
                return card["uid"], False
    return card["uid"], False


def scan_region_list(region: str, target_keyword: str = "") -> dict:
    _, search_url = get_region_urls(region)
    session = build_session(region=region, pool_size=16)

    resp = session.get(search_url, timeout=20)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    products = []
    for opt in soup.select("select#series option"):
        val = (opt.get("value") or "").strip()
        label = opt.get_text(" ", strip=True)
        if not val or "不指定" in label or "選擇" in label or "すべて" in label:
            continue
        if target_keyword and target_keyword not in label and target_keyword not in val:
            continue
        products.append((val, label))

    discovered = {}
    extra_pages = []

    with ThreadPoolExecutor(max_workers=LIST_WORKERS) as pool:
        futs = {pool.submit(parse_list_page, session, region, pv, pl, 1): (pv, pl) for pv, pl in products}
        for fut in as_completed(futs):
            pv, pl = futs[fut]
            try:
                items, max_p = fut.result()
                for it in items:
                    discovered[sanitize_uid(it["card_no"])] = it
                for p in range(2, max_p + 1):
                    extra_pages.append((pv, pl, p))
            except Exception as e:
                print(f"  [列表第1頁失敗] ({region}) {pl}: {e}")

    if extra_pages:
        with ThreadPoolExecutor(max_workers=LIST_WORKERS) as pool:
            futs = [pool.submit(parse_list_page, session, region, pv, pl, p) for pv, pl, p in extra_pages]
            for fut in as_completed(futs):
                try:
                    items, _ = fut.result()
                    for it in items:
                        discovered[sanitize_uid(it["card_no"])] = it
                except Exception as e:
                    print(f"  [列表分頁失敗] ({region}): {e}")

    return discovered


def run_fast_scraper(target_keyword: str = "", region_mode: str = "all"):
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    if DOWNLOAD_IMAGES:
        IMAGES_DIR.mkdir(parents=True, exist_ok=True)
        for tmp in IMAGES_DIR.glob("*.tmp"):
            try:
                tmp.unlink()
            except OSError:
                pass

    if TRANSLATOR is not None:
        try:
            TRANSLATOR.reload()
        except Exception as e:
            print(f"  [警告] 重新載入詞庫失敗：{e}")

    if region_mode == "all":
        regions = ["tc", "jp"]
    elif region_mode in ("tc", "jp"):
        regions = [region_mode]
    else:
        regions = ["tc", "jp"]

    t0 = time.time()
    cards_map = load_existing()

    if RETRANSLATE_EXISTING:
        retranslated_cnt = 0
        for card in cards_map.values():
            if card.get("is_jp_only") or card.get("region") == "jp":
                refresh_jp_card_translation(card, collect_unknown=True)
                retranslated_cnt += 1
            elif isinstance(card.get("effect_text"), str):
                card["effect_text"] = re.sub(r"\[每回合1(?:次)?\]", "[一回合1次]", card["effect_text"])
            # 顏色一律重算（舊資料有被效果文人名誤導的錯誤，例如紫5 的卡被判成紅）
            if isinstance(card.get("specs"), dict):
                card["color"] = detect_card_color(card["specs"]) or card.get("color", "")
        if retranslated_cnt:
            print(f"  -> 已對 {retranslated_cnt} 張既有日文補抓卡片重新套用詞庫翻譯")

    print(f"1/3 正在併發掃描卡表清單（模式：{region_mode}，順序：{', '.join(regions)}）...")
    merged_discovered = {}
    jp_only_count = 0

    for reg in regions:
        try:
            reg_items = scan_region_list(reg, target_keyword=target_keyword)
        except Exception as e:
            print(f"  [警告] 掃描 [{reg}] 清單失敗：{e}")
            reg_items = {}

        if reg == "tc":
            merged_discovered.update(reg_items)
            print(f"  -> [TC] 掃描到 {len(reg_items)} 張繁中卡片")
        elif reg == "jp":
            added = 0
            for uid, it in reg_items.items():
                if uid not in merged_discovered:
                    merged_discovered[uid] = it
                    added += 1
            jp_only_count = added
            print(
                f"  -> [JP] 掃描到 {len(reg_items)} 張日文卡片，"
                f"其中 {added} 張為繁中尚未收錄（將自動補齊並翻譯）"
            )

    print(
        f"  -> 清單掃描完成（耗時 {time.time() - t0:.1f}s），"
        f"合併後共 {len(merged_discovered)} 張（含日文補齊 {jp_only_count} 張）"
    )

    need_detail = []
    legacy_jp_refetch_cnt = 0
    for uid, it in merged_discovered.items():
        existing = cards_map.get(uid)
        target_reg = it.get("region", "tc")
        legacy_jp = is_legacy_jp_card_needing_refetch(existing)
        if FORCE_REFETCH == "all" or (FORCE_REFETCH == "jp" and target_reg == "jp"):
            legacy_jp = True
        if legacy_jp:
            legacy_jp_refetch_cnt += 1

        if (
            not existing
            or not existing.get("_detail_ok")
            or (existing.get("region") == "jp" and target_reg == "tc")
            or legacy_jp
        ):
            need_detail.append(it)

    if legacy_jp_refetch_cnt:
        print(f"  -> 偵測到 {legacy_jp_refetch_cnt} 張舊格式日文先行卡，已自動加入重抓隊列")

    print(f"2/3 正在抓取卡片規格文字（待抓：{len(need_detail)} 張，{DETAIL_WORKERS} 線程）...")

    sessions_by_region = {reg: build_session(region=reg, pool_size=16) for reg in set(regions)}

    if need_detail:
        with ThreadPoolExecutor(max_workers=DETAIL_WORKERS) as pool:
            futs = {
                pool.submit(fetch_detail_only, sessions_by_region[it.get("region", "tc")], it): it
                for it in need_detail
            }
            for idx, fut in enumerate(as_completed(futs), 1):
                try:
                    res = fut.result()
                    cards_map[res["uid"]] = res
                except Exception as e:
                    it = futs[fut]
                    print(f"  [詳情執行緒例外] {it.get('card_no')}: {e}")
                if idx % 200 == 0:
                    save_cards(cards_map)
                    print(f"  -> 文字進度：{idx}/{len(need_detail)}")
        save_cards(cards_map)
    elif cards_map:
        save_cards(cards_map)

    if TRANSLATOR is not None and getattr(TRANSLATOR, "unknown_terms", None):
        try:
            TRANSLATOR.save_todo(TODO_GLOSSARY_FILE)
            print(f"  -> 已將 {len(TRANSLATOR.unknown_terms)} 個待補詞彙寫入 {TODO_GLOSSARY_FILE}")
        except Exception as e:
            print(f"  [警告] 寫入待補詞彙失敗：{e}")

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
            img_session = build_session(region="jp" if regions == ["jp"] else "tc", pool_size=16)
            with ThreadPoolExecutor(max_workers=IMAGE_WORKERS) as pool:
                futs = [pool.submit(download_image_worker, img_session, c) for c in need_images]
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
    run_fast_scraper(target_keyword=TARGET_KEYWORD, region_mode=REGION_MODE)
