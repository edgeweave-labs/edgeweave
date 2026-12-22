/* 「裝置」頁：我的裝置、還沒加入的裝置、最近移除的裝置；單一裝置頁的改名、移除、基本資料。
   資料來自 Live Hub 的 hub.devices（工作台轉成 /api/devices、/api/device/…）；接的不是 Live Hub 時退回工作台自己看到的裝置，
   只能看、不能改名或移除。所有字都經過 T()（語言檔 i18n/<語言>/ui.json、dev.json）。 */
(() => {
'use strict';
const E = () => window.EW;
Object.assign(window.ICONS = window.ICONS || {}, {
  pencil: '<path d="M21.174 6.812a1 1 0 0 0-3.986-3.987L3.842 16.174a2 2 0 0 0-.5.83l-1.321 4.352a.5.5 0 0 0 .623.622l4.353-1.32a2 2 0 0 0 .83-.497z"/><path d="m15 5 4 4"/>',
  battery: '<rect width="16" height="10" x="2" y="7" rx="2" ry="2"/><line x1="22" x2="22" y1="11" y2="13"/>',
});

const store = () => E().store;
const hubOn = () => !!(store().devices && store().devices.enabled);
const retention = () => (store().devices && store().devices.retention_days) || 30;
const kindOfNode = n => (n.deploy && n.deploy.kind) || n.kind || (n.mode === 'sim' ? 'sim' : 'device');

// ------------------------------------------------------------------ 資料：把 Hub 的清單和工作台的畫面資料合成一列一台裝置
function dur(sec) {
  sec = Math.max(0, Math.floor(sec));
  if (sec < 90) return T('dev.dur.sec', { n: Math.max(1, sec) });
  if (sec < 5400) return T('dev.dur.min', { n: Math.round(sec / 60) });
  if (sec < 172800) return T('dev.dur.hour', { n: Math.round(sec / 3600) });
  return T('dev.dur.day', { n: Math.round(sec / 86400) });
}
const hhmm = ts => { const t = new Date(ts * 1000); return String(t.getHours()).padStart(2, '0') + ':' + String(t.getMinutes()).padStart(2, '0'); };

/* 一句話的狀態：線上／睡眠中（下次醒來）／離線（多久） */
function stateText(r) {
  const now = E().nowS();
  if (r.online) return T('dev.state.online');
  if (r.sleepy) {
    if (r.link === 'lost') return T('dev.state.lost');
    if (r.link === 'overdue') return r.next_wake_at ? T('dev.state.overdue', { time: hhmm(r.next_wake_at) }) : T('dev.state.lost');
    return r.next_wake_at ? T('dev.state.asleep', { time: hhmm(r.next_wake_at) }) : T('dev.state.asleep_unknown');
  }
  return r.last_seen_at ? T('dev.state.offline_for', { dur: dur(now - r.last_seen_at) }) : T('dev.state.offline');
}
/* Hub 沒有接受的宣告（hub/refusals.py）：沒接受什麼、哪一邊要更新；和 cli/mydevices.py refused_text 同一組句子 */
function refusedText(x) {
  const which = (update, kinds = []) => T('dev.refused.' + (x.declared == null ? 'unreadable' : update), { declared: x.declared, hub: x.hub, kinds: kinds.join(T('sep')) });
  if (x.what !== 'caps') return T('dev.refused.whole') + ' ' + which(x.update);
  return [...new Set(x.caps.map(c => c.update))].map(up => {      // 依「哪一邊要改」分組：不認得的種類不是韌體的錯誤，旁邊有真的錯誤時也一樣
    const cs = x.caps.filter(c => c.update === up);
    return T('dev.refused.caps', { list: cs.map(c => c.id).join(T('sep')) }) + ' ' + which(up, [...new Set(cs.map(c => c.kind))]);
  }).join('\n');
}
const refusedWhy = x => (x.what === 'caps' ? x.caps.map(c => c.id + ': ' + c.reason) : [x.reason]).map(reason => T('dev.refused.reason', { reason }));
function refusedNote(x) {
  const { h, icon } = E();
  return h('div', { class: 'dv-refused' }, h('span', { class: 'pill bad' }, icon('warn'), T('dev.refused.badge')), h('span', {}, refusedText(x)),
    refusedWhy(x).map(t => h('span', { class: 'why' }, t)));
}
/* 單一裝置頁：Hub 從來沒有接受過的裝置沒有畫面和能力可以看，只有名字、時間和原因 */
function refusedCard(dev) {
  const { h, agoEl } = E();
  return h('div', { class: 'card panel', style: { marginTop: '16px' } }, h('h2', {}, dev.label || dev.name), h('div', { class: 'muted' }, agoEl(dev.refused.at)), refusedNote(dev.refused));
}
const dotClass = r => r.online ? 'on' : (r.sleepy && (r.link === 'sleeping') ? 'warn' : r.link === 'overdue' || r.link === 'lost' ? 'bad' : '');

function batteryOf(n) {
  const s = n && n.sensors ? n.sensors.find(x => x.kind === 'sense.battery') : null;
  return s && s.value != null ? { value: s.value } : null;
}
/* 一台裝置的一列資料 */
function rowOf(dev, n) {
  const node = n || null;
  const caps = dev ? dev.caps : (node ? node.caps : []);
  const hasScreen = caps.some(c => c.kind === 'display.scene');
  const kind = dev ? dev.kind : kindOfNode(node);
  const refused = dev ? dev.refused || null : null;
  const cls = refused && !dev.added && !caps.length ? 'refused' : !hasScreen ? 'service' : kind === 'unknown' ? 'pending' : kind === 'device' ? 'physical' : 'simulated';
  return {
    name: dev ? dev.name : node.name, label: dev ? dev.label : null,
    model: node ? node.board_name : (dev ? dev.board : ''), boardId: dev ? dev.board : (node ? node.board : ''),
    kind, cls, added: dev ? dev.added : true, caps,
    online: dev ? dev.online : node.online, sleepy: dev ? dev.sleepy : false, asleep: dev ? dev.asleep : false, link: dev ? dev.link : (node.online ? 'online' : 'offline'),
    last_seen_at: dev ? dev.last_seen_at : null, next_wake_at: dev ? dev.next_wake_at : null,
    battery: (dev && dev.battery) || batteryOf(node), firmware: dev ? dev.firmware : null,
    apps: dev ? dev.apps : [], removable: dev ? dev.removable : false, why_not: dev ? dev.why_not : [], refused, live: !!dev,
  };
}
function allRows() {
  const byName = new Map(store().nodes.map(n => [n.name, n]));
  if (hubOn()) {
    return store().devices.devices.filter(d => !d.owner).map(d => rowOf(d, byName.get(d.name)));       // a trial device is an app's, not a device of yours
  }
  return store().nodes.map(n => rowOf(null, n));
}
const find = name => (hubOn() ? store().devices.devices.find(d => d.name === name) || null : null);
const shown = r => r.label || r.name;

// ------------------------------------------------------------------ 動作：改名、移除、復原
function whyText(dev) {
  const apps = (dev.apps || []).map(a => E().appName(a.app)).join(T('sep'));
  return (dev.why_not || []).map(w => T('dev.err.' + w, { apps })).join(' ');
}
function renameDialog(dev) {
  const { h, icon, modal, api, act, toast } = E();
  const input = h('input', { type: 'text', value: dev.label || dev.name, maxlength: 40, style: { width: '100%' }, 'aria-label': T('devices.rename_aria') });
  const save = h('button', { class: 'btn primary' }, icon('check'), T('common.save'));
  const box = modal(T('devices.rename_title', { name: dev.name }), h('div', {},
    h('p', { class: 'muted', style: { margin: '0 0 10px', fontSize: '13.5px' } }, T('devices.rename_hint')), input),
    h('div', { style: { marginTop: '16px', display: 'flex', justifyContent: 'flex-end', gap: '8px' } }, h('button', { class: 'btn', onclick: () => box.remove() }, T('common.cancel')), save));
  const go = async () => {
    save.disabled = true;
    const r = await act(() => api('/api/device/rename', { node: dev.name, name: input.value }));
    if (r) { box.remove(); toast(T(input.value.trim() && input.value.trim() !== dev.name ? 'devices.renamed' : 'devices.renamed_reset', { name: dev.name, label: input.value.trim() })); } else save.disabled = false;
  };
  save.addEventListener('click', go);
  input.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.isComposing) go(); });
  setTimeout(() => { input.focus(); input.select(); }, 0);
}
function confirmRemove(dev) {
  const { h, icon, modal, api, act, toast } = E();
  const name = dev.label || dev.name;
  const go = h('button', { class: 'btn danger' }, icon('trash'), T('devices.remove'));
  const box = modal(T('devices.remove_title', { name }), h('div', {},
    h('p', { style: { margin: '0 0 8px' } }, T('devices.remove_text', { days: retention() })),
    h('p', { class: 'muted', style: { margin: 0, fontSize: '13.5px' } }, T('devices.remove_undo', { id: dev.name }))),
    h('div', { style: { marginTop: '16px', display: 'flex', justifyContent: 'flex-end', gap: '8px' } }, h('button', { class: 'btn', onclick: () => box.remove() }, T('common.cancel')), go));
  go.addEventListener('click', async () => {
    go.disabled = true;
    const r = await act(() => E().api('/api/device/remove', { node: dev.name }));
    if (r) {
      box.remove();
      toast(T('devices.removed', { name, days: retention() }));
      if (location.hash.startsWith('#/node/')) location.hash = '#/devices';
    } else go.disabled = false;
  });
}
function restore(x) {
  const { api, act, toast } = E();
  return act(() => api('/api/device/restore', { node: x.name })).then(r => { if (r) toast(T('devices.restored', { name: x.label || x.name })); });
}
/* 「加入」：打開加入裝置的三個步驟（add.js）；Hub 已經看到的裝置帶著它的 id，型號和連接方式就不用再選 */
const addGuide = r => { location.hash = '#/devices/add' + (r ? '/' + encodeURIComponent(r.name) : ''); };

