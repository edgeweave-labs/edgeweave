/* EdgeWeave 工作台：原生 JS、沒有框架、沒有打包。畫面一律是從裝置讀回的 PNG（伺服器端的 display.scene.snapshot），
   這裡不另外實作渲染器。即時更新靠 Server-Sent Events。所有看得到的字都經過 T()（語言檔在 i18n/，見 i18n.js）。 */
(() => {
'use strict';

// ------------------------------------------------------------------ 小工具
const store = { hub: {}, nodes: [], apps: [], timeline: [], offset: 0, connected: false, boards: null, ready: false, deploy: null, devices: null };
const TL_MAX = 1500;

function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === false || v == null) continue;
    if (k === 'class') el.className = v;
    else if (k === 'html') el.innerHTML = v;
    else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'style' && typeof v === 'object') Object.assign(el.style, v);
    else if (k === 'data') Object.assign(el.dataset, v);
    else if (v === true) el.setAttribute(k, '');
    else el.setAttribute(k, v);
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid == null || kid === false) continue;
    el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  return el;
}
function icon(name, cls) {
  const s = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  s.setAttribute('viewBox', '0 0 24 24');
  s.setAttribute('class', 'i' + (cls ? ' ' + cls : ''));
  s.setAttribute('aria-hidden', 'true');
  s.innerHTML = (window.ICONS || {})[name] || '';
  return s;
}
const nowS = () => Date.now() / 1000 + store.offset;
function ago(ts) {
  if (ts == null) return '—';
  const d = Math.max(0, nowS() - ts);
  if (d < 5) return T('time.just_now');
  if (d < 60) return T('time.sec_ago', { n: Math.floor(d) });
  if (d < 3600) return T('time.min_ago', { n: Math.floor(d / 60) });
  if (d < 86400) return T('time.hour_ago', { n: Math.floor(d / 3600) });
  const t = new Date(ts * 1000);
  return `${t.getMonth() + 1}/${t.getDate()} ${clock(ts)}`;
}
/* 月/日（給「更新日期」用；不顯示年、不顯示 UTC） */
function shortDate(ts) { const t = new Date(ts * 1000); return `${t.getMonth() + 1}/${t.getDate()}`; }
function clock(ts) {
  const t = new Date(ts * 1000);
  const p = n => String(n).padStart(2, '0');
  return `${p(t.getHours())}:${p(t.getMinutes())}:${p(t.getSeconds())}`;
}
/* fmt：語言檔的字（有 {ago} 的那種，例如「Updated {ago}」）；沒給就只顯示「多久前」 */
const agoText = (ts, fmt) => fmt ? T(fmt, { ago: ago(ts) }) : ago(ts);
function agoEl(ts, fmt) {
  return h('span', { data: { ago: ts, fmt: fmt || '' } }, agoText(ts, fmt));
}
setInterval(() => {
  document.querySelectorAll('[data-ago]').forEach(el => { el.textContent = agoText(+el.dataset.ago, el.dataset.fmt); });
}, 1000);

