# UNION ARENA 卡牌資料庫 & 單色組牌器（wsrv.nl 輕量 GitHub 版）

本專案整合 **UNION ARENA** 雙池加速爬蟲、GitHub Actions 自動更新排程，以及**版本 A（左側篩選三欄版）**單色組牌器網頁。
圖片預設透過 **`wsrv.nl` CDN 代理快取**（自動轉 WebP 與自適應寬度），無需把大量卡圖推上 GitHub 儲存庫。

## 專案檔案結構

```text
.
├── .gitignore                    # 排除本機下載的 output/images/，保持 Repo 輕量
├── .github/
│   └── workflows/
│       └── update-ua-cards.yml   # GitHub Actions 每日自動抓卡表 JSON 並同步網頁
├── scraper/
│   └── ua_scraper_fast.py        # 雙池加速爬蟲（預設只抓卡表 JSON，可選開下載圖片）
├── web/
│   └── index.html                # 版本 A：左側篩選三欄版（預設 wsrv.nl 載圖 + 支援掛載本機圖）
├── index.html                    # GitHub Pages 入口網頁（與 web/index.html 同步）
└── cards.json                    # 執行爬蟲後產出的最新卡表
```

## 快速部署至 GitHub

1. 在 GitHub 建立新 Repository（建議設為 Public 以便啟用免費 GitHub Pages）。
2. 將本壓縮包解壓縮後，把所有檔案（包含隱藏檔 `.gitignore` 與 `.github/` 資料夾）推送到 `main` 分支。
3. 前往 GitHub 儲存庫的 **Settings → Pages**，將 **Source** 設為 **Deploy from a branch**，分支選 `main`、資料夾選 `/ (root)`，儲存後即可透過 `https://<你的帳號>.github.io/<儲存庫名稱>/` 開啟網頁。
4. 前往 **Actions** 分頁，點選 **Update UNION ARENA Card Database → Run workflow** 即可手動觸發抓取最新卡表 JSON。
