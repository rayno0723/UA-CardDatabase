"""日文 -> 繁中 卡片文字翻譯器。

翻譯流程（每個欄位依序執行）：
  0. normalize  ：全形數字、雙層括號【【 】】、舊版爬蟲把「顏色圖示」搬到句首的錯位修正
  1. long exact ：glossary.exact 中整句（含標點或很長）的規則（手動補的整句翻譯優先）
  2. keywords   ：glossary.keywords（關鍵字說明括號 / 裸關鍵字 / 觸發器，有順序的正規表示式）
  3. 選取句文法 ：「自分の場の他のキャラを1枚まで選び」→「選擇最多1張自己場上其他的角色卡」
     patterns   ：glossary.patterns（句型，有順序的正規表示式）
  4. exact      ：glossary.exact + series + traits + characters（長的先換，跑兩輪）
  4b. post_patterns：glossary.post_patterns（收尾句型，比對 exact 之後的半翻譯文字，例如「前線に移動させる」）
  5. cleanup    ：僅在「漢字與漢字之間」的 の 才換成「的」，並整理重複標點

重點：舊版把「の」整個換成「的」，會弄壞所有殘留假名（こ的角色卡、くぎさき的ばら…）。
現在 の 只在最後一步、且只處理兩側都是漢字的情況。
"""
import json
import re
from pathlib import Path

# 平假名 + 片假名「字母」。刻意排除中點「・」(U+30FB) 與長音符「ー」(U+30FC)：
# 中文人名、列舉項目也會用「・」，舊版把它算成假名，導致翻好的卡片仍被當成「日文未翻譯」
JP_KANA = re.compile(r"[\u3041-\u3096\u309D-\u309F\u30A1-\u30FA\u30FD-\u30FF]")
TODO_GLOSSARY_FILE = Path(__file__).resolve().parent / "todo_glossary.json"
# 整句翻譯對照檔：key = 日文原文（整段效果 / 觸發器），value = 繁中譯文。查得到就直接用，不再套詞庫規則。
FULL_TRANSLATIONS_FILE = Path(__file__).resolve().parent / "jp_full_translations.json"

LONG_RULE_LEN = 14
_KATA = r"[\u30A1-\u30FA\u30FC]"
_PURE_KATA = re.compile(r"[\u30A1-\u30FA\u30FC]+")
SEL_L, SEL_R = "⟦", "⟧"  # 名詞片語哨兵，翻譯期間用來框住「已完成翻譯的名詞片語」

_FULLWIDTH_DIGITS = str.maketrans("０１２３４５６７８９", "0123456789")

# ---------------------------------------------------------------- 名詞片語 ----
_OWNER = {"自分": "自己", "相手": "對手"}
_AREA = {
    "場外": "場外",
    "場": "場上",
    "フロントL": "前線",
    "エナジーL": "能源線",
    "手札": "手牌",
}
_NOUN = {
    "キャラクターカード": "角色卡",
    "キャラクター": "角色卡",
    "キャラカード": "角色卡",
    "キャラ": "角色卡",
    "フィールド": "場域卡",
    "イベント": "事件卡",
    "APカード": "AP卡",
    "カード": "卡片",
}
_COND = (
    r"(?:『[^』]*』|アクティブ|レスト|元々のBPが\d+(?:以上|以下)|BP\d+(?:以上|以下)"
    r"|必要エナジーが\d+(?:以上|以下)|消費APが\d+(?:以上|以下))"
)
_NP = re.compile(
    rf"(?P<conds>(?:{_COND}の)*)"
    r"(?P<owner>自分|相手)の"
    r"(?P<area>場外|場|フロントL|エナジーL|手札)"
    r"(?:(?P<other>の他の)|の)"
    r"(?P<noun>キャラクターカード|キャラクター|キャラカード|キャラ|フィールド|イベント|APカード|カード)"
)
_NP_AP = re.compile(r"(?P<owner>自分|相手)の(?P<noun>APカード)")


def _cond_zh(cond: str) -> str:
    cond = cond[:-1] if cond.endswith("の") else cond
    cond = re.sub(r"^元々のBPが", "原本BP", cond)
    cond = re.sub(r"^必要エナジーが", "能源需求", cond)
    cond = re.sub(r"^消費APが", "消耗AP", cond)
    cond = {"アクティブ": "活動狀態", "レスト": "休息狀態"}.get(cond, cond)
    return cond