let toastTimer = null;
function toast(msg, bad) {
  document.querySelectorAll('.toast').forEach(t => t.remove());
  const t = h('div', { class: 'toast' + (bad ? ' bad' : ''), role: 'status' }, msg);
  document.body.append(t);
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.remove(), bad ? 6000 : 2500);
}
/* 伺服器用請求的語言寫錯誤訊息和時間軸：每個 API 呼叫都帶 ?lang= */
const withLang = path => path + (path.includes('?') ? '&' : '?') + 'lang=' + encodeURIComponent(I18N.lang);
/* keepalive: the request is finished even when the page is being closed */
async function api(path, body, keepalive) {
  const opt = body === undefined ? {} : { keepalive: !!keepalive, method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Weave-Wb': '1' }, body: JSON.stringify(body) };
  let r;
  try { r = await fetch(withLang(path), opt); } catch (e) { throw new Error(T('common.cannot_reach')); }
  let j = {};
  try { j = await r.json(); } catch (e) { /* 不是 JSON */ }
  if (!r.ok || j.ok === false && j.error && !j.results) throw new Error(j.error || ('HTTP ' + r.status));
  return j;
}
async function act(fn, okMsg) {
  try { const r = await fn(); if (okMsg) toast(okMsg); return r; } catch (e) { toast(e.message, true); return null; }
}
function lightbox(src) {
  const box = h('div', { class: 'lightbox', onclick: () => box.remove() }, h('img', { src }));
  document.body.append(box);
}
function modal(title, body, actions) {
  const box = h('div', { class: 'lightbox', style: { cursor: 'default' }, onclick: e => { if (e.target === box) box.remove(); } },
    h('div', { class: 'card', style: { padding: '20px', width: 'min(92vw, 560px)', maxHeight: '88vh', overflow: 'auto' } },
      h('div', { class: 'page-head', style: { marginBottom: '12px' } }, h('h2', { style: { margin: 0, flex: 1, fontSize: '17px' } }, title),
        h('button', { class: 'btn small ghost', 'aria-label': T('common.close'), onclick: () => box.remove() }, icon('x'))),
      body, actions));
  document.body.append(box);
  return box;
}

// ------------------------------------------------------------------ 螢幕（整數倍放大，像素不模糊）
const fitters = new Set();
const ro = new ResizeObserver(es => es.forEach(e => e.target._fit && e.target._fit()));
function fitScreen(stage, frame, img, w, h2, maxH) {
  const fit = () => {
    const cw = stage.clientWidth;
    if (!cw) return;
    const cs = getComputedStyle(frame);
    const padX = parseFloat(cs.paddingLeft) + parseFloat(cs.paddingRight);
    const padY = parseFloat(cs.paddingTop) + parseFloat(cs.paddingBottom);
    const dpr = window.devicePixelRatio || 1;
    const raw = Math.min((cw - padX) * dpr / w, (maxH - padY) * dpr / h2);
    const k = raw >= 1 ? Math.floor(raw) : raw;           // whole-pixel steps when it fits at 1:1 or more; a screen wider than its box (800 px in a narrow column) is scaled down, not cut off
    img.style.width = (w * k / dpr) + 'px';
    img.style.height = (h2 * k / dpr) + 'px';
  };
  stage._fit = fit;
  ro.observe(stage);
  requestAnimationFrame(fit);
}
const BLANK = 'data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7';

/* 一塊螢幕：外框（電子紙／LCD 外觀不同）＋從節點讀回的圖。回傳 {el, update(node, scr, src)}。 */
function screenView(node, scr, opts = {}) {
  const base = opts.base || '';          // App 的模擬環境的網址前綴（/f/<名稱>）；主工作台是空的
  const kind = scr.refresh === 'slow' ? 'epaper' : 'lcd';
  const img = h('img', { alt: T('screen.alt', { name: nameOf(node.name) }), draggable: 'false', width: scr.width, height: scr.height, src: BLANK });
  const frame = h('div', { class: 'frame ' + kind }, img);
  const stage = h('div', { class: 'stage' }, frame);
  const view = { el: stage, img, frame, cur: null };
  if (scr.readable === false) {          // the device does not offer its picture: say so instead of an empty frame
    frame.replaceWith(h('div', { class: 'noread' }, icon('info'), h('span', {}, T('screen.no_readback'))));
    view.update = () => {};
    return view;
  }
  view.update = (n, s, src) => {
    frame.classList.toggle('offline', !n.online);
    const touch = n.touches.length && n.mode === 'sim' && n.online;
    frame.classList.toggle('touchable', !!touch);
    const want = src || (s.ver ? `${base}/api/screen/${encodeURIComponent(n.name)}/${encodeURIComponent(s.cap)}.png?v=${s.ver}` : BLANK);
    if (view.cur !== want) { view.cur = want; img.src = want; }
    img.style.background = s.ver ? '' : '#1b1c1f';
  };
  const at = ev => {
    const r = img.getBoundingClientRect();
    return [Math.min(scr.width - 1, Math.max(0, Math.floor((ev.clientX - r.left) / r.width * scr.width))),
      Math.min(scr.height - 1, Math.max(0, Math.floor((ev.clientY - r.top) / r.height * scr.height)))];
  };
  let path = null;                       // the finger on the picture: where it went, one point for every 12 screen pixels
  img.style.touchAction = 'none';
  img.addEventListener('pointerdown', ev => {
    const n = view.node;
    if (!n || !n.touches.length || n.mode !== 'sim' || !n.online || ev.button) return;
    path = [at(ev)];
    img.setPointerCapture(ev.pointerId);
  });
  img.addEventListener('pointermove', ev => {
    if (!path) return;
    const p = at(ev), q = path[path.length - 1];
    if (Math.hypot(p[0] - q[0], p[1] - q[1]) >= 12 && path.length < 63) path.push(p);
  });
  img.addEventListener('pointercancel', () => { path = null; });
  img.addEventListener('pointerup', ev => {
    const n = view.node, points = path;
    path = null;
    if (!points) return;
    const m = h('span', { class: 'tap', style: { left: (ev.clientX - frame.getBoundingClientRect().left) + 'px', top: (ev.clientY - frame.getBoundingClientRect().top) + 'px' } });
    frame.append(m);
    setTimeout(() => m.remove(), 600);
    act(() => api(base + '/api/touch', { node: n.name, cap: n.touches[0].cap, ...(points.length > 1 ? { points: [...points, at(ev)] } : { x: points[0][0], y: points[0][1] }) }));
  });
  fitScreen(stage, frame, img, scr.width, scr.height, opts.maxH || 640);
  return view;
}

/* A button of a device: a click is a click, holding it for HOLD_MS is a long press (sent when it starts to count, like on a device). */
const HOLD_MS = 700;
function pressButton(label, send) {
  let timer = null, held = false;
  const stop = () => { clearTimeout(timer); timer = null; };
  return h('button', { class: 'btn', title: T('ctrl.hold_hint'),
    onpointerdown: ev => { held = false; if (!ev.button) timer = setTimeout(() => { held = true; send('long'); }, HOLD_MS); },
    onpointerup: stop, onpointerleave: stop, onpointercancel: stop, oncontextmenu: ev => ev.preventDefault(),
    onclick: () => { stop(); if (held) held = false; else send('click'); } }, label);
}

/* 模擬裝置的操作區：按鈕列、感測值滑桿。實體裝置、離線的裝置沒有這一區（不能操作的就不顯示）。 */
function controlsView(node, base = '') {
  const root = h('div', { class: 'ctrl' });
  const sensors = new Map();
  const build = n => {
    root.replaceChildren();
    sensors.clear();
    if (n.mode !== 'sim' || !n.online) return;
    if (n.buttons.length) {
      root.append(h('div', { class: 'row' }, h('span', { class: 'lab' }, T('ctrl.buttons')),
        n.buttons.map(b => pressButton(b.label, value => act(() => api(base + '/api/inject', { node: n.name, cap: b.cap, value })))),
        h('span', { class: 'muted' }, T('ctrl.hold_hint'))));
    }
    if (n.engine === 'firmware') {
      root.append(h('div', { class: 'row' }, h('button', { class: 'btn', onclick: () => act(() => api(base + '/api/inject', { node: n.name, cap: 'sim', value: 'power_cycle' })) }, T('ctrl.power_cycle'))));
    }
    for (const s of n.sensors) {
      const slabel = T('ctrl.sensor.' + s.kind);
      const num = h('input', { type: 'number', placeholder: '—', min: s.min, max: s.max, step: s.step, 'aria-label': slabel });
      const rng = h('input', { type: 'range', min: s.min, max: s.max, step: s.step, 'aria-label': slabel });
      const send = v => { if (v === '' || isNaN(+v)) return; act(() => api(base + '/api/inject', { node: n.name, cap: s.cap, value: +v })); };
      rng.addEventListener('input', () => { num.value = rng.value; rng.dataset.active = '1'; });
      rng.addEventListener('change', () => { delete rng.dataset.active; send(rng.value); });
      num.addEventListener('change', () => { rng.value = num.value; send(num.value); });
      sensors.set(s.cap, { rng, num });
      root.append(h('div', { class: 'sensor' }, h('span', { class: 'name' }, slabel), rng, h('span', { class: 'val' }, num, h('span', { class: 'muted' }, s.unit))));
    }
    if (n.touches.length) root.append(h('div', { class: 'hint' }, icon('hand'), T('ctrl.touch_hint')));
  };
  const sig = n => [n.mode, n.online, n.buttons.map(b => b.cap).join(), n.sensors.map(s => s.cap).join(), n.touches.length].join('|');
  let last = null;
  return {
    el: root,
    update(n) {
      const s = sig(n);
      if (s !== last) { last = s; build(n); }
      for (const sn of n.sensors) {
        const e = sensors.get(sn.cap);
        if (!e || sn.value == null || e.rng.dataset.active || document.activeElement === e.num) continue;
        e.rng.value = sn.value; e.num.value = sn.value;
      }
    },
  };
}

/* 物理或模擬、還沒加入：不寫「只能看」這種每張卡都重複的話 */
function modePill(n) {
  const kind = (n.deploy && n.deploy.kind) || n.kind;
  if (kind === 'fw-host') return h('span', { class: 'pill' }, T('pill.fw_host'));
  if (kind === 'service') return h('span', { class: 'pill' }, T('pill.service'));
  if (n.mode !== 'sim' && kind === 'unknown') return h('span', { class: 'pill warn' }, T('pill.not_added'));
  const fw = n.engine === 'firmware';
  return n.mode === 'sim' ? h('span', { class: 'pill' + (fw ? ' accent' : ''), title: fw ? T('engine.firmware.hint') : T('engine.scene.hint') }, T('pill.simulated') + '・' + (fw ? T('engine.firmware') : T('engine.scene'))) : h('span', { class: 'pill accent' }, T('pill.physical'));
}
/* The state dot, worded like `weave device list`: a device that sleeps between wake-ups (the Live Hub says sleepy) is Asleep until its
   expected wake time has passed; only when it did not wake in time (overdue / lost) is it Offline. Without a Live Hub: Online / Offline. */
function onlinePill(n) {
  const d = n.deploy;
  let cls = '', text = T('state.offline');
  if (n.online) { cls = 'on'; text = T('state.online'); }
  else if (d && d.sleepy && d.link === 'sleeping') { cls = 'warn'; text = T('dev.state.asleep_unknown'); }
  return h('span', { class: 'pill', style: { border: 0, padding: 0 } }, h('span', { class: 'dot ' + cls }), text);
}
/* 裝置給人看的名字：改過名就是新名字，沒有就是裝置自己的 id */
function nameOf(id) {
  const d = store.devices && store.devices.enabled ? store.devices.devices.find(x => x.name === id) : null;
  return (d && d.label) || id;
}
function screenMeta(n, s) {
  const bits = [];
  if (s.ver) {
    bits.push(h('span', {}, icon('clock'), agoEl(s.updated, 'screen.updated')));
    if (s.app) bits.push(h('span', {}, IA.drawing([s.app])));
  } else if (s.readable !== false) bits.push(h('span', {}, T('screen.none')));
  bits.push(h('span', {}, s.refresh === 'slow' ? T('screen.slow') : T('screen.fast')));
  if (s.draws === false) bits.push(h('span', {}, T('screen.view_only')));
  if (s.sleepy) bits.push(h('span', {}, T('screen.sleepy')));
  if (!s.readback_ok) bits.push(h('span', { style: { color: 'var(--bad)' } }, icon('warn'), T('screen.identity_bad')));
  return bits;
}

// ------------------------------------------------------------------ 時間軸列
const LVL_ICON = { ok: 'check', info: 'dot', warn: 'warn', error: 'alert' };
function evRow(item) {
  const tx = h('div', { class: 'tx' }, item.text);
  const row = h('div', { class: 'row-ev ' + item.lvl + (item.main ? '' : ' detail'), data: { n: item.n }, role: 'button', tabindex: 0 },
    h('div', { class: 'tm' }, clock(item.wall)), h('div', { class: 'ic' }, icon(LVL_ICON[item.lvl] || 'dot')), tx);
  const body = h('div', {});
  tx.append(body);
  if (item.rejected != null) loadReject(item.rejected, body);
  let rawEl = null;
  const toggle = async ev => {
    if (ev && ev.target.closest && ev.target.closest('.reject')) return;
    if (rawEl) { rawEl.remove(); rawEl = null; return; }
    rawEl = h('pre', { class: 'raw' }, T('common.loading'));
    body.append(rawEl);
    try {
      const raw = await (await fetch('/api/event/' + item.n)).json();
      rawEl.textContent = JSON.stringify(raw, null, 2);
    } catch (e) { rawEl.textContent = T('ev.raw_gone'); }
  };
  row.addEventListener('click', toggle);
  row.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggle(e); } });
  return row;
}
async function loadReject(id, into) {
  try {
    const r = await api('/api/rejected/' + id);
    const els = r.info.elements;
    const bad = els.filter(e => !e.ok);
    const lis = (bad.length > 6 ? bad.slice(0, 6) : els).map(e => h('li', { class: e.ok ? '' : 'bad' },
      h('span', { class: 'n' }, e.n), e.kind_label + (e.text ? ' “' + e.text + '”' : ''), e.ok ? '' : ': ' + e.reason + (e.outside ? ' ' + T('rej.outside') : '')));
    const ok = els.length - bad.length;
    into.append(h('div', { class: 'reject' }, h('img', { src: r.png, alt: T('rej.alt'), onclick: () => lightbox(r.png) }),
      h('ul', {}, lis, h('li', { class: 'muted' }, T('rej.legend', { w: r.screen.width, h: r.screen.height, ok })))));
  } catch (e) { /* 已經不在了就不附圖 */ }
}

