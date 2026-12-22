/* 安裝到裝置：把 App 的某一版送到 Live Hub 的實體裝置，並顯示安裝狀態。
   資料都來自工作台的 /api/deploy/…（它只是把 Live Hub 的 hub.deploy 轉過來）；讀回的畫面是 Live Hub 從裝置讀回的圖，
   這裡不另外畫。接的不是 Live Hub 時整組停用，並用白話說明原因。所有字都經過 T()。 */
(() => {
'use strict';
const E = () => window.EW;
const D = { listeners: new Set() };
Object.assign(window.ICONS = window.ICONS || {}, {
  rocket: window.ICONS && window.ICONS.rocket || '<path d="M4.5 16.5c-1.5 1.26-2 5-2 5s3.74-.5 5-2c.71-.84.7-2.13-.09-2.91a2.18 2.18 0 0 0-2.91-.09z"/><path d="m12 15-3-3a22 22 0 0 1 2-3.95A12.88 12.88 0 0 1 22 2c0 2.72-.78 7.5-6 11a22.35 22.35 0 0 1-4 2z"/><path d="M9 12H4s.55-3.03 2-4c1.62-1.08 5 0 5 0"/><path d="M12 15v5s3.03-.55 4-2c1.08-1.62 0-5 0-5"/>',
  moon: '<path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/>',
});

const KIND_PILL = { sim: 'pill.simulated', 'fw-host': 'pill.fw_host', device: 'pill.physical', service: 'pill.service', unknown: 'pill.not_added' };
const stateText = s => I18N.has('dstate.' + s) ? T('dstate.' + s) : s;
const permText = p => I18N.has('perm.' + p) ? T('perm.' + p) : p;
const NO_DEPLOY = () => T('deploy.not_live');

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
  const t = a < 90 ? T('dev.dur.sec', { n: Math.max(1, Math.round(a)) }) : a < 5400 ? T('dev.dur.min', { n: Math.round(a / 60) }) : T('dev.dur.hour', { n: (a / 3600).toFixed(1) });
  return sec >= 0 ? T('time.in', { t }) : T('time.passed', { t });
}
function untilEl(ts) { return E().h('span', { data: { until: ts } }, rel(ts - E().nowS())); }
setInterval(() => document.querySelectorAll('[data-until]').forEach(el => { el.textContent = rel(+el.dataset.until - E().nowS()); }), 1000);

/* 版本的名字（詳細的地方才用）：使用者那句話＋短碼 */
function vname(short, subject, n) {
  const s = (subject || '').trim();
  return (n != null ? T('ver.n', { n }) : '') + (s ? ' “' + s + '”' : '') + ' (' + short + ')';
}
/* 一般畫面上的版本：App 自己的版號（app.toml 的 version）加「更新日期」，例如 v1.3 · updated 11/24。commit 訊息和 SHA 不放這裡。 */
function verLabel(x) {
  const bits = [];
  if (x.app_version) bits.push('v' + String(x.app_version).replace(/^v/i, ''));
  if (x.deployed_at) bits.push(T('ver.updated', { date: E().shortDate(x.deployed_at) }));
  return bits.join(' · ');
}
function kindPill(x) {
  const { h } = E();
  const real = x.kind === 'device' || x.real_device;
  return h('span', { class: 'pill ' + (real ? 'accent' : x.kind === 'unknown' ? 'warn' : '') }, T(KIND_PILL[x.kind] || 'pill.device'));
}
function wakeLine(t) {                    // t：target 或 node（有 asleep、next_wake_at、link）
  const { h, icon } = E();
  if (!t.asleep && t.link !== 'overdue' && t.link !== 'lost') return null;
  const bits = [icon('moon'), h('span', {}, t.next_wake_at ? [T('wake.asleep_next', { time: hhmm(t.next_wake_at) }) + ' (', untilEl(t.next_wake_at), ')'] : T('wake.asleep_unknown'))];
  if (t.link === 'overdue') bits.push(h('span', { class: 'dp-warn' }, ' ' + T('wake.overdue')));
  if (t.link === 'lost') bits.push(h('span', { class: 'dp-bad' }, ' ' + T('wake.lost')));
  return h('div', { class: 'dp-line' }, bits);
}
const evUrl = (app, node, sha) => `/api/deploy/evidence/${encodeURIComponent(app)}/${encodeURIComponent(node)}.png?v=${encodeURIComponent(sha || '')}`;
function shot(app, t) {                   // 讀回的畫面（正式場從節點讀回的圖）
  const { h, icon, lightbox, ago } = E();
  const ev = t.evidence;
  if (!ev) return h('div', { class: 'dp-line muted' }, t.state === 'waiting_wake' ? T('shot.after_wake') : T('shot.none'));
  if (ev.reason_code === 'no_snapshot') return h('div', { class: 'dp-line muted' }, icon('info'), h('span', {}, T('screen.no_readback')));
  if (!ev.sha256) return h('div', { class: 'dp-line dp-warn' }, icon('warn'), T('shot.unreadable', { why: ev.reason || T('shot.unknown') }));
  const url = evUrl(app, t.node, ev.sha256);
  const k = Math.max(1, Math.floor(220 / (ev.width || 200)));
  const img = h('img', { class: 'dp-shot', src: url, alt: T('shot.alt', { name: E().nameOf(t.node) }), width: (ev.width || 200) * k, height: (ev.height || 200) * k, onclick: () => lightbox(url) });
  return h('div', { class: 'dp-shotbox' }, img, h('div', { class: 'dp-cap' },
    h('div', {}, h('span', {}, E().agoEl(ev.at, 'shot.read_back'))),
    ev.sha256_verified === false ? h('div', { class: 'dp-bad' }, T('shot.hash_bad')) : null,
    ev.real_device ? h('div', {}, T('shot.from_physical')) : h('div', { class: 'dp-warn' }, T('shot.not_physical'))));
}
function targetCard(dep, t) {
  const { h, icon } = E();
  const stateCls = t.state === 'faulted' ? 'bad' : t.state === 'running' ? 'on' : t.state === 'stopped' ? '' : 'warn';
  let text = stateText(t.state);
  const sleepNote = t.asleep || t.link === 'overdue' || t.link === 'lost';
  const wake = wakeLine(t);
  if (t.state === 'waiting_wake') text = h('span', {}, t.next_wake_at ? [T('wake.updates_at', { time: hhmm(t.next_wake_at) }) + ' (', untilEl(t.next_wake_at), ')'] : T('wake.updates_unknown'));
  return h('div', { class: 'dp-target' + (t.state === 'faulted' ? ' bad' : '') },
    h('div', { class: 'dp-thead' }, h('span', { class: 'dot ' + stateCls }), h('b', {}, E().nameOf(t.node)), kindPill(t), h('span', { class: t.state === 'faulted' ? 'dp-bad' : 'muted' }, text)),
    t.state === 'waiting_wake' ? null : (sleepNote ? wake : null),
    h('div', { class: 'dp-line muted' }, h('span', {}, t.last_update ? E().agoEl(t.last_update, 'dp.last_update') : T('dp.never_updated'))),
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
  d.foot.append(h('button', { class: 'btn', onclick: d.close }, T('common.not_now')),
    h('button', { class: 'btn ' + (danger ? 'danger' : 'primary'), onclick: async () => { d.close(); await fn(); } }, okLabel));
}

/* Take an app off one device or off all of them. The dialog stays open when the Hub refuses (for example: the app is a page of a screen schedule). */
function removeDialog(dep) {
  const { h, icon, api, toast } = E();
  const d = dialog(T('remove.title', { app: dep.app }), 520);
  const targets = dep.targets.map(t => t.node), one = targets.length < 2;
  let pick = one ? 'all' : null;
  const err = h('div', { role: 'alert' });
  const data = h('input', { type: 'checkbox' });
  const dataNote = h('div', { class: 'dp-fine', style: { marginTop: 0 } }, T('remove.data_kept'));
  const go = h('button', { class: 'btn danger', disabled: !pick }, icon('trash'), T('remove.go'));
  const sync = () => {                          // the data belongs to the app, not to one device: it can only go with the last device
    data.disabled = pick !== 'all';
    if (data.disabled) data.checked = false;
    dataNote.hidden = pick === 'all' || pick === null;
    go.disabled = !pick;
  };
  const option = (value, label) => {
    const r = h('input', { type: 'radio', name: 'dp-remove' });
    r.addEventListener('change', () => { pick = value; sync(); });
    return h('label', { class: 'dp-node' }, r, h('div', { class: 'dp-ninfo' }, label));
  };
  put(d.body, one ? (targets.length ? h('div', {}, T('remove.from_one', { name: E().nameOf(targets[0]) })) : null)
    : [h('div', { class: 'dp-sub' }, T('remove.which')), h('div', { class: 'dp-nodes' }, option('all', T('remove.all', { n: targets.length })), targets.map(t => option(t, E().nameOf(t))))],
    h('p', { style: { margin: '6px 0 0' } }, T('remove.text')),
    h('label', { class: 'dp-node' }, data, h('div', { class: 'dp-ninfo' }, h('div', {}, T('remove.data')), h('div', { class: 'dp-fine', style: { marginTop: 0 } }, T('remove.data_text')))), dataNote, err);
  put(d.foot, h('button', { class: 'btn', onclick: d.close }, T('common.not_now')), go);
  sync();
  go.addEventListener('click', async () => {
    go.disabled = true;
    put(err);
    const body = { app: dep.app };
    if (pick !== 'all') body.nodes = [pick];
    if (data.checked) body.delete_data = true;
    try {
      const r = await api('/api/deploy/remove', body);
      if (!r.ok) throw new Error(r.message);
      d.close();
      toast(r.message);
    } catch (e) { put(err, h('div', { class: 'dp-note dp-bad' }, icon('alert'), e.message)); go.disabled = false; }
  });
}

// ------------------------------------------------------------------ 裝到裝置（對話框）
/* opts.vibe：{versions:[{n, commit, sentence, ok}]}（vibe 的版本，新的在後）。opts.version：預選的版本（commit 全碼或前 8 碼）。 */
D.open = async function open(app, opts = {}) {
  const { h, icon, api, act, toast } = E();
  if (!D.enabled()) { toast(NO_DEPLOY(), true); return; }
  const d = dialog(T('install.title'));
  const S = { app, version: null, picked: new Set(), chk: null, info: null, vmap: new Map(), confirmed: false, busy: false, seq: 0 };
  d.body.append(h('div', { class: 'muted' }, T('common.loading')));
  let vibe = opts.vibe || null;
  try {
    if (!vibe) { try { vibe = await api('/api/vibe/p/' + encodeURIComponent(app)); } catch (e) { vibe = null; } }
    S.info = await api('/api/deploy/app/' + encodeURIComponent(app));
    S.chk = await api('/api/deploy/check', { app, nodes: [], sim: false });
  } catch (e) { put(d.body, h('div', { class: 'err' }, icon('alert'), e.message)); put(d.foot, h('button', { class: 'btn', onclick: d.close }, T('common.close'))); return; }
  if (!d.alive()) return;
  for (const v of (vibe && vibe.versions) || []) if (v.commit) S.vmap.set(v.commit, v);
  const rows = S.info.versions;
  const byShort = s => rows.find(r => r.version === s || r.short === String(s).slice(0, 8));
  const latestVibe = vibe && vibe.versions && vibe.versions.length ? vibe.versions[vibe.versions.length - 1] : null;
  const want = opts.version || (latestVibe && latestVibe.commit) || (rows[0] && rows[0].version);
  S.version = (byShort(want) || rows[0] || {}).version || null;
  const dep = S.info.deployment;
  if (dep) dep.targets.forEach(t => S.picked.add(t.node));
  (opts.nodes || []).forEach(n => S.picked.add(n));                      // 「在哪裡跑」勾了某台：預選它（原本裝著的那些照舊）
  for (const n of S.chk.nodes) if (!n.fits) S.picked.delete(n.name);

  const vlabel = r => {
    const v = S.vmap.get(r.version);
    return vname(r.short, r.subject, v ? v.n : null) + (r.online ? '  ← ' + T('install.installed_now') : '') + (latestVibe && latestVibe.commit === r.version ? '  (' + T('install.current') + ')' : '');
  };
  const verSel = h('select', { 'aria-label': T('install.version_aria') }, rows.map(r => h('option', { value: r.version }, vlabel(r))));
  verSel.value = S.version || '';
  verSel.addEventListener('change', () => { S.version = verSel.value; recheck(); });
  const notes = h('div', { class: 'dp-notes' });
  const nodesBox = h('div', { class: 'dp-nodes' });
  const permBox = h('div', { class: 'dp-perm' });
  const goBtn = h('button', { class: 'btn primary', onclick: () => run() }, icon('rocket'), T('install.go'));
  const cancelBtn = h('button', { class: 'btn', onclick: d.close }, T('common.cancel'));

  const nodeRow = n => {
    const c = h('input', { type: 'checkbox', disabled: !n.fits });
    c.checked = S.picked.has(n.name) && n.fits;
    c.addEventListener('change', () => { c.checked ? S.picked.add(n.name) : S.picked.delete(n.name); recheck(); });
    const state = n.online ? T('state.online') : n.sleepy ? null : T('state.offline');
    const taken = (n.used_by || []).filter(x => x !== app);
    const conflict = S.chk && S.chk.conflicts.filter(x => x.node === n.name);
    return h('label', { class: 'dp-node' + (n.fits ? '' : ' no') },
      c, h('div', { class: 'dp-ninfo' },
        h('div', { class: 'dp-nhead' }, h('b', {}, E().nameOf(n.name)), kindPill(n), state ? h('span', { class: 'muted' }, state) : null),
        n.asleep ? wakeLine(Object.assign({}, n, { asleep: true })) : null,
        n.fits ? null : h('div', { class: 'dp-line dp-bad' }, icon('x'), T('install.no_fit', { why: n.reasons.join('; ') })),
        n.fits && taken.length ? h('div', { class: 'dp-line dp-warn' }, icon('warn'), T('install.taken', { apps: taken.join(T('sep')) }) + (conflict && conflict.length ? ' ' + T('install.will_replace') : '')) : null,
        dep && dep.targets.some(t => t.node === n.name) ? h('div', { class: 'dp-line muted' }, T('install.has_it')) : null));
  };
  const draw = () => {
    const chk = S.chk;
    const sel = byShort(S.version);
    const picked = S.picked.size > 0;
    const hard = picked || chk.nodes.length ? [] : chk.reasons;            // 還沒選裝置前：原因只有「沒有版本／app.toml 有問題」這類
    const blockers = picked ? chk.reasons : hard;
    put(notes, ...[
      S.info.dirty ? h('div', { class: 'dp-note' }, icon('info'), T('install.dirty')) : null,
      sel && sel.online ? h('div', { class: 'dp-note' }, icon('info'), T('install.same_installed'))
        : sel && sel.same_content && dep ? h('div', { class: 'dp-note' }, icon('info'), T('install.same_content')) : null,
      S.version && S.vmap.get(S.version) && S.vmap.get(S.version).ok === false ? h('div', { class: 'dp-note dp-warn' }, icon('warn'), T('install.version_failed')) : null,
      !rows.length ? h('div', { class: 'dp-note dp-bad' }, icon('alert'), S.info.message || T('install.no_versions')) : null,
      ...blockers.map(r => h('div', { class: 'dp-note dp-bad' }, icon('alert'), r))].filter(Boolean));
    put(nodesBox, ...(chk.nodes.length ? chk.nodes.slice().sort((a, b) => (b.fits - a.fits) || a.name.localeCompare(b.name)).map(nodeRow) : [h('div', { class: 'muted' }, chk.reasons.length ? T('install.cannot_list') : T('install.no_devices'))]));
    const p = chk.permissions || {};
    const uses = (p.uses || []).map(x => h('span', { class: 'chip' + ((p.new || []).includes(x) ? ' dp-new' : '') }, permText(x) + ((p.new || []).includes(x) ? ' ' + T('install.perm_new') : '')));
    put(permBox, ...(uses.length ? [h('div', { class: 'dp-sub' }, T('install.uses')), h('div', { class: 'chips' }, uses)] : []));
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
    h('div', { class: 'dp-sub' }, T('install.which_version')), verSel, notes,
    h('div', { class: 'dp-sub', style: { marginTop: '14px' } }, T('install.which_devices')), nodesBox, permBox,
    h('div', { class: 'dp-fine' }, T('install.fine')));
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
  const back = () => { S.busy = false; S.confirmed = false; put(d.body, h('div', { class: 'dp-sub' }, T('install.which_version')), verSel, notes, h('div', { class: 'dp-sub', style: { marginTop: '14px' } }, T('install.which_devices')), nodesBox, permBox,
    h('div', { class: 'dp-fine' }, T('install.fine_short'))); put(d.foot, cancelBtn, goBtn); draw(); recheck(); };
  const blocked = (title, reasons, extraBtn) => {
    S.busy = false;
    put(d.body, h('div', { class: 'dp-block' }, h('div', { class: 'dp-bhead dp-bad' }, icon('alert'), title),
      h('ul', {}, [...new Set(reasons)].map(r => h('li', {}, r)))));
    put(d.foot, h('button', { class: 'btn', onclick: back }, T('install.back')), extraBtn || null, h('button', { class: 'btn', onclick: d.close }, T('common.close')));
  };
  const run = async () => {
    if (S.busy) return;
    S.busy = true;
    const nodes = [...S.picked], version = S.version || undefined;
    const list = [{ st: 'active', text: T('install.step.check') }, { st: 'pending', text: T('install.step.apply') }, { st: 'pending', text: T('install.step.readback') }];
    showSteps(list);
    let c;
    try { c = await api('/api/deploy/check', { app, version, nodes, recheck: !!S.recheck }); } catch (e) { S.busy = false; back(); toast(e.message, true); return; }
    S.recheck = false;
    if (!d.alive()) return;
    S.chk = c;
    if (c.reasons.length) {
      const sim = c.sim_check && c.sim_check.ok === false;
      blocked(sim ? T('install.sim_failed') : T('install.cannot_now'), c.reasons,
        sim ? h('button', { class: 'btn', onclick: () => { S.recheck = true; run(); } }, icon('restart'), T('install.recheck')) : null);
      return;
    }
    if ((c.conflicts.length || c.needs_confirm.length) && !S.confirmed) { confirmView(c); return; }
    apply(c);
  };
  const confirmView = c => {
    const items = [];
    for (const x of c.conflicts) items.push(h('li', {}, T('install.conflict', { node: E().nameOf(x.node), what: I18N.kind(x.kind), app: x.used_by })));
    for (const p of c.needs_confirm) items.push(h('li', {}, T('install.new_perm', { perm: permText(p) })));
    put(d.body, h('div', { class: 'dp-block' }, h('div', { class: 'dp-bhead dp-warn' }, icon('warn'), T('install.confirm_first')), h('ul', {}, items)));
    put(d.foot, h('button', { class: 'btn', onclick: back }, T('install.not_now')),
      h('button', { class: 'btn primary', onclick: () => { S.confirmed = true; apply(c); } }, icon('check'), c.conflicts.length ? T('install.agree_replace') : T('install.agree')));
  };
  const apply = async c => {
    const list = [{ st: 'done', text: T('install.step.checked') }, { st: 'active', text: T('install.step.applying') }, { st: 'pending', text: T('install.step.readback') }];
    showSteps(list);
    let r;
    try {
      r = await api('/api/deploy/deploy', { app, version: S.version || undefined, nodes: [...S.picked], replace: c.conflicts.length > 0, confirm: c.needs_confirm, wait: 15 });
    } catch (e) { S.busy = false; back(); toast(e.message, true); return; }
    S.busy = false;
    if (!d.alive()) return;
    if (!r.ok) { blocked(r.message, (r.reasons && r.reasons.length ? r.reasons : [r.message])); return; }
    list[1] = { st: 'done', text: T('install.step.applied') };
    list[2] = { st: 'active', text: T('install.step.reading') };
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
      h('div', { class: 'dp-rhead' }, icon(faulted ? 'alert' : 'check'), h('b', {}, headline(dpl))),
      h('div', { class: 'dp-line muted' }, T('install.version_line', { v: verLabel(dpl) || '—' }) + '  ' + vname(dpl.short, dpl.subject, (S.vmap.get(dpl.version) || {}).n)),
      h('div', { class: 'dp-targets' }, dpl.targets.map(t => targetCard(dpl, t))),
      h('div', { class: 'dp-fine' }, dpl.targets.some(t => !t.real_device) ? T('install.not_physical_note') : '')));
    put(d.foot, h('button', { class: 'btn primary', onclick: d.close }, T('common.done')));
  };
};