// ------------------------------------------------------------------ 單一裝置頁用的：標題列按鈕、基本資料卡
function headerActions(n, dev) {
  const { h, icon } = E();
  const launcher = (n.caps || []).some(c => c.kind === 'sys.launcher') ? [h('a', { class: 'btn small', href: '#/devices/launcher/' + encodeURIComponent(n.name) }, icon('grid'), T('launch.link_device'))] : [];
  if (!dev) return launcher;
  const off = !dev.removable;
  return [...launcher, h('button', { class: 'btn small', onclick: () => renameDialog(dev) }, icon('pencil'), T('devices.rename')),
    h('button', { class: 'btn small danger', disabled: off, title: off ? whyText(dev) : T('devices.remove'), onclick: () => confirmRemove(dev) }, icon('trash'), T('devices.remove'))];
}
function appChip(a) {
  const { h } = E();
  const v = a.app_version ? ' v' + String(a.app_version).replace(/^v/i, '') : '';
  return h('a', { class: 'chip app', href: '#/make/' + encodeURIComponent(a.app), title: window.Deploy ? window.Deploy.verLabel(a) : '' }, window.AppIcon.byId(a.app, null, 'small'), E().appName(a.app) + v);
}
function factsCard(n, dev) {
  const { h, icon, agoEl } = E();
  const r = rowOf(dev, n);
  const rows = [
    [T('dev.col.model'), r.model || r.boardId],
    [T('dev.col.state'), h('span', {}, h('span', { class: 'dot ' + dotClass(r) }), ' ' + stateText(r), r.added ? null : h('span', { class: 'pill warn', style: { marginLeft: '8px' } }, T('pill.not_added')))],
    [T('dev.col.battery'), r.battery ? r.battery.value + '%' : '—'],
    [T('dev.col.firmware'), r.firmware ? r.firmware.version : '—'],
    [T('dev.col.apps'), r.apps.length ? h('span', { class: 'chips' }, r.apps.map(appChip)) : h('span', { class: 'muted' }, T('node.no_apps'))],
    r.last_seen_at && !r.online ? [T('devices.last_seen'), agoEl(r.last_seen_at)] : null,
    [T('devices.id'), h('span', { class: 'mono' }, r.name)],
  ].filter(Boolean);
  const card = h('div', { class: 'card panel' }, h('h2', {}, T('devices.about')),
    h('div', { class: 'speclist' }, rows.map(([k, v]) => h('div', { class: 'it' }, h('div', { class: 'k' }, k), h('div', {}, v)))));
  if (r.refused) card.append(refusedNote(r.refused));
  if (dev && !dev.removable) card.append(h('div', { class: 'hint', style: { marginTop: '10px' } }, icon('info'), T('devices.cannot_remove', { why: whyText(dev) })));
  if (!dev) card.append(h('div', { class: 'hint', style: { marginTop: '10px' } }, icon('info'), T('devices.sim_hub_note')));
  return h('div', { style: { marginBottom: '16px' } }, card, debugPanel(n, dev));
}

