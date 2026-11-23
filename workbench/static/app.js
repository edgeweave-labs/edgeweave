/* EdgeWeave 工作台：原生 JS、沒有框架、沒有打包。畫面一律是從節點讀回的 PNG（伺服器端的 display.scene.snapshot），
   這裡不另外實作渲染器。即時更新靠 Server-Sent Events。 */
(() => {
'use strict';

// ------------------------------------------------------------------ 小工具
const store = { hub: {}, nodes: [], apps: [], timeline: [], offset: 0, connected: false, boards: null, ready: false, deploy: null };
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
  if (d < 5) return '剛剛';
  if (d < 60) return Math.floor(d) + ' 秒前';
  if (d < 3600) return Math.floor(d / 60) + ' 分鐘前';
  if (d < 86400) return Math.floor(d / 3600) + ' 小時前';
  const t = new Date(ts * 1000);
  return `${t.getMonth() + 1}/${t.getDate()} ${clock(ts)}`;
}
function clock(ts) {
  const t = new Date(ts * 1000);
  const p = n => String(n).padStart(2, '0');
  return `${p(t.getHours())}:${p(t.getMinutes())}:${p(t.getSeconds())}`;
}
function agoEl(ts, prefix = '') {
  return h('span', { data: { ago: ts, prefix } }, prefix + ago(ts));
}
setInterval(() => {
  document.querySelectorAll('[data-ago]').forEach(el => { el.textContent = (el.dataset.prefix || '') + ago(+el.dataset.ago); });
}, 1000);

let toastTimer = null;
function toast(msg, bad) {
  document.querySelectorAll('.toast').forEach(t => t.remove());
  const t = h('div', { class: 'toast' + (bad ? ' bad' : ''), role: 'status' }, msg);
  document.body.append(t);
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.remove(), bad ? 6000 : 2500);
}
async function api(path, body) {
  const opt = body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Weave-Wb': '1' }, body: JSON.stringify(body) };
  let r;
  try { r = await fetch(path, opt); } catch (e) { throw new Error('連不上工作台'); }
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
        h('button', { class: 'btn small ghost', 'aria-label': '關閉', onclick: () => box.remove() }, icon('x'))),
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
    const k = Math.max(1, Math.floor(Math.min((cw - padX) * dpr / w, (maxH - padY) * dpr / h2)));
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
  const base = opts.base || '';          // 小專案模擬場的網址前綴（/f/<名稱>）；主工作台是空的
  const kind = scr.refresh === 'slow' ? 'epaper' : 'lcd';
  const img = h('img', { alt: node.name + ' 的畫面', draggable: 'false', width: scr.width, height: scr.height, src: BLANK });
  const frame = h('div', { class: 'frame ' + kind }, img);
  const stage = h('div', { class: 'stage' }, frame);
  const view = { el: stage, img, frame, cur: null };
  view.update = (n, s, src) => {
    frame.classList.toggle('offline', !n.online);
    const touch = n.touches.length && n.mode === 'sim' && n.online;
    frame.classList.toggle('touchable', !!touch);
    const want = src || (s.ver ? `${base}/api/screen/${encodeURIComponent(n.name)}/${encodeURIComponent(s.cap)}.png?v=${s.ver}` : BLANK);
    if (view.cur !== want) { view.cur = want; img.src = want; }
    img.style.background = s.ver ? '' : '#1b1c1f';
  };
  img.addEventListener('click', ev => {
    const n = view.node;
    if (!n || !n.touches.length || n.mode !== 'sim' || !n.online) return;
    const r = img.getBoundingClientRect();
    const x = Math.min(scr.width - 1, Math.max(0, Math.floor((ev.clientX - r.left) / r.width * scr.width)));
    const y = Math.min(scr.height - 1, Math.max(0, Math.floor((ev.clientY - r.top) / r.height * scr.height)));
    const m = h('span', { class: 'tap', style: { left: (ev.clientX - frame.getBoundingClientRect().left) + 'px', top: (ev.clientY - frame.getBoundingClientRect().top) + 'px' } });
    frame.append(m);
    setTimeout(() => m.remove(), 600);
    act(() => api(base + '/api/touch', { node: n.name, cap: n.touches[0].cap, x, y }));
  });
  fitScreen(stage, frame, img, scr.width, scr.height, opts.maxH || 640);
  return view;
}