/* 一句白話的安裝狀況，由結構化的資料組出來（Hub 寫的 headline 是單一語言，不用） */
function headline(dep) {
  const names = dep.targets.map(t => E().nameOf(t.node)).join(T('sep'));
  if (dep.state === 'faulted') return T('hl.faulted', { app: dep.app });
  if (dep.state === 'stopped') return T('hl.stopped', { app: dep.app });
  if (dep.state === 'not_running') return T('hl.not_running', { app: dep.app });
  if (dep.state === 'running') return dep.targets.length === 1 ? T('hl.running_one', { app: dep.app }) : T('hl.running', { app: dep.app, n: dep.targets.length });
  if (dep.state === 'waiting_wake') return T('hl.waiting', { app: dep.app, names: dep.targets.filter(t => t.state === 'waiting_wake').map(t => E().nameOf(t.node)).join(T('sep')) });
  return T('hl.applying', { app: dep.app, names });
}

// ------------------------------------------------------------------ settings of the installed version (part of the install panel)
/* The values, defaults and declarations come from the Hub (deployment.settings); the Hub's check is the only check: a refused value comes back as a
   sentence. What was typed but not saved is kept per app, so a page that is drawn again does not lose it. */
const drafts = new Map();
function settingsSection(app) {
  const { h, icon, api } = E();
  const S = { el: h('div', { class: 'dp-settings' }), sig: null };
  const mine = drafts.get(app) || new Map();
  drafts.set(app, mine);
  const errBox = h('div', { role: 'alert' });
  const saveBtn = h('button', { class: 'btn small primary', onclick: () => send({ values: Object.fromEntries(mine) }) }, icon('check'), T('settings.save'));
  const say = lines => put(errBox, lines.map(x => h('div', { class: 'dp-note dp-bad' }, icon('alert'), x)));
  const touched = () => { saveBtn.disabled = !mine.size; };
  const send = async body => {
    S.el.inert = true;                            // one change at a time: the Hub restarts the app for each
    say([]);
    try {
      const r = await api('/api/deploy/set_settings', Object.assign({ app }, body));
      if (!r.ok) say(r.reasons && r.reasons.length ? r.reasons : [r.message]);
      else {
        for (const k of [...Object.keys(body.values || {}), ...(body.reset || [])]) mine.delete(k);
        S.sig = null;
        if (r.deployment) S.update(r.deployment);
        E().toast(r.message);
      }
    } catch (e) { say([e.message]); }
    S.el.inert = false;
    touched();
  };
  const show = (v, d) => typeof v === 'boolean' ? T(v ? 'settings.on' : 'settings.off') : v === '' ? T('settings.empty_text') : typeof v === 'object' ? JSON.stringify(v) : String(v) + (d && d.unit ? ' ' + d.unit : '');
  const limits = d => !d ? null : d.kind === 'number' ? T(d.step > 1 ? 'settings.range_step' : 'settings.range', { min: d.min, max: d.max, step: d.step }) : d.kind === 'text' ? T('settings.max_len', { n: d.max_len }) : null;
  const item = (k, s) => {
    const d = (s.decls || {})[k], secret = (s.secret || []).includes(k);
    const def = s.defaults[k], eff = mine.has(k) ? mine.get(k) : s.effective[k], over = k in s.overrides;
    const kind = d ? d.kind : secret ? 'text' : { boolean: 'toggle', number: 'number', string: 'text' }[typeof def];
    const label = d ? d.label : k === 'interval_minutes' ? T('settings.interval') : k;
    const set = v => { if (!secret && v === s.effective[k]) mine.delete(k); else mine.set(k, v); touched(); };
    let input;
    if (kind === 'toggle') {
      const c = h('input', { type: 'checkbox', 'aria-label': label });
      const word = h('span', {}, show(!!eff));
      c.checked = !!eff;
      c.addEventListener('change', () => { word.textContent = show(c.checked); set(c.checked); });
      input = h('label', { class: 'switch' }, c, h('span', { class: 'track' }), word);
    } else if (kind === 'choice') {
      input = h('select', { 'aria-label': label }, [...new Set([...d.options, eff])].map(o => h('option', { value: o, selected: o === eff }, o)));
      input.addEventListener('change', () => set(input.value));
    } else if (kind === 'number') {
      input = h('input', { type: 'number', 'aria-label': label, min: d && d.min, max: d && d.max, step: d ? d.step : 'any', value: eff });
      input.addEventListener('input', () => set(input.value === '' ? null : Number(input.value)));        // an empty field is not 0: the Hub says what is wrong
    } else if (kind === 'text') {
      input = h('input', { type: secret ? 'password' : 'text', autocomplete: secret ? 'new-password' : 'off', 'aria-label': label, value: secret ? mine.get(k) || '' : eff, placeholder: secret ? T('settings.secret_ph') : '' });
      input.addEventListener('input', () => { if (secret && !input.value) { mine.delete(k); touched(); } else set(input.value); });
    } else input = h('div', { class: 'mono muted' }, show(def));                                        // a table or a list: only app.toml can change it
    return h('div', { class: 'dp-set' },
      h('div', { class: 'dp-setname' }, h('span', { title: k }, label), over ? h('span', { class: 'pill warn' }, T('settings.changed')) : null),
      h('div', { class: 'dp-setin' }, input, kind === 'number' && d && d.unit ? h('span', { class: 'muted' }, d.unit) : null,
        over ? h('button', { class: 'btn small ghost', onclick: () => send({ reset: [k] }) }, icon('undo'), T('settings.reset')) : null),
      h('div', { class: 'dp-sethint' }, [kind ? null : T('settings.fixed'), secret ? T('settings.secret_hint') : T('settings.default', { v: show(def, d) }), kind === 'number' || kind === 'text' ? limits(d) : null].filter(Boolean).join(' · ')));
  };
  S.update = dep => {
    const s = dep && dep.settings, keys = Object.keys((s && s.defaults) || {});
    const sig = JSON.stringify([dep && dep.version, s]);
    if (sig === S.sig) return;                    // nothing new: leave the fields alone, somebody may be typing
    S.sig = sig;
    S.el.hidden = !dep;
    for (const k of [...mine.keys()]) if (!keys.includes(k)) mine.delete(k);
    put(S.el, h('h3', {}, T('settings.title')), keys.length ? [h('div', { class: 'dp-line muted' }, T('settings.hint')), keys.map(k => item(k, s)), errBox, h('div', { class: 'dp-acts' }, saveBtn)]
      : h('div', { class: 'dp-line muted' }, T('settings.none')));
    touched();
  };
  return S;
}

