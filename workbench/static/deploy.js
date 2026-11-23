/* 裝到裝置：把小專案的某一版送到正式場的真裝置，並顯示線上狀態（SPEC-DEPLOY）。
   資料都來自工作台的 /api/deploy/…（它只是把正式場 Hub 的 hub.deploy 轉過來）；讀回的畫面是正式場從節點讀回的圖，
   這裡不另外畫。接的不是正式場時整組停用，並用白話說明原因。 */
(() => {
'use strict';
const E = () => window.EW;
const D = { listeners: new Set() };
Object.assign(window.ICONS = window.ICONS || {}, {
  rocket: window.ICONS && window.ICONS.rocket || '<path d="M4.5 16.5c-1.5 1.26-2 5-2 5s3.74-.5 5-2c.71-.84.7-2.13-.09-2.91a2.18 2.18 0 0 0-2.91-.09z"/><path d="m12 15-3-3a22 22 0 0 1 2-3.95A12.88 12.88 0 0 1 22 2c0 2.72-.78 7.5-6 11a22.35 22.35 0 0 1-4 2z"/><path d="M9 12H4s.55-3.03 2-4c1.62-1.08 5 0 5 0"/><path d="M12 15v5s3.03-.55 4-2c1.08-1.62 0-5 0-5"/>',
  moon: '<path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/>',
});

const KIND_PILL = { sim: '模擬節點', 'fw-host': 'Linux 版 C 節點（不是真機）', device: '真機', unknown: '未登記的節點' };
const STATE_ZH = { running: '線上運作', applying: '啟動中（等第一張畫面）', waiting_wake: '等它醒來換上', faulted: '故障（已停掉）', stopped: '已停止', offline: '離線', sleeping: '睡眠中' };
const PERM_ZH = { read: '讀數據', control: '控制輸出', capture: '麥克風與相機', network: '借網路' };
const NO_DEPLOY = '這個工作台接的是模擬場，不是正式場，所以不能裝到真的裝置。';

// DOM 的 replaceChildren 會把 null 變成字串「null」：一律用 put，空的和 false 都略過
const put = (el, ...kids) => el.replaceChildren(...kids.flat(Infinity).filter(k => k != null && k !== false));
const st = () => E().store;
D.enabled = () => !!(st().hub && st().hub.deploy);
D.state = () => st().deploy && st().deploy.enabled ? st().deploy : null;
D.notify = () => D.listeners.forEach(fn => fn());
D.deployment = app => { const s = D.state(); return s ? s.deployments.find(d => d.app === app) || null : null; };

// ------------------------------------------------------------------ 小工具
function hhmm(ts) {
  const t = new Date(ts * 1000);
  const p = n => String(n).padStart(2, '0');
  return `${p(t.getHours())}:${p(t.getMinutes())}`;
}
function rel(sec) {                       // 正數＝還有多久，負數＝已經過了多久
  const a = Math.abs(sec);
  const t = a < 90 ? Math.max(1, Math.round(a)) + ' 秒' : a < 5400 ? Math.round(a / 60) + ' 分鐘' : (a / 3600).toFixed(1) + ' 小時';
  return sec >= 0 ? '約 ' + t + '後' : '已過 ' + t;
}
function untilEl(ts) { return E().h('span', { data: { until: ts } }, rel(ts - E().nowS())); }
setInterval(() => document.querySelectorAll('[data-until]').forEach(el => { el.textContent = rel(+el.dataset.until - E().nowS()); }), 1000);

function vname(short, subject, n) {       // 版本的名字：使用者那句話＋短碼；不顯示完整 id
  const s = (subject || '').trim();
  return (n != null ? '第 ' + n + ' 版' : '') + (s ? '「' + s + '」' : '') + '（' + short + '）';
}
function kindPill(x) {
  const { h } = E();
  const real = x.kind === 'device' || x.real_device;
  return h('span', { class: 'pill ' + (real ? 'accent' : '') }, KIND_PILL[x.kind] || x.kind_label || '裝置');
}
function wakeLine(t) {                    // t：target 或 node（有 asleep、next_wake_at、link）
  const { h, icon } = E();
  if (!t.asleep && t.link !== 'overdue' && t.link !== 'lost') return null;
  const bits = [icon('moon'), h('span', {}, t.next_wake_at ? ['睡眠中，下次醒來約 ' + hhmm(t.next_wake_at) + '（', untilEl(t.next_wake_at), '）'] : '睡眠中，醒來時間還不知道')];
  if (t.link === 'overdue') bits.push(h('span', { class: 'dp-warn' }, '　已超過預期時間還沒醒'));
  if (t.link === 'lost') bits.push(h('span', { class: 'dp-bad' }, '　失聯（超過預期時間的兩倍）'));
  return h('div', { class: 'dp-line' }, bits);
}
const evUrl = (app, node, sha) => `/api/deploy/evidence/${encodeURIComponent(app)}/${encodeURIComponent(node)}.png?v=${encodeURIComponent(sha || '')}`;
function shot(app, t) {                   // 讀回的畫面（正式場從節點讀回的圖）
  const { h, icon, lightbox, ago } = E();
  const ev = t.evidence;
  if (!ev) return h('div', { class: 'dp-line muted' }, t.state === 'waiting_wake' ? '醒來換好之後，才讀得回畫面' : '還沒有讀回的畫面');
  if (!ev.sha256) return h('div', { class: 'dp-line dp-warn' }, icon('warn'), '畫面讀不到：' + (ev.reason || '原因不明'));
  const url = evUrl(app, t.node, ev.sha256);
  const k = Math.max(1, Math.floor(220 / (ev.width || 200)));
  const img = h('img', { class: 'dp-shot', src: url, alt: t.node + ' 讀回的畫面', width: (ev.width || 200) * k, height: (ev.height || 200) * k, onclick: () => lightbox(url) });
  return h('div', { class: 'dp-shotbox' }, img, h('div', { class: 'dp-cap' },
    h('div', {}, h('span', {}, '從 ' + t.node + ' 讀回的畫面・', E().agoEl(ev.at))),
    ev.sha256_verified === false ? h('div', { class: 'dp-bad' }, '像素雜湊對不上！') : null,
    ev.real_device ? h('div', {}, '真機讀回') : h('div', { class: 'dp-warn' }, ev.note || '這不是真機讀回的畫面')));
}
function targetCard(dep, t) {
  const { h, icon } = E();
  const stateCls = t.state === 'faulted' ? 'bad' : t.state === 'running' ? 'on' : t.state === 'stopped' ? '' : 'warn';
  let text = STATE_ZH[t.state] || t.state;
  const sleepNote = t.asleep || t.link === 'overdue' || t.link === 'lost';
  const wake = wakeLine(t);
  if (t.state === 'waiting_wake') text = h('span', {}, t.next_wake_at ? ['它在睡。下次醒來（約 ' + hhmm(t.next_wake_at) + '，', untilEl(t.next_wake_at), '）會換上'] : '它在睡。醒來之後會換上（醒來時間還不知道）');
  return h('div', { class: 'dp-target' + (t.state === 'faulted' ? ' bad' : '') },
    h('div', { class: 'dp-thead' }, h('span', { class: 'dot ' + stateCls }), h('b', {}, t.node), kindPill(t), h('span', { class: t.state === 'faulted' ? 'dp-bad' : 'muted' }, text)),
    t.state === 'waiting_wake' ? null : (sleepNote ? wake : null),
    h('div', { class: 'dp-line muted' }, h('span', {}, t.last_update ? ['最後更新 ', E().agoEl(t.last_update)] : '還沒有更新過')),
    shot(dep.app, t));
}

// ------------------------------------------------------------------ 需要時才開的對話框
function dialog(title, width) {
  const { h, modal } = E();
  const body = h('div', { class: 'dp-body' });
  const foot = h('div', { class: 'dp-foot' });
  const box = modal(title, body, foot);
  box.firstChild.style.width = 'min(94vw, ' + (width || 640) + 'px)';
  box.classList.add('dp-modal');
  window.addEventListener('hashchange', () => box.remove(), { once: true });       // 換頁就收起來
  return { box, body, foot, close: () => box.remove(), alive: () => box.isConnected };
}
function confirmDialog(title, text, okLabel, fn, danger) {
  const { h } = E();
  const d = dialog(title, 460);
  d.body.append(h('p', { style: { margin: '0 0 6px' } }, text));
  d.foot.append(h('button', { class: 'btn', onclick: d.close }, '先不要'),
    h('button', { class: 'btn ' + (danger ? 'danger' : 'primary'), onclick: async () => { d.close(); await fn(); } }, okLabel));
}

// ------------------------------------------------------------------ 裝到裝置（對話框）
/* opts.vibe：{versions:[{n, commit, sentence, ok}]}（vibe 的版本，新的在後）。opts.version：預選的版本（commit 全碼或前 8 碼）。 */
D.open = async function open(app, opts = {}) {
  const { h, icon, api, act, toast } = E();
  if (!D.enabled()) { toast(NO_DEPLOY, true); return; }
  const d = dialog('裝到裝置');
  const S = { app, version: null, picked: new Set(), chk: null, info: null, vmap: new Map(), confirmed: false, busy: false, seq: 0 };
  d.body.append(h('div', { class: 'muted' }, '讀取中…'));
  let vibe = opts.vibe || null;
  try {
    if (!vibe) { try { vibe = await api('/api/vibe/p/' + encodeURIComponent(app)); } catch (e) { vibe = null; } }
    S.info = await api('/api/deploy/app/' + encodeURIComponent(app));
    S.chk = await api('/api/deploy/check', { app, nodes: [], sim: false });
  } catch (e) { put(d.body, h('div', { class: 'err' }, icon('alert'), e.message)); put(d.foot, h('button', { class: 'btn', onclick: d.close }, '關閉')); return; }
  if (!d.alive()) return;
  for (const v of (vibe && vibe.versions) || []) if (v.commit) S.vmap.set(v.commit, v);
  const rows = S.info.versions;
  const byShort = s => rows.find(r => r.version === s || r.short === String(s).slice(0, 8));
  const latestVibe = vibe && vibe.versions && vibe.versions.length ? vibe.versions[vibe.versions.length - 1] : null;
  const want = opts.version || (latestVibe && latestVibe.commit) || (rows[0] && rows[0].version);
  S.version = (byShort(want) || rows[0] || {}).version || null;
  const dep = S.info.deployment;
  if (dep) dep.targets.forEach(t => S.picked.add(t.node));
  for (const n of S.chk.nodes) if (!n.fits) S.picked.delete(n.name);

  const vlabel = r => {
    const v = S.vmap.get(r.version);
    return vname(r.short, r.subject, v ? v.n : null) + (r.online ? '　← 線上這一版' : '') + (latestVibe && latestVibe.commit === r.version ? '　（現在這一版）' : '');
  };
  const verSel = h('select', { 'aria-label': '要上線的版本' }, rows.map(r => h('option', { value: r.version }, vlabel(r))));
  verSel.value = S.version || '';
  verSel.addEventListener('change', () => { S.version = verSel.value; recheck(); });
  const notes = h('div', { class: 'dp-notes' });
  const nodesBox = h('div', { class: 'dp-nodes' });
  const permBox = h('div', { class: 'dp-perm' });
  const goBtn = h('button', { class: 'btn primary', onclick: () => run() }, icon('rocket'), '裝上去');
  const cancelBtn = h('button', { class: 'btn', onclick: d.close }, '取消');

  const nodeRow = n => {
    const c = h('input', { type: 'checkbox', disabled: !n.fits });
    c.checked = S.picked.has(n.name) && n.fits;
    c.addEventListener('change', () => { c.checked ? S.picked.add(n.name) : S.picked.delete(n.name); recheck(); });
    const state = n.online ? '在線' : n.sleepy ? null : '離線';
    const taken = (n.used_by || []).filter(x => x !== app);
    const conflict = S.chk && S.chk.conflicts.filter(x => x.node === n.name);
    return h('label', { class: 'dp-node' + (n.fits ? '' : ' no') },
      c, h('div', { class: 'dp-ninfo' },
        h('div', { class: 'dp-nhead' }, h('b', {}, n.name), kindPill(n), state ? h('span', { class: 'muted' }, state) : null),
        n.asleep ? wakeLine(Object.assign({}, n, { asleep: true })) : null,
        n.fits ? null : h('div', { class: 'dp-line dp-bad' }, icon('x'), '不符合：' + n.reasons.join('；')),
        n.fits && taken.length ? h('div', { class: 'dp-line dp-warn' }, icon('warn'), '現在由 ' + taken.join('、') + ' 使用' + (conflict && conflict.length ? '：裝上去會換掉它' : '')) : null,
        dep && dep.targets.some(t => t.node === n.name) ? h('div', { class: 'dp-line muted' }, '這個小專案現在裝著') : null));
  };
  const draw = () => {
    const chk = S.chk;
    const sel = byShort(S.version);
    const picked = S.picked.size > 0;
    const hard = picked || chk.nodes.length ? [] : chk.reasons;            // 還沒選裝置前：原因只有「沒有版本／app.toml 有問題」這類
    const blockers = picked ? chk.reasons : hard;
    put(notes, ...[
      S.info.dirty ? h('div', { class: 'dp-note' }, icon('info'), '這個小專案還有沒存成版本的改動，它們不會裝上去；裝的是上面選的那一版。') : null,
      sel && sel.online ? h('div', { class: 'dp-note' }, icon('info'), '這一版就是現在線上的那一版；再裝一次會重新啟動它。')
        : sel && sel.same_content && dep ? h('div', { class: 'dp-note' }, icon('info'), '這一版的內容和現在線上的一樣。') : null,
      S.version && S.vmap.get(S.version) && S.vmap.get(S.version).ok === false ? h('div', { class: 'dp-note dp-warn' }, icon('warn'), '這一版當時沒成功，模擬檢查可能會擋下來。') : null,
      !rows.length ? h('div', { class: 'dp-note dp-bad' }, icon('alert'), S.info.message || '還沒有可以上線的版本（要先有 commit）。') : null,
      ...blockers.map(r => h('div', { class: 'dp-note dp-bad' }, icon('alert'), r))].filter(Boolean));
    put(nodesBox, ...(chk.nodes.length ? chk.nodes.slice().sort((a, b) => (b.fits - a.fits) || a.name.localeCompare(b.name)).map(nodeRow) : [h('div', { class: 'muted' }, chk.reasons.length ? '沒辦法列出裝置（原因在上面）。' : '正式場還沒有任何裝置連上來過。')]));
    const p = chk.permissions || {};
    const uses = (p.uses || []).map(x => h('span', { class: 'chip' + ((p.new || []).includes(x) ? ' dp-new' : '') }, (PERM_ZH[x] || x) + ((p.new || []).includes(x) ? '（新增）' : '')));
    put(permBox, ...(uses.length ? [h('div', { class: 'dp-sub' }, '這個小專案會用到'), h('div', { class: 'chips' }, uses)] : []));
    goBtn.disabled = S.busy || !picked || !rows.length || blockers.length > 0;
  };
  const recheck = async () => {
    const my = ++S.seq;
    if (!S.picked.size) { S.chk = Object.assign({}, S.chk, { conflicts: [], needs_confirm: [], reasons: [] }); draw(); return; }
    try {
      const r = await api('/api/deploy/check', { app, version: S.version || undefined, nodes: [...S.picked], sim: false });
      if (my !== S.seq || !d.alive()) return;
      S.chk = r;
    } catch (e) { toast(e.message, true); }
    draw();
  };
  put(d.body, 
    h('div', { class: 'dp-sub' }, '要裝哪一版'), verSel, notes,
    h('div', { class: 'dp-sub', style: { marginTop: '14px' } }, '裝在哪些裝置（可以選好幾台）'), nodesBox, permBox,
    h('div', { class: 'dp-fine' }, '裝上去不用燒錄、不重開機，幾秒內生效。裝的是你選的那一版，之後在模擬場再怎麼改，線上都不會變，要再按一次才會換。'));
  put(d.foot, cancelBtn, goBtn);
  draw();
  if (S.picked.size) recheck();

  // ---- 按下「裝上去」之後
  const steps = list => h('div', { class: 'dp-steps' }, list.map(s => h('div', { class: 'dp-step ' + s.st },
    s.st === 'active' ? h('span', { class: 'spinner' }) : icon(s.st === 'done' ? 'check' : s.st === 'fail' ? 'alert' : 'dot'), h('span', {}, s.text))));
  const showSteps = (list, foot) => {
    put(d.body, steps(list));
    put(d.foot, ...(foot || []));
  };
  const back = () => { S.busy = false; S.confirmed = false; put(d.body, h('div', { class: 'dp-sub' }, '要裝哪一版'), verSel, notes, h('div', { class: 'dp-sub', style: { marginTop: '14px' } }, '裝在哪些裝置（可以選好幾台）'), nodesBox, permBox,
    h('div', { class: 'dp-fine' }, '裝上去不用燒錄、不重開機，幾秒內生效。')); put(d.foot, cancelBtn, goBtn); draw(); recheck(); };
  const blocked = (title, reasons, extraBtn) => {
    S.busy = false;
    put(d.body, h('div', { class: 'dp-block' }, h('div', { class: 'dp-bhead dp-bad' }, icon('alert'), title),
      h('ul', {}, [...new Set(reasons)].map(r => h('li', {}, r)))));
    put(d.foot, h('button', { class: 'btn', onclick: back }, '回去改'), extraBtn || null, h('button', { class: 'btn', onclick: d.close }, '關閉'));
  };
  const run = async () => {
    if (S.busy) return;
    S.busy = true;
    const nodes = [...S.picked], version = S.version || undefined;
    const list = [{ st: 'active', text: '檢查裝置符不符合、模擬檢查（用同規格的模擬板子先跑一遍，這是模擬的結果，不是真機）…' }, { st: 'pending', text: '裝上去，等裝置畫出第一張畫面' }, { st: 'pending', text: '讀回畫面確認' }];
    showSteps(list);
    let c;
    try { c = await api('/api/deploy/check', { app, version, nodes, recheck: !!S.recheck }); } catch (e) { S.busy = false; back(); toast(e.message, true); return; }
    S.recheck = false;
    if (!d.alive()) return;
    S.chk = c;
    if (c.reasons.length) {
      const sim = c.sim_check && c.sim_check.ok === false;
      blocked(sim ? '模擬檢查沒有通過，先不裝' : '現在不能裝', c.reasons,
        sim ? h('button', { class: 'btn', onclick: () => { S.recheck = true; run(); } }, icon('restart'), '再檢查一次') : null);
      return;
    }
    if ((c.conflicts.length || c.needs_confirm.length) && !S.confirmed) { confirmView(c); return; }
    apply(c);
  };
  const confirmView = c => {
    const labels = (c.permissions && c.permissions.labels) || PERM_ZH;
    const items = [];
    for (const x of c.conflicts) items.push(h('li', {}, x.node + ' 的' + x.label + '現在是 ' + x.used_by + ' 在用。要換掉它嗎？（' + x.used_by + ' 會從這台拿掉；它在別台的不受影響）'));
    for (const p of c.needs_confirm) items.push(h('li', {}, '這一版多用了一類權限：' + (labels[p] || PERM_ZH[p] || p) + '。要同意嗎？'));
    put(d.body, h('div', { class: 'dp-block' }, h('div', { class: 'dp-bhead dp-warn' }, icon('warn'), '要先請你確認'), h('ul', {}, items)));
    put(d.foot, h('button', { class: 'btn', onclick: back }, '先不要，回去改'),
      h('button', { class: 'btn primary', onclick: () => { S.confirmed = true; apply(c); } }, icon('check'), c.conflicts.length ? '同意，換掉它並裝上去' : '同意並裝上去'));
  };
  const apply = async c => {
    const list = [{ st: 'done', text: '檢查通過（模擬檢查是模擬節點的結果，不是真機）' }, { st: 'active', text: '裝上去，等裝置畫出第一張畫面…' }, { st: 'pending', text: '讀回畫面確認' }];
    showSteps(list);
    let r;
    try {
      r = await api('/api/deploy/deploy', { app, version: S.version || undefined, nodes: [...S.picked], replace: c.conflicts.length > 0, confirm: c.needs_confirm, wait: 15 });
    } catch (e) { S.busy = false; back(); toast(e.message, true); return; }
    S.busy = false;
    if (!d.alive()) return;
    if (!r.ok) { blocked(r.message, (r.reasons && r.reasons.length ? r.reasons : [r.message])); return; }
    list[1] = { st: 'done', text: r.message };
    list[2] = { st: 'active', text: '讀回畫面確認…' };
    showSteps(list);
    let dpl = r.deployment;
    for (let i = 0; i < 10 && dpl.targets.some(t => t.state === 'applying') && d.alive(); i++) {
      await new Promise(res => setTimeout(res, 2000));
      try { const s = await api('/api/deploy/state'); dpl = s.deployments.find(x => x.app === app) || dpl; } catch (e) { break; }
    }
    if (!d.alive()) return;
    result(dpl);
  };
  const result = dpl => {
    const faulted = dpl.state === 'faulted';
    put(d.body, h('div', { class: 'dp-result' + (faulted ? ' bad' : '') },
      h('div', { class: 'dp-rhead' }, icon(faulted ? 'alert' : 'check'), h('b', {}, dpl.headline)),
      h('div', { class: 'dp-line muted' }, '版本：' + vname(dpl.short, dpl.subject, (S.vmap.get(dpl.version) || {}).n)),
      h('div', { class: 'dp-targets' }, dpl.targets.map(t => targetCard(dpl, t))),
      h('div', { class: 'dp-fine' }, dpl.targets.some(t => !t.real_device) ? '標著「模擬節點」或「Linux 版 C 節點」的，讀回的畫面不是真機的結果。' : '')));
    put(d.foot, h('button', { class: 'btn primary', onclick: d.close }, '完成'));
  };
};

// ------------------------------------------------------------------ 線上狀態（小專案頁）
/* ctx：{latest(): 現在這一版的 commit（沒有 vibe 紀錄就是 null）, vmap(): Map(commit → {n, sentence}), versions(): vibe 的版本清單} */
D.panel = function panel(app, ctx) {
  const { h, icon, api, act, toast } = E();
  const root = h('div', { class: 'card panel dp-panel' });
  const P = { el: root, info: null, key: null };
  const vmap = () => (ctx && ctx.vmap && ctx.vmap()) || new Map();
  const fetchInfo = async () => {
    try { P.info = await api('/api/deploy/app/' + encodeURIComponent(app)); } catch (e) { P.info = null; }
    draw();
  };
  const head = (...kids) => h('div', { class: 'dp-phead' }, h('h2', {}, icon('rocket'), ' 線上狀態'), h('div', { class: 'grow' }), ...kids);
  const draw = () => {
    if (!D.enabled()) {
      put(root, head(), h('div', { class: 'dp-line muted' }, icon('info'), '沒有正式場，所以沒有線上狀態可以看。'));
      return;
    }
    const dep = D.deployment(app);
    const openBtn = (label, ver) => h('button', { class: 'btn small primary', onclick: () => D.open(app, { version: ver, vibe: ctx && ctx.vibe && ctx.vibe() }) }, icon('rocket'), label);
    if (!dep) { put(root, head(), h('div', { class: 'dp-line muted' }, '還沒裝到任何裝置。按上面的「裝到裝置」，選一版裝到真的裝置上。')); return; }
    const latest = ctx && ctx.latest && ctx.latest();
    const rows = (P.info && P.info.versions) || [];
    const lrow = latest ? rows.find(r => r.version === latest) : rows[0];
    const same = latest ? (latest === dep.version || !!(lrow && lrow.same_content)) : (!rows.length || !!(rows[0] && (rows[0].online || rows[0].same_content)));
    const vm = vmap();
    const onN = (vm.get(dep.version) || {}).n, curN = latest ? (vm.get(latest) || {}).n : null;
    const faulted = dep.state === 'faulted';
    const pillCls = faulted ? 'bad' : dep.state === 'running' ? 'on' : dep.state === 'stopped' ? '' : 'warn';
    const acts = [];
    if (faulted || dep.state === 'stopped') acts.push(h('button', { class: 'btn small', onclick: () => act(() => api('/api/deploy/retry', { app }).then(r => { if (!r.ok) throw new Error(r.message); toast(r.message); return r; })) }, icon('restart'), '重試'));
    if (dep.previous) acts.push(h('button', { class: 'btn small', onclick: () => confirmDialog('回到上一版', '線上會換回上一版（' + dep.previous + '），幾秒內生效。你在模擬場的內容不會動。', '回到上一版', async () => {
      const r = await act(() => api('/api/deploy/rollback', { app, wait: 15 }));
      if (r) toast(r.message, !r.ok);
    }) }, icon('undo'), '回到上一版'));
    if (dep.state !== 'stopped') acts.push(h('button', { class: 'btn small danger', onclick: () => confirmDialog('停止', '停止後，裝置會保留最後一張畫面，不再更新。之後可以按「重試」或重新裝上去。', '停止', async () => {
      const r = await act(() => api('/api/deploy/stop', { app }));
      if (r) toast(r.message, !r.ok);
    }, true) }, icon('square'), '停止'));
    const fault = dep.fault ? h('div', { class: 'dp-fault' }, icon('alert'), h('div', {}, h('div', {}, dep.fault.reason),
      (dep.fault.errors || []).slice(-2).map(e => h('div', { class: 'muted dp-err' }, e)))) : null;
    put(root, head(),
      h('div', { class: 'dp-vline' }, h('span', { class: 'dot ' + pillCls }), h('b', {}, STATE_ZH[dep.state] || dep.state),
        h('span', {}, '・線上是 ' + vname(dep.short, dep.subject, onN))),
      h('div', { class: 'dp-line muted' }, dep.headline),
      fault,
      same ? h('div', { class: 'dp-same' }, icon('check'), latest ? '和你現在這一版一樣' : '和最新的版本一樣')
        : h('div', { class: 'dp-diff' }, icon('warn'), h('div', {}, h('div', {}, '你改過了，還沒裝上去。'),
          h('div', { class: 'muted' }, '線上是 ' + vname(dep.short, dep.subject, onN) + (lrow ? '；你現在是 ' + vname(lrow.short, lrow.subject, curN) : '') + '。'),
          h('div', { style: { marginTop: '8px' } }, openBtn('把現在這一版裝上去', latest || (rows[0] && rows[0].version))))),
      acts.length ? h('div', { class: 'dp-acts' }, acts) : null,
      h('div', { class: 'dp-targets' }, dep.targets.map(t => targetCard(dep, t))),
      P.info && P.info.dirty ? h('div', { class: 'dp-line muted' }, icon('info'), '這個小專案還有沒存成版本的改動，它們不會上線。') : null);
  };
  P.sync = () => {
    const dep = D.deployment(app);
    const key = (dep ? dep.version : '') + '|' + (ctx && ctx.latest ? ctx.latest() : '') + '|' + D.enabled();
    if (key !== P.key) { P.key = key; if (D.enabled()) fetchInfo(); }
    draw();
  };
  const fn = () => { if (!root.isConnected) { D.listeners.delete(fn); return; } P.sync(); };
  D.listeners.add(fn);
  P.sync();
  return P;
};

// ------------------------------------------------------------------ 按鈕（標題列）
/* 回傳 {btn, note}：note 是停用時的白話原因（要放在標題列下面，手機上也看得到）。 */
D.headerButton = function headerButton(app, opts = {}) {
  const { h, icon } = E();
  const ok = D.enabled();
  const btn = h('button', { class: 'btn small primary', disabled: !ok, title: ok ? '把這個小專案的某一版裝到真的裝置' : NO_DEPLOY, onclick: () => D.open(app, opts.open ? opts.open() : {}) }, icon('rocket'), '裝到裝置');
  const note = ok ? null : h('div', { class: 'dp-offnote' }, icon('info'), NO_DEPLOY + '要裝的話，先啟動正式場，再把工作台接上去。');
  return { btn, note };
};

/* 版本卡上的捷徑 */
D.versionButton = function versionButton(app, commit, okVersion, vibe) {
  const { h, icon } = E();
  const ok = D.enabled() && !!commit && okVersion !== false;
  return h('button', { class: 'btn small', disabled: !ok, title: !D.enabled() ? NO_DEPLOY : !commit ? '這一版沒有 commit' : okVersion === false ? '這一版沒成功，不能裝' : '把這一版裝到裝置',
    onclick: () => D.open(app, { version: commit, vibe }) }, icon('rocket'), '裝到裝置');
};

// ------------------------------------------------------------------ 首頁的裝置卡片
D.fillNode = function fillNode(el, n) {
  const { h, icon, ago } = E();
  const d = n.deploy;
  if (!d) { put(el, ); el.hidden = true; return; }
  el.hidden = false;
  const kids = [];
  const run = d.runs[0];
  if (!d.runs.length) kids.push(h('div', { class: 'dp-line muted' }, icon('rocket'), '沒有小專案在跑'));
  for (const r of d.runs) {
    const bad = r.state === 'faulted';
    kids.push(h('div', { class: 'dp-line' + (bad ? ' dp-bad' : '') }, icon(bad ? 'alert' : 'rocket'),
      h('span', {}, '正在跑 ', h('a', { class: 'dp-link', href: '#/make/' + encodeURIComponent(r.app) }, r.app), '・' + vname(r.short, r.subject)),
      h('span', { class: 'pill ' + (bad ? 'bad' : r.state === 'running' ? '' : 'warn') }, STATE_ZH[r.state] || r.state)));
  }
  for (const sc of d.schedules || []) {                         // 螢幕排程（只讀）：時段、頁面、現在是哪一頁
    kids.push(h('div', { class: 'dp-line' }, icon('info'),
      h('span', {}, '排程 ' + sc.slots.map(x => x.start + '–' + x.end + ' ' + (x.freeze ? '凍結' : x.pages.join('→')) + (x.current ? '（現在）' : '')).join('；'))));
    const now = sc.now;
    kids.push(h('div', { class: 'dp-line muted' }, icon('info'),
      h('span', {}, '現在是第 ' + (now.index + 1) + ' 頁／共 ' + now.pages + ' 頁：' + (now.page || '沒有頁面在線上') +
        (now.keys_lent ? '；換頁鍵：' + sc.keys.prev + '（上一頁）、' + sc.keys.next + '（下一頁）' : '；只有一頁，不借鍵'))));
  }
  const w = wakeLine({ asleep: d.asleep, next_wake_at: d.next_wake_at, link: d.link });
  if (w) kids.push(w);
  else if (d.sleepy) kids.push(h('div', { class: 'dp-line muted' }, icon('moon'), '會睡覺的裝置，醒來才更新畫面'));
  const shown = n.screens.length ? n.screens[0].updated : null;
  if (!n.online && run && run.last_update && shown && shown < run.last_update - 1) {
    kids.push(h('div', { class: 'dp-line dp-warn' }, icon('info'), '上面是睡著之前讀回的畫面；它醒來時已經換了新的，要等下次醒來才讀得回來。'));
  }
  if (!n.online && run && run.evidence) {
    const url = evUrl(run.app, n.name, run.evidence);
    kids.push(h('div', { class: 'dp-shotbox' }, h('img', { class: 'dp-shot', src: url, alt: n.name + ' 最後讀回的畫面', style: { maxHeight: '110px', width: 'auto' }, onclick: () => E().lightbox(url) }),
      h('div', { class: 'dp-cap' }, h('div', {}, '最後一次讀回的畫面・', E().agoEl(run.last_update)), run.evidence_real ? null : h('div', { class: 'dp-warn' }, run.evidence_note || '不是真機讀回的畫面'))));
  }
  put(el, ...kids);
};

// ------------------------------------------------------------------ 小專案列表：上線中的
D.appsSection = function appsSection() {
  const { h, icon } = E();
  const s = D.state();
  const box = h('div', { class: 'apps', style: { marginBottom: '16px' } });
  if (!s || (!s.deployments.length && !(s.available || []).length)) return null;
  if (s.deployments.length) box.append(h('h2', {}, '線上的小專案'), ...s.deployments.map(d => h('div', { class: 'card app' },
    h('div', {}, h('div', { class: 'name' }, h('a', { href: '#/make/' + encodeURIComponent(d.app) }, d.app),
      h('span', { class: 'pill ' + (d.state === 'faulted' ? 'bad' : d.state === 'running' ? '' : 'warn') }, STATE_ZH[d.state] || d.state),
      d.source ? h('span', { class: 'pill', title: '來源：' + d.source.label }, d.source.label) : null),
      h('div', { class: 'sum' }, d.headline)))));
  const avail = s.available || [];
  if (avail.length) box.append(h('h2', {}, '還沒上線的小專案'), ...avail.map(v => h('div', { class: 'card app' },
    h('div', {}, h('div', { class: 'name' }, h('a', { href: '#/make/' + encodeURIComponent(v.id) }, v.id),
      h('span', { class: 'pill warn' }, '未安裝'), v.source ? h('span', { class: 'pill', title: '來源：' + v.source.label }, v.source.label) : null),
      h('div', { class: 'sum' }, (v.summary || '（還沒寫說明：在 app.toml 加一行 summary）') +
        (v.version ? ' ・ 最新可上線版本 ' + v.version : ' ・ 還沒 commit，不能上線'))))));
  return box;
};

D.NO_DEPLOY = NO_DEPLOY;
window.Deploy = D;
})();
