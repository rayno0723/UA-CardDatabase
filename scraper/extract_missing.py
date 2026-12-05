from collections import Counter
import json
from pathlib import Path
import re

from jp_translator import JP_KANA, JPTranslator, strip_reading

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


def main():
  cards_path = find_target_file(['cards.json', 'cards_2.json'])
  output_path = Path(__file__).resolve().parent / 'missing_breakdown.json'

  # 與爬蟲共用同一個翻譯器（jp_translator.py），殘留片段才會和實際比對的文字一致
  tr = JPTranslator()
  with open(cards_path, 'r', encoding='utf-8') as f:
    cards = json.load(f)

  clause_counter = Counter()
  trait_counter = Counter()
  name_counter = Counter()
  series_counter = Counter()
  full_line_samples = {}

  def core(text):
    # translate_core = 詞庫比對的最後狀態；在 glossary.exact 補的翻譯就是比對這份文字
    return tr.translate_core(text) if text else ''

  for card in cards:
    specs = card.get('specs') or {}
    specs_jp = card.get('specs_jp') or {}

    # 日文先行卡一律從「原始日文」重新翻譯，不要拿已翻過一次的文字再翻
    orig_name = strip_reading(card.get('name_jp') or card.get('name', ''))
    if JP_KANA.search(core(orig_name)):
      name_counter[orig_name] += 1

    orig_series = card.get('product_jp') or card.get('product') or specs.get('作品名') or ''
    if JP_KANA.search(core(orig_series)):
      series_counter[orig_series] += 1

    orig_trait_field = specs_jp.get('特徴') or specs.get('特徵') or specs.get('特徴') or ''
    if orig_trait_field:
      for t in re.split(r'[/／・\s]+', orig_trait_field):
        if t and JP_KANA.search(core(t)):
          trait_counter[t] += 1

    effect = specs_jp.get('効果') or specs_jp.get('テキスト') or card.get('effect_text') or specs.get('效果') or ''
    trigger = specs_jp.get('トリガー') or specs.get('觸發器') or ''

    for raw_text in [effect, trigger]:
      if not raw_text:
        continue
      trans_text = core(raw_text)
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