def _np_sub(m: "re.Match") -> str:
    conds = re.findall(rf"{_COND}の", m.group("conds") or "")
    head = _OWNER[m.group("owner")] + _AREA[m.group("area")]
    if m.group("other"):
        head += "其他"
    head += "".join(_cond_zh(c) for c in conds)
    return f"{SEL_L}{head}的{_NOUN[m.group('noun')]}{SEL_R}"


def _np_ap_sub(m: "re.Match") -> str:
    return f"{SEL_L}{_OWNER[m.group('owner')]}的{_NOUN[m.group('noun')]}{SEL_R}"


_NPZ = rf"{SEL_L}([^{SEL_R}]*){SEL_R}"
_SELECTION_RULES = [
    # 選取
    (rf"{_NPZ}を(\d+)枚まで選び、?", r"選擇最多\2張\1，"),
    (rf"{_NPZ}を(\d+)枚選び、?", r"選擇\2張\1，"),
    # 放回手牌 / 加入手牌
    (rf"{_NPZ}を(\d+)枚まで手札に戻す", r"將最多\2張\1放回手牌"),
    (rf"{_NPZ}を(\d+)枚手札に戻す", r"將\2張\1放回手牌"),
    (rf"{_NPZ}を(\d+)枚まで手札に加える", r"將最多\2張\1加入手牌"),
    (rf"{_NPZ}を(\d+)枚手札に加える", r"將\2張\1加入手牌"),
    # 轉為休息 / 退場
    (rf"{_NPZ}を(\d+)枚まで退場させてもよい", r"可以使最多\2張\1退場"),
    (rf"{_NPZ}を(\d+)枚退場させてもよい", r"可以使\2張\1退場"),
    (rf"{_NPZ}を(\d+)枚まで退場させる", r"使最多\2張\1退場"),
    (rf"{_NPZ}を(\d+)枚退場させる", r"使\2張\1退場"),
    (rf"{_NPZ}を(\d+)枚レストにする", r"將\2張\1轉為休息"),
    # 全體
    (rf"{_NPZ}全ては、?", r"\1全部，"),
    (rf"{_NPZ}全て", r"\1全部"),
    # 指定對象後的動詞
    (rf"{_NPZ}を(\d+)枚まで", r"最多\2張\1"),
    (rf"{_NPZ}を(\d+)枚", r"\2張\1"),
    (rf"{_NPZ}を", r"\1"),
    # 哨兵收尾
    (rf"{_NPZ}", r"\1"),
]

# ------------------------------------------------------- 舊版錯位的顏色圖示修正 ----
_COLOR_CH = "赤青黄緑紫紅藍黃綠"
_COLOR_TOK = re.compile(r"(?<![^\s])([" + _COLOR_CH + r"](?:×\d+)?)(?![^\s])")
_COLOR_GAP = re.compile(r"(発生エナジー\+|必要エナジーを)(\s+)(?=[。、と）」]|減らす)")


def _fix_color_gaps(t: str) -> str:
    """舊版爬蟲把顏色圖示集中在句首，句中留下「発生エナジー+ 。」之類的空洞；
    連續的顏色圖示（如「緑 綠」＝兩顆）視為同一組，整組依序放回空洞（新版爬蟲已依文件順序輸出，沒有空洞時不做事）。"""
    toks = list(_COLOR_TOK.finditer(t))
    gaps = list(_COLOR_GAP.finditer(t))
    if not toks or not gaps:
        return t
    runs = []
    for m in toks:
        if runs and not t[runs[-1][-1].end():m.start()].strip():
            runs[-1].append(m)
        else:
            runs.append([m])
    k = min(len(runs), len(gaps))
    edits = []
    for run, gap in zip(runs[:k], gaps[:k]):
        end = run[-1].end()
        while end < len(t) and t[end] == " ":
            end += 1
        edits.append((run[0].start(), end, ""))
        word = "".join(m.group(1) for m in run)
        nxt = t[gap.end():gap.end() + 2]
        edits.append((gap.start(), gap.end(), gap.group(1) + word + (" " if nxt.startswith("減") else "")))
    for s_, e_, r_ in sorted(edits, key=lambda x: x[0], reverse=True):
        t = t[:s_] + r_ + t[e_:]
    return t


# 舊版爬蟲還會把「獲得／賦予」的關鍵字圖示整個拆走，句中只剩「このキャラは を得る」的空洞。
# 沒有說明括號可以反推時，用句首殘留、尚未被消耗的關鍵字依序補回（新版爬蟲依文件順序輸出，不會有空洞）。
_KW_TOKEN = re.compile(r"【(?:衝擊／Impact|狙擊|踏步／Step|傷害（\+?\d+）)】(?!（)")
_GAIN_GAP = re.compile(r"(?:BP([+-]\d+)と\s*|(?<=\s))を(得る|与える)")


