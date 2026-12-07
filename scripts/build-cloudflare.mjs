// Cloudflare Workers 部署用建置腳本（wrangler.jsonc 的 build.command 會呼叫）
// 1. 把網站需要的檔案複製到 dist/（排除原始碼、爬蟲、測試、設定檔）
// 2. 把 index.html、sw.js 裡的 {{BUILD_VERSION}} 換成「台灣時間 (commit 短碼)」，
//    跟 GitHub Pages 部署流程寫入的格式相同
import { cpSync, existsSync, readFileSync, readdirSync, rmSync, writeFileSync, mkdirSync } from 'node:fs';
import { execSync } from 'node:child_process';
import { join } from 'node:path';

const OUT = 'dist';
const EXCLUDE = new Set([
  OUT, '.git', '.github', '.wrangler', 'node_modules', 'scripts', 'scraper', 'test',
  'package.json', 'package-lock.json', 'wrangler.jsonc', 'wrangler.json', 'wrangler.toml',
  '.gitignore', '.assetsignore', 'README.md', 'scrape_all.js',
]);

rmSync(OUT, { recursive: true, force: true });
mkdirSync(OUT);
for (const name of readdirSync('.')) {
  if (EXCLUDE.has(name)) continue;
  cpSync(name, join(OUT, name), { recursive: true });
}

let sha = process.env.WORKERS_CI_COMMIT_SHA || process.env.GITHUB_SHA || '';
if (!sha) {
  try { sha = execSync('git rev-parse HEAD', { encoding: 'utf8' }).trim(); } catch { sha = 'local'; }
}
const parts = Object.fromEntries(
  new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Taipei', year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
  }).formatToParts(new Date()).map((p) => [p.type, p.value]),
);
const version = `${parts.year}-${parts.month}-${parts.day} ${parts.hour}:${parts.minute} (${sha.slice(0, 7)})`;

for (const file of ['index.html', 'sw.js']) {
  const path = join(OUT, file);
  if (!existsSync(path)) continue;
  const src = readFileSync(path, 'utf8');
  if (src.includes('{{BUILD_VERSION}}')) writeFileSync(path, src.replaceAll('{{BUILD_VERSION}}', version));
}
console.log(`Cloudflare build ready in ${OUT}/ (version ${version})`);
