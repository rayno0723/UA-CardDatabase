"""判例翻譯潤稿：讓翻譯的用字盡量跟官方繁中卡面一字不差。

qa_translations.json 存的是翻譯原稿；ua_qa_scraper.py 產生 qa.json 時會呼叫這裡的
Polisher.polish() 套用以下處理（原稿不會被改寫，所以每天重跑結果都一樣）。
卡面對照來自 scraper/qa_card_text.py 產生的 qa_card_text.json（日文卡面 ↔ 繁中卡面逐句對照）。

手動預覽：python scraper/qa_polish.py  （印出前後差異的前幾筆與統計）

處理內容
1. 引用的效果文：判例日文原文裡「…」引用的句子，若能在該卡（或關聯卡、或任一張卡）的日文卡面
   找到同一句（或連續數句），就把翻譯中相同位置的「…」換成該卡官方繁中卡面的句子。
2. 卡名、特徵：〈日文卡名〉、［特徵：日文］、「卡號 日文卡名」換成卡表上的繁中名稱。
3. 常用術語統一成卡面最常見的寫法（若有執行此動作時、消耗AP、移動至另一條線…）。
"""

import collections
import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
TR_PATH = HERE / "qa_translations.json"
CARD_TEXT = HERE / "qa_card_text.json"

# 卡面最常見寫法（依官方繁中卡面出現次數挑選）
TERM_FIXES = [
    ("若如此做", "若有執行此動作時"),
    ("消費AP", "消耗AP"),
    ("移動到另一條線上", "移動至另一條線"),
    ("移動到另一條線", "移動至另一條線"),
    ("移動到前線", "移動至前線"),
    ("移動到能源線", "移動至能源線"),
    ("起始階段", "開始階段"),
    ("直到下一個自己的回合開始時", "直到下一個我方回合開始前"),
    ("不同卡名", "不同卡片名稱"),
    ("同卡名", "同卡片名稱"),
    ("卡名為", "卡片名稱為"),
    ("卡名含有", "卡片名稱含有"),
    ("卡名的種類", "卡片名稱的種類"),
    ("卡名種類", "卡片名稱種類"),
    ("的卡名", "的卡片名稱"),
    ("卡名有", "卡片名稱有"),
    ("卡名不是", "卡片名稱不是"),
]

# 日文官網判例用 ■…■、▼…▼、＃…＃ 標示圖示，繁中卡面一律用【…】
REGEX_FIXES = [
    (re.compile(r"▼顏色觸發器▼"), "【顏色觸發】"),
    (re.compile(r"▼最終觸發器▼"), "【最終觸發】"),
    (re.compile(r"▼特別觸發器▼"), "【特殊觸發】"),
    (re.compile(r"▼獲得觸發器▼"), "【獲得觸發】"),
    (re.compile(r"▼觸發器▼"), "【觸發器】"),
    (re.compile(r"[■▼]踏步[■▼]"), "【踏步／Step】"),
    (re.compile(r"[■▼]([^■▼\n]{1,12})[■▼]"), r"【\1】"),
    (re.compile(r"＃([^＃\n]{1,16})＃"), r"【\1】"),
]

CARD_NO_IN_TEXT = re.compile(r"((?:[A-Z0-9]+/)?[A-Z]{2,4}-\d+-\d+)([\s　]*)([^\s　」『』、，。]+(?:[ 　][^\s　」『』、，。]+)?)")


def norm(s: str) -> str:
    s = str(s or "")
    s = s.replace("突襲／Raid", "レイド").replace("衝擊／Impact", "インパクト").replace("衝擊（", "インパクト（")
    s = s.replace("顏色", "カラー").replace("ターン1", "")
    s = re.sub(r"[\s　【】■▼『』\[\]［］・]", "", s)
    return s.rstrip("。")


def top_quotes(text: str):
    """回傳最外層「」的 (start, end) 位置（內容不含括號）。"""
    spans, depth, start = [], 0, None
    for i, ch in enumerate(text):
        if ch == "「":
            if depth == 0:
                start = i + 1
            depth += 1
        elif ch == "」" and depth:
            depth -= 1
            if depth == 0:
                spans.append((start, i))
    return spans


# 卡面句首的圖示（日文頁抓下來是「登場時」「起動メイン」等文字，繁中卡面是【…】／[…]）
JP_LEAD = re.compile(
    r"^(?:\s|【[^】]*】|\[[^\]]*\]|(?:突襲／Raid|レイド)?\s*〈[^〉]*〉アクティブにし、フロントLに移動できる"
    r"|登場時|起動メイン|起動バトル|アタック時|退場時|ブロック時|レストにする|ターン1"
    r"|フロントLにある場合|エナジーLにある場合|場外にある場合|自分のターン中|相手のターン中)+")
ZH_LEAD = re.compile(r"^(?:\s|【[^】]*】|\[[^\]]*\]|〈[^〉]*〉置為活動，並可移動至前線)+")
JP_THEN = re.compile(r"^(?:そうした場合|そうしなかった場合)、")
ZH_THEN = re.compile(r"^(?:若有執行此動作時|若如此做|若沒有執行此動作時)[，、]?")


def variants(j: str, z: str):
    """一句卡面的幾種寫法：原句、去掉句首圖示、去掉「そうした場合、」。"""
    out = [(j, z)]
    j2, z2 = JP_LEAD.sub("", j), ZH_LEAD.sub("", z)
    if j2 != j and z2 != z and j2 and z2:
        out.append((j2, z2))
    for jj, zz in list(out):
        j3, z3 = JP_THEN.sub("", jj), ZH_THEN.sub("", zz)
        if j3 != jj and z3 != zz:
            out.append((j3, z3))
    return out


