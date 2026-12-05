import json
from pathlib import Path
import re

JP_KANA = re.compile(r"[\u3040-\u309F\u30A0-\u30FF]")
TODO_GLOSSARY_FILE = Path(__file__).resolve().parent / "todo_glossary.json"


class JPTranslator:

  def __init__(self, glossary_path: Path | None = None):
    self.script_dir = Path(__file__).resolve().parent
    self.glossary_path = glossary_path or (self.script_dir / "glossary.json")
    self.rules = []
    self.unknown_terms = set()
    self.reload()

  def reload(self):
    self.rules = []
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
    for section in ("exact", "series", "traits", "characters"):
      merged.update(data.get(section, {}))

    for pat_str, repl_str in sorted(
        merged.items(), key=lambda x: len(x[0]), reverse=True
    ):
      is_regex = ("\\d" in pat_str) or ("(" in pat_str and "\\1" in repl_str)
      if is_regex:
        self.rules.append(("regex", re.compile(pat_str), repl_str))
      else:
        self.rules.append(("exact", pat_str, repl_str))

  def translate(self, text: str, collect_unknown: bool = True) -> str:
    if not text:
      return text
    res = str(text)
    for _ in range(2):
      for r_type, pat, repl in self.rules:
        res = pat.sub(repl, res) if r_type == "regex" else res.replace(pat, repl)
    if collect_unknown and JP_KANA.search(res):
      self.unknown_terms.add(res)
    return res

  def save_todo(self, out_path: Path = TODO_GLOSSARY_FILE):
    out_path.parent.mkdir(parents=True, exist_ok=True)
    todo_obj = {"unknown": {term: "" for term in sorted(self.unknown_terms)}}
    out_path.write_text(
        json.dumps(todo_obj, ensure_ascii=False, indent=2), encoding="utf-8"
    )