/* 模擬節點的操作區：按鈕列、感測值滑桿。真機只顯示「只能看」。 */
function controlsView(node, base = '') {
  const root = h('div', { class: 'ctrl' });
  const sensors = new Map();
  const build = n => {
    root.replaceChildren();
    sensors.clear();
    if (n.mode !== 'sim') {
      root.append(h('div', { class: 'readonly' }, (n.kind && n.kind !== 'device' ? n.kind_label : '真機') + '：只能看，不能從這裡操作'));
      return;
    }
    if (!n.online) { root.append(h('div', { class: 'readonly' }, '離線中，沒辦法操作')); return; }
    if (n.buttons.length) {
      root.append(h('div', { class: 'row' }, h('span', { class: 'lab' }, '按鈕'),
        n.buttons.map(b => h('button', { class: 'btn', onclick: () => act(() => api(base + '/api/inject', { node: n.name, cap: b.cap, value: 'click' })) }, b.label))));
    }
    for (const s of n.sensors) {
      const num = h('input', { type: 'number', placeholder: '—', min: s.min, max: s.max, step: s.step, 'aria-label': s.label });
      const rng = h('input', { type: 'range', min: s.min, max: s.max, step: s.step, 'aria-label': s.label });
      const send = v => { if (v === '' || isNaN(+v)) return; act(() => api(base + '/api/inject', { node: n.name, cap: s.cap, value: +v })); };
      rng.addEventListener('input', () => { num.value = rng.value; rng.dataset.active = '1'; });
      rng.addEventListener('change', () => { delete rng.dataset.active; send(rng.value); });
      num.addEventListener('change', () => { rng.value = num.value; send(num.value); });
      sensors.set(s.cap, { rng, num });
      root.append(h('div', { class: 'sensor' }, h('span', { class: 'name' }, s.label), rng, h('span', { class: 'val' }, num, h('span', { class: 'muted' }, s.unit))));
    }
    if (n.touches.length) root.append(h('div', { class: 'hint' }, icon('hand'), '點上面的畫面＝觸控'));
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

function modePill(n) {
  if (n.kind && n.kind !== 'sim' && n.kind !== 'device') return h('span', { class: 'pill' }, n.kind === 'fw-host' ? 'Linux 版 C 節點（不是真機）' : n.kind_label);
  return n.mode === 'sim' ? h('span', { class: 'pill' }, '模擬') : h('span', { class: 'pill accent' }, '真機');
}
function onlinePill(n) {
  return h('span', { class: 'pill', style: { border: 0, padding: 0 } }, h('span', { class: 'dot ' + (n.online ? 'on' : '') }), n.online ? '在線' : '離線');
}
function screenMeta(n, s) {
  const bits = [];
  if (s.ver) {
    bits.push(h('span', {}, icon('clock'), agoEl(s.updated, '畫面 '), '更新'));
    if (s.app) bits.push(h('span', {}, IA.drawing([s.app])));
  } else bits.push(h('span', {}, '還沒有畫面'));
  bits.push(h('span', {}, s.refresh === 'slow' ? '電子紙・整頁慢速刷新' : 'LCD・快速刷新'));
  if (s.sleepy) bits.push(h('span', {}, '會睡覺，醒來才更新'));
  if (!s.readback_ok) bits.push(h('span', { style: { color: 'var(--bad)' } }, icon('warn'), '讀回的身分對不上'));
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
    rawEl = h('pre', { class: 'raw' }, '讀取中…');
    body.append(rawEl);
    try {
      const raw = await (await fetch('/api/event/' + item.n)).json();
      rawEl.textContent = JSON.stringify(raw, null, 2);
    } catch (e) { rawEl.textContent = '這筆事件的原始內容已經不在了'; }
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
      h('span', { class: 'n' }, e.n), e.kind_zh + (e.text ? '「' + e.text + '」' : ''), e.ok ? '' : '：' + e.reason + (e.outside ? '（超出螢幕的部分在圖上螢幕框的外面）' : '')));
    const ok = els.length - bad.length;
    into.append(h('div', { class: 'reject' }, h('img', { src: r.png, alt: '被拒絕的畫面的輪廓圖', onclick: () => lightbox(r.png) }),
      h('ul', {}, lis, h('li', { class: 'muted' }, `螢幕 ${r.screen.width}×${r.screen.height}；紅框是出錯的元素，灰框是沒問題的（${ok} 個）。點圖放大。`))));
  } catch (e) { /* 已經不在了就不附圖 */ }
}

// ------------------------------------------------------------------ 頁面：裝置
function addBoardDialog() {
  const sel = { board: null };
  const nameIn = h('input', { type: 'text', placeholder: '名稱（不填就自動取）', maxlength: 32, style: { width: '100%' } });
  const list = h('div', { class: 'boards' }, '讀取中…');
  const go = h('button', { class: 'btn primary', disabled: true }, icon('plus'), '加進來');
  const box = modal('加一塊板子', h('div', {}, h('div', { class: 'muted', style: { marginBottom: '10px', fontSize: '13.5px' } }, '從 boards/ 選一塊，起一個模擬節點。加好之後，執行中的小專案要重新啟動才會用到它。'), list, nameIn),
    h('div', { style: { marginTop: '16px', display: 'flex', justifyContent: 'flex-end' } }, go));
  (async () => {
    store.boards = store.boards || (await api('/api/boards')).boards;
    list.replaceChildren(...store.boards.map(b => {
      const r = h('input', { type: 'radio', name: 'board' });
      const lab = h('label', { class: 'boardpick' }, r, h('span', { style: { flex: 1 } }, h('div', {}, b.name),
        h('div', { class: 'muted', style: { fontSize: '12.5px' } }, b.screen ? `${b.screen.width}×${b.screen.height}　${b.screen.palette.length} 色　${b.screen.refresh === 'slow' ? '電子紙' : 'LCD'}` : '主機上的服務，沒有螢幕')));
      r.addEventListener('change', () => { sel.board = b.id; go.disabled = false; list.querySelectorAll('.boardpick').forEach(x => x.classList.remove('on')); lab.classList.add('on'); });
      return lab;
    }));
  })().catch(e => { list.textContent = e.message; });
  go.addEventListener('click', async () => {
    go.disabled = true;
    const r = await act(() => api('/api/sim/add', { board: sel.board, name: nameIn.value }));
    if (r) { box.remove(); toast('已加入「' + r.name + '」'); } else go.disabled = false;
  });
}

