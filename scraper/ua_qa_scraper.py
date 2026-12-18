"""UNION ARENA 官方卡片判例（Q&A）爬蟲 → qa.json

資料來源：日本官網 https://www.unionarena-tcg.com/jp/faq/
（繁中官網沒有 Q&A 頁，只有日文版有判例。）

官網結構（2026-12 確認）
- list.php?category=カード個別 一次就會回傳「全部」卡片判例（伺服器端輸出，分頁是前端 JS），
  所以只要抓一頁。
- 每則判例是 section.faqUnit：
    h2.tit            → "Q535" + <span>2023.09.25更新</span>
    .cardID / .cardName → 卡號（例 UA08BT/BLC-1-003）與卡名
    .question p / .answer p → 問題與回答（<br> 換行）
    .answer .relatedCards img[alt] → 關聯卡片卡號（回答中提到的其他卡）
    .connectionWordList a → 收錄彈別（series=UA08BT）與作品（sub_category=…）
- list.php?freeword=<卡號> 只列出該卡的判例，用來當「原文連結」。

翻譯
- scraper/qa_translations.json（可選）：{ "日文原文": "繁中翻譯" }，問題與回答各自整段查表，
  查得到就寫入 q_zh / a_zh；查不到的判例前端只顯示日文原文。
- 寫入前用 qa_polish.Polisher 潤稿：引用的效果文換成官方繁中卡面原句、卡名／特徵換成繁中名稱、
  術語統一成卡面寫法（需要 scraper/qa_card_text.json，由 qa_card_text.py 產生）。

安全機制
- 抓到的筆數比上次少一半以上（或為 0）時視為官網改版／暫時故障，保留舊的 qa.json 不覆寫。
"""

import hashlib
import json
import re
import sys
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter

sys.path.insert(0, str(Path(__file__).resolve().parent))
from urllib3.util.retry import Retry

BASE = "https://www.unionarena-tcg.com/jp/faq/"
LIST_URL = BASE + "list.php"
CARD_CATEGORY = "カード個別"

ROOT = Path(__file__).resolve().parent.parent
OUT_PATH = ROOT / "qa.json"
TRANSLATIONS_PATH = Path(__file__).resolve().parent / "qa_translations.json"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; UA-CardDatabase QA bot)",
    "Accept-Language": "ja,zh-TW;q=0.8",
}

CARD_NO_RE = re.compile(r"^[A-Z0-9]+/([A-Z0-9]+-[A-Z0-9]+-[A-Z0-9]+)")


def make_session() -> requests.Session:
    s = requests.Session()
    retry = Retry(total=4, backoff_factor=2, status_forcelist=(429, 500, 502, 503, 504))
    s.mount("https://", HTTPAdapter(max_retries=retry))
    s.headers.update(HEADERS)
    return s


def base_key(card_no: str) -> str:
    """UA08BT/BLC-1-003 → BLC-1-003（同一張卡在不同商品再錄時，斜線後的編號相同）。"""
    card_no = re.sub(r"_p\d+$", "", card_no.strip(), flags=re.I)
    m = CARD_NO_RE.match(card_no)
    return m.group(1) if m else card_no.split("/")[-1]


def text_of(el) -> str:
    if el is None:
        return ""
    for br in el.find_all("br"):
        br.replace_with("\n")
    lines = [ln.strip() for ln in el.get_text().split("\n")]
    return "\n".join(ln for ln in lines if ln)


def load_translations() -> dict:
    if not TRANSLATIONS_PATH.exists():
        return {}
    try:
        data = json.loads(TRANSLATIONS_PATH.read_text(encoding="utf-8"))
        return {str(k).strip(): str(v).strip() for k, v in data.items() if str(v).strip()}
    except Exception as e:  # 對照檔壞掉不影響抓取
        print(f"::warning::qa_translations.json 讀取失敗：{e}")
        return {}


