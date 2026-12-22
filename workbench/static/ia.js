/* 首頁放什麼（homeModel：最近做過的 App 和裝置、出狀況的裝置，什麼都沒做過就是起手的幾件事），和裝置畫面頁的資訊架構：裝置分區、Live／模擬、主機服務卡的白話、能力的合併。全是純函式（沒有 DOM），瀏覽器和 tests/test_workbench_ia.py 跑同一份。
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

// ------------------------------------------------------------------ how large a screen is drawn
/* One rule for every picture of a device screen. The screens of one group (a page, a list) share one scale, so 800 dots are always as wide as 800 dots next to them, upright or lying.
   The scale is the largest at which every screen of the group fits its own space, and never more than `cap` CSS pixels per dot (larger shows nothing more).
   A small screen beside a large one would become a stamp: its long side is at least `floor` CSS pixels, as far as its own space and `cap` allow.
   `dpr` device pixels per CSS pixel: a scale close to a whole number of device pixels is taken down to it (sharp dots); any other one is drawn smooth, never with dots of uneven size.
   items: [{w, h, availW, availH}] -> [{w, h, sharp}] in CSS pixels. */
const SNAP = .85;
function fitScreens(items, { cap = 1, floor = 160, dpr = 1 } = {}) {
  const own = items.map(i => Math.max(0, Math.min(cap, i.availW / i.w, i.availH / i.h)));
  const shared = Math.min(...own.filter(k => k > 0), cap);
  return items.map((i, n) => {
    let k = Math.min(own[n], Math.max(shared, floor / Math.max(i.w, i.h)));
    const dots = Math.floor(k * dpr + 1e-6);
    const sharp = dots >= 1 && dots / dpr >= k * SNAP;
    if (sharp) k = dots / dpr;
    return { w: Math.round(i.w * k * 100) / 100, h: Math.round(i.h * k * 100) / 100, sharp };
  });
}

// ------------------------------------------------------------------ 首頁
const RECENT = 9, LOST_S = 86400, LOW_BATTERY = 15;
function dur(sec) {
  if (sec < 5400) return T('dev.dur.min', { n: Math.max(1, Math.round(sec / 60)) });
  if (sec < 172800) return T('dev.dur.hour', { n: Math.round(sec / 3600) });
  return T('dev.dur.day', { n: Math.round(sec / 86400) });
}
/* 這台裝置要不要人處理：回一句原因，不用就 null。只看已加入的實體裝置（模擬的、還沒加入的不算）；會睡的看 Hub 判定的失聯，其他的一天沒連線才算（關著一下子不算）。 */
function troubleOf(d, now) {
  if (d.kind !== 'device') return null;
  const gone = !d.online && (d.sleepy ? d.link === 'lost' : d.last_seen_at != null && now - d.last_seen_at > LOST_S);
  if (gone) return d.last_seen_at != null ? T('home.trouble.gone', { dur: dur(now - d.last_seen_at) }) : T('dev.state.lost');
  if (d.battery && d.battery.value != null && d.battery.value <= LOW_BATTERY) return T('home.trouble.battery', { n: Math.round(d.battery.value) });
  return null;
}
function trouble(devices, now) {
  const bad = (devices || []).map(d => [d, troubleOf(d, now)]).filter(([, why]) => why);
  if (!bad.length) return null;
  const names = bad.map(([d, why]) => T('home.trouble.item', { name: d.label || d.name, why })).join(T('sep'));
  return { text: T(bad.length === 1 ? 'home.trouble.one' : 'home.trouble.many', { n: bad.length, names }), href: bad.length === 1 ? '#/node/' + encodeURIComponent(bad[0][0].name) : '#/devices' };
}
/* What was done lately, newest first, one entry per app and per device. Everything is a record the platform keeps anyway:
     projects     the user's apps (vibe/engine.py summary): the last sentence, the newest commit
     deployments  the Hub's installs, with their history
     devices      the Hub's devices: `last_op`, the last thing the workbench or `weave` did to one (hub/opslog.py)
   An operation that names an app belongs to that app; what is done on a device that an app is tried on belongs to that app too. */