function nodeCard(n) {
  const cards = [];
  const head = h('div', { class: 'node-head' });
  const body = h('div', {});
  const ctrl = controlsView(n);
  const depl = h('div', { class: 'dp-node-slot', hidden: true });       // 正式場：正在跑哪個小專案、哪一版、下次醒來
  const card = h('div', { class: 'card node', data: { name: n.name } }, head, body, depl, ctrl.el);
  const screens = new Map();
  const open = () => { location.hash = '#/node/' + encodeURIComponent(n.name); };
  const view = {
    el: card,
    update(n2) {
      n = n2;
      head.replaceChildren(h('div', { class: 'grow', onclick: open, role: 'link', tabindex: 0, onkeydown: e => { if (e.key === 'Enter') open(); } },
        h('div', { class: 'title' }, n.name), h('div', { class: 'sub' }, n.board_name)),
        modePill(n), onlinePill(n),
        ...(n.removable ? [h('button', { class: 'btn small ghost danger', 'aria-label': '移除 ' + n.name, title: '移除這個模擬節點', onclick: async () => { if (confirm('移除「' + n.name + '」？')) act(() => api('/api/sim/remove', { name: n.name })); } }, icon('trash'))] : []));
      if (!n.screens.length) {
        body.replaceChildren(h('div', { class: 'hint', style: { justifyContent: 'center', padding: '22px 0' } }, n.caps.map(c => c.kind_zh).join('、') || '沒有能力'));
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

/* 服務能力（沒有螢幕的節點，例如主機服務）：一列講完「它提供什麼、現在能不能用」，不放螢幕框。 */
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
        h('div', { class: 'title' }, n.name), h('div', { class: 'sub' }, n.board_name)),
        modePill(n), onlinePill(n),
        ...(n.removable ? [h('button', { class: 'btn small ghost danger', 'aria-label': '移除 ' + n.name, title: '移除這個模擬節點', onclick: async () => { if (confirm('移除「' + n.name + '」？')) act(() => api('/api/sim/remove', { name: n.name })); } }, icon('trash'))] : []));
      info.replaceChildren(...[h('div', { class: 'svc-provides' }, h('span', { class: 'lab' }, '提供'), si.provides),
        n.online ? null : h('div', { class: 'svc-status' }, icon('info'), si.status)].filter(Boolean));
      if (window.Deploy) window.Deploy.fillNode(depl, n);
    },
  };
  view.update(n);
  return view;
}

const Devices = {
  title: '裝置',
  render(main) {
    this.cards = new Map();         // 節點名稱 -> {kind: 'service'|'board', view}
    this.secs = new Map();          // 分區 key -> {el, title, grid}
    this.venueEl = h('span', { class: 'pill venue', id: 'venue' });
    this.wrap = h('div', { class: 'sections' });
    if (window.Vibe) main.append(window.Vibe.home());       // 首頁最上面：想做什麼？＋最近的小專案
    main.append(h('div', { class: 'page-head' }, h('h1', {}, '裝置'), this.venueEl, h('div', { class: 'grow' }),
      h('button', { class: 'btn primary', onclick: addBoardDialog }, icon('plus'), '加一塊板子')), this.wrap);
    this.empty = h('div', { class: 'empty' }, h('h3', {}, '還沒有裝置'), '按右上角「加一塊板子」起一個模擬節點，或用 bin/weave sim 接一個進來。');
    this.paintVenue();
    this.sync();
  },
  paintVenue() {
    const v = IA.venue(store.hub);
    this.venueEl.className = 'pill venue ' + v.key;
    this.venueEl.textContent = v.text;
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
    const names = store.nodes.map(n => n.name);
    for (const [name, c] of this.cards) if (!names.includes(name)) { c.view.el.remove(); this.cards.delete(name); }
    const secs = IA.sections(store.nodes);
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
    if (!store.nodes.length) { if (!this.empty.isConnected) this.wrap.after(this.empty); } else this.empty.remove();
  },
  onData(kind) {
    if (kind === 'hub' || kind === 'hello' || kind === 'deploy') this.paintVenue();
    if (kind === 'nodes' || kind === 'hello') this.sync();
  },
};

