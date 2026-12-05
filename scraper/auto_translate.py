import json
import os
from pathlib import Path
import re
import shutil

from jp_translator import JP_KANA
# 與爬蟲共用同一套「從原始日文重新翻譯」的流程（含卡名去讀音、顏色重算）
from ua_scraper_fast import refresh_jp_card_translation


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


def main():
  cards_path = find_target_file(['cards.json', 'cards_2.json'])
  print(f'[Info] 讀取卡表：{cards_path}')

  # 若非在 GitHub Actions CI 環境下執行，自動建立本地備份
  if not os.getenv('GITHUB_ACTIONS'):
    backup_path = cards_path.with_name(f'{cards_path.stem}_backup.json')
    shutil.copyfile(cards_path, backup_path)
    print(f'[Info] 已建立本地備份：{backup_path}')

  with open(cards_path, 'r', encoding='utf-8') as f:
    cards = json.load(f)

  updated_cards = 0
  remaining_jp_cards = 0

  for card in cards:
    before = json.dumps(card, ensure_ascii=False, sort_keys=True)

    # 日文先行卡：一律從 specs_jp / name_jp / product_jp（原始日文）重新翻譯。
    # 舊版是拿「已經翻過一次」的文字再翻，詞庫改了也救不回被舊規則弄壞的字（例如 こ的角色卡）。
    if card.get('is_jp_only') or card.get('region') == 'jp':
      refresh_jp_card_translation(card, collect_unknown=False)
      specs = card.get('specs') or {}
      check_str = (
          f"{card.get('name', '')} {card.get('effect_text', '')}"
          f" {specs.get('觸發器', '')}"
      )
      if not JP_KANA.search(check_str):
        card['is_jp_only'] = False
      else:
        remaining_jp_cards += 1

    if json.dumps(card, ensure_ascii=False, sort_keys=True) != before:
      updated_cards += 1

  with open(cards_path, 'w', encoding='utf-8') as f:
    json.dump(cards, f, ensure_ascii=False, indent=2)

  print(f'[Success] 更新完成！本次共更新 {updated_cards} 張卡片。')
  print(f'[Stats] 目前仍含有日文假名的卡片剩餘：{remaining_jp_cards} 張。')


if __name__ == '__main__':
  main()