// ------------------------------------------------------------------ 頁面：裝置
function addBoardDialog() {
  const sel = { board: null };
  const nameIn = h('input', { type: 'text', placeholder: T('addsim.name_ph'), maxlength: 32, style: { width: '100%' } });
  const list = h('div', { class: 'boards' }, T('common.loading'));
  const go = h('button', { class: 'btn primary', disabled: true }, icon('plus'), T('addsim.go'));
  const box = modal(T('addsim.title'), h('div', {}, h('div', { class: 'muted', style: { marginBottom: '10px', fontSize: '13.5px' } }, T('addsim.intro')), list, nameIn),
    h('div', { style: { marginTop: '16px', display: 'flex', justifyContent: 'flex-end' } }, go));
  (async () => {
    store.boards = store.boards || (await api('/api/boards')).boards;
    list.replaceChildren(...store.boards.map(b => {
      const r = h('input', { type: 'radio', name: 'board' });
      const lab = h('label', { class: 'boardpick' }, r, h('span', { style: { flex: 1 } }, h('div', {}, b.name),
        h('div', { class: 'muted', style: { fontSize: '12.5px' } }, b.screen ? T('model.screen_line', { w: b.screen.width, h: b.screen.height, colors: b.screen.palette.length, type: b.screen.refresh === 'slow' ? T('screen.type_epaper') : T('screen.type_lcd') }) : T('model.no_screen'))));
      r.addEventListener('change', () => { sel.board = b.id; go.disabled = false; list.querySelectorAll('.boardpick').forEach(x => x.classList.remove('on')); lab.classList.add('on'); });
      return lab;
    }));
  })().catch(e => { list.textContent = e.message; });
  go.addEventListener('click', async () => {
    go.disabled = true;
    const r = await act(() => api('/api/sim/add', { board: sel.board, name: nameIn.value }));
    if (r) { box.remove(); toast(T('addsim.added', { name: r.name })); } else go.disabled = false;
  });
}

/* 移除的按鈕：這個工作台自己起的模擬裝置直接收掉；Live Hub 記著的、現在離線也沒裝 App 的裝置，走「我的裝置」的移除（確認後可復原）。 */
function removeControl(n) {
  if (n.removable) {
    return [h('button', { class: 'btn small ghost danger', 'aria-label': T('node.remove_aria', { name: nameOf(n.name) }), title: T('node.remove_sim'),
      onclick: async () => { if (confirm(T('node.remove_sim_confirm', { name: n.name }))) act(() => api('/api/sim/remove', { name: n.name })); } }, icon('trash'))];
  }
  const d = window.Devs && window.Devs.find(n.name);
  if (d && d.removable) {
    return [h('button', { class: 'btn small ghost danger', 'aria-label': T('node.remove_aria', { name: nameOf(n.name) }), title: T('devices.remove'),
      onclick: () => window.Devs.confirmRemove(d) }, icon('trash'))];
  }
  return [];
}

function nodeCard(n) {
  const cards = [];
  const head = h('div', { class: 'node-head' });
  const body = h('div', {});
  const ctrl = controlsView(n);
  const depl = h('div', { class: 'dp-node-slot', hidden: true });       // Live Hub：裝著哪些 App、哪一版、下次醒來
  const card = h('div', { class: 'card node', data: { name: n.name } }, head, body, depl, ctrl.el);
  const screens = new Map();
  const open = () => { location.hash = '#/node/' + encodeURIComponent(n.name); };
  const view = {
    el: card,
    update(n2) {
      n = n2;
      head.replaceChildren(h('div', { class: 'grow', onclick: open, role: 'link', tabindex: 0, onkeydown: e => { if (e.key === 'Enter') open(); } },
        h('div', { class: 'title' }, nameOf(n.name)), h('div', { class: 'sub' }, n.board_name)),
        modePill(n), onlinePill(n), ...removeControl(n));
      if (!n.screens.length) {
        body.replaceChildren(h('div', { class: 'hint', style: { justifyContent: 'center', padding: '22px 0' } }, IA.summarizeCaps(n.caps).map(c => c.label).join(T('sep')) || T('node.no_caps')));
      }
      const seen = new Set();
      for (const s of n.screens) {
        seen.add(s.cap);
        let e = screens.get(s.cap);
        if (!e) {
          const sv = screenView(n, s);
          const meta = h('div', { class: 'meta' });
          const wrap = h('div', {}, sv.el, meta);
          e = { sv, meta, wrap };
          screens.set(s.cap, e);
          body.append(wrap);
        }
        e.sv.node = n;
        e.sv.update(n, s);
        e.meta.replaceChildren(...screenMeta(n, s));
      }
      for (const [cap, e] of screens) if (!seen.has(cap)) { e.wrap.remove(); screens.delete(cap); }
      ctrl.update(n);
      if (window.Deploy) window.Deploy.fillNode(depl, n);
    },
  };
  view.update(n);
  return view;
}

/* 主機服務（沒有螢幕的裝置）：一列講完「它提供什麼、現在能不能用」，不放螢幕框。 */
function serviceCard(n) {
  const head = h('div', { class: 'node-head' });
  const info = h('div', { class: 'svc-info' });
  const depl = h('div', { class: 'dp-node-slot', hidden: true });
  const card = h('div', { class: 'card node svc', data: { name: n.name } }, head, info, depl);
  const open = () => { location.hash = '#/node/' + encodeURIComponent(n.name); };
  const view = {
    el: card,
    update(n2) {
      n = n2;
      const si = IA.serviceInfo(n);
      card.classList.toggle('off', !n.online);
      head.replaceChildren(h('div', { class: 'grow', onclick: open, role: 'link', tabindex: 0, onkeydown: e => { if (e.key === 'Enter') open(); } },
        h('div', { class: 'title' }, nameOf(n.name)), h('div', { class: 'sub' }, n.board_name)),
        modePill(n), onlinePill(n), ...removeControl(n));
      info.replaceChildren(...[h('div', { class: 'svc-provides' }, h('span', { class: 'lab' }, T('home.provides')), si.provides),
        n.online ? null : h('div', { class: 'svc-status' }, icon('info'), si.status)].filter(Boolean));
      if (window.Deploy) window.Deploy.fillNode(depl, n);
    },
  };
  view.update(n);
  return view;
}