def build_index(cards: dict):
    per_card = {}
    glob = collections.defaultdict(collections.Counter)
    for no, v in cards.items():
        jp, zh = v.get("jp") or [], v.get("zh") or []
        if len(jp) != len(zh) or not jp:
            continue
        m = {}
        for i in range(len(jp)):
            for j in range(i, min(len(jp), i + 4)):
                for first_j, first_z in variants(jp[i], zh[i]):
                    k = norm(first_j + "".join(jp[i + 1:j + 1]))
                    if len(k) < 6:
                        continue
                    val = (first_z + "".join(zh[i + 1:j + 1])).strip()
                    m.setdefault(k, val)
                    glob[k][val] += 1
        per_card[no] = m
    glob_best = {k: c.most_common(1)[0][0] for k, c in glob.items() if len(c) == 1 or c.most_common(1)[0][1] > 1}
    return per_card, glob_best


def build_maps(cards: dict, names: dict):
    nm = collections.defaultdict(collections.Counter)
    tr = collections.defaultdict(collections.Counter)
    for v in cards.values():
        jp, zh = v.get("jp") or [], v.get("zh") or []
        if len(jp) != len(zh):
            continue
        for j, z in zip(jp, zh):
            a, b = re.findall(r"〈([^〉]+)〉", j), re.findall(r"〈([^〉]+)〉", z)
            if len(a) == len(b):
                for x, y in zip(a, b):
                    nm[x][y] += 1
            a, b = re.findall(r"［特徴：([^］]+)］", j), re.findall(r"［特徵：([^］]+)］", z)
            if len(a) == len(b):
                for x, y in zip(a, b):
                    tr[x][y] += 1
    name_map = {k: c.most_common(1)[0][0] for k, c in nm.items()}
    for k, v in names.items():
        name_map.setdefault(k, v)
    trait_map = {k: c.most_common(1)[0][0] for k, c in tr.items()}
    return name_map, trait_map


class Polisher:
    def __init__(self, cards_db: list, card_text: dict):
        self.per_card, self.glob = build_index(card_text.get("cards", {}))
        self.name_map, self.trait_map = build_maps(card_text.get("cards", {}), card_text.get("names", {}))
        self.key_name = {}
        # 官方繁中卡優先，其次日版先行卡（翻好的名稱）
        for official in (True, False):
            for c in cards_db:
                if bool(c.get("is_jp_only")) == official:
                    continue
                key = re.sub(r"_p\d+$", "", c["card_no"]).split("/")[-1]
                self.key_name.setdefault(key, c.get("name", ""))
        self.stats = collections.Counter()

    @classmethod
    def load(cls):
        if not CARD_TEXT.exists():
            return None
        cards_db = json.loads((ROOT / "cards.json").read_text(encoding="utf-8"))
        return cls(cards_db, json.loads(CARD_TEXT.read_text(encoding="utf-8")))

    def official_quote(self, jp_quote, nos):
        k = norm(jp_quote)
        if len(k) < 6:
            return None
        for no in nos:
            v = self.per_card.get(no, {}).get(k)
            if v:
                return v
        return self.glob.get(k)

    def fix_names(self, z):
        z = re.sub(r"〈([^〉]+)〉", lambda m: "〈" + self.name_map.get(m.group(1), m.group(1)) + "〉", z)
        z = re.sub(r"［特(?:徵|徴)：([^］]+)］",
                   lambda m: "［特徵：" + self.trait_map.get(m.group(1), m.group(1)) + "］", z)

        def card_ref(m):
            no, sp, nm = m.group(1), m.group(2), m.group(3)
            zh_name = self.key_name.get(no.split("/")[-1])
            if zh_name and re.search(r"[\u3040-\u30fa]", nm) and not re.search(r"[\u3040-\u30fa]", zh_name):
                self.stats["card_ref"] += 1
                return f"{no}{sp or ' '}{zh_name}"
            return m.group(0)
        return CARD_NO_IN_TEXT.sub(card_ref, z)

    def polish(self, jp: str, zh: str, nos=()) -> str:
        nos = list(dict.fromkeys(nos))
        jq, zq = top_quotes(jp), top_quotes(zh)
        if jq and len(jq) == len(zq):
            pieces, last = [], 0
            for (js, je), (zs, ze) in zip(jq, zq):
                off = self.official_quote(jp[js:je], nos)
                pieces.append(zh[last:zs])
                if off:
                    if not jp[js:je].lstrip().startswith("・"):
                        off = off.lstrip("・ 　")
                    pieces.append(off)
                    self.stats["quote_official"] += 1
                else:
                    pieces.append(zh[zs:ze])
                    self.stats["quote_kept"] += 1
                last = ze
            pieces.append(zh[last:])
            zh = "".join(pieces)
        elif jq:
            self.stats["quote_count_mismatch"] += 1
        zh = self.fix_names(zh)
        for a, b in TERM_FIXES:
            zh = zh.replace(a, b)
        for rx, b in REGEX_FIXES:
            zh = rx.sub(b, zh)
        return zh


def main():
    qa = json.loads((ROOT / "qa.json").read_text(encoding="utf-8"))
    trs = json.loads(TR_PATH.read_text(encoding="utf-8"))
    p = Polisher.load()
    shown = 0
    for it in qa["items"]:
        for k in ("q", "a"):
            zh = trs.get(it[k])
            if not zh:
                continue
            new = p.polish(it[k], zh, [it["card_no"]] + list(it.get("related") or []))
            if new != zh and shown < 8:
                shown += 1
                print("JP ", it[k][:120]); print("OLD", zh[:120]); print("NEW", new[:120]); print()
    print(dict(p.stats))


if __name__ == "__main__":
    main()