function sensorText(n, c) {
  const s = n.sensors.find(x => x.cap === c.id);
  return s ? (s.value == null ? '還沒有數值' : '現在 ' + s.value + ' ' + s.unit) : '';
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
      this.root.append(h('a', { class: 'crumb', href: '#/' }, icon('left'), '裝置'),
        h('div', { class: 'empty', style: { marginTop: '16px' } }, h('h3', {}, '找不到「' + this.name + '」'), '它可能被移除了。'));
      return;
    }
    this.root.append(h('div', { class: 'page-head' }, h('a', { class: 'crumb', href: '#/' }, icon('left'), '裝置'), h('div', { class: 'grow' })),
      h('div', { class: 'page-head', style: { marginTop: '-8px' } }, h('h1', {}, n.name), modePill(n), onlinePill(n), h('span', { class: 'muted' }, n.board_name)));
    const left = h('div', {}), right = h('div', {});
    this.screens = [];
    const frames = (this.detail && this.detail.frames) || {};
    for (const s of n.screens) {
      const fl = frames[s.cap] || [];
      const st = this.state[s.cap] = this.state[s.cap] || { idx: null, follow: true };
      const sv = screenView(n, s, { maxH: 720 });
      sv.node = n;
      const now = h('div', { class: 'now' });
      const range = h('input', { type: 'range', min: 0, max: Math.max(0, fl.length - 1), step: 1, 'aria-label': '畫面歷史' });
      const thumbs = h('div', { class: 'thumbs' });
      const latestBtn = h('button', { class: 'btn small', onclick: () => { st.follow = true; st.idx = null; this.updateHistory(); } }, icon('right'), '回到最新');
      const prev = h('button', { class: 'btn small ghost', 'aria-label': '上一格', onclick: () => this.step(s.cap, -1) }, icon('left'));
      const next = h('button', { class: 'btn small ghost', 'aria-label': '下一格', onclick: () => this.step(s.cap, 1) }, icon('right'));
      range.addEventListener('input', () => { st.follow = false; st.idx = +range.value; if (st.idx === fl.length - 1) st.follow = true; this.updateHistory(); });
      left.append(h('div', { class: 'card panel' }, sv.el, h('div', { class: 'meta', style: { marginTop: '8px' } }, screenMeta(n, s)),
        h('div', { class: 'history' }, h('h2', { style: { margin: '6px 0 0' } }, h('span', {}, icon('history'), ' 畫面歷史')),
          fl.length ? [h('div', { class: 'bar' }, prev, range, next, latestBtn), now, thumbs] : h('div', { class: 'muted' }, '還沒有畫面。畫面一變，這裡就多一格。'))));
      this.screens.push({ s, sv, fl, st, now, range, thumbs, latestBtn });
    }
    const ctrl = controlsView(n);
    ctrl.update(n);
    right.append(h('div', { class: 'card panel' }, h('h2', {}, '操作'), ctrl.el),
      h('div', { class: 'card panel' }, h('h2', {}, '這台裝置有什麼'), h('div', { class: 'speclist' }, n.caps.map(c =>
        h('div', { class: 'it' }, h('div', { class: 'k' }, c.kind_zh), h('div', {}, c.spec_text || sensorText(n, c) || h('span', { class: 'muted' }, '—')))))),
      h('div', { class: 'card panel' }, h('h2', {}, '和它有關的事件'), h('div', { class: 'tl', id: 'dev-events' })));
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
      e.now.replaceChildren(isLast ? `最新（第 ${idx + 1} 格，共 ${fl.length} 格）` : `第 ${idx + 1} 格，共 ${fl.length} 格`, ' ・ ', clock(f.wall), f.app ? ' ・ ' + f.app + ' 畫的' : '');
      e.latestBtn.style.visibility = isLast ? 'hidden' : 'visible';
      e.thumbs.replaceChildren(...fl.map((x, i) => h('button', { class: i === idx ? 'on' : '', title: clock(x.wall), onclick: () => { st.follow = i === fl.length - 1; st.idx = i; this.updateHistory(); } },
        h('img', { src: `/api/screen/${encodeURIComponent(n.name)}/${encodeURIComponent(e.s.cap)}/${x.i}.png`, alt: '第 ' + (i + 1) + ' 格' }))));
      const active = e.thumbs.querySelector('.on');
      if (active && active.scrollIntoView) active.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    }
  },
  fillEvents() {
    const box = $('#dev-events');
    if (!box) return;
    const items = store.timeline.filter(i => i.main && (i.nodes || []).includes(this.name)).slice(-30).reverse();
    box.replaceChildren(...(items.length ? items.map(evRow) : [h('div', { class: 'muted' }, '還沒有事件')]));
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
  },
};
const $ = (sel, el = document) => el.querySelector(sel);