/* 除錯模式面板（規格 kb 規格/EdgeWeave-裝置除錯模式 階段 2）：狀態與開關走 /api/device/debug，
   畫面用工作台已存的最後一帧（/api/screen/<node>/<cap>.png，睡著時就是上次讀到的），
   log 讀 Hub 收存的 flash 段（/api/device/debug-log）。按了才讀，不輪詢。 */
function debugPanel(n, dev) {
  const { h, icon, api, act, toast } = E();
  const r = rowOf(dev, n);
  const cap = (r.caps || []).find(c => c.kind === 'sys.debug');
  const screenCap = (r.caps || []).find(c => c.kind === 'display.scene' && !(n.screens || []).some(s => s.cap === c.id && s.readable === false));
  const name = r.name;
  const st = h('div', { class: 'muted' }, '…');
  const by = h('div', { class: 'muted', style: { fontSize: '12.5px' } });
  const onBtn = h('button', { class: 'btn small primary' }, T('devices.debug_on'));
  const offBtn = h('button', { class: 'btn small' }, T('devices.debug_off'));
  const img = screenCap ? E().screenPicture('/api/screen/' + encodeURIComponent(name) + '/' + encodeURIComponent(screenCap.id) + '.png', T('devices.debug_screen'), 0, 0, { maxH: 360, group: 'debug' }) : null;
  if (img) img.firstChild.onerror = () => img.remove();
  const logPre = h('pre', { class: 'usb-log debug-log' }, T('devices.debug_log_none'));
  const dl = h('a', { class: 'btn small', href: '#', style: { display: 'none' } }, T('devices.debug_download'));
  const paint = s => {
    if (!s) { st.textContent = T('devices.debug_unsupported'); onBtn.disabled = true; offBtn.disabled = true; return; }
    st.textContent = s.enabled ? (s.on_power ? T('devices.debug_status_on_power') : T('devices.debug_status_on_batt', { n: s.budget_left_min || 0 })) : T('devices.debug_status_off');
    by.textContent = s.by ? T('devices.debug_by', { by: s.by, from: s.from || '?' }) : '';
    onBtn.disabled = !!s.enabled; offBtn.disabled = !s.enabled;
  };
  const load = async () => {
    let r = null;
    try { r = await api('/api/device/debug', { node: name, action: 'status' }); } catch (e) { /* 睡著時讀不到：面板說還讀不到，不彈錯 */ }
    paint(r && r.ok ? r.result : null);
    let l = null;
    try { l = await api('/api/device/debug-log?node=' + encodeURIComponent(name)); } catch (e) { /* 還沒有收存的段落 */ }
    if (l && l.ok && l.lines && l.lines.length) {
      logPre.textContent = l.lines.join('\n');
      const blob = new Blob([l.lines.join('\n') + '\n'], { type: 'text/plain' });
      dl.href = URL.createObjectURL(blob); dl.download = (l.key || 'debug') + '.log'; dl.style.display = '';
    }
  };
  const go = async action => {
    const r = await act(() => api('/api/device/debug', { node: name, action }));
    if (!r) return;
    if (action === 'on') toast(T('devices.debug_status_on_batt', { n: (r.result && r.result.budget_left_min) || 30 }));
    load();
  };
  onBtn.addEventListener('click', () => go('on'));
  offBtn.addEventListener('click', () => go('off'));
  const card = h('div', { class: 'card panel', style: { marginTop: '12px' } },
    h('h2', {}, T('devices.debug_title')),
    h('p', { class: 'muted', style: { margin: '0 0 8px', fontSize: '13px' } }, T('devices.debug_hint')),
    h('div', { style: { display: 'flex', gap: '8px', alignItems: 'center', flexWrap: 'wrap' } },
      h('span', {}, st), onBtn, offBtn),
    by,
    img ? h('div', { style: { marginTop: '10px' } }, h('div', { class: 'muted', style: { fontSize: '12.5px' } }, T('devices.debug_screen')), img) : null,
    h('div', { style: { marginTop: '10px' } },
      h('div', { class: 'muted', style: { fontSize: '12.5px', marginBottom: '4px' } }, T('devices.debug_log')),
      logPre,
      h('div', { style: { marginTop: '6px' } }, dl)));
  if (!cap) { st.textContent = T('devices.debug_unsupported'); onBtn.disabled = true; offBtn.disabled = true; }
  else load();
  return card;
}