const Home = {
  render(main) {
    this.cards = new Map();         // 裝置 id -> {kind: 'service'|'board', view}
    this.secs = new Map();          // 分區 key -> {el, title, grid}
    this.venueEl = h('span', { class: 'pill venue', id: 'venue' });
    this.wrap = h('div', { class: 'sections' });
    if (window.Vibe) main.append(window.Vibe.home());       // 首頁最上面：想做什麼？＋最近的 App
    main.append(h('div', { class: 'page-head' }, h('h1', {}, T('home.devices')), this.venueEl, h('div', { class: 'grow' }),
      h('button', { class: 'btn primary', onclick: addBoardDialog }, icon('plus'), T('home.add_sim'))), this.wrap);
    this.empty = h('div', { class: 'empty' }, h('h3', {}, T('home.empty_title')), T('home.empty_text'));
    this.paintVenue();
    this.sync();
  },
  paintVenue() {
    const v = IA.venue(store.hub);
    this.venueEl.className = 'pill venue ' + v.key;
    this.venueEl.textContent = v.label;
    this.venueEl.title = T('venue.' + v.key + '_hint');
  },
  section(key, title) {
    let s = this.secs.get(key);
    if (!s) {
      s = { title: h('h2', { class: 'sec-title' }), grid: h('div', { class: 'grid' + (key === 'service' ? ' svc-grid' : '') }) };
      s.el = h('section', { class: 'dev-sec', data: { sec: key } }, s.title, s.grid);
      this.secs.set(key, s);
    }
    return s;
  },
  sync() {
    const mine = store.nodes.filter(n => !(n.deploy && n.deploy.owner));       // a trial device belongs to an app's page, not to the home page
    const names = mine.map(n => n.name);
    for (const [name, c] of this.cards) if (!names.includes(name)) { c.view.el.remove(); this.cards.delete(name); }
    const secs = IA.sections(mine);
    for (const sec of secs) {
      const want = sec.key === 'service' ? 'service' : 'board';
      const s = this.section(sec.key);
      s.title.textContent = sec.label;
      const els = sec.nodes.map(n => {
        let c = this.cards.get(n.name);
        if (c && c.kind !== want) { c.view.el.remove(); c = null; }       // 分類換了（有了螢幕、或模擬變真機）：換成對的卡片
        if (!c) { c = { kind: want, view: want === 'service' ? serviceCard(n) : nodeCard(n) }; this.cards.set(n.name, c); } else c.view.update(n);
        return c.view.el;
      });
      if (els.length !== s.grid.children.length || els.some((e, i) => s.grid.children[i] !== e)) s.grid.replaceChildren(...els);
    }
    const sectionEls = secs.map(sec => this.secs.get(sec.key).el);
    if (sectionEls.length !== this.wrap.children.length || sectionEls.some((e, i) => this.wrap.children[i] !== e)) this.wrap.replaceChildren(...sectionEls);
    if (!mine.length) { if (!this.empty.isConnected) this.wrap.after(this.empty); } else this.empty.remove();
  },
  onData(kind) {
    if (kind === 'hub' || kind === 'hello' || kind === 'deploy') this.paintVenue();
    if (kind === 'nodes' || kind === 'hello' || kind === 'devices') this.sync();
  },
};

function sensorText(n, c) {
  const s = n.sensors.find(x => x.cap === c.id);
  return s ? (s.value == null ? T('node.no_value') : T('node.value_now', { value: s.value, unit: s.unit })) : '';
}
/* 能力的規格寫成一句話（語言檔的字＋規格的數字）：螢幕 200×200・黑白・慢速刷新…；其他種類沒有規格就空的 */
function specText(kind, spec) {
  if (kind === 'display.scene') {
    const pal = spec.palette || [];
    const names = pal.map(c => T('color.' + c)).join(T('sep'));
    return T('spec.screen', { w: spec.width, h: spec.height, colors: pal.length === 2 ? T('spec.mono') : T('spec.n_colors', { n: pal.length }), palette: names,
      refresh: spec.refresh === 'fast' ? T('spec.fast') : T('spec.slow') }) + (spec.sleepy ? ' ' + T('spec.sleepy') : '') + (spec.emissive ? ' ' + T('spec.emissive') : '');
  }
  if (kind === 'input.touch') return T('spec.touch', { w: spec.width, h: spec.height });
  if (kind === 'input.button') return T('spec.button', { label: spec.label || '' });
  return '';
}

