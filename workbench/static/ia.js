/* 首頁的資訊架構：裝置分區、Live／模擬、主機服務卡的白話、能力的合併。全是純函式（沒有 DOM），瀏覽器和 tests/test_workbench_ia.py 跑同一份。
   分類只看裝置資料（有沒有螢幕、mode、種類），不認名字。字從 I18N（i18n.js）來；沒有 I18N 時（單元測試沒載語言檔）就回字的代碼。 */
(function (root) {
'use strict';

const I = () => root.I18N || (typeof require !== 'undefined' ? require('./i18n.js') : { t: k => k, kind: k => k });
const T = (k, p) => I().t(k, p);

const SECTIONS = [['real', 'home.sec.physical'], ['sim', 'home.sec.simulated'], ['pending', 'home.sec.pending'], ['service', 'home.sec.service']];

/* 有螢幕：screens 非空，或能力清單裡有 display.scene（睡著／離線的實體裝置只剩能力清單）。 */
function hasScreen(n) {
  return (n.screens || []).length > 0 || (n.caps || []).some(c => c.kind === 'display.scene');
}
/* real＝實體裝置；sim＝模擬裝置（含 Linux 版 C 節點：不是實體）；pending＝Live Hub 看到、但還沒加入的裝置；service＝沒有螢幕的主機服務 */
function classify(n) {
  if (!hasScreen(n)) return 'service';
  const kind = (n.deploy && n.deploy.kind) || n.kind;
  if (n.mode !== 'sim' && kind === 'unknown') return 'pending';
  return n.mode === 'sim' ? 'sim' : 'real';
}
/* 只回有裝置的區；區內順序照原本的順序。 */
function sections(nodes) {
  const by = { real: [], sim: [], pending: [], service: [] };
  for (const n of nodes || []) by[classify(n)].push(n);
  return SECTIONS.filter(([k]) => by[k].length).map(([k, key]) => { const title = T(key); return { key: k, title, label: title + ' (' + by[k].length + ')', nodes: by[k] }; });
}

/* 目前接的是哪邊：Live Hub（有 hub.deploy）＝Live，其他（自己起的、或接上現有的模擬 Hub）＝Simulated。 */
function venue(hub) {
  hub = hub || {};
  const key = hub.deploy ? 'live' : 'sim';
  return { key, label: T('venue.' + key) };
}

/* 主機服務（沒有螢幕）：它提供什麼、現在能不能用。 */
function serviceInfo(n) {
  const names = (n.caps || []).filter(c => c.kind !== 'sim.control').map(c => I().kind(c.kind));
  return {
    provides: [...new Set(names)].join(T('sep')) || T('home.no_caps'),
    status: n.online ? T('state.online') : T('home.service_offline'),
  };
}

/* 「哪個 App 正在用哪塊螢幕」只有這一句式：裝置卡寫 App 名、App 頁寫裝置名。 */
function drawing(names) {
  return T('home.drawing', { names: names.join(T('sep')) });
}

/* 能力清單合併成人看得懂的幾項：同種的合成「3 個按鈕」，溫度計＋濕度計合成一項；內部 id 放在 ids（滑過或詳細頁才顯示）。
   隱藏診斷用的（sim.control、sys.log）。回傳 [{key, label, count, ids, kinds}]。 */
const HIDDEN = new Set(['sim.control', 'sys.log']);
function summarizeCaps(caps) {
  const groups = new Map();
  for (const c of caps || []) {
    if (HIDDEN.has(c.kind)) continue;
    const g = groups.get(c.kind) || { kind: c.kind, ids: [] };
    g.ids.push(c.id);
    groups.set(c.kind, g);
  }
  const out = [];
  const th = ['sense.temperature', 'sense.humidity'];
  const merged = th.every(k => groups.has(k));
  for (const [kind, g] of groups) {
    if (merged && kind === 'sense.humidity') continue;
    if (merged && kind === 'sense.temperature') {
      out.push({ key: 'temp_humidity', label: T('cap.temp_humidity'), count: 1, ids: [...g.ids, ...groups.get('sense.humidity').ids], kinds: th });
      continue;
    }
    const n = g.ids.length;
    out.push({ key: kind, label: n > 1 && I().has('kind.' + kind + '.n') ? T('kind.' + kind + '.n', { n }) : I().kind(kind), count: n, ids: g.ids, kinds: [kind] });
  }
  return out;
}

const IA = { SECTIONS, hasScreen, classify, sections, venue, serviceInfo, drawing, summarizeCaps };
if (typeof module !== 'undefined' && module.exports) module.exports = IA;
else root.IA = IA;
})(typeof window !== 'undefined' ? window : globalThis);