// ------------------------------------------------------------------ 頁面：裝置
function row(r) {
  const { h, icon } = E();
  const open = () => { location.hash = '#/node/' + encodeURIComponent(r.name); };
  const dev = r.live ? find(r.name) : null;
  const apps = r.apps.length ? h('span', { class: 'chips' }, r.apps.map(appChip)) : h('span', { class: 'muted' }, '—');
  return h('div', { class: 'dv-row' + (r.online ? '' : ' off') },
    h('div', { class: 'dv-name', role: 'link', tabindex: 0, onclick: open, onkeydown: e => { if (e.key === 'Enter') open(); } },
      h('span', { class: 'dot ' + dotClass(r) }), h('div', {}, h('div', { class: 'title' }, shown(r)), h('div', { class: 'sub' }, r.model || r.boardId))),
    h('div', { class: 'dv-cell dv-state', 'data-label': T('dev.col.state') }, stateText(r)),
    h('div', { class: 'dv-cell', 'data-label': T('dev.col.battery') }, r.battery ? r.battery.value + '%' : '—'),
    h('div', { class: 'dv-cell', 'data-label': T('dev.col.firmware') }, r.firmware ? r.firmware.version : '—'),
    h('div', { class: 'dv-cell dv-apps', 'data-label': T('dev.col.apps') }, apps),
    h('div', { class: 'dv-act' }, r.cls === 'pending'
      ? h('button', { class: 'btn small primary', onclick: () => addGuide(r) }, icon('plus'), T('devices.add'))
      : (dev && dev.removable ? h('button', { class: 'btn small ghost danger', 'aria-label': T('node.remove_aria', { name: shown(r) }), title: T('devices.remove'), onclick: () => confirmRemove(dev) }, icon('trash')) : null)),
    r.refused ? refusedNote(r.refused) : null);
}
function head() {
  const { h } = E();
  return h('div', { class: 'dv-row dv-head' }, h('div', {}, T('dev.col.name')), h('div', {}, T('dev.col.state')), h('div', {}, T('dev.col.battery')),
    h('div', {}, T('dev.col.firmware')), h('div', {}, T('dev.col.apps')), h('div', {}));
}
function section(title, hint, rows, extra) {
  const { h } = E();
  return h('section', { class: 'dev-sec' }, h('h2', { class: 'sec-title' }, title), hint ? h('p', { class: 'muted dv-hint' }, hint) : null,
    h('div', { class: 'card dv-table' }, head(), rows.map(row)), extra || null);
}
/* 從來沒有被接受過的裝置：只知道名字和原因，沒有自己的頁面可以打開 */
function refusedList(rows) {
  const { h, agoEl } = E();
  return h('section', { class: 'dev-sec' }, h('h2', { class: 'sec-title' }, T('dev.refused.title', { n: rows.length })),
    h('p', { class: 'muted dv-hint' }, T('dev.refused.hint')),
    h('div', { class: 'card dv-removed' }, rows.map(r => h('div', { class: 'dv-rem' },
      h('div', {}, h('div', { class: 'title' }, shown(r)), h('div', { class: 'sub' }, agoEl(r.refused.at)), refusedNote(r.refused))))));
}
function removedList() {
  const { h, icon } = E();
  const list = (store().devices && store().devices.removed) || [];
  if (!list.length) return null;
  return h('section', { class: 'dev-sec' }, h('h2', { class: 'sec-title' }, T('devices.removed_title', { n: list.length })),
    h('p', { class: 'muted dv-hint' }, T('devices.removed_hint', { days: retention() })),
    h('div', { class: 'card dv-removed' }, list.map(x => h('div', { class: 'dv-rem' },
      h('div', {}, h('div', { class: 'title' }, x.label || x.name), h('div', { class: 'sub' }, T('devices.restorable_until', { date: E().shortDate(x.restorable_until) }))),
      h('button', { class: 'btn small', onclick: () => restore(x) }, icon('undo'), T('devices.restore'))))));
}