// ------------------------------------------------------------------ 頁面：單一裝置
const Device = {
  render(main, name) {
    this.name = name;
    this.main = main;
    this.state = {};     // cap -> {idx, follow}
    this.detail = null;
    this.root = h('div', {});
    main.append(this.root);
    this.load();
  },
  async load() {
    const key = this.sigOf();
    try { this.detail = await api('/api/node/' + encodeURIComponent(this.name)); } catch (e) { this.detail = null; }
    this.lastSig = key;
    this.draw();
  },
  sigOf() { const n = store.nodes.find(x => x.name === this.name); return n ? n.screens.map(s => s.ver).join() : ''; },
  node() { return store.nodes.find(x => x.name === this.name); },
  draw() {
    const n = this.node();
    this.root.replaceChildren();
    if (!n) {
      const known = window.Devs ? window.Devs.find(this.name) : null;
      this.root.append(h('a', { class: 'crumb', href: '#/devices' }, icon('left'), T('nav.devices')),
        known && known.refused ? window.Devs.refusedCard(known) : h('div', { class: 'empty', style: { marginTop: '16px' } }, h('h3', {}, T('node.not_found', { name: this.name })), T('node.not_found_hint')));
      return;
    }
    const dev = window.Devs ? window.Devs.find(n.name) : null;
    this.root.append(h('div', { class: 'page-head' }, h('a', { class: 'crumb', href: '#/devices' }, icon('left'), T('nav.devices')), h('div', { class: 'grow' }),
      ...(window.Devs ? window.Devs.headerActions(n, dev) : [])),
      h('div', { class: 'page-head', style: { marginTop: '-8px' } }, h('h1', {}, nameOf(n.name)), modePill(n), onlinePill(n), h('span', { class: 'muted' }, n.board_name)));
    const left = h('div', {}), right = h('div', {});
    this.screens = [];
    const frames = (this.detail && this.detail.frames) || {};
    for (const s of n.screens) {
      const fl = frames[s.cap] || [];
      const st = this.state[s.cap] = this.state[s.cap] || { idx: null, follow: true };
      const sv = screenView(n, s, { maxH: 720 });
      sv.node = n;
      const now = h('div', { class: 'now' });
      const range = h('input', { type: 'range', min: 0, max: Math.max(0, fl.length - 1), step: 1, 'aria-label': T('history.title') });
      const thumbs = h('div', { class: 'thumbs' });
      const latestBtn = h('button', { class: 'btn small', onclick: () => { st.follow = true; st.idx = null; this.updateHistory(); } }, icon('right'), T('history.latest'));
      const prev = h('button', { class: 'btn small ghost', 'aria-label': T('history.prev'), onclick: () => this.step(s.cap, -1) }, icon('left'));
      const next = h('button', { class: 'btn small ghost', 'aria-label': T('history.next'), onclick: () => this.step(s.cap, 1) }, icon('right'));
      range.addEventListener('input', () => { st.follow = false; st.idx = +range.value; if (st.idx === fl.length - 1) st.follow = true; this.updateHistory(); });
      left.append(h('div', { class: 'card panel' }, sv.el, h('div', { class: 'meta', style: { marginTop: '8px' } }, screenMeta(n, s)),
        s.readable === false ? null : h('div', { class: 'history' }, h('h2', { style: { margin: '6px 0 0' } }, h('span', {}, icon('history'), ' ' + T('history.title'))),
          fl.length ? [h('div', { class: 'bar' }, prev, range, next, latestBtn), now, thumbs] : h('div', { class: 'muted' }, T('history.empty')))));
      this.screens.push({ s, sv, fl, st, now, range, thumbs, latestBtn });
    }
    const ctrl = controlsView(n);
    ctrl.update(n);
    const canControl = n.mode === 'sim' && n.online;
    right.append(...(window.Devs ? [window.Devs.factsCard(n, dev)] : []),
      ...(canControl ? [h('div', { class: 'card panel' }, h('h2', {}, T('node.controls')), ctrl.el)] : []),
      h('div', { class: 'card panel' }, h('h2', {}, T('node.has')), h('div', { class: 'speclist' }, IA.summarizeCaps(n.caps).map(g => {
        const first = n.caps.find(c => g.ids.includes(c.id));
        const detail = g.count === 1 && first ? (specText(first.kind, first.spec) || sensorText(n, first)) : '';
        return h('div', { class: 'it', title: g.ids.join(', ') }, h('div', { class: 'k' }, g.label), h('div', {}, detail || h('span', { class: 'muted' }, '—')));
      })),
        h('details', { class: 'techdetails' }, h('summary', {}, T('node.technical')), h('div', { class: 'speclist' }, n.caps.map(c =>
          h('div', { class: 'it' }, h('div', { class: 'k mono' }, c.id), h('div', { class: 'mono muted' }, c.kind)))))),
      h('div', { class: 'card panel' }, h('h2', {}, T('node.events')), h('div', { class: 'tl', id: 'dev-events' })));
    this.root.append(h('div', { class: 'detail' }, left, right));
    this.ctrl = ctrl;
    this.updateHistory();
    this.fillEvents();
  },
  step(cap, d) {
    const e = this.screens.find(x => x.s.cap === cap);
    const cur = e.st.idx == null ? e.fl.length - 1 : e.st.idx;
    e.st.idx = Math.min(e.fl.length - 1, Math.max(0, cur + d));
    e.st.follow = e.st.idx === e.fl.length - 1;
    this.updateHistory();
  },
  updateHistory() {
    const n = this.node();
    if (!n) return;
    for (const e of this.screens || []) {
      const { fl, st } = e;
      const live = n.screens.find(x => x.cap === e.s.cap) || e.s;
      if (!fl.length) { e.sv.update(n, live); continue; }
      const idx = st.follow || st.idx == null ? fl.length - 1 : st.idx;
      const f = fl[idx];
      e.range.value = idx;
      e.range.max = fl.length - 1;
      const isLast = idx === fl.length - 1;
      e.sv.update(n, live, isLast ? null : `/api/screen/${encodeURIComponent(n.name)}/${encodeURIComponent(e.s.cap)}/${f.i}.png`);
      e.now.replaceChildren(isLast ? T('history.at_latest', { i: idx + 1, n: fl.length }) : T('history.at', { i: idx + 1, n: fl.length }), ' · ', clock(f.wall), f.app ? ' · ' + T('history.drawn_by', { app: f.app }) : '');
      e.latestBtn.style.visibility = isLast ? 'hidden' : 'visible';
      e.thumbs.replaceChildren(...fl.map((x, i) => h('button', { class: i === idx ? 'on' : '', title: clock(x.wall), onclick: () => { st.follow = i === fl.length - 1; st.idx = i; this.updateHistory(); } },
        h('img', { src: `/api/screen/${encodeURIComponent(n.name)}/${encodeURIComponent(e.s.cap)}/${x.i}.png`, alt: T('history.step_alt', { i: i + 1 }) }))));
      const active = e.thumbs.querySelector('.on');
      if (active && active.scrollIntoView) active.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    }
  },
  fillEvents() {
    const box = $('#dev-events');
    if (!box) return;
    const items = store.timeline.filter(i => i.main && (i.nodes || []).includes(this.name)).slice(-30).reverse();
    box.replaceChildren(...(items.length ? items.map(evRow) : [h('div', { class: 'muted' }, T('node.no_events'))]));
  },
  onData(kind) {
    if (kind === 'nodes') {
      const n = this.node();
      if (!n) { this.draw(); return; }
      const sig = this.sigOf();
      if (sig !== this.lastSig) { this.load(); return; }
      this.ctrl && this.ctrl.update(n);
      for (const e of this.screens) e.sv.node = n;
    } else if (kind === 'timeline') this.fillEvents();
    else if (kind === 'devices' || kind === 'hello') this.draw();
  },
};
const $ = (sel, el = document) => el.querySelector(sel);

// ------------------------------------------------------------------ 頁面：App
function statePill(a) {
  const cls = { running: 'on', waiting: 'warn', stopped: '', failed: 'bad' }[a.state] || '';
  return h('span', { class: 'pill', style: { border: 0, padding: 0, color: a.state === 'failed' ? 'var(--bad)' : '' } }, h('span', { class: 'dot ' + cls }), I18N.has('app.state.' + a.state) ? T('app.state.' + a.state) : a.state);
}
function appButtons(a, small) {
  const cls = 'btn' + (small ? ' small' : '');
  const doit = (action, msg) => () => act(() => api('/api/app', { id: a.id, action }), msg);
  const running = a.state === 'running' || a.state === 'waiting';
  return [
    h('button', { class: cls + ' primary', disabled: running, onclick: doit('start') }, icon('play'), T('app.start')),
    h('button', { class: cls, disabled: !running, onclick: doit('stop') }, icon('square'), T('app.stop')),
    h('button', { class: cls, onclick: doit('restart') }, icon('restart'), T('app.restart')),
  ];
}
const nodesOf = list => [...new Set(list.map(x => x.split('/')[0]))];
function boundChips(a) {
  const used = a.needs.filter(n => n.bound.length);
  if (!used.length) return h('span', { class: 'muted' }, a.state === 'running' ? T('app.bound_none') : T('app.bound_stopped'));
  return h('div', { class: 'chips' }, used.map(n => h('span', { class: 'chip' }, n.kind === 'display.scene' ? IA.drawing(nodesOf(n.bound).map(nameOf)) : I18N.kind(n.kind) + ': ' + nodesOf(n.bound).map(nameOf).join(T('sep')))));
}
function errLine(a) {
  if (a.problem && a.state !== 'waiting') return h('div', { class: 'err' }, icon('alert'), a.problem);
  if (!a.last_error) return null;
  const when = store.hub.wall0 + a.last_error.t;
  const stale = a.since != null && a.last_error.t < a.since;
  return h('div', { class: 'err', style: stale ? { color: 'var(--muted)' } : {} }, icon('alert'), h('span', {}, T('app.last_error'), stale ? ' ' + T('app.before_restart') : '', ': ', a.last_error.msg, ' · ', agoEl(when)));
}
const Apps = {
  render(main) {
    this.list = h('div', { class: 'apps' });
    const sw = h('input', { type: 'checkbox' });
    this.sw = sw;
    sw.addEventListener('change', () => act(() => api('/api/watch', { on: sw.checked }), sw.checked ? T('apps.watch_on') : T('apps.watch_off')));
    main.append(h('div', { class: 'page-head' }, h('h1', {}, T('nav.apps'))),
      h('div', { class: 'toolbar' }, h('label', { class: 'switch' }, sw, h('span', { class: 'track' }), h('span', {}, T('apps.watch'))),
        h('span', { class: 'muted', style: { fontSize: '13.5px' } }, T('apps.watch_hint'))), this.list);
    this.sync();
  },
  sync() {
    this.sw.checked = !!store.hub.watch;
    this.sw.disabled = !store.hub.control;
    const online = window.Deploy && store.hub.deploy ? window.Deploy.appsSection() : null;       // 接正式場：先列線上的
    if (!store.hub.control) { this.list.replaceChildren(h('div', { class: 'empty' }, h('h3', {}, T('apps.no_control_title')), T('apps.no_control_text'))); return; }
    if (!store.apps.length) { this.list.replaceChildren(...[online, store.hub.deploy ? h('div', { class: 'empty' }, h('h3', {}, T('apps.live_title')), T('apps.live_text')) : h('div', { class: 'empty' }, h('h3', {}, T('apps.none_title')), T('apps.none_text'))].filter(Boolean)); return; }
    this.list.replaceChildren(...[online].filter(Boolean), ...store.apps.map(a => h('div', { class: 'card app' },
      h('div', {}, h('div', { class: 'name' }, h('a', { href: '#/apps/' + encodeURIComponent(a.id) }, a.id), statePill(a), a.source ? h('span', { class: 'pill', title: T('app.source', { label: a.source.label }) }, a.source.label) : null),
        h('div', { class: 'sum' }, a.summary || T('app.no_summary'))),
      h('div', { class: 'acts' }, appButtons(a, true)),
      h('div', { class: 'more' }, h('div', { class: 'hint', style: { gap: '10px' } }, h('span', {}, T('app.uses')), boundChips(a)),
        a.state === 'waiting' && a.problem ? h('div', { class: 'note' }, icon('clock'), a.problem) : null,
        errLine(a),
        a.unused && a.unused.length ? h('div', { class: 'note' }, icon('info'), T('app.unused', { names: nodesOf(a.unused).map(nameOf).join(T('sep')) })) : null))));
  },
  onData(kind) { if (kind === 'apps' || kind === 'hub' || kind === 'hello' || kind === 'deploy') this.sync(); },
};

