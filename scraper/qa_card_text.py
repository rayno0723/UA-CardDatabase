"""判例翻譯輔助：抓判例相關卡片的日文卡面，與官方繁中卡面逐句對照。

用途
- 判例內文常用「」引用卡片效果文。翻譯判例時，引用的部分要跟卡面（官方繁中）一字不差，
  所以先把「日文卡面句子 → 繁中卡面句子」對照出來，再把判例裡對得上的引用換成卡面原文。
- 也整理出〈日文卡名〉→〈繁中卡名〉對照（判例的卡號＋日文卡名 對 卡表同卡號的繁中卡名）。

輸出 scraper/qa_card_text.json（每日 workflow 在判例爬蟲前執行；日文卡面有快取，只抓新出現的卡）：
{
  "cards":  { 卡號: {"jp": [日文句子…], "zh": [繁中句子…]} },
  "names":  { 日文卡名: 繁中卡名 },
}

用法：python scraper/qa_card_text.py   （需能連到 unionarena-tcg.com）
"""

import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import requests
from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ua_scraper_fast import extract_icon_value  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT = Path(__file__).resolve().parent / "qa_card_text.json"
JP_DETAIL = "https://www.unionarena-tcg.com/jp/cardlist/detail_iframe.php?card_no={}"


def split_sentences(text: str) -> list:
    """以「。」切句，但不切開「」（）內的句號。"""
    out, buf, depth = [], "", 0
    for ch in str(text or "").strip():
        buf += ch
        if ch in "「（(〔":
            depth += 1
        elif ch in "」）)〕":
            depth = max(0, depth - 1)
        elif ch == "。" and depth == 0:
            out.append(buf.strip())
            buf = ""
    if buf.strip():
        out.append(buf.strip())
    return [s for s in out if s]


def fetch_jp(session, card_no):
    for attempt in range(3):
        try:
            r = session.get(JP_DETAIL.format(card_no), timeout=30)
            r.raise_for_status()
            soup = BeautifulSoup(r.text, "html.parser")
            eff, trig = "", ""
            for dt in soup.find_all("dt"):
                dd = dt.find_next_sibling("dd")
                k = re.sub(r"\s+", "", dt.get_text())
                if not dd:
                    continue
                if k in ("効果", "テキスト"):
                    eff = extract_icon_value(dd, is_trigger=False)
                elif k == "トリガー":
                    trig = extract_icon_value(dd, is_trigger=True)
            return card_no, eff, trig
        except Exception:
            time.sleep(1 + attempt)
    return card_no, None, None


def main():
    qa = json.loads((ROOT / "qa.json").read_text(encoding="utf-8"))
    cards = json.loads((ROOT / "cards.json").read_text(encoding="utf-8"))
    by_no = {c["card_no"]: c for c in cards}

    names = {}
    wanted = set()
    for it in qa["items"]:
        wanted.add(it["card_no"])
        wanted.update(it.get("related") or [])
        c = by_no.get(it["card_no"])
        if c and it.get("card_name") and c.get("name") and not c.get("is_jp_only"):
            names.setdefault(it["card_name"], c["name"])
    # 日版先行卡：卡表裡有日文卡名（name_jp）與翻好的名稱
    for c in cards:
        if c.get("name_jp") and c.get("name"):
            names.setdefault(c["name_jp"], c["name"])

    old = {}
    if OUT.exists():
        old = json.loads(OUT.read_text(encoding="utf-8")).get("cards", {})

    todo = sorted(n for n in wanted if n in by_no and n not in old)
    print(f"{len(wanted)} cards referenced, {len(todo)} to fetch")
    s = requests.Session()
    s.headers["User-Agent"] = "Mozilla/5.0 (compatible; UA-CardDatabase QA helper)"
    result = dict(old)
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = [ex.submit(fetch_jp, s, n) for n in todo]
        for i, f in enumerate(as_completed(futs), 1):
            no, eff, trig = f.result()
            if eff is None:
                print("  failed", no)
                continue
            result[no] = {"jp": split_sentences(eff) + ([trig] if trig and trig != "-" else [])}
            if i % 200 == 0:
                print(f"  {i}/{len(todo)}")
    # 繁中卡面每次都從最新的 cards.json 重新取（官方勘誤會跟著更新）；日文卡面沿用快取
    for no, v in result.items():
        c = by_no.get(no)
        if not c:
            continue
        sp = c.get("specs", {})
        zh_eff = sp.get("效果") or c.get("effect_text") or ""
        zh_trig = sp.get("觸發器") or ""
        v["zh"] = split_sentences(zh_eff) + ([zh_trig] if zh_trig and zh_trig != "-" else [])
    OUT.write_text(json.dumps({"cards": result, "names": names}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"Wrote {OUT} ({len(result)} cards, {len(names)} names)")


if __name__ == "__main__":
    main()