def _fill_icon_gaps(t: str) -> str:
    gaps = list(_GAIN_GAP.finditer(t))
    if not gaps:
        return t
    toks = list(_KW_TOKEN.finditer(t))
    toks = [m for m in toks if m.end() <= gaps[0].start()]
    k = min(len(gaps), len(toks))
    if not k:
        return t
    use = toks[-k:]  # 取最後 k 個：句首的突襲／登場時之後，才是句中獲得的關鍵字
    edits = []
    for tok, gap in zip(use, gaps[:k]):
        word = tok.group(0)
        if gap.group(1):
            rep = f"獲得BP{gap.group(1)}與{word}"
        elif gap.group(2) == "得る":
            rep = f"獲得{word}"
        else:
            rep = f"使其獲得{word}"
        edits.append((gap.start(), gap.end(), rep))
        end = tok.end()
        while end < len(t) and t[end] == " ":
            end += 1
        edits.append((tok.start(), end, ""))
    for st, en, r in sorted(edits, key=lambda x: x[0], reverse=True):
        t = t[:st] + r + t[en:]
    return t


def normalize_raw(text: str) -> str:
    t = str(text).translate(_FULLWIDTH_DIGITS)
    t = re.sub(r"【{2,}", "【", t)
    t = re.sub(r"】{2,}", "】", t)
    t = _fix_color_gaps(t)
    return t


# ------------------------------------------------------------------ 卡名讀音 ----
_READING_TOKEN = re.compile(r"[ぁ-ゟァ-ヶー・゛゜＝=／/＆&「」：！？0-9０-９、，。～☆()（）\"]+")
_HAS_HIRA = re.compile(r"[ぁ-ゟ]")


def strip_reading(name: str) -> str:
    """日本官網卡名後面會附平假名讀音（例如「紅月 カレン こうづき　かれん」），去掉讀音。

    做法：以空白切詞，從尾端往前取連續「讀音樣式」的詞（平假名為主，可含 ＝／＆・ー、數字、
    片假名別讀），最多取詞數的一半；且前面剩下的部分必須含漢字/片假名/英文，才視為有讀音。
    """
    if not isinstance(name, str):
        return name
    s = re.sub(r"[\s　]+", " ", name).strip()
    toks = s.split(" ")
    n = len(toks)
    if n < 2:
        return s
    run = 0
    while run < n and _READING_TOKEN.fullmatch(toks[n - 1 - run]) and _HAS_HIRA.search(toks[n - 1 - run]):
        run += 1
    k = min(run, n - 1)
    if k == 0:
        return s
    head = toks[: n - k]
    if any(re.search(r"[一-鿿゠-ヿA-Za-z]", t) for t in head):
        return " ".join(head)
    return s



MANUAL_OVERRIDES_FILE = Path(__file__).resolve().parent / "manual_overrides.json"
_OVERRIDES_CACHE = None


def apply_manual_overrides(card: dict) -> dict:
    """套用 manual_overrides.json 的手動翻譯（以卡片 uid 為 key；可覆蓋 效果／觸發器 等 specs 欄位）。"""
    global _OVERRIDES_CACHE
    if _OVERRIDES_CACHE is None:
        try:
            _OVERRIDES_CACHE = json.loads(MANUAL_OVERRIDES_FILE.read_text(encoding="utf-8"))
        except Exception:
            _OVERRIDES_CACHE = {}
    ov = _OVERRIDES_CACHE.get(card.get("uid") or card.get("card_no"))
    if isinstance(ov, dict):
        specs = card.setdefault("specs", {})
        for k, v in ov.items():
            specs[k] = v
        if "效果" in ov:
            card["effect_text"] = ov["效果"]
    return card


# 與官方繁中卡片用語對齊（官方卡 vs 日版翻譯用詞不同的地方）
_UNIFY = [
    (re.compile(r"突襲來源卡(?!片)"), "突襲來源卡片"),
    (re.compile(r"卡片名(?!稱)"), "卡片名稱"),
    (re.compile(r"消費AP"), "消耗AP"),
    (re.compile(r"必要能源"), "能源需求"),
    (re.compile(r"特徴"), "特徵"),
    (re.compile(r"相手"), "對手"),
    (re.compile(r"卡組的下面"), "卡組下面"),
    (re.compile(r"(不會被[^，。]{0,14})選為對象"), r"\1選擇"),
]