const App = {
  render(main, id) {
    this.id = id;
    this.root = h('div', {});
    main.append(this.root);
    this.load();
  },
  async load() {
    try { this.data = await api('/api/app/' + encodeURIComponent(this.id)); } catch (e) { this.data = null; }
    this.draw();
  },
  draw() {
    this.root.replaceChildren();
    const d = this.data;
    if (!d) { this.root.append(h('a', { class: 'crumb', href: '#/apps' }, icon('left'), T('nav.apps')), h('div', { class: 'empty', style: { marginTop: '16px' } }, h('h3', {}, T('node.not_found', { name: this.id })))); return; }
    const a = d.app;
    const dp = window.Deploy ? window.Deploy.headerButton(a.id) : null;
    this.root.append(h('div', { class: 'page-head' }, h('a', { class: 'crumb', href: '#/apps' }, icon('left'), T('nav.apps'))),
      h('div', { class: 'page-head', style: { marginTop: '-8px' } }, h('h1', {}, a.id), statePill(a), h('div', { class: 'grow' }), h('div', { class: 'acts', style: { display: 'flex', gap: '8px', flexWrap: 'wrap' } }, window.Vibe ? h('a', { class: 'btn small primary', href: '#/make/' + encodeURIComponent(a.id) }, icon('sparkles'), T('app.edit_with_a_sentence')) : null, dp && dp.btn, appButtons(a, true))),
      dp && dp.note,
      h('p', { class: 'muted', style: { margin: '-6px 0 18px' } }, a.summary || ''));
    if (window.Deploy) this.root.append(h('div', { style: { marginBottom: '16px' } }, window.Deploy.panel(a.id, null).el));
    if (window.RunTargets) this.root.append(h('div', { style: { marginBottom: '16px' } }, window.RunTargets.panel(a.id, null).el));
    const err = errLine(a);
    if (err) this.root.append(h('div', { class: 'card panel', style: { marginBottom: '16px' } }, err));
    const needs = h('div', {}, a.needs.map(n => {
      const none = !n.bound.length;
      return h('div', { class: 'need' }, h('div', {}, h('div', {}, I18N.kind(n.kind)), h('div', { class: 'muted', style: { fontSize: '12.5px' } }, T('need.count.' + n.count) + ' · ' + (n.optional ? T('need.optional') : T('need.required')))),
        h('div', {}, n.bound.length ? h('div', { class: 'chips' }, nodesOf(n.bound).map(x => h('span', { class: 'chip' }, nameOf(x))))
          : a.state === 'running' ? h('span', { style: { color: n.optional ? 'var(--warn)' : 'var(--bad)' } }, icon('warn'), ' ' + (n.optional ? T('need.unbound_optional') : T('need.unbound')))
            : h('span', { class: 'muted' }, a.state === 'stopped' ? T('need.stopped_will_use', { names: nodesOf(n.available).map(nameOf).join(T('sep')) || T('need.none_now') }) : T('need.waiting', { names: nodesOf(n.available).map(nameOf).join(T('sep')) || T('need.none_yet') }))));
    }));
    const shows = h('div', { class: 'shows' }, d.shows.slice().reverse().map(s => {
      const ok = s.ok;
      const src = ok ? (s.frame ? `/api/screen/${encodeURIComponent(s.node)}/${encodeURIComponent(s.cap)}/${s.frame}.png` : null) : (s.rejected != null ? `/api/rejected/${s.rejected}.png` : null);
      return h('div', { class: 'show' + (ok ? '' : ' bad') }, src ? h('img', { src, alt: '', loading: 'lazy', onclick: () => lightbox(src) }) : h('div', { class: 'muted', style: { padding: '30px 0' } }, T('app.no_picture')),
        h('div', {}, nameOf(s.node) + ' · ' + clock(s.wall)), h('div', { style: { color: ok ? 'var(--muted)' : 'var(--bad)' } }, ok ? T('app.show_ok') : T('app.show_rejected', { why: s.error })));
    }));
    const logs = h('div', { class: 'tl' }, d.logs.slice().reverse().map(evRow));
    this.root.append(h('div', { class: 'detail' },
      h('div', {}, h('div', { class: 'card panel' }, h('h2', {}, T('app.pictures')), d.shows.length ? shows : h('div', { class: 'muted' }, T('app.no_pictures'))),
        h('div', { class: 'card panel' }, h('h2', {}, T('app.needs')), needs)),
      h('div', { class: 'card panel' }, h('h2', {}, T('app.log')), d.logs.length ? logs : h('div', { class: 'muted' }, T('app.no_log')))));
  },
  onData(kind) {
    if (kind === 'apps' || kind === 'timeline') { clearTimeout(this.t); this.t = setTimeout(() => this.load(), 250); }
  },
};