// ------------------------------------------------------------------ 頁面：小專案
const STATE_ZH = { running: '執行中', waiting: '等能力上線', stopped: '已停止', failed: '出錯了' };
function statePill(a) {
  const cls = { running: 'on', waiting: 'warn', stopped: '', failed: 'bad' }[a.state] || '';
  return h('span', { class: 'pill', style: { border: 0, padding: 0, color: a.state === 'failed' ? 'var(--bad)' : '' } }, h('span', { class: 'dot ' + cls }), STATE_ZH[a.state] || a.state);
}
function appButtons(a, small) {
  const cls = 'btn' + (small ? ' small' : '');
  const doit = (action, msg) => () => act(() => api('/api/app', { id: a.id, action }), msg);
  const running = a.state === 'running' || a.state === 'waiting';
  return [
    h('button', { class: cls + ' primary', disabled: running, onclick: doit('start') }, icon('play'), '啟動'),
    h('button', { class: cls, disabled: !running, onclick: doit('stop') }, icon('square'), '停止'),
    h('button', { class: cls, onclick: doit('restart') }, icon('restart'), '重新啟動'),
  ];
}
const KIND_ZH = { 'display.scene': '螢幕', 'input.button': '按鈕', 'input.touch': '觸控', 'sense.temperature': '溫度計', 'sense.humidity': '濕度計', 'sense.battery': '電量', 'actuator.led': 'LED', 'audio.tone': '蜂鳴器', 'raster.text': '中文點陣化', 'ai.llm': 'AI 語言模型', 'net.http': '網路代理' };
const nodesOf = list => [...new Set(list.map(x => x.split('/')[0]))];
function boundChips(a) {
  const used = a.needs.filter(n => n.bound.length);
  if (!used.length) return h('span', { class: 'muted' }, a.state === 'running' ? '還沒綁到任何裝置' : '停止時沒有綁定');
  return h('div', { class: 'chips' }, used.map(n => h('span', { class: 'chip' }, n.kind === 'display.scene' ? IA.drawing(nodesOf(n.bound)) : (KIND_ZH[n.kind] || n.kind) + '：' + nodesOf(n.bound).join('、'))));
}
function errLine(a) {
  if (a.problem && a.state !== 'waiting') return h('div', { class: 'err' }, icon('alert'), a.problem);
  if (!a.last_error) return null;
  const when = store.hub.wall0 + a.last_error.t;
  const stale = a.since != null && a.last_error.t < a.since;
  return h('div', { class: 'err', style: stale ? { color: 'var(--muted)' } : {} }, icon('alert'), h('span', {}, '最近一次錯誤', stale ? '（重新啟動前）' : '', '：', a.last_error.msg, ' ・ ', agoEl(when)));
}
const Apps = {
  render(main) {
    this.list = h('div', { class: 'apps' });
    const sw = h('input', { type: 'checkbox' });
    this.sw = sw;
    sw.addEventListener('change', () => act(() => api('/api/watch', { on: sw.checked }), sw.checked ? '已開啟存檔就重跑' : '已關閉存檔就重跑'));
    main.append(h('div', { class: 'page-head' }, h('h1', {}, '小專案')),
      h('div', { class: 'toolbar' }, h('label', { class: 'switch' }, sw, h('span', { class: 'track' }), h('span', {}, '存檔就重跑')),
        h('span', { class: 'muted', style: { fontSize: '13.5px' } }, '改 main.lua 或 app.toml 存檔，執行中的小專案自動重新啟動，畫面跟著更新。')), this.list);
    this.sync();
  },
  sync() {
    this.sw.checked = !!store.hub.watch;
    this.sw.disabled = !store.hub.control;
    const online = window.Deploy && store.hub.deploy ? window.Deploy.appsSection() : null;       // 接正式場：先列線上的
    if (!store.hub.control) { this.list.replaceChildren(h('div', { class: 'empty' }, h('h3', {}, '這個 Hub 沒有開管理介面'), '看得到裝置，但不能從這裡管理小專案。')); return; }
    if (!store.apps.length) { this.list.replaceChildren(...[online, store.hub.deploy ? h('div', { class: 'empty' }, h('h3', {}, '這是正式場，只跑已經上線的版本'), '沒有「存檔就重跑」的開發中小專案。要做新的或改舊的，到首頁用一句話開始，再按「裝到裝置」。') : h('div', { class: 'empty' }, h('h3', {}, '還沒有小專案'), '用 bin/weave app new <名稱> 在工作區建一個（範例在 examples/）。')].filter(Boolean)); return; }
    this.list.replaceChildren(...[online].filter(Boolean), ...store.apps.map(a => h('div', { class: 'card app' },
      h('div', {}, h('div', { class: 'name' }, h('a', { href: '#/apps/' + encodeURIComponent(a.id) }, a.id), statePill(a), a.source ? h('span', { class: 'pill', title: '來源：' + a.source.label }, a.source.label) : null),
        h('div', { class: 'sum' }, a.summary || '（還沒寫說明：在 app.toml 加一行 summary）')),
      h('div', { class: 'acts' }, appButtons(a, true)),
      h('div', { class: 'more' }, h('div', { class: 'hint', style: { gap: '10px' } }, h('span', {}, '用到：'), boundChips(a)),
        a.state === 'waiting' && a.problem ? h('div', { class: 'note' }, icon('clock'), a.problem) : null,
        errLine(a),
        a.unused && a.unused.length ? h('div', { class: 'note' }, icon('info'), '有新的能力還沒用上（' + nodesOf(a.unused).join('、') + '），重新啟動才會用到。') : null))));
  },
  onData(kind) { if (kind === 'apps' || kind === 'hub' || kind === 'hello' || kind === 'deploy') this.sync(); },
};