def unify_official(text: str) -> str:
    if not isinstance(text, str):
        return text
    for pat, rep in _UNIFY:
        text = pat.sub(rep, text)
    return text


# ------------------------------------------------------------------ 翻譯器 ----
class JPTranslator:

  def __init__(self, glossary_path: Path | None = None):
    self.script_dir = Path(__file__).resolve().parent
    self.glossary_path = glossary_path or (self.script_dir / "glossary.json")
    self.long_rules = []
    self.keywords = []
    self.patterns = []
    self.post_patterns = []
    self.full = {}
    self.rules = []
    self.unknown_terms = set()
    self.reload()

  # -- 載入 -------------------------------------------------------------
  @staticmethod
  def _compile_exact(merged: dict, bounded=frozenset()):
    # 回傳 (類型, 比對, 譯文)；類型 "word" = 以 lookaround 包住的單詞規則（reload 會轉回 "regex"）
    rules = []
    for pat_str, repl_str in sorted(merged.items(), key=lambda x: len(x[0]), reverse=True):
      is_regex = ("\\d" in pat_str) or ("(" in pat_str and "\\1" in repl_str)
      if pat_str in bounded:
        # 純片假名的角色名 / 特徵（例如 リリ、ベル）：前後不能緊接片假名，避免把「リリサ」「レベル」換成「莉莉サ」「レ貝爾」
        rx = f"(?<!{_KATA}){re.escape(pat_str)}(?!{_KATA})"
        rules.append(("word", re.compile(rx), repl_str.replace("\\", "\\\\")))
      elif is_regex:
        rules.append(("regex", re.compile(pat_str), repl_str))
      elif pat_str and pat_str in repl_str and pat_str != repl_str:
        # 譯文本身包含原文（例如 HUNTER×HUNTER → 獵人 HUNTER×HUNTER）：exact 會跑兩輪，
        # 直接 replace 會變成「獵人 獵人 HUNTER×HUNTER」。改用前後文 lookaround，已翻過的就不再換。
        i = repl_str.index(pat_str)
        pre, post = repl_str[:i], repl_str[i + len(pat_str):]
        rx = re.escape(pat_str)
        if pre:
          rx = f"(?<!{re.escape(pre)})" + rx
        if post:
          rx = rx + f"(?!{re.escape(post)})"
        rules.append(("word", re.compile(rx), repl_str.replace("\\", "\\\\")))
      else:
        rules.append(("exact", pat_str, repl_str))
    return rules

  def reload(self):
    self.long_rules, self.keywords, self.patterns, self.rules = [], [], [], []
    self.post_patterns = []
    self.full = {}
    full_path = self.script_dir / FULL_TRANSLATIONS_FILE.name
    if full_path.exists():
      try:
        data = json.loads(full_path.read_text(encoding="utf-8"))
        self.full = {k.strip(): v for k, v in data.items() if not k.startswith("_") and isinstance(v, str) and v.strip()}
      except Exception as e:
        print(f"[Warn] 無法讀取 {full_path.name}：{e}")
    if not self.glossary_path.exists():
      for candidate in ("glossary.json", "glossary_3.json"):
        found = list(self.script_dir.parent.rglob(candidate))
        if found:
          self.glossary_path = found[0]
          break
    if not self.glossary_path.exists():
      return

    raw = self.glossary_path.read_text(encoding="utf-8")
    raw = re.sub(r'("\s*:\s*"[^"]*")\s*\n(\s*")', r"\1,\n\2", raw)
    data = json.loads(raw)

    merged = {}
    bounded = set()
    for section in ("exact", "series", "traits", "characters"):
      merged.update(data.get(section, {}))
      if section in ("traits", "characters"):
        bounded.update(k for k in data.get(section, {}) if _PURE_KATA.fullmatch(k))

    self.rules = self._compile_exact(merged, frozenset(bounded))
    self._wrapped_keys = {r[1].pattern for r in self.rules if r[0] == "word"}
    self.rules = [("regex",) + r[1:] if r[0] == "word" else r for r in self.rules]
    # 「整句」規則（含標點或很長）先於句型規則套用；單詞規則（如 アクティブにする）不可提前，否則會破壞句型比對
    def _is_clause(r):
      if r[0] == "regex" and r[1].pattern in self._wrapped_keys:
        return False  # 角色名 / 譯文含原文的單詞規則：pattern 被 lookaround 撐長，但本質上是單詞
      key = r[1] if r[0] == "exact" else r[1].pattern
      return len(key) >= LONG_RULE_LEN or "。" in key or "、" in key
    self.long_rules = [r for r in self.rules if _is_clause(r)]
    # keywords / patterns：依檔案順序套用（JSON 物件保留順序）
    for pat_str, repl_str in data.get("keywords", {}).items():
      self.keywords.append((re.compile(pat_str), repl_str))
    for pat_str, repl_str in data.get("patterns", {}).items():
      self.patterns.append((re.compile(pat_str), repl_str))
    for pat_str, repl_str in data.get("post_patterns", {}).items():
      self.post_patterns.append((re.compile(pat_str), repl_str))

  # -- 翻譯 -------------------------------------------------------------
  @staticmethod
  def _apply(rules, res: str) -> str:
    for r_type, pat, repl in rules:
      res = pat.sub(repl, res) if r_type == "regex" else res.replace(pat, repl)
    return res

  def translate_core(self, text: str) -> str:
    """翻譯到「詞庫比對的最後狀態」為止（尚未做 の→的 / 標點整理）。

    extract_missing 以這個結果切出「還沒翻的片段」；你在 glossary.exact 補的翻譯是用同一份文字比對，
    所以一定對得上（舊版殘留片段與實際比對的文字不是同一份，補了也會失效）。"""
    full = self.full.get(str(text).strip())
    if full:
      return full
    res = normalize_raw(text)

    res = self._apply(self.long_rules, res)

    # 關鍵字 / 說明括號 / 裸關鍵字：必須先於名詞片語轉換（說明括號裡也有「相手のフロントLのキャラ」）
    for pat, repl in self.keywords:
      res = pat.sub(repl, res)

    res = _fill_icon_gaps(res)

    res = _NP.sub(_np_sub, res)
    res = _NP_AP.sub(_np_ap_sub, res)
    for pat, repl in _SELECTION_RULES:
      res = re.sub(pat, repl, res)
    res = res.replace(SEL_L, "").replace(SEL_R, "")

    for pat, repl in self.patterns:
      res = pat.sub(repl, res)

    for _ in range(2):
      res = self._apply(self.rules, res)

    # 收尾句型：比對 exact 之後的半翻譯文字（短片語、動詞結尾），避免太早套用而破壞 exact 的整句規則
    for pat, repl in self.post_patterns:
      res = pat.sub(repl, res)
    return res

  def translate(self, text: str, collect_unknown: bool = True, title: bool = False) -> str:
    """title=True：卡名 / 系列名等標題，不做「の→的」與標點轉換（避免弄壞 君のことが… 這類原名）。"""
    if not text:
      return text
    full = self.full.get(str(text).strip())
    if full:
      return full
    core = self.translate_core(text)
    if collect_unknown and JP_KANA.search(core):
      for sent in re.split(r"(?<=。)", core):
        sent = sent.strip()
        if sent and JP_KANA.search(sent):
          self.unknown_terms.add(sent)
    return self._cleanup(core, title=title)

  @staticmethod
  def _cleanup(res: str, title: bool = False) -> str:
    if not title:
      # の 只在「漢字 の 漢字」之間視為所有格；其餘（殘留日文、假名名稱）一律不動
      res = re.sub(r"(?<=[\u4e00-\u9fff])の(?=[\u4e00-\u9fff])", "的", res)
      # 日文頓號 → 繁中逗號（名稱列舉「〈A〉、〈B〉」保留頓號）
      res = re.sub(r"(?<!〉)、(?!〈)", "，", res)
      res = re.sub(r"[，、]{2,}", "，", res)
      res = re.sub(r"，(?=[。）」])", "", res)
    res = res.replace("発生能源", "產生能源").replace("発生エナジー", "產生能源")
    if not title:
      res = unify_official(res)
    res = re.sub(r"[ \t]{2,}", " ", res)
    res = re.sub(r"\s+([。，、）」])", r"\1", res)
    res = re.sub(r"([，])\s+", r"\1", res)
    return res.strip()

  def save_todo(self, out_path: Path = TODO_GLOSSARY_FILE):
    out_path.parent.mkdir(parents=True, exist_ok=True)
    todo_obj = {"unknown": {term: "" for term in sorted(self.unknown_terms)}}
    out_path.write_text(
        json.dumps(todo_obj, ensure_ascii=False, indent=2), encoding="utf-8"
    )