// ------------------------------------------------------------------ 頁面：除錯
const evFilters = { app: '', node: '', errors: false, detail: false };
function passes(i) {
  if (!evFilters.detail && !i.main && i.lvl !== 'error') return false;
  if (evFilters.errors && i.lvl !== 'error') return false;
  if (evFilters.app && i.app !== evFilters.app) return false;
  if (evFilters.node && !(i.nodes || []).includes(evFilters.node)) return false;
  return true;
}
const Debug = {
  render(main, tab) {
    this.tab = tab || 'events';
    const tabs = [['events', T('debug.tab.events')], ['pool', T('debug.tab.pool')], ['time', T('debug.tab.time')]];
    main.append(h('div', { class: 'page-head' }, h('h1', {}, T('nav.debug'))),
      h('div', { class: 'tabs' }, tabs.map(([k, t]) => h('a', { href: k === 'events' ? '#/debug' : '#/debug/' + k, class: k === this.tab ? 'on' : '' }, t))));
    this.body = h('div', {});
    main.append(this.body);
    this[this.tab + 'View']();
  },
  eventsView() {
    const appSel = h('select', { 'aria-label': T('debug.app') }, h('option', { value: '' }, T('debug.all_apps')));
    const nodeSel = h('select', { 'aria-label': T('debug.device') }, h('option', { value: '' }, T('debug.all_devices')));
    const fill = () => {
      const apps = [...new Set([...store.apps.map(a => a.id), ...store.timeline.map(i => i.app).filter(Boolean)])];
      appSel.replaceChildren(h('option', { value: '' }, T('debug.all_apps')), ...apps.map(a => h('option', { value: a }, a)));
      nodeSel.replaceChildren(h('option', { value: '' }, T('debug.all_devices')), ...store.nodes.map(n => h('option', { value: n.name }, nameOf(n.name))));
      appSel.value = evFilters.app; nodeSel.value = evFilters.node;
    };
    fill();
    appSel.addEventListener('change', () => { evFilters.app = appSel.value; this.list(); });
    nodeSel.addEventListener('change', () => { evFilters.node = nodeSel.value; this.list(); });
    const mk = (key, label) => {
      const c = h('input', { type: 'checkbox' });
      c.checked = evFilters[key];
      c.addEventListener('change', () => { evFilters[key] = c.checked; this.list(); });
      return h('label', { class: 'switch' }, c, h('span', { class: 'track' }), h('span', {}, label));
    };
    this.box = h('div', { class: 'tl card', style: { padding: '6px 14px' } });
    this.body.append(h('div', { class: 'filters' }, appSel, nodeSel, mk('errors', T('debug.only_errors')), mk('detail', T('debug.show_detail'))), this.box);
    this.fill = fill;
    this.list();
  },
  list() {
    const items = store.timeline.filter(passes).slice(-300).reverse();
    this.box.replaceChildren(...(items.length ? items.map(evRow) : [h('div', { class: 'muted', style: { padding: '26px 0', textAlign: 'center' } }, T('debug.no_match'))]));
  },
  poolView() {
    const nodes = store.nodes;
    if (!nodes.length) { this.body.append(h('div', { class: 'empty' }, h('h3', {}, T('debug.pool_empty')), T('debug.pool_empty_text'))); return; }
    const users = {};
    for (const a of store.apps) for (const n of a.needs) for (const b of n.bound) (users[b] = users[b] || new Set()).add(a.id);
    this.body.append(h('div', { class: 'pool' }, nodes.map(n => h('div', { class: 'card pool-node' },
      h('h3', {}, nameOf(n.name), modePill(n), onlinePill(n), h('span', { class: 'muted', style: { fontSize: '13px', fontWeight: 400 } }, n.board_name)),
      n.caps.length ? n.caps.map(c => {
        const u = [...(users[n.name + '/' + c.id] || [])];
        return h('div', { class: 'cap', title: c.id }, h('div', {}, I18N.kind(c.kind)), h('div', {}, specText(c.kind, c.spec) || sensorText(n, c) || h('span', { class: 'muted' }, '—')),
          h('div', {}, u.length ? h('div', { class: 'chips' }, u.map(x => h('span', { class: 'chip' }, T('debug.in_use_by', { app: x })))) : h('span', { class: 'muted' }, T('debug.not_used'))));
      }) : h('div', { class: 'muted' }, T('node.no_caps'))))));
  },
  timeView() {
    this.body.append(h('div', { class: 'note-box' }, icon('ff'), h('div', {}, h('div', { style: { color: 'var(--text)', marginBottom: '4px' } }, T('debug.time_title')),
      T('debug.time_text'))),
      h('div', { class: 'ff' }, h('button', { class: 'btn', disabled: true }, icon('ff'), T('debug.plus15')), h('button', { class: 'btn', disabled: true }, icon('ff'), T('debug.plus60'))));
  },
  onData(kind) {
    if (this.tab === 'events') {
      if (kind === 'timeline') { this.list(); }
      if (kind === 'nodes' || kind === 'apps') { this.fill && this.fill(); }
    } else if (this.tab === 'pool' && (kind === 'nodes' || kind === 'apps')) { this.body.replaceChildren(); this.poolView(); }
  },
};

// ------------------------------------------------------------------ 頁面：設計確認
const colorName = c => I18N.has('color.' + c) ? T('color.' + c) : c;
const SAMPLE = {
  background: 'white',
  elements: [
    { kind: 'text', x: 8, y: 8, text: 'Hello', tier: 'medium', color: 'black' },
    { kind: 'rect', x: 8, y: 44, w: 120, h: 40, color: 'red', filled: true },
    { kind: 'text', x: 16, y: 56, text: '23.5 C', tier: 'large', color: 'white' },
    { kind: 'polyline', points: [8, 120, 60, 100, 110, 130, 160, 96], stroke: 2, color: 'black' },
  ],
};
const Design = {
  render(main) {
    let saved = {};
    try { saved = JSON.parse(localStorage.getItem('wb-design') || '{}'); } catch (e) { /* 沒有就算了 */ }
    this.sel = new Set(saved.boards || []);
    const ta = h('textarea', { spellcheck: 'false', placeholder: T('design.ph'), 'aria-label': T('design.scene_json') });
    ta.value = saved.scene || JSON.stringify(SAMPLE, null, 2);
    const file = h('input', { type: 'file', accept: '.json,application/json', style: { display: 'none' } });
    file.addEventListener('change', async () => { if (file.files[0]) { ta.value = await file.files[0].text(); this.go(); } });
    this.ta = ta;
    this.results = h('div', {});
    this.boardsBox = h('div', { class: 'boards' }, T('common.loading'));
    main.append(h('div', { class: 'page-head' }, h('h1', {}, T('nav.design'))),
      h('p', { class: 'muted', style: { margin: '-8px 0 18px' } }, T('design.intro')),
      h('div', { class: 'design' }, h('div', { class: 'card panel' }, ta,
        h('div', { class: 'ff', style: { margin: '10px 0 0' } }, h('button', { class: 'btn small', onclick: () => file.click() }, icon('upload'), T('design.load_file')), file,
          h('button', { class: 'btn small', onclick: () => { ta.value = JSON.stringify(SAMPLE, null, 2); this.go(); } }, T('design.sample')))),
        h('div', { class: 'card panel' }, h('h2', {}, T('design.pick_models')), this.boardsBox)), this.results);
    ta.addEventListener('input', () => { clearTimeout(this.t); this.t = setTimeout(() => this.go(), 350); });
    (async () => {
      store.boards = store.boards || (await api('/api/boards')).boards;
      const withScreen = store.boards.filter(b => b.screen);
      if (!this.sel.size) (withScreen.filter(b => !['none', 'host'].includes(b.chip)).slice(0, 2)).forEach(b => this.sel.add(b.id));
      this.boardsBox.replaceChildren(...withScreen.map(b => {
        const c = h('input', { type: 'checkbox' });
        c.checked = this.sel.has(b.id);
        const lab = h('label', { class: 'boardpick' + (c.checked ? ' on' : '') }, c, h('span', { style: { flex: 1 } }, h('div', {}, b.name),
          h('div', { class: 'muted', style: { fontSize: '12.5px' } }, T('model.screen_line', { w: b.screen.width, h: b.screen.height, colors: b.screen.palette.length, type: b.screen.refresh === 'slow' ? T('screen.type_epaper') : T('screen.type_lcd') }))));
        c.addEventListener('change', () => { c.checked ? this.sel.add(b.id) : this.sel.delete(b.id); lab.classList.toggle('on', c.checked); this.go(); });
        return lab;
      }));
      this.go();
    })().catch(e => { this.boardsBox.textContent = e.message; });
  },
  async go() {
    try { localStorage.setItem('wb-design', JSON.stringify({ scene: this.ta.value, boards: [...this.sel] })); } catch (e) { /* 私密視窗 */ }
    if (!this.sel.size) { this.results.replaceChildren(h('div', { class: 'empty' }, T('design.pick_one'))); return; }
    const seq = this.seq = (this.seq || 0) + 1;
    let r;
    try { r = await api('/api/design', { scene: this.ta.value, boards: [...this.sel] }); } catch (e) { r = { ok: false, error: e.message, results: [] }; }
    if (seq !== this.seq) return;
    if (!r.ok) { this.results.replaceChildren(h('div', { class: 'note-box', style: { color: 'var(--bad)' } }, icon('alert'), r.error)); return; }
    this.results.replaceChildren(h('div', { class: 'results' }, r.results.map(x => this.card(x))), h('p', { class: 'muted', style: { fontSize: '13px', marginTop: '14px' } }, r.note));
  },
  card(x) {
    const head = h('div', { class: 'hd' }, h('div', { style: { fontWeight: 600 } }, x.name), x.width ? h('div', { class: 'muted', style: { fontSize: '12.5px' } }, `${x.width}×${x.height}  ${x.refresh === 'slow' ? T('screen.type_epaper') : T('screen.type_lcd')}`) : null);
    if (x.ok) {
      const src = 'data:image/png;base64,' + x.png;
      const kind = x.refresh === 'slow' ? 'epaper' : 'lcd';
      const img = h('img', { src, alt: T('design.preview_alt', { name: x.name }), width: x.width, height: x.height });
      const frame = h('div', { class: 'frame ' + kind }, img);
      const stage = h('div', { class: 'stage', style: { alignSelf: 'stretch' } }, frame);
      fitScreen(stage, frame, img, x.width, x.height, 620);
      return h('div', { class: 'card result' }, head, stage,
        h('div', { class: 'hint' }, icon('check'), T('design.passed', { colors: x.colors.map(colorName).join(T('sep')) })));
    }
    if (x.outline) {
      const bad = x.outline.elements.filter(e => !e.ok);
      const src = 'data:image/png;base64,' + x.outline_png;
      return h('div', { class: 'card result' }, head, h('div', { class: 'rej' }, icon('alert'), ' ' + T('design.rejected', { n: x.outline.first_bad, why: bad[0] ? bad[0].reason : '' })),
        h('img', { class: 'shot', src, alt: T('design.outline_alt'), style: { cursor: 'zoom-in' }, onclick: () => lightbox(src) }),
        h('div', { class: 'reject', style: { alignSelf: 'stretch' } }, h('ul', {}, x.outline.elements.map(e => h('li', { class: e.ok ? '' : 'bad' },
          h('span', { class: 'n' }, e.n), e.kind_label + (e.text ? ' “' + e.text + '”' : ''), e.ok ? '' : ': ' + e.reason)))));
    }
    return h('div', { class: 'card result' }, head, h('div', { class: 'rej' }, icon('alert'), ' ' + x.error));
  },
  onData() {},
};