const NEED_COUNT = { one: '一個', all: '全部' };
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
    if (!d) { this.root.append(h('a', { class: 'crumb', href: '#/apps' }, icon('left'), '小專案'), h('div', { class: 'empty', style: { marginTop: '16px' } }, h('h3', {}, '找不到「' + this.id + '」'))); return; }
    const a = d.app;
    const dp = window.Deploy ? window.Deploy.headerButton(a.id) : null;
    this.root.append(h('div', { class: 'page-head' }, h('a', { class: 'crumb', href: '#/apps' }, icon('left'), '小專案')),
      h('div', { class: 'page-head', style: { marginTop: '-8px' } }, h('h1', {}, a.id), statePill(a), h('div', { class: 'grow' }), h('div', { class: 'acts', style: { display: 'flex', gap: '8px', flexWrap: 'wrap' } }, window.Vibe ? h('a', { class: 'btn small primary', href: '#/make/' + encodeURIComponent(a.id) }, icon('sparkles'), '用一句話改它') : null, dp && dp.btn, appButtons(a, true))),
      dp && dp.note,
      h('p', { class: 'muted', style: { margin: '-6px 0 18px' } }, a.summary || ''));
    if (window.Deploy) this.root.append(h('div', { style: { marginBottom: '16px' } }, window.Deploy.panel(a.id, null).el));
    const err = errLine(a);
    if (err) this.root.append(h('div', { class: 'card panel', style: { marginBottom: '16px' } }, err));
    const needs = h('div', {}, a.needs.map(n => {
      const none = !n.bound.length;
      return h('div', { class: 'need' }, h('div', {}, h('div', {}, KIND_ZH[n.kind] || n.kind), h('div', { class: 'muted', style: { fontSize: '12.5px' } }, (NEED_COUNT[n.count] || n.count) + '・' + (n.optional ? '選用' : '必要'))),
        h('div', {}, n.bound.length ? h('div', { class: 'chips' }, nodesOf(n.bound).map(x => h('span', { class: 'chip' }, x)))
          : a.state === 'running' ? h('span', { style: { color: n.optional ? 'var(--warn)' : 'var(--bad)' } }, icon('warn'), n.optional ? ' 沒有綁到（選用的，沒有也能跑）' : ' 沒有綁到')
            : h('span', { class: 'muted' }, a.state === 'stopped' ? '停止中。啟動時會用：' + (nodesOf(n.available).join('、') || '（現在池子裡沒有）') : '等待：' + (nodesOf(n.available).join('、') || '池子裡還沒有'))));
    }));
    const shows = h('div', { class: 'shows' }, d.shows.slice().reverse().map(s => {
      const ok = s.ok;
      const src = ok ? (s.frame ? `/api/screen/${encodeURIComponent(s.node)}/${encodeURIComponent(s.cap)}/${s.frame}.png` : null) : (s.rejected != null ? `/api/rejected/${s.rejected}.png` : null);
      return h('div', { class: 'show' + (ok ? '' : ' bad') }, src ? h('img', { src, alt: '', loading: 'lazy', onclick: () => lightbox(src) }) : h('div', { class: 'muted', style: { padding: '30px 0' } }, '（沒有圖）'),
        h('div', {}, s.node + ' ・ ' + clock(s.wall)), h('div', { style: { color: ok ? 'var(--muted)' : 'var(--bad)' } }, ok ? '成功' : '被拒絕：' + s.error));
    }));
    const logs = h('div', { class: 'tl' }, d.logs.slice().reverse().map(evRow));
    this.root.append(h('div', { class: 'detail' },
      h('div', {}, h('div', { class: 'card panel' }, h('h2', {}, '它送出的畫面'), d.shows.length ? shows : h('div', { class: 'muted' }, '還沒送出過畫面。')),
        h('div', { class: 'card panel' }, h('h2', {}, '需要的能力'), needs)),
      h('div', { class: 'card panel' }, h('h2', {}, '它的紀錄'), d.logs.length ? logs : h('div', { class: 'muted' }, '還沒有紀錄。'))));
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
    const tabs = [['events', '事件'], ['pool', '能力池'], ['time', '快轉時間']];
    main.append(h('div', { class: 'page-head' }, h('h1', {}, '除錯')),
      h('div', { class: 'tabs' }, tabs.map(([k, t]) => h('a', { href: k === 'events' ? '#/debug' : '#/debug/' + k, class: k === this.tab ? 'on' : '' }, t))));
    this.body = h('div', {});
    main.append(this.body);
    this[this.tab + 'View']();
  },
  eventsView() {
    const appSel = h('select', { 'aria-label': '小專案' }, h('option', { value: '' }, '全部小專案'));
    const nodeSel = h('select', { 'aria-label': '裝置' }, h('option', { value: '' }, '全部裝置'));
    const fill = () => {
      const apps = [...new Set([...store.apps.map(a => a.id), ...store.timeline.map(i => i.app).filter(Boolean)])];
      appSel.replaceChildren(h('option', { value: '' }, '全部小專案'), ...apps.map(a => h('option', { value: a }, a)));
      nodeSel.replaceChildren(h('option', { value: '' }, '全部裝置'), ...store.nodes.map(n => h('option', { value: n.name }, n.name)));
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
    this.body.append(h('div', { class: 'filters' }, appSel, nodeSel, mk('errors', '只看錯誤'), mk('detail', '顯示底層細節')), this.box);
    this.fill = fill;
    this.list();
  },
  list() {
    const items = store.timeline.filter(passes).slice(-300).reverse();
    this.box.replaceChildren(...(items.length ? items.map(evRow) : [h('div', { class: 'muted', style: { padding: '26px 0', textAlign: 'center' } }, '沒有符合的事件')]));
  },
  poolView() {
    const nodes = store.nodes;
    if (!nodes.length) { this.body.append(h('div', { class: 'empty' }, h('h3', {}, '能力池是空的'), '還沒有任何節點上線。')); return; }
    const users = {};
    for (const a of store.apps) for (const n of a.needs) for (const b of n.bound) (users[b] = users[b] || new Set()).add(a.id);
    this.body.append(h('div', { class: 'pool' }, nodes.map(n => h('div', { class: 'card pool-node' },
      h('h3', {}, n.name, modePill(n), onlinePill(n), h('span', { class: 'muted', style: { fontSize: '13px', fontWeight: 400 } }, n.board_name)),
      n.caps.length ? n.caps.map(c => {
        const u = [...(users[n.name + '/' + c.id] || [])];
        return h('div', { class: 'cap' }, h('div', {}, c.kind_zh), h('div', {}, c.spec_text || sensorText(n, c) || h('span', { class: 'muted' }, '—')),
          h('div', {}, u.length ? h('div', { class: 'chips' }, u.map(x => h('span', { class: 'chip' }, x + ' 在用'))) : h('span', { class: 'muted' }, '沒有小專案在用')));
      }) : h('div', { class: 'muted' }, '沒有提供任何能力')))));
  },
  timeView() {
    this.body.append(h('div', { class: 'note-box' }, icon('ff'), h('div', {}, h('div', { style: { color: 'var(--text)', marginBottom: '4px' } }, '快轉時間：這個 Hub 還不能用'),
      '快轉要 Hub 有一個可以控制的假時鐘，現在沒有：小專案的計時（weave.sleep、weave.every）用的是行程自己的真實時間，Hub 也沒有提供調整它的介面。為了不在工作台偷改時間，這項先關著；Hub 補上假時鐘之後，這裡才會有 +15 分鐘、+1 小時。')),
      h('div', { class: 'ff' }, h('button', { class: 'btn', disabled: true }, icon('ff'), '+15 分鐘'), h('button', { class: 'btn', disabled: true }, icon('ff'), '+1 小時')));
  },
  onData(kind) {
    if (this.tab === 'events') {
      if (kind === 'timeline') { this.list(); }
      if (kind === 'nodes' || kind === 'apps') { this.fill && this.fill(); }
    } else if (this.tab === 'pool' && (kind === 'nodes' || kind === 'apps')) { this.body.replaceChildren(); this.poolView(); }
  },
};

