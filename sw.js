/*
 * UNION ARENA 卡牌資料庫：離線快取 Service Worker
 *
 * 快取策略
 * - 網頁本體 (index.html / ./)：網路優先，逾時或斷網改用快取。
 * - version.json：網路優先，斷網時回傳最後一次成功取得的版本。
 * - cards.json：依 version.json 的 db_version 對應。前端以 ?v=<db_version> 請求，
 *   快取中的版本相同就直接用快取（不再重下 22MB），不同就重新下載並取代舊資料；
 *   斷網時一律回傳最後一份快取。
 * - qa.json（官方判例）：同 cards.json 的做法，前端以 ?v=<qa_hash> 請求。
 * - 卡圖 (wsrv.nl 等)：快取優先，以 CORS 取得可正常計算容量的回應，
 *   超過 IMG_CACHE_MAX 張時刪除最早存入的圖片。
 */
const SW_VERSION = "ua-sw-v13";
const SHELL_CACHE = "ua-shell-v13";
const DATA_CACHE = "ua-data-v1";
const IMG_CACHE = "ua-img-v1";
const KEEP_CACHES = [SHELL_CACHE, DATA_CACHE, IMG_CACHE];

const IMG_CACHE_MAX = 1500;            // 約 50–80MB（wsrv 360px webp 每張約 30–50KB）
const NAV_TIMEOUT_MS = 4000;           // 網頁本體等待網路的上限
const VERSION_TIMEOUT_MS = 3000;       // version.json 等待網路的上限
const DATA_TIMEOUT_MS = 10000;         // 已有舊卡表時，等待新卡表下載的上限
const DATA_VERSION_HEADER = "X-UA-Data-Version";

const SHELL_ASSETS = [
  "./",
  "./index.html",
  "./manifest.json",
  "./color.png",
  "./special.png",
  "./final.png",
  "./icons/icon-192.png",
  "./icons/icon-512.png",
  "./icons/apple-touch-icon.png",
];

const SCOPE_PATH = new URL(self.registration.scope).pathname; // 例如 /UA-CardDatabase/
const DATA_FILES = new Set(["cards.json", "output/cards.json", "cards_2.json", "qa.json"]);
const VERSION_FILES = new Set(["version.json", "output/version.json"]);
const IMAGE_HOSTS = new Set(["wsrv.nl", "images.weserv.nl", "www.unionarena-tcg.com", "unionarena-tcg.com"]);

self.addEventListener("install", (event) => {
  event.waitUntil(
    (async () => {
      const cache = await caches.open(SHELL_CACHE);
      // 個別加入，單一檔案失敗不影響其他檔案
      await Promise.all(
        SHELL_ASSETS.map(async (url) => {
          try {
            const res = await fetch(url, { cache: "no-cache" });
            if (res.ok) await cache.put(shellKey(new URL(url, self.registration.scope)), res);
          } catch (_) {}
        })
      );
      await self.skipWaiting();
    })()
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    (async () => {
      const names = await caches.keys();
      await Promise.all(names.filter((n) => n.startsWith("ua-") && !KEEP_CACHES.includes(n)).map((n) => caches.delete(n)));
      await self.clients.claim();
      // 第一次安裝時頁面的 cards.json 請求不會經過 SW，這裡補存一份，確保之後能離線開啟
      warmDataCache().then(warmQaCache).catch(() => {});
    })()
  );
});