// ------------------------------------------------------------------ 外殼與路由
let view = null;
let shell = null;
let curGroup = 'home';
const NAV = [['home', '#/', 'nav.home', 'monitor'], ['devices', '#/devices', 'nav.devices', 'cpu'], ['apps', '#/apps', 'nav.apps', 'grid'], ['models', '#/models', 'nav.models', 'layers'],
  ['debug', '#/debug', 'nav.debug', 'bug'], ['design', '#/design', 'nav.design', 'ruler']];
function errorCount() { const t = nowS() - 600; return store.timeline.filter(i => i.lvl === 'error' && i.wall > t).length; }
function buildShell() {
  const root = $('#root');
  const mkNav = (cls) => NAV.map(([k, href, label, ic]) => h('a', { href, class: cls, data: { nav: k } }, icon(ic), h('span', {}, T(label)), k === 'debug' ? h('span', { class: 'badge', data: { badge: '1' }, hidden: true }) : null));
  const state = h('div', { class: 'hubstate' }, h('span', { class: 'dot', id: 'hubdot' }), h('span', { id: 'hubtxt' }, T('hub.connecting')), languageSwitch());
  shell = {
    main: h('main', { id: 'main' }),
    state,
  };
  root.replaceChildren(h('div', { class: 'shell' },
    h('aside', { class: 'side' }, h('div', { class: 'brand' }, h('span', { class: 'mark' }, icon('layers')), T('app.brand')), h('nav', { class: 'nav' }, mkNav('')), state),
    shell.main), h('nav', { class: 'tabbar' }, mkNav('')));
}
function paintChrome(group) {
  document.querySelectorAll('[data-nav]').forEach(a => a.classList.toggle('on', a.dataset.nav === group));
  const n = errorCount();
  document.querySelectorAll('[data-badge]').forEach(b => { b.hidden = !n; b.textContent = n > 99 ? '99+' : n; });
  const ok = store.connected && store.hub.connected !== false;
  const dot = $('#hubdot'), txt = $('#hubtxt');
  if (dot) { dot.className = 'dot ' + (ok ? 'on' : 'bad'); txt.textContent = !store.connected ? T('hub.reconnecting') : store.hub.connected === false ? T('hub.lost') : T('hub.connected'); }
}
/* 側欄底下的語言切換：選擇記在 localStorage（i18n.js），換了就重新載入 */
function languageSwitch() {
  const sel = h('select', { class: 'langsel', 'aria-label': T('app.language'), title: T('app.language'), onchange: () => I18N.setLanguage(sel.value) },
    Object.entries(I18N.LANGS).map(([k, name]) => h('option', { value: k, selected: k === I18N.lang }, name)));
  return sel;
}
function route() {
  const parts = decodeURIComponent((location.hash || '#/').slice(1)).split('/').filter(Boolean);
  let V = Home, group = 'home', args = [];
  if (parts[0] === 'node' && parts[1]) { V = Device; group = 'devices'; args = [parts.slice(1).join('/')]; }
  else if (parts[0] === 'devices' && parts[1] === 'add' && window.AddDevice) { V = window.AddDevice.Page; group = 'devices'; args = [parts.slice(2).join('/')]; }
  else if (parts[0] === 'devices' && parts[1] === 'launcher' && window.Launcher) { V = window.Launcher.Page; group = 'devices'; args = [parts.slice(2).join('/')]; }
  else if (parts[0] === 'devices' && window.Devs) { V = window.Devs.Page; group = 'devices'; }
  else if (parts[0] === 'models' && window.Boards) { group = 'models'; if (parts[1]) { V = window.Boards.Detail; args = [parts.slice(1).join('/')]; } else V = window.Boards.Library; }
  else if (parts[0] === 'apps') { group = 'apps'; if (parts[1]) { V = App; args = [parts[1]]; } else V = Apps; }
  else if (parts[0] === 'debug') { V = Debug; group = 'debug'; args = [parts[1]]; }
  else if (parts[0] === 'design') { V = Design; group = 'design'; }
  else if (parts[0] === 'make' && parts[1] && window.Vibe) { V = window.Vibe.Page; group = 'home'; args = [parts[1]]; }
  if (view && view.leave) view.leave();         // the page that is left may have something to put back (add.js: an unused pairing key)
  fitters.clear();
  ro.disconnect();
  view = V;
  shell.main.replaceChildren();
  document.title = T('app.title');
  V.render(shell.main, ...args);
  curGroup = group;
  paintChrome(group);
  window.scrollTo(0, 0);
}
function dispatch(kind) {
  paintChrome(curGroup);
  if (view && view.onData) view.onData(kind);
}

async function loadTimeline() {
  try { store.timeline = (await api('/api/timeline?limit=1200')).items; } catch (e) { store.timeline = []; }
}
function connect() {
  const es = new EventSource(withLang('/api/events'));
  es.addEventListener('hello', async e => {
    const d = JSON.parse(e.data);
    store.offset = d.now - Date.now() / 1000;
    store.hub = d.hub; store.nodes = d.nodes; store.apps = d.apps; store.deploy = d.deploy; store.devices = d.devices;
    await loadTimeline();
    store.connected = true;
    if (!store.ready) { store.ready = true; route(); } else dispatch('hello');
    if (window.Deploy) window.Deploy.notify();
    if (view) { ['nodes', 'apps', 'timeline'].forEach(k => view.onData && view.onData(k)); }
  });
  es.addEventListener('nodes', e => { const d = JSON.parse(e.data); store.offset = d.now - Date.now() / 1000; store.nodes = d.nodes; dispatch('nodes'); });
  es.addEventListener('apps', e => { store.apps = JSON.parse(e.data).apps; dispatch('apps'); });
  es.addEventListener('hub', e => { store.hub = JSON.parse(e.data); dispatch('hub'); });
  es.addEventListener('deploy', e => { store.deploy = JSON.parse(e.data); if (window.Deploy) window.Deploy.notify(); dispatch('deploy'); });
  es.addEventListener('devices', e => { store.devices = JSON.parse(e.data); dispatch('devices'); });
  es.addEventListener('timeline', async e => {
    const d = JSON.parse(e.data);
    if (d.reset) await loadTimeline();
    else { store.timeline.push(...d.items); if (store.timeline.length > TL_MAX) store.timeline.splice(0, store.timeline.length - TL_MAX); }
    dispatch('timeline');
  });
  es.onerror = () => { store.connected = false; paintChrome(''); };
}

window.EW = { h, icon, api, act, toast, modal, lightbox, clock, ago, agoEl, shortDate, screenView, controlsView, nodeCard, store, nowS, nameOf, modePill, onlinePill, specText, dispatch };
buildShell();
window.addEventListener('hashchange', () => { if (store.ready) route(); });
window.addEventListener('resize', () => { document.querySelectorAll('.stage').forEach(s => s._fit && s._fit()); });
connect();
})();