// ------------------------------------------------------------------ USB 紀錄面板（唯讀）：連接、重開機、存檔；純函式在 serial.js
const usb = { lines: [], partial: '', paused: false, sess: null, saved: null, el: null };
function usbPanel() {
  const { h } = E();
  const S = window.Serial;
  const mode = S.panelMode(S.env());
  const root = h('section', { class: 'card usb-panel' });
  const log = h('pre', { class: 'usb-log' });
  const facts = h('div', { class: 'usb-facts' });
  const crash = h('pre', { class: 'usb-crash' });
  const decoded = h('div', { class: 'usb-decode usb-decoded' });
  const decodeBar = h('div', { class: 'usb-decode-bar' });
  const bar = h('div', { class: 'usb-bar' }, h('div', { class: 'title' }, T('usb.title')));
  root.append(bar);
  if (!S.showConnect(mode)) {
    const unsupported = { need_chrome: () => T('usb.need_chrome'), need_https: () => T('usb.need_https') };
    root.append(h('p', { class: 'muted' }, (unsupported[mode] || unsupported.need_chrome)()));
    return root;
  }
  /* 按了才解：把目前抓到的當機段落經 E().api 送到 /api/serial/decode，答案畫進 .usb-decode。
     第一行是 T('usb.decode.<state>') 的白話句子，下面接 formatDecode 的函式與行號（或每一個原始位址）；
     請求失敗時把錯誤訊息寫在同一個框裡，不只跳提示。
     沒有 E().api 的環境看不到按鈕的解碼路徑，沿用原本自動 fetch 解碼的那條路（見 askDecode）。 */
  const decodeBtn = h('button', { class: 'btn small', onclick: () => runDecode() }, T('usb.decode'));
  const DECODE_STATES = ['ok', 'no_app', 'no_elf', 'no_tool', 'sha_mismatch', 'failed', 'no_addr'];
  // A failed reply still lists every raw address it carries; an empty message still says failed.
  const failureText = r => {
    const msg = r && (r.error || r.reason) ? String(r.error || r.reason) : '';
    const body = S.formatDecode(r || {});
    const rest = body && body !== msg ? (msg && body.startsWith(msg + '\n') ? body.slice(msg.length + 1) : body) : '';
    return [msg || T('usb.decode.failed'), rest].filter(Boolean).join('\n');
  };
  const errorText = e => {
    const m = e && e.message ? String(e.message) : typeof e === 'string' ? e : '';
    return m || T('usb.decode.failed');
  };
  const runDecode = async () => {
    const p = S.crashPayload(usb.lines.join('\n')) || '';
    if (!p) return;
    decoded.textContent = '';
    decodeBtn.disabled = true;
    try {
      const r = await E().api('/api/serial/decode', { text: p });
      if (S.crashPayload(usb.lines.join('\n')) !== p) return;
      if (r && r.ok === false) { decoded.textContent = failureText(r); return; }
      const state = r && DECODE_STATES.includes(String(r.state)) ? String(r.state) : 'failed';
      const body = S.formatDecode(r);
      decoded.textContent = body ? T('usb.decode.' + state) + '\n' + body : T('usb.decode.' + state);
    } catch (e) {
      if (S.crashPayload(usb.lines.join('\n')) === p) decoded.textContent = errorText(e);
    } finally { decodeBtn.disabled = false; }
  };
  let decodeShown = false;
  const paint = () => {
    const text = usb.lines.join('\n');
    log.textContent = text || T('usb.empty');
    if (S.shouldFollow(usb.paused)) log.scrollTop = log.scrollHeight;
    const sha = S.lastSha(text), mac = S.lastMac(text);
    facts.textContent = [sha && T('usb.sha') + ': ' + sha, mac && T('usb.mac') + ': ' + mac].filter(Boolean).join('   ');
    const payload = S.crashPayload(text) || '';
    crash.textContent = payload;
    if (!!payload !== decodeShown) {
      decodeShown = !!payload;
      if (payload) decodeBar.replaceChildren(decodeBtn); else decodeBar.replaceChildren();
    }
    if (!payload) { decodeFor = null; decoded.textContent = ''; }
    else if (payload !== decodeFor) {
      decodeFor = payload;
      decoded.textContent = '';
      if (typeof E().api !== 'function') askDecode(payload);
    }
  };
  let decodeFor = null;
  // 退回路徑：EW 沒有 api 的環境才自動解（正常頁面走上面的按鈕與 E().api）。
  const askDecode = async p => {
    try {
      const lang = typeof I18N !== 'undefined' && I18N.lang ? I18N.lang : 'en';
      const r = await fetch('/api/serial/decode?lang=' + encodeURIComponent(lang), {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Weave-Wb': '1' }, body: JSON.stringify({ text: p }),
      });
      const d = await r.json();
      if (decodeFor !== p) return;
      decoded.textContent = d && d.ok === false ? failureText(d) : S.formatDecode(d);
    } catch (e) { if (decodeFor === p) { decodeFor = null; decoded.textContent = T('usb.decode.failed'); } } // a browser network error is not catalog text
  };
  const feed = chunk => {
    const parts = (usb.partial + chunk).split(/\r?\n/);
    usb.partial = parts.pop();
    usb.lines = S.pushLines(usb.lines, parts);
    paint();
  };
  const attach = async port => {
    if (usb.sess) await usb.sess.close();
    const i = port.getInfo ? port.getInfo() : {};
    usb.saved = { usbVendorId: i.usbVendorId, usbProductId: i.usbProductId, serialNumber: i.serialNumber || null };
    const sess = S.session(port, feed, () => { if (usb.sess === sess) { usb.sess = null; syncBtns(); } });
    usb.sess = sess;
    syncBtns();
    sess.start().catch(() => { if (usb.sess === sess) { usb.sess = null; syncBtns(); } });
  };
  const connect = h('button', { class: 'btn primary', onclick: async () => {
    try { await attach(await navigator.serial.requestPort()); } catch (e) { /* cancelled */ }
  } }, T('usb.connect'));
  const reboot = h('button', { class: 'btn small', onclick: () => usb.sess && usb.sess.reboot(S.resetSteps()).catch(() => {}) }, T('usb.reboot'));
  const save = h('button', { class: 'btn small', onclick: () => {
    const f = S.logDownload(usb.lines);
    const a = h('a', { href: URL.createObjectURL(new Blob([f.body], { type: 'text/plain' })), download: f.name });
    document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 0);
  } }, T('usb.save'));
  const pause = h('button', { class: 'btn small', onclick: () => { usb.paused = !usb.paused; syncBtns(); paint(); } }, T('usb.pause'));
  const note = h('span', { class: 'muted' });
  function syncBtns() {
    reboot.disabled = !usb.sess;
    pause.textContent = usb.paused ? T('usb.resume') : T('usb.pause');
    note.textContent = !usb.sess && usb.saved ? T('usb.reconnecting') : '';
  }
  S.watch(() => (usb.sess ? null : usb.saved), attach);
  bar.append(note, connect, reboot, pause, save);
  root.append(facts, log, crash, decodeBar, decoded);
  syncBtns(); paint();
  return root;
}