const APP_OPS = { 'hub.apps.install': 'recent.installed', 'hub.apps.rollback': 'recent.rolled_back', 'hub.deploy.stop': 'recent.stopped' };
const DEVICE_OPS = { 'hub.apps.remove': 'recent.removed', 'display.scene.show': 'recent.shown', 'hub.devices.rename': 'recent.renamed', 'hub.devices.pair': 'recent.added', 'hub.deploy.register_node': 'recent.added', 'sys.firmware.restart': 'recent.rebooted' };
function recentItems({ projects = [], deployments = [], available = [], devices = [] }) {
  const rows = new Map(), done = new Map();
  for (const r of [...available, ...deployments]) rows.set(r.app || r.id, r);
  const mine = new Map(projects.map(p => [p.name, p]));
  const name = id => { const d = devices.find(x => x.name === id); return (d && d.label) || id; };
  const add = (kind, id, at, what) => { const k = kind + ':' + id, old = done.get(k); if (at && (!old || at > old.at)) done.set(k, { kind, id, at, what }); };
  for (const p of projects) {
    if (p.edited) add('app', p.name, p.edited.at, T('recent.changed', { text: p.edited.text }));
    if (p.updated) add('app', p.name, p.updated, p.sentence ? T('recent.said', { text: p.sentence }) : p.summary);
  }
  for (const d of deployments) {
    const last = (d.history || []).find(x => x.action === 'deploy' || x.action === 'rollback');
    if (last) add('app', d.app, last.at, T(last.action === 'deploy' ? 'recent.installed' : 'recent.rolled_back', { names: (last.targets || []).map(name).join(T('sep')) }));
  }
  for (const d of devices) {
    const op = d.last_op, key = op && op.cap + '.' + op.method;
    if (!op) continue;
    if (d.owner) add('app', d.owner, op.at, T('recent.tried', { name: name(d.source || d.name) }));
    else if (op.app && APP_OPS[key]) add('app', op.app, op.at, T(APP_OPS[key], { names: name(d.name) }));
    else if (d.added && hasScreen(d) && !(op.app && op.cap === 'hub.deploy' && key !== 'hub.deploy.register_node')) {
      const row = rows.get(op.app) || mine.get(op.app);
      add('device', d.name, op.at, T(DEVICE_OPS[key] || 'recent.operated', { app: (row && row.title) || op.app || '' }));
    }
  }
  return [...done.values()].sort((a, b) => b.at - a.at).map(x => {
    if (x.kind === 'device') return { ...x, title: name(x.id), href: '#/node/' + encodeURIComponent(x.id) };
    const p = mine.get(x.id), row = p || rows.get(x.id) || {};
    return { ...x, title: row.title || x.id, mark: row.mark || x.id[0].toUpperCase(), icon: row.icon || null, summary: row.summary || '', thumbs: (p && p.thumbs) || [], status: p ? p.status : null, queued: p ? p.queued : 0,
      href: '#/make/' + encodeURIComponent(x.id) };
  });
}
/* 首頁要畫的全部：最近做過的在最上面，出狀況的裝置一行。什麼都沒做過（而且真的讀到了：ready）就給起手的幾件事。devices：hub.devices 的清單；now：epoch 秒。 */
function homeModel({ projects, deployments, available, devices, now, ready = true }) {
  const recent = recentItems({ projects, deployments, available, devices });
  const start = !recent.length && ready ? [['cpu', 'home.start.device', '#/devices/add'], ['grid', 'home.start.apps', '#/apps']].map(([icon, key, href]) => ({ icon, title: T(key), text: T(key + '_text'), href })) : null;
  return { recent: recent.slice(0, RECENT), start, trouble: trouble(devices, now) };
}

/* The App page: apps by what can be done with them (installed on devices / in development / not installed yet), the ones that need care first, then by title.
   tone: how the state is painted. on = running, warn = on its way, idle = nothing is wrong and it waits, bad = needs somebody, off = not running on purpose. */
const APP_TONE = { running: 'on', applying: 'warn', waiting_wake: 'idle', faulted: 'bad', not_running: 'bad', stopped: 'off', waiting: 'warn', failed: 'bad', not_installed: 'off', no_version: 'off' };
const TONE_ORDER = ['bad', 'warn', 'on', 'idle', 'off'];
function appGroups({ deployments = [], available = [], apps = [] }) {
  // an app in development that runs, but whose last error is newer than its start (a refused picture), needs somebody as much as one that failed
  const broken = row => !!row.last_error && !(row.since != null && row.last_error.t < row.since);
  const item = (group, row, id, state, nodes) => ({ group, id, state, tone: group === 'dev' && state === 'running' && broken(row) ? 'bad' : APP_TONE[state] || 'off', title: row.title || id, mark: row.mark || id[0].toUpperCase(), icon: row.icon || null, summary: row.summary || '',
    source: row.source || null, nodes: [...new Set(nodes)], row });
  const rank = x => TONE_ORDER.indexOf(x.tone);
  const group = (key, items) => ({ key, items: items.sort((a, b) => rank(a) - rank(b) || a.title.localeCompare(b.title) || a.id.localeCompare(b.id)), bad: items.filter(x => x.tone === 'bad').length });
  return [
    group('installed', deployments.map(d => item('installed', d, d.app, d.state, d.targets.map(t => t.node)))),
    group('dev', apps.map(a => item('dev', a, a.id, a.state, a.needs.flatMap(n => n.bound.map(b => b.split('/')[0]))))),
    group('available', available.map(a => item('available', a, a.id, a.version ? 'not_installed' : 'no_version', []))),
  ].filter(g => g.items.length);
}

const IA = { homeModel, recentItems, appGroups, fitScreens, SECTIONS, hasScreen, classify, sections, venue, serviceInfo, drawing, summarizeCaps };
if (typeof module !== 'undefined' && module.exports) module.exports = IA;
else root.IA = IA;
})(typeof window !== 'undefined' ? window : globalThis);