self.addEventListener("message", (event) => {
  const msg = event.data || {};
  if (msg.type === "WARM_DATA") {
    event.waitUntil(warmDataCache(msg.dbVersion).then(warmQaCache).catch(() => {}));
  } else if (msg.type === "SKIP_WAITING") {
    self.skipWaiting();
  }
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);

  if (url.origin === self.location.origin && url.pathname.startsWith(SCOPE_PATH)) {
    const rel = url.pathname.slice(SCOPE_PATH.length);
    if (req.mode === "navigate" || rel === "" || rel === "index.html") {
      event.respondWith(handleNavigation(req, url));
      return;
    }
    if (VERSION_FILES.has(rel)) {
      event.respondWith(handleVersion(req, url));
      return;
    }
    if (DATA_FILES.has(rel)) {
      event.respondWith(handleData(req, url));
      return;
    }
    if (rel === "sw.js") return;
    event.respondWith(handleStatic(req, url));
    return;
  }

  if (IMAGE_HOSTS.has(url.hostname)) {
    event.respondWith(handleImage(req));
  }
});

// ---------- 網頁本體 ----------
function shellKey(url) {
  const rel = url.pathname.slice(SCOPE_PATH.length);
  const path = rel === "" ? "index.html" : rel;
  return new URL(path, self.registration.scope).toString();
}

async function handleNavigation(req, url) {
  const cache = await caches.open(SHELL_CACHE);
  const key = shellKey(url);
  const network = fetch(req, { cache: "no-cache" })
    .then(async (res) => {
      if (res.ok && res.type === "basic") await cache.put(key, res.clone());
      return res;
    });
  try {
    return await withTimeout(network, NAV_TIMEOUT_MS);
  } catch (_) {
    const cached = await cache.match(key);
    if (cached) {
      network.catch(() => {}); // 網路稍後回來時仍會在背景更新快取
      return cached;
    }
    return network.catch(() => new Response("<h1>目前離線，且尚未有快取的網頁。</h1>", {
      status: 503,
      headers: { "Content-Type": "text/html; charset=utf-8" },
    }));
  }
}

// ---------- 其它同源靜態檔（manifest、圖示、三張觸發圖示等） ----------
async function handleStatic(req, url) {
  const cache = await caches.open(SHELL_CACHE);
  const key = url.origin + url.pathname;
  const cached = await cache.match(key);
  const network = fetch(req)
    .then(async (res) => {
      if (res.ok && res.type === "basic") await cache.put(key, res.clone());
      return res;
    });
  if (cached) {
    network.catch(() => {});
    return cached;
  }
  return network;
}

// ---------- version.json ----------
async function handleVersion(req, url) {
  const cache = await caches.open(DATA_CACHE);
  const key = url.origin + url.pathname;
  const network = fetch(url.origin + url.pathname, { cache: "no-store" })
    .then(async (res) => {
      if (res.ok) await cache.put(key, res.clone());
      return res;
    });
  try {
    return await withTimeout(network, VERSION_TIMEOUT_MS);
  } catch (_) {
    network.catch(() => {});
    const cached = await cache.match(key);
    if (cached) return cached;
    return new Response("offline", { status: 503 });
  }
}

// ---------- cards.json ----------
async function handleData(req, url) {
  const cache = await caches.open(DATA_CACHE);
  const key = url.origin + url.pathname;
  const wanted = url.searchParams.get("v") || "";
  const cached = await cache.match(key);

  // 前端指定的 db_version 與快取一致：直接用快取，不再下載
  if (cached && wanted && cached.headers.get(DATA_VERSION_HEADER) === wanted) {
    return cached;
  }

  const network = fetch(url.origin + url.pathname, { cache: "no-store" }).then(async (res) => {
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    // 沒有指定版本（?t=）時，以最新 version.json 的 db_version 標記
    const tag = wanted || (await latestDbVersion()) || "";
    await cache.put(key, await tagResponse(res.clone(), tag));
    return res;
  });
  if (!cached) return network;
  try {
    // 已有舊卡表時，網路太慢（收訊不良）就先用舊的，新版在背景下載完成後下次開啟生效
    return await withTimeout(network, DATA_TIMEOUT_MS);
  } catch (_) {
    network.catch(() => {});
    return cached; // 斷網或逾時：回傳最後一份卡表
  }
}