// ------------------------------------------------------------------ 安裝狀態（App 頁）
/* ctx：{latest(): 現在這一版的 commit（沒有 vibe 紀錄就是 null）, vmap(): Map(commit → {n, sentence}), versions(): vibe 的版本清單} */
D.panel = function panel(app, ctx) {
  const { h, icon, api, act, toast } = E();
  const root = h('div', { class: 'dp-main' });
  const settings = settingsSection(app);
  const P = { el: h('div', { class: 'card panel dp-panel' }, root, settings.el), info: null, key: null };
  const vmap = () => (ctx && ctx.vmap && ctx.vmap()) || new Map();
  const fetchInfo = async () => {
    try { P.info = await api('/api/deploy/app/' + encodeURIComponent(app)); } catch (e) { P.info = null; }
    draw();
  };
  const head = (...kids) => h('div', { class: 'dp-phead' }, h('h2', {}, icon('rocket'), ' ' + T('panel.title')), h('div', { class: 'grow' }), ...kids);
  const draw = () => {
    settings.update(D.enabled() ? D.deployment(app) : null);
    if (!D.enabled()) {
      put(root, head(), h('div', { class: 'dp-line muted' }, icon('info'), T('panel.no_live')));
      return;
    }
    const dep = D.deployment(app);
    const openBtn = (label, ver) => h('button', { class: 'btn small primary', onclick: () => D.open(app, { version: ver, vibe: ctx && ctx.vibe && ctx.vibe() }) }, icon('rocket'), label);
    if (!dep) { put(root, head(), h('div', { class: 'dp-line muted' }, T('panel.not_installed'))); return; }
    const latest = ctx && ctx.latest && ctx.latest();
    const rows = (P.info && P.info.versions) || [];
    const lrow = latest ? rows.find(r => r.version === latest) : rows[0];
    const same = latest ? (latest === dep.version || !!(lrow && lrow.same_content)) : (!rows.length || !!(rows[0] && (rows[0].online || rows[0].same_content)));
    const vm = vmap();
    const onN = (vm.get(dep.version) || {}).n, curN = latest ? (vm.get(latest) || {}).n : null;
    const faulted = dep.state === 'faulted';
    const pillCls = faulted ? 'bad' : dep.state === 'running' ? 'on' : dep.state === 'stopped' ? '' : 'warn';
    const acts = [];
    if (faulted || dep.state === 'stopped') acts.push(h('button', { class: 'btn small', onclick: () => act(() => api('/api/deploy/retry', { app }).then(r => { if (!r.ok) throw new Error(r.message); toast(r.message); return r; })) }, icon('restart'), T('panel.retry')));
    if (dep.previous) acts.push(h('button', { class: 'btn small', onclick: () => confirmDialog(T('panel.rollback'), T('panel.rollback_text', { prev: dep.previous }), T('panel.rollback'), async () => {
      const r = await act(() => api('/api/deploy/rollback', { app, wait: 15 }));
      if (r) toast(r.message, !r.ok);
    }) }, icon('undo'), T('panel.rollback')));
    if (dep.state !== 'stopped') acts.push(h('button', { class: 'btn small danger', onclick: () => confirmDialog(T('panel.stop'), T('panel.stop_text'), T('panel.stop'), async () => {
      const r = await act(() => api('/api/deploy/stop', { app }));
      if (r) toast(r.message, !r.ok);
    }, true) }, icon('square'), T('panel.stop')));
    acts.push(h('button', { class: 'btn small danger', onclick: () => removeDialog(dep) }, icon('trash'), T('remove.button')));
    const fault = dep.fault ? h('div', { class: 'dp-fault' }, icon('alert'), h('div', {}, h('div', {}, dep.fault.reason),
      (dep.fault.errors || []).slice(-2).map(e => h('div', { class: 'muted dp-err' }, e)))) : null;
    put(root, head(),
      h('div', { class: 'dp-vline' }, h('span', { class: 'dot ' + pillCls }), h('b', {}, stateText(dep.state)),
        h('span', {}, ' · ' + T('panel.installed_is', { v: verLabel(dep) || '—' }))),
      h('div', { class: 'dp-line muted' }, headline(dep)),
      fault,
      same ? h('div', { class: 'dp-same' }, icon('check'), latest ? T('panel.same_as_current') : T('panel.same_as_latest'))
        : h('div', { class: 'dp-diff' }, icon('warn'), h('div', {}, h('div', {}, T('panel.changed')),
          h('div', { class: 'muted' }, T('panel.installed_detail', { v: vname(dep.short, dep.subject, onN) }) + (lrow ? ' ' + T('panel.yours_detail', { v: vname(lrow.short, lrow.subject, curN) }) : '')),
          h('div', { style: { marginTop: '8px' } }, openBtn(T('panel.update'), latest || (rows[0] && rows[0].version))))),
      acts.length ? h('div', { class: 'dp-acts' }, acts) : null,
      h('div', { class: 'dp-targets' }, dep.targets.map(t => targetCard(dep, t))),
      P.info && P.info.dirty ? h('div', { class: 'dp-line muted' }, icon('info'), T('panel.dirty')) : null);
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
  const btn = h('button', { class: 'btn small primary', disabled: !ok, title: ok ? T('install.button_hint') : NO_DEPLOY(), onclick: () => D.open(app, opts.open ? opts.open() : {}) }, icon('rocket'), T('install.button'));
  const note = ok ? null : h('div', { class: 'dp-offnote' }, icon('info'), NO_DEPLOY());
  return { btn, note };
};

/* 版本卡上的捷徑 */
D.versionButton = function versionButton(app, commit, okVersion, vibe) {
  const { h, icon } = E();
  const ok = D.enabled() && !!commit && okVersion !== false;
  return h('button', { class: 'btn small', disabled: !ok, title: !D.enabled() ? NO_DEPLOY() : !commit ? T('install.no_commit') : okVersion === false ? T('install.failed_version') : T('install.this_version'),
    onclick: () => D.open(app, { version: commit, vibe }) }, icon('rocket'), T('install.button'));
};

// ------------------------------------------------------------------ 首頁的裝置卡片
D.fillNode = function fillNode(el, n) {
  const { h, icon, ago } = E();
  const d = n.deploy;
  if (!d) { put(el, ); el.hidden = true; return; }
  el.hidden = false;
  const kids = [];
  const run = d.runs[0];
  if (!d.runs.length && !(d.drafts || []).length) kids.push(h('div', { class: 'dp-line muted' }, icon('rocket'), T('node.no_apps')));
  for (const r of d.runs) {
    const bad = r.state === 'faulted';
    const asleepWait = r.state === 'waiting_wake' && d.next_wake_at ? T('wake.updates_at', { time: hhmm(d.next_wake_at) }) : null;
    kids.push(h('div', { class: 'dp-line' + (bad ? ' dp-bad' : '') }, icon(bad ? 'alert' : 'rocket'),
      h('span', {}, h('a', { class: 'dp-link', href: '#/make/' + encodeURIComponent(r.app) }, r.app), ' ' + (verLabel(r) || '')),
      h('span', { class: 'pill ' + (bad ? 'bad' : r.state === 'running' ? '' : 'warn'), title: asleepWait || '' }, asleepWait || stateText(r.state))));
  }
  for (const sc of d.schedules || []) {                         // 螢幕排程（只讀）：時段、頁面、現在是哪一頁
    kids.push(h('div', { class: 'dp-line' }, icon('info'),
      h('span', {}, T('sched.title') + ' ' + sc.slots.map(x => x.start + '–' + x.end + ' ' + (x.freeze ? T('sched.freeze') : x.pages.join(' → ')) + (x.current ? ' ' + T('sched.now') : '')).join('; '))));
    const now = sc.now;
    kids.push(h('div', { class: 'dp-line muted' }, icon('info'),
      h('span', {}, T('sched.page', { i: now.index + 1, n: now.pages, page: now.page || T('sched.no_page') }) +
        (now.keys_lent ? ' ' + T('sched.keys', { prev: sc.keys.prev, next: sc.keys.next }) : ' ' + T('sched.one_page')))));
    if (sc.wake_warning) kids.push(h('div', { class: 'dp-line dp-bad' }, icon('alert'),
      h('span', {}, T('sched.wake_warning', { app: sc.wake_warning.app || T('sched.no_page'), n: sc.wake_warning.consecutive_missed }))));
  }
  for (const dr of d.drafts || []) {                            // 草稿佔著這台模擬裝置的畫面：看得出是哪個 App 的草稿
    kids.push(h('div', { class: 'dp-line' + (dr.state === 'failed' ? ' dp-bad' : '') }, icon('info'), h('span', {}, h('a', { class: 'dp-link', href: '#/make/' + encodeURIComponent(dr.app) }, T('rt.draft_of', { app: dr.app })))));
  }
  const w = wakeLine({ asleep: d.asleep, next_wake_at: d.next_wake_at, link: d.link });
  if (w) kids.push(w);
  else if (d.sleepy) kids.push(h('div', { class: 'dp-line muted' }, icon('moon'), T('wake.sleepy_note')));
  const shown = n.screens.length ? n.screens[0].updated : null;
  if (!n.online && run && run.last_update && shown && shown < run.last_update - 1) {
    kids.push(h('div', { class: 'dp-line dp-warn' }, icon('info'), T('shot.stale')));
  }
  if (!n.online && run && run.evidence) {
    const url = evUrl(run.app, n.name, run.evidence);
    kids.push(h('div', { class: 'dp-shotbox' }, h('img', { class: 'dp-shot', src: url, alt: T('shot.last_alt', { name: E().nameOf(n.name) }), style: { maxHeight: '110px', width: 'auto' }, onclick: () => E().lightbox(url) }),
      h('div', { class: 'dp-cap' }, h('div', {}, E().agoEl(run.last_update, 'shot.last_read')), run.evidence_real ? null : h('div', { class: 'dp-warn' }, T('shot.not_physical_short')))));
  }
  put(el, ...kids);
};

// ------------------------------------------------------------------ 小專案列表：上線中的
D.appsSection = function appsSection() {
  const { h, icon } = E();
  const s = D.state();
  const box = h('div', { class: 'apps', style: { marginBottom: '16px' } });
  if (!s || (!s.deployments.length && !(s.available || []).length)) return null;
  if (s.deployments.length) box.append(h('h2', {}, T('apps.installed')), ...s.deployments.map(d => h('div', { class: 'card app' },
    h('div', {}, h('div', { class: 'name' }, h('a', { href: '#/make/' + encodeURIComponent(d.app) }, d.app),
      h('span', { class: 'pill ' + (d.state === 'faulted' ? 'bad' : d.state === 'running' ? '' : 'warn') }, stateText(d.state)),
      d.source ? h('span', { class: 'pill', title: T('app.source', { label: d.source.label }) }, d.source.label) : null),
      h('div', { class: 'sum' }, [verLabel(d), headline(d)].filter(Boolean).join(' · '))))));
  const avail = s.available || [];
  if (avail.length) box.append(h('h2', {}, T('apps.available')), ...avail.map(v => h('div', { class: 'card app' },
    h('div', {}, h('div', { class: 'name' }, h('a', { href: '#/make/' + encodeURIComponent(v.id) }, v.id),
      h('span', { class: 'pill warn' }, T('apps.not_installed')), v.source ? h('span', { class: 'pill', title: T('app.source', { label: v.source.label }) }, v.source.label) : null),
      h('div', { class: 'sum' }, (v.summary || T('app.no_summary')) + (v.version ? ' · ' + T('apps.installable') : ' · ' + T('apps.no_commit')))))));
  return box;
};

/* 讓這個 App 在某一台裝置上停止（其他裝置照舊）：問過再做 */
D.stopOn = (app, node) => {
  const { act, api, toast } = E();
  const name = E().nameOf(node);
  confirmDialog(T('rt.stop_title', { name }), T('rt.stop_text', { name }), T('rt.stop_here'), async () => {
    const r = await act(() => api('/api/deploy/stop', { app, nodes: [node] }));
    if (r) toast(r.message, !r.ok);
  }, true);
};
D.kindPill = kindPill;
D.NO_DEPLOY = NO_DEPLOY;
D.verLabel = verLabel;
window.Deploy = D;
})();