const Page = {
  render(main) {
    const { h, icon } = E();
    this.main = main;
    this.body = h('div', { class: 'sections' });
    main.append(h('div', { class: 'page-head' }, h('h1', {}, T('nav.devices')), h('div', { class: 'grow' }), h('a', { class: 'btn', href: '#/devices/launcher' }, icon('grid'), T('launch.link')), h('button', { class: 'btn primary', onclick: () => addGuide() }, icon('plus'), T('devices.add_button'))), h('p', { class: 'muted', style: { margin: '-8px 0 18px' } }, T('devices.subtitle')), this.body);
    if (!usb.el) usb.el = usbPanel();
    main.append(usb.el);
    this.draw();
  },
  draw() {
    const { h, icon } = E();
    const rows = allRows();
    const by = k => rows.filter(r => r.cls === k && r.added);
    const mine = rows.filter(r => r.added && r.cls !== 'service');
    const services = by('service');
    const pending = rows.filter(r => r.cls === 'pending' || (!r.added && r.cls !== 'service' && r.cls !== 'refused'));
    const refused = rows.filter(r => r.cls === 'refused');
    const parts = [h('div', {}, h('a', { class: 'btn', href: '#/devices/screens' }, icon('monitor'), T('home.screens')))];
    if (!hubOn()) parts.push(h('div', { class: 'note-box' }, icon('info'), h('div', {}, T('devices.sim_hub_note'))));
    parts.push(mine.length ? section(T('devices.mine', { n: mine.length }), null, mine)
      : h('section', { class: 'dev-sec' }, h('h2', { class: 'sec-title' }, T('devices.mine', { n: 0 })), h('div', { class: 'empty' }, h('h3', {}, T('devices.none_title')), T('devices.none_text'))));
    if (services.length) parts.push(section(T('home.sec.service') + ' (' + services.length + ')', T('devices.services_hint'), services));
    if (pending.length) parts.push(section(T('home.sec.pending') + ' (' + pending.length + ')', T('devices.pending_hint'), pending));
    if (refused.length) parts.push(refusedList(refused));
    const rem = removedList();
    if (rem) parts.push(rem);
    this.body.replaceChildren(...parts);
  },
  onData(kind) { if (kind === 'nodes' || kind === 'devices' || kind === 'hello' || kind === 'hub') this.draw(); },
};
setInterval(() => { const p = Page; if (p.body && p.body.isConnected) p.draw(); }, 30000);       // 「離線多久」每半分鐘更新一次

window.Devs = { Page, find, rows: allRows, rowOf, confirmRemove, renameDialog, headerActions, factsCard, stateText, refusedText, refusedCard, debugPanel };
})();
