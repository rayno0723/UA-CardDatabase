import json
from pathlib import Path
import re


def main():
  script_dir = Path(__file__).resolve().parent
  glossary_path = script_dir / 'glossary.json'
  breakdown_path = script_dir / 'missing_breakdown.json'

  if not breakdown_path.exists():
    print(f'[Error] 找不到 {breakdown_path}，請先執行 extract_missing.py')
    return

  with open(glossary_path, 'r', encoding='utf-8') as f:
    raw = f.read()
  raw = re.sub(r'("\s*:\s*"[^"]*")\s*\n(\s*")', r'\1,\n\2', raw)
  glossary = json.loads(raw)

  with open(breakdown_path, 'r', encoding='utf-8') as f:
    breakdown = json.load(f)

  added_count = 0

  # 1. 合併 series, traits, characters
  mapping = {
      'missing_series': 'series',
      'missing_traits': 'traits',
      'missing_names': 'characters',
  }
  for b_key, g_key in mapping.items():
    glossary.setdefault(g_key, {})
    for jp, tc in breakdown.get(b_key, {}).items():
      if tc and tc.strip():
        if jp not in glossary[g_key]:
          added_count += 1
        glossary[g_key][jp] = tc.strip()

  # 2. 合併 short clauses 到 exact
  glossary.setdefault('exact', {})
  for item in breakdown.get('missing_clauses_by_freq', []):
    jp = item.get('phrase', '').strip()
    tc = item.get('translated', '').strip()
    if jp and tc:
      if jp not in glossary['exact']:
        added_count += 1
      glossary['exact'][jp] = tc

  # 3. 依 Key 排序保持字典整潔（方便 Git Diff 檢視）
  for section in ['exact', 'series', 'traits', 'characters']:
    if section in glossary:
      glossary[section] = dict(sorted(glossary[section].items()))

  with open(glossary_path, 'w', encoding='utf-8') as f:
    json.dump(glossary, f, ensure_ascii=False, indent=2)

  print(
      f'[Success] 合併完成！共新增/更新 {added_count} 筆規則至'
      f' {glossary_path.name}。'
  )


if __name__ == '__main__':
  main()