async function tagResponse(res, tag) {
  const headers = new Headers(res.headers);
  headers.set(DATA_VERSION_HEADER, tag);
  headers.delete("Content-Encoding");
  headers.delete("Content-Length");
  return new Response(await res.blob(), { status: res.status, statusText: res.statusText, headers });
}

async function latestDbVersion() {
  const cache = await caches.open(DATA_CACHE);
  for (const f of VERSION_FILES) {
    const res = await cache.match(new URL(f, self.registration.scope).toString());
    if (!res) continue;
    try {
      const info = await res.json();
      const v = String(info.db_version || info.hash || info.version || "").trim();
      if (v) return v;
    } catch (_) {}
  }
  return "";
}

// 確保卡表已存入快取（第一次安裝、或前端回報新版本時）
async function warmDataCache(dbVersion) {
  const scope = self.registration.scope;
  let v = dbVersion || "";
  if (!v) {
    try {
      const res = await fetch(new URL("version.json", scope), { cache: "no-store" });
      if (res.ok) {
        const cache = await caches.open(DATA_CACHE);
        await cache.put(new URL("version.json", scope).toString(), res.clone());
        const info = await res.json();
        v = String(info.db_version || info.hash || info.version || "").trim();
      }
    } catch (_) {}
  }
  const cache = await caches.open(DATA_CACHE);
  const key = new URL("cards.json", scope).toString();
  const cached = await cache.match(key);
  if (cached && (!v || cached.headers.get(DATA_VERSION_HEADER) === v)) return;
  const res = await fetch(key, { cache: "no-store" });
  if (res.ok) await cache.put(key, await tagResponse(res, v));
}

// 判例 qa.json 也先存一份，離線時打開卡片詳情仍看得到判例
async function warmQaCache() {
  const scope = self.registration.scope;
  const cache = await caches.open(DATA_CACHE);
  let qv = "";
  const verRes = await cache.match(new URL("version.json", scope).toString());
  if (verRes) {
    try { qv = String((await verRes.json()).qa_hash || "").trim(); } catch (_) {}
  }
  if (!qv) return; // 舊版 version.json 沒有 qa_hash：等前端第一次開詳情時再存
  const key = new URL("qa.json", scope).toString();
  const cached = await cache.match(key);
  if (cached && cached.headers.get(DATA_VERSION_HEADER) === qv) return;
  const res = await fetch(key, { cache: "no-store" });
  if (res.ok) await cache.put(key, await tagResponse(res, qv));
}

// ---------- 卡圖 ----------
let trimTimer = null;

async function handleImage(req) {
  const cache = await caches.open(IMG_CACHE);
  const cached = await cache.match(req.url);
  if (cached) return cached;

  let res;
  try {
    // 以 CORS 取圖：可得到一般回應（不會被當成 opaque 而灌大容量計算）
    res = await fetch(req.url, { mode: "cors", credentials: "omit" });
  } catch (_) {
    res = null;
  }
  if (res && res.ok) {
    await cache.put(req.url, res.clone());
    scheduleTrim();
    return res;
  }
  // 來源不支援 CORS 或暫時失敗：照原請求取得，但不存入快取（opaque 回應在部分瀏覽器會被計為數 MB）
  return fetch(req);
}

function scheduleTrim() {
  if (trimTimer) return;
  trimTimer = setTimeout(async () => {
    trimTimer = null;
    try {
      const cache = await caches.open(IMG_CACHE);
      const keys = await cache.keys();
      const excess = keys.length - IMG_CACHE_MAX;
      for (let i = 0; i < excess; i++) await cache.delete(keys[i]);
    } catch (_) {}
  }, 5000);
}

function withTimeout(promise, ms) {
  return new Promise((resolve, reject) => {
    const t = setTimeout(() => reject(new Error("timeout")), ms);
    promise.then(
      (v) => { clearTimeout(t); resolve(v); },
      (e) => { clearTimeout(t); reject(e); }
    );
  });
}