// ------------------------------------------------------------------ 頁面：設計確認
const COLOR_ZH = { white: '白', black: '黑', red: '紅', yellow: '黃', green: '綠', blue: '藍', gray: '灰' };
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
    const ta = h('textarea', { spellcheck: 'false', placeholder: '貼上場景 JSON，格式見 build/gen/api.md 的「場景」', 'aria-label': '場景 JSON' });
    ta.value = saved.scene || JSON.stringify(SAMPLE, null, 2);
    const file = h('input', { type: 'file', accept: '.json,application/json', style: { display: 'none' } });
    file.addEventListener('change', async () => { if (file.files[0]) { ta.value = await file.files[0].text(); this.go(); } });
    this.ta = ta;
    this.results = h('div', {});
    this.boardsBox = h('div', { class: 'boards' }, '讀取中…');
    main.append(h('div', { class: 'page-head' }, h('h1', {}, '設計確認')),
      h('p', { class: 'muted', style: { margin: '-8px 0 18px' } }, '畫面長什麼樣還沒定的時候，先在這裡看：貼上或載入一份場景，選一塊（或多塊）板子，馬上看到畫出來的樣子，或被拒絕的原因。'),
      h('div', { class: 'design' }, h('div', { class: 'card panel' }, ta,
        h('div', { class: 'ff', style: { margin: '10px 0 0' } }, h('button', { class: 'btn small', onclick: () => file.click() }, icon('upload'), '載入檔案'), file,
          h('button', { class: 'btn small', onclick: () => { ta.value = JSON.stringify(SAMPLE, null, 2); this.go(); } }, '放入範例'))),
        h('div', { class: 'card panel' }, h('h2', {}, '要看哪些板子'), this.boardsBox)), this.results);
    ta.addEventListener('input', () => { clearTimeout(this.t); this.t = setTimeout(() => this.go(), 350); });
    (async () => {
      store.boards = store.boards || (await api('/api/boards')).boards;
      const withScreen = store.boards.filter(b => b.screen);
      if (!this.sel.size) (withScreen.filter(b => !['none', 'host'].includes(b.chip)).slice(0, 2)).forEach(b => this.sel.add(b.id));
      this.boardsBox.replaceChildren(...withScreen.map(b => {
        const c = h('input', { type: 'checkbox' });
        c.checked = this.sel.has(b.id);
        const lab = h('label', { class: 'boardpick' + (c.checked ? ' on' : '') }, c, h('span', { style: { flex: 1 } }, h('div', {}, b.name),
          h('div', { class: 'muted', style: { fontSize: '12.5px' } }, `${b.screen.width}×${b.screen.height}　${b.screen.palette.length} 色　${b.screen.refresh === 'slow' ? '電子紙' : 'LCD'}`)));
        c.addEventListener('change', () => { c.checked ? this.sel.add(b.id) : this.sel.delete(b.id); lab.classList.toggle('on', c.checked); this.go(); });
        return lab;
      }));
      this.go();
    })().catch(e => { this.boardsBox.textContent = e.message; });
  },
  async go() {
    try { localStorage.setItem('wb-design', JSON.stringify({ scene: this.ta.value, boards: [...this.sel] })); } catch (e) { /* 私密視窗 */ }
    if (!this.sel.size) { this.results.replaceChildren(h('div', { class: 'empty' }, '選一塊板子')); return; }
    const seq = this.seq = (this.seq || 0) + 1;
    let r;
    try { r = await api('/api/design', { scene: this.ta.value, boards: [...this.sel] }); } catch (e) { r = { ok: false, error: e.message, results: [] }; }
    if (seq !== this.seq) return;
    if (!r.ok) { this.results.replaceChildren(h('div', { class: 'note-box', style: { color: 'var(--bad)' } }, icon('alert'), r.error)); return; }
    this.results.replaceChildren(h('div', { class: 'results' }, r.results.map(x => this.card(x))), h('p', { class: 'muted', style: { fontSize: '13px', marginTop: '14px' } }, r.note));
  },
  card(x) {
    const head = h('div', { class: 'hd' }, h('div', { style: { fontWeight: 600 } }, x.name), x.width ? h('div', { class: 'muted', style: { fontSize: '12.5px' } }, `${x.width}×${x.height}　${x.refresh === 'slow' ? '電子紙' : 'LCD'}`) : null);
    if (x.ok) {
      const src = 'data:image/png;base64,' + x.png;
      const kind = x.refresh === 'slow' ? 'epaper' : 'lcd';
      const img = h('img', { src, alt: x.name + ' 的預覽', width: x.width, height: x.height });
      const frame = h('div', { class: 'frame ' + kind }, img);
      const stage = h('div', { class: 'stage', style: { alignSelf: 'stretch' } }, frame);
      fitScreen(stage, frame, img, x.width, x.height, 620);
      return h('div', { class: 'card result' }, head, stage,
        h('div', { class: 'hint' }, icon('check'), '通過驗證。用到的顏色：' + x.colors.map(c => COLOR_ZH[c] || c).join('、')));
    }
    if (x.outline) {
      const bad = x.outline.elements.filter(e => !e.ok);
      const src = 'data:image/png;base64,' + x.outline_png;
      return h('div', { class: 'card result' }, head, h('div', { class: 'rej' }, icon('alert'), ' 被拒絕：第 ' + x.outline.first_bad + ' 個元素' + (bad[0] ? bad[0].reason : '')),
        h('img', { class: 'shot', src, alt: '輪廓圖', style: { cursor: 'zoom-in' }, onclick: () => lightbox(src) }),
        h('div', { class: 'reject', style: { alignSelf: 'stretch' } }, h('ul', {}, x.outline.elements.map(e => h('li', { class: e.ok ? '' : 'bad' },
          h('span', { class: 'n' }, e.n), e.kind_zh + (e.text ? '「' + e.text + '」' : ''), e.ok ? '' : '：' + e.reason)))));
    }
    return h('div', { class: 'card result' }, head, h('div', { class: 'rej' }, icon('alert'), ' ' + x.error));
  },
  onData() {},
};

