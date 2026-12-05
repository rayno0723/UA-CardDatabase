from collections import Counter
import json
from pathlib import Path
import re

JP_KANA = re.compile(r'[\u3040-\u309F\u30A0-\u30FF]')
BRACKET_TAG = re.compile(r'〈([^〉]+)〉')


def find_target_file(candidates):
  script_dir = Path(__file__).resolve().parent
  project_root = script_dir.parent
  for name in candidates:
    for root in [Path.cwd(), script_dir, project_root]:
      if (root / name).exists():
        return root / name
    for found in project_root.rglob(name):
      return found
  raise FileNotFoundError(f'找不到以下任何檔案：{candidates}')


def load_rules(glossary_path):
  with open(glossary_path, 'r', encoding='utf-8') as f:
    raw = f.read()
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


def apply_rules(text, rules):
  if not text:
    return ''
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
  output_path = Path(__file__).resolve().parent / 'missing_breakdown.json'

  rules = load_rules(glossary_path)
  with open(cards_path, 'r', encoding='utf-8') as f:
    cards = json.load(f)

  clause_counter = Counter()
  trait_counter = Counter()
  name_counter = Counter()
  series_counter = Counter()
  full_line_samples = {}

  for card in cards:
    specs = card.get('specs') or {}

    orig_name = card.get('name', '')
    if JP_KANA.search(apply_rules(orig_name, rules)):
      name_counter[orig_name] += 1

    orig_series = card.get('product') or specs.get('作品名') or ''
    if JP_KANA.search(apply_rules(orig_series, rules)):
      series_counter[orig_series] += 1

    orig_trait_field = specs.get('特徵') or specs.get('特徴') or ''
    if orig_trait_field:
      for t in re.split(r'[/／・\s]+', orig_trait_field):
        if t and JP_KANA.search(apply_rules(t, rules)):
          trait_counter[t] += 1

    effect = card.get('effect_text') or specs.get('效果') or ''
    trigger = specs.get('觸發器') or ''

    for raw_text in [effect, trigger]:
      if not raw_text:
        continue
      trans_text = apply_rules(raw_text, rules)
      if not JP_KANA.search(trans_text):
        continue

      for tag in BRACKET_TAG.findall(trans_text):
        if JP_KANA.search(tag):
          trait_counter[tag] += 1

      for line in trans_text.split('\n'):
        line = line.strip()
        if not JP_KANA.search(line):
          continue
        if line not in full_line_samples:
          full_line_samples[line] = card.get('card_no', '')

        clauses = re.split(r'(?<=[。、])', line)
        for c in clauses:
          c = c.strip()
          if c and JP_KANA.search(c):
            clause_counter[c] += 1

  output = {
      'summary': {
          'untranslated_clauses_count': len(clause_counter),
          'untranslated_traits_count': len(trait_counter),
          'untranslated_names_count': len(name_counter),
          'untranslated_series_count': len(series_counter),
      },
      'missing_series': {k: '' for k, _ in series_counter.most_common()},
      'missing_traits': {k: '' for k, _ in trait_counter.most_common()},
      'missing_names': {k: '' for k, _ in name_counter.most_common()},
      'missing_clauses_by_freq': [
          {'count': count, 'phrase': phrase, 'translated': ''}
          for phrase, count in clause_counter.most_common()
      ],
      'full_untranslated_lines': [
          {'sample_card': cid, 'line': line}
          for line, cid in list(full_line_samples.items())[:200]
      ],
  }

  with open(output_path, 'w', encoding='utf-8') as f:
    json.dump(output, f, ensure_ascii=False, indent=2)

  print(f'[Success] 拆解完成！結果已存為：{output_path}')
  print(
      f'- 未翻作品名：{len(series_counter)} | 特徵：{len(trait_counter)} |'
      f' 卡名：{len(name_counter)} | 短句：{len(clause_counter)}'
  )


if __name__ == '__main__':
  main()