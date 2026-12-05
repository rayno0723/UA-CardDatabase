import json
import os
from pathlib import Path
import re
import shutil

JP_KANA = re.compile(r'[\u3040-\u309F\u30A0-\u30FF]')


def find_target_file(candidates):
  """從腳本所在目錄及整個專案根目錄自動搜尋目標檔案"""
  script_dir = Path(__file__).resolve().parent
  project_root = script_dir.parent

  search_roots = [Path.cwd(), script_dir, project_root]
  for name in candidates:
    for root in search_roots:
      direct = root / name
      if direct.exists():
        return direct
    for found in project_root.rglob(name):
      return found

  raise FileNotFoundError(
      f'在 {project_root} 內找不到以下任何檔案：{candidates}'
  )


def load_rules(glossary_path):
  with open(glossary_path, 'r', encoding='utf-8') as f:
    raw = f.read()
  # 容錯處理：自動修補 JSON 行尾可能遺漏的逗號
  raw = re.sub(r'("\s*:\s*"[^"]*")\s*\n(\s*")', r'\1,\n\2', raw)
  data = json.loads(raw)

  merged = {}
  for section in ['exact', 'series', 'traits', 'characters']:
    merged.update(data.get(section, {}))

  sorted_items = sorted(merged.items(), key=lambda x: len(x[0]), reverse=True)

  compiled_rules = []
  for pattern_str, repl_str in sorted_items:
    is_regex = ('\\d' in pattern_str) or (
        '(' in pattern_str and '\\1' in repl_str
    )
    if is_regex:
      compiled_rules.append(('regex', re.compile(pattern_str), repl_str))
    else:
      compiled_rules.append(('exact', pattern_str, repl_str))

  return compiled_rules


def translate_text(text, rules):
  if not text:
    return text
  res = str(text)
  for _ in range(2):
    for r_type, pat, repl in rules:
      if r_type == 'regex':
        res = pat.sub(repl, res)
      else:
        res = res.replace(pat, repl)
  return res


def main():
  cards_path = find_target_file(['cards.json', 'cards_2.json'])
  glossary_path = find_target_file(['glossary.json', 'glossary_3.json'])

  print(f'[Info] 讀取卡表：{cards_path}')
  print(f'[Info] 讀取字典：{glossary_path}')

  # 若非在 GitHub Actions CI 環境下執行，自動建立本地備份
  if not os.getenv('GITHUB_ACTIONS'):
    backup_path = cards_path.with_name(f'{cards_path.stem}_backup.json')
    shutil.copyfile(cards_path, backup_path)
    print(f'[Info] 已建立本地備份：{backup_path}')

  rules = load_rules(glossary_path)
  with open(cards_path, 'r', encoding='utf-8') as f:
    cards = json.load(f)

  updated_cards = 0
  remaining_jp_cards = 0

  for card in cards:
    specs = card.get('specs') or {}
    changed = False

    if card.get('name'):
      new_name = translate_text(card['name'], rules)
      if new_name != card['name']:
        card['name'] = new_name
        changed = True

    if card.get('product'):
      new_prod = translate_text(card['product'], rules)
      if new_prod != card['product']:
        card['product'] = new_prod
        changed = True

    orig_eff = card.get('effect_text') or ''
    if orig_eff:
      new_eff = translate_text(orig_eff, rules)
      if new_eff != orig_eff:
        card['effect_text'] = new_eff
        changed = True
      if '效果' in specs:
        specs['效果'] = new_eff

    for key in ['觸發器', '特徵', '特徴', '作品名', 'card']:
      if specs.get(key):
        new_val = translate_text(specs[key], rules)
        if new_val != specs[key]:
          specs[key] = new_val
          changed = True

    check_str = (
        f"{card.get('name', '')} {card.get('effect_text', '')}"
        f" {specs.get('觸發器', '')}"
    )
    if not JP_KANA.search(check_str):
      if card.get('is_jp_only'):
        card['is_jp_only'] = False
        changed = True
    else:
      remaining_jp_cards += 1

    if changed:
      updated_cards += 1

  with open(cards_path, 'w', encoding='utf-8') as f:
    json.dump(cards, f, ensure_ascii=False, indent=2)

  print(f'[Success] 更新完成！本次共更新 {updated_cards} 張卡片。')
  print(f'[Stats] 目前仍含有日文假名的卡片剩餘：{remaining_jp_cards} 張。')


if __name__ == '__main__':
  main()