// ------------------------------------------------------------------ 外殼與路由
let view = null;
let shell = null;
let curGroup = 'devices';
const NAV = [['devices', '#/', '首頁', 'monitor'], ['apps', '#/apps', '小專案', 'grid'], ['debug', '#/debug', '除錯', 'bug'], ['design', '#/design', '設計確認', 'ruler']];
function errorCount() { const t = nowS() - 600; return store.timeline.filter(i => i.lvl === 'error' && i.wall > t).length; }
function buildShell() {
  const root = $('#root');
  const mkNav = (cls) => NAV.map(([k, href, label, ic]) => h('a', { href, class: cls, data: { nav: k } }, icon(ic), h('span', {}, label), k === 'debug' ? h('span', { class: 'badge', data: { badge: '1' }, hidden: true }) : null));
  const state = h('div', { class: 'hubstate' }, h('span', { class: 'dot', id: 'hubdot' }), h('span', { id: 'hubtxt' }, '連線中…'));
  shell = {
    main: h('main', { id: 'main' }),
    state,
  };
  root.replaceChildren(h('div', { class: 'shell' },
    h('aside', { class: 'side' }, h('div', { class: 'brand' }, h('span', { class: 'mark' }, icon('layers')), 'EdgeWeave 工作台'), h('nav', { class: 'nav' }, mkNav('')), state),
    shell.main), h('nav', { class: 'tabbar' }, mkNav('')));
}
function paintChrome(group) {
  document.querySelectorAll('[data-nav]').forEach(a => a.classList.toggle('on', a.dataset.nav === group));
  const n = errorCount();
  document.querySelectorAll('[data-badge]').forEach(b => { b.hidden = !n; b.textContent = n > 99 ? '99+' : n; });
  const ok = store.connected && store.hub.connected !== false;
  const dot = $('#hubdot'), txt = $('#hubtxt');
  if (dot) { dot.className = 'dot ' + (ok ? 'on' : 'bad'); txt.textContent = !store.connected ? '重新連線中…' : store.hub.connected === false ? 'Hub 斷線了' : (store.hub.deploy ? '已接上正式場' : store.hub.mode === 'attached' ? '已接上現有的 Hub' : 'Hub 運作中'); }
}
function route() {
  const parts = decodeURIComponent((location.hash || '#/').slice(1)).split('/').filter(Boolean);
  let V = Devices, group = 'devices', args = [];
  if (parts[0] === 'node' && parts[1]) { V = Device; args = [parts.slice(1).join('/')]; }
  else if (parts[0] === 'apps') { group = 'apps'; if (parts[1]) { V = App; args = [parts[1]]; } else V = Apps; }
  else if (parts[0] === 'debug') { V = Debug; group = 'debug'; args = [parts[1]]; }
  else if (parts[0] === 'design') { V = Design; group = 'design'; }
  else if (parts[0] === 'make' && parts[1] && window.Vibe) { V = window.Vibe.Page; group = 'devices'; args = [parts[1]]; }
  fitters.clear();
  ro.disconnect();
  view = V;
  shell.main.replaceChildren();
  document.title = 'EdgeWeave 工作台';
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
  const es = new EventSource('/api/events');
  es.addEventListener('hello', async e => {
    const d = JSON.parse(e.data);
    store.offset = d.now - Date.now() / 1000;
    store.hub = d.hub; store.nodes = d.nodes; store.apps = d.apps; store.deploy = d.deploy;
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
  es.addEventListener('timeline', async e => {
    const d = JSON.parse(e.data);
    if (d.reset) await loadTimeline();
    else { store.timeline.push(...d.items); if (store.timeline.length > TL_MAX) store.timeline.splice(0, store.timeline.length - TL_MAX); }
    dispatch('timeline');
  });
  es.onerror = () => { store.connected = false; paintChrome(''); };
}

window.EW = { h, icon, api, act, toast, modal, lightbox, clock, ago, agoEl, screenView, controlsView, store, nowS };
buildShell();
window.addEventListener('hashchange', () => { if (store.ready) route(); });
window.addEventListener('resize', () => { document.querySelectorAll('.stage').forEach(s => s._fit && s._fit()); });
connect();
})();