def parse_units(html: str) -> list:
    soup = BeautifulSoup(html, "html.parser")
    items = []
    for unit in soup.select("section.faqUnit"):
        tit = unit.select_one("h2.tit")
        if tit is None:
            continue
        date_el = tit.find("span")
        date_txt = date_el.get_text(strip=True) if date_el else ""
        if date_el:
            date_el.extract()
        qid = tit.get_text(strip=True)
        m = re.search(r"\d{4}\.\d{2}\.\d{2}", date_txt)
        updated = m.group(0) if m else ""

        card_no = (unit.select_one(".cardID").get_text(strip=True) if unit.select_one(".cardID") else "")
        if not CARD_NO_RE.match(card_no):
            continue  # 非卡片判例（理論上 カード個別 分類不會出現）
        card_name = unit.select_one(".cardName").get_text(strip=True) if unit.select_one(".cardName") else ""

        answer = unit.select_one(".answer")
        related = []
        if answer is not None:
            for img in answer.select(".relatedCards img"):
                no = (img.get("alt") or "").strip()
                if no and no not in related:
                    related.append(no)
            for sec in answer.select(".relatedCards"):
                sec.extract()
        q = text_of(unit.select_one(".question p") or unit.select_one(".question"))
        a = text_of(answer.select_one("p") if answer is not None else None)
        if answer is not None and not a:
            a = text_of(answer)

        series, title = "", ""
        for link in unit.select(".connectionWordList.pc a, .connectionWordList a"):
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(link.get("href", "")).query)
            if not series and qs.get("series"):
                series = qs["series"][0]
            if not title and qs.get("sub_category"):
                title = qs["sub_category"][0]

        items.append({
            "id": qid,
            "hash": hashlib.sha1(f"{qid}|{card_no}|{q}|{a}".encode("utf-8")).hexdigest()[:10],
            "card_no": card_no,
            "key": base_key(card_no),
            "card_name": card_name,
            "series": series,
            "title": title,
            "updated_at": updated,
            "q": q,
            "a": a,
            "related": related,
            "url": f"{LIST_URL}?freeword={urllib.parse.quote(card_no, safe='')}",
        })
    return items


def main() -> int:
    session = make_session()
    url = f"{LIST_URL}?category={urllib.parse.quote(CARD_CATEGORY)}"
    print(f"Fetching {url}")
    res = session.get(url, timeout=120)
    res.raise_for_status()
    res.encoding = "utf-8"
    items = parse_units(res.text)

    m = re.search(r"検索結果\s*<span>\s*(\d+)", res.text)
    site_total = int(m.group(1)) if m else None
    print(f"Parsed {len(items)} QA items (site says {site_total}).")

    prev_total = 0
    if OUT_PATH.exists():
        try:
            prev_total = int(json.loads(OUT_PATH.read_text(encoding="utf-8")).get("total", 0))
        except Exception:
            prev_total = 0
    if not items or (prev_total and len(items) < prev_total * 0.5):
        print(f"::warning::判例筆數異常（這次 {len(items)}、上次 {prev_total}），保留舊的 qa.json。")
        return 0

    tr = load_translations()
    polisher = None
    if tr:
        try:
            from qa_polish import Polisher
            polisher = Polisher.load()
        except Exception as e:  # 潤稿失敗就用翻譯原稿
            print(f"::warning::qa_polish 載入失敗：{e}")
    translated = 0
    for it in items:
        qz, az = tr.get(it["q"]), tr.get(it["a"])
        if polisher is not None:
            nos = [it["card_no"]] + it["related"]
            qz = polisher.polish(it["q"], qz, nos) if qz else qz
            az = polisher.polish(it["a"], az, nos) if az else az
        if qz:
            it["q_zh"] = qz
        if az:
            it["a_zh"] = az
        if qz and az:
            translated += 1

    # 新的判例（Q 編號大）排前面
    def qnum(it):
        mm = re.search(r"\d+", it["id"])
        return int(mm.group(0)) if mm else 0
    items.sort(key=qnum, reverse=True)

    out = {
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": BASE,
        "lang": "ja",
        "total": len(items),
        "translated": translated,
        "items": items,
    }
    new_text = json.dumps(out, ensure_ascii=False, indent=1)
    # 內容沒變就不改檔，避免每天只因時間戳而多一筆提交
    if OUT_PATH.exists():
        try:
            old = json.loads(OUT_PATH.read_text(encoding="utf-8"))
            if old.get("items") == items:
                print("QA unchanged; qa.json not rewritten.")
                return 0
        except Exception:
            pass
    OUT_PATH.write_text(new_text + "\n", encoding="utf-8")
    print(f"Wrote {OUT_PATH} ({len(items)} items, {translated} translated).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
