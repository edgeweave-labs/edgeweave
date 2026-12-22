/* 說一句話做出功能：首頁的輸入框、小專案的對話頁。
   對話、進度、版本都來自伺服器（/api/vibe/…）；右邊的模擬場是這個小專案自己的 Hub（/f/<名稱>/…），
   用和首頁同一套畫面元件顯示，畫面一律是從模擬節點讀回的圖。 */
(() => {
'use strict';
Object.assign(window.ICONS = window.ICONS || {}, {
  sparkles: '<path d="m12 3-1.9 5.8a2 2 0 0 1-1.3 1.3L3 12l5.8 1.9a2 2 0 0 1 1.3 1.3L12 21l1.9-5.8a2 2 0 0 1 1.3-1.3L21 12l-5.8-1.9a2 2 0 0 1-1.3-1.3Z"/>',
  up: '<path d="m5 12 7-7 7 7"/><path d="M12 19V5"/>',
  undo: '<path d="M9 14 4 9l5-5"/><path d="M4 9h10.5a5.5 5.5 0 0 1 5.5 5.5a5.5 5.5 0 0 1-5.5 5.5H11"/>',
  chevr: '<path d="m9 18 6-6-6-6"/>',
  rocket: '<path d="M4.5 16.5c-1.5 1.26-2 5-2 5s3.74-.5 5-2c.71-.84.7-2.13-.09-2.91a2.18 2.18 0 0 0-2.91-.09z"/><path d="m12 15-3-3a22 22 0 0 1 2-3.95A12.88 12.88 0 0 1 22 2c0 2.72-.78 7.5-6 11a22.35 22.35 0 0 1-4 2z"/><path d="M9 12H4s.55-3.03 2-4c1.62-1.08 5 0 5 0"/><path d="M12 15v5s3.03-.55 4-2c1.08-1.62 0-5 0-5"/>',
});

const statusText = s => (window.I18N.has('vibe.status.' + s) ? T('vibe.status.' + s) : s);
const TARGETS = [['all', 'vibe.target.all'], ['epaper', 'vibe.target.epaper'], ['c6', 'vibe.target.c6']];
const nodeName = n => (window.I18N.has('vibe.node.' + n) ? T('vibe.node.' + n) : n);
let EW = null;
const E = () => EW || (EW = window.EW);

const V = { projects: [], needs: [], limits: null, es: null, listeners: new Set(), loaded: false };
V.vapi = (path, body) => E().api('/api/vibe' + path, body);

async function refresh() {
  try {
    const d = await E().api('/api/vibe/state');
    V.projects = d.projects; V.needs = d.needs; V.limits = d.limits; V.loaded = true;
  } catch (e) { /* 連不上就保留舊的 */ }
  V.listeners.forEach(fn => fn('state'));
}
let rt = null;
const refreshSoon = () => { clearTimeout(rt); rt = setTimeout(refresh, 200); };

function connectEvents() {
  if (V.es) return;
  V.es = new EventSource('/api/vibe/events');
  V.es.addEventListener('vibe', e => {
    const d = JSON.parse(e.data);
    if (d.type === 'hello') { refresh(); return; }
    if (d.type === 'status' || d.type === 'versions') refreshSoon();
    V.listeners.forEach(fn => fn('event', d));
  });
}

function ago(ts) { return ts ? E().ago(ts) : ''; }
function statusPill(s, n) {
  const { h } = E();
  if (!s || s === 'idle') return null;
  const cls = { running: 'on', queued: 'warn', waiting: 'accent', failed: 'bad', needs_platform: 'warn', stopped: '' }[s] || '';
  const label = statusText(s) + ((s === 'queued' || s === 'running') && n > 0 ? ' ' + T('vibe.ahead', { n }) : '');
  return h('span', { class: 'pill ' + (cls === 'accent' ? 'accent' : cls === 'bad' ? 'bad' : cls === 'warn' ? 'warn' : '') },
    s === 'running' ? h('span', { class: 'dot on pulse' }) : null, label);
}
function thumbsRow(thumbs, cls) {
  const { h, lightbox } = E();
  return h('div', { class: 'vthumbs ' + (cls || '') }, (thumbs || []).map(t =>
    h('img', { class: 'vthumb ' + (t.refresh === 'slow' ? 'epaper' : 'lcd'), src: t.url, alt: T('screen.alt', { name: nodeName(t.node) }), title: nodeName(t.node),
      width: t.width, height: t.height, onclick: () => lightbox(t.url) })));
}

// ------------------------------------------------------------------ 首頁
V.home = () => {
  const { h, icon, act } = E();
  const ta = h('textarea', { class: 'vinput', rows: 1, placeholder: T('vibe.home.ph'), 'aria-label': T('vibe.home.aria') });
  const sel = h('select', { 'aria-label': T('vibe.home.target_aria') }, TARGETS.map(([k, t]) => h('option', { value: k }, T(t))));
  const go = h('button', { class: 'btn primary' }, icon('sparkles'), T('vibe.home.go'));
  const submit = async () => {
    const text = ta.value.trim();
    if (!text) { ta.focus(); return; }
    go.disabled = true;
    const r = await act(() => V.vapi('/new', { text, target: sel.value }));
    go.disabled = false;
    if (r) { ta.value = ''; location.hash = '#/make/' + encodeURIComponent(r.name); }
  };
  go.addEventListener('click', submit);
  ta.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); submit(); } });
  const list = h('div', { class: 'vrecent' });
  const needs = h('div', {});
  const root = h('section', { class: 'vhome' },
    h('div', { class: 'vstart' }, ta, sel, go),
    list, needs);
  const draw = () => {
    const mine = V.projects.filter(p => p.touched).slice(0, 8);
    const others = V.projects.filter(p => !p.touched);
    list.replaceChildren(...[
      mine.length ? h('h2', { class: 'vh' }, T('vibe.home.my_apps')) : null,
      mine.length ? h('div', { class: 'vcards' }, mine.map(projectCard)) : null,
      others.length ? h('div', { class: 'muted vother' }, T('vibe.home.others'), ' ', others.map(p => h('a', { class: 'chip', href: '#/make/' + encodeURIComponent(p.name) }, p.title))) : null].filter(Boolean));
    needs.replaceChildren(...(V.needs.length ? [h('div', { class: 'card vneeds' }, h('h2', {}, icon('warn'), ' ' + T('vibe.home.needs')),
      V.needs.slice(0, 6).map(n => h('div', { class: 'vneed' }, h('div', {}, n.what), h('div', { class: 'muted' }, (n.why || '') + '  ' + T('vibe.home.needs_from', { app: E().appName(n.app) })))))] : []));
  };
  const fn = k => { if (!root.isConnected) { V.listeners.delete(fn); return; } if (k === 'state') draw(); };
  V.listeners.add(fn);
  draw();
  return root;
};

function projectCard(p) {
  const { h } = E();
  return h('a', { class: 'card vcard', href: '#/make/' + encodeURIComponent(p.name) },
    h('div', { class: 'vcard-top' }, h('div', { class: 'vtitle' }, p.title), statusPill(p.status, p.queued)),
    p.thumbs.length ? thumbsRow(p.thumbs, 'small') : h('div', { class: 'vnothumb' }, T('screen.none')),
    h('div', { class: 'muted vsent' }, p.sentence ? '“' + p.sentence + '”' : (p.summary || '')),
    h('div', { class: 'faint vmeta' }, p.versions ? (T('vibe.versions', { n: p.versions }) + ' · ') : '', ago(p.updated)));
}

// ------------------------------------------------------------------ 小專案頁
const Page = {
  render(main, name) {
    const { h, icon, act, toast } = E();
    this.name = name;
    this.d = null;
    this.stick = true;
    this.open = new Set();
    this.header = h('div', { class: 'page-head' });
    this.about = h('div', { class: 'ap-about' });
    this.chat = h('div', { class: 'vchat' });
    this.field = h('div', { class: 'vfield' }, h('div', { class: 'muted' }, T('vibe.field.preparing')));
    this.ta = h('textarea', { class: 'vinput', rows: 2, placeholder: T('vibe.page.ph_more'), 'aria-label': T('vibe.page.say_aria') });
    this.send = h('button', { class: 'btn primary', 'aria-label': T('vibe.page.send') }, icon('up'), T('vibe.page.send'));
    this.stopBtn = h('button', { class: 'btn danger', hidden: true }, icon('square'), T('app.stop'));
    const submit = async () => {
      const text = this.ta.value.trim();
      if (!text) return;
      this.ta.value = '';
      this.stick = true;
      const r = await act(() => V.vapi('/p/' + encodeURIComponent(name) + '/say', { text }));
      if (!r) this.ta.value = text;
    };
    this.send.addEventListener('click', submit);
    this.ta.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); submit(); } });
    this.stopBtn.addEventListener('click', () => act(() => V.vapi('/p/' + encodeURIComponent(name) + '/stop', {}), T('vibe.page.stop_asked')));
    const composer = h('div', { class: 'vcomposer' }, this.ta, h('div', { class: 'vrow' }, h('span', { class: 'muted hint' }, T('vibe.page.keys')), h('div', { class: 'grow' }), this.stopBtn, this.send));
    this.dnote = h('div', { class: 'vdnote' });            // 「裝到裝置」停用時的白話原因
    this.dpanel = window.Deploy ? window.Deploy.panel(name, this.deployCtx()) : null;        // 線上狀態
    main.append(this.header, this.about, this.dnote, h('div', { class: 'vpage' },
      h('div', { class: 'vleft card' }, this.chat, composer),
      h('div', { class: 'vright' }, this.dpanel ? this.dpanel.el : null, this.field)));
    this.fn = (k, d) => {
      if (!main.isConnected) { V.listeners.delete(this.fn); return; }
      if (k === 'event' && d.project === name) { clearTimeout(this.t); this.t = setTimeout(() => this.load(), 120); }
    };
    V.listeners.add(this.fn);
    this.chat.addEventListener('scroll', () => { this.stick = this.chat.scrollHeight - this.chat.scrollTop - this.chat.clientHeight < 60; });
    this.load().then(() => this.openField());
  },
  async load() {
    try { this.d = await V.vapi('/p/' + encodeURIComponent(this.name)); } catch (e) { this.d = null; this.err = e.message; }
    this.draw();
  },
  async openField() {
    const { h } = E();
    try { await V.vapi('/p/' + encodeURIComponent(this.name) + '/open', {}); } catch (e) { this.field.replaceChildren(h('div', { class: 'err' }, e.message)); return; }
    this.connectField('/f/' + encodeURIComponent(this.name));
  },
  onData() {},
  /* 給「線上狀態」用：現在這一版是哪個 commit、vibe 的版本清單 */
  deployCtx() {
    return { vibe: () => this.d, latest: () => { const v = this.d && this.d.versions; return v && v.length ? v[v.length - 1].commit || null : null; },
      vmap: () => new Map(((this.d && this.d.versions) || []).filter(v => v.commit).map(v => [v.commit, v])) };
  },
  draw() {
    const { h, icon } = E();
    const d = this.d;
    if (!d) {
      this.header.replaceChildren(h('a', { class: 'crumb', href: '#/' }, icon('left'), T('nav.home')));
      this.chat.replaceChildren(h('div', { class: 'empty' }, h('h3', {}, T('vibe.page.not_found')), this.err || ''));
      return;
    }
    const s = d.summary;
    document.title = s.title + ' | ' + T('app.title');
    const running = s.status === 'running' || s.status === 'queued';
    this.stopBtn.hidden = !running;
    const dp = window.Deploy ? window.Deploy.headerButton(this.name, { open: () => ({ vibe: this.d }) }) : null;
    this.dnote.replaceChildren(...(dp && dp.note ? [dp.note] : []));
    if (this.dpanel) this.dpanel.sync();
    this.header.replaceChildren(...[h('a', { class: 'crumb', href: '#/' }, icon('left'), T('nav.home')), h('h1', {}, s.title), statusPill(s.status, s.queued),
      h('div', { class: 'grow' }),
      dp ? dp.btn : null,
      h('a', { class: 'btn small ghost', href: '#/apps/' + encodeURIComponent(this.name) }, T('vibe.page.log'))].filter(Boolean));
    this.about.replaceChildren(...[s.summary ? h('p', {}, s.summary) : null, s.title !== s.name ? h('span', { class: 'mono' }, s.name) : null].filter(Boolean));
    this.ta.placeholder = d.chat.length ? T('vibe.page.ph_more') : T('vibe.page.ph_first');
    const items = this.renderChat(d, running);
    this.chat.replaceChildren(...items.filter(Boolean));
    if (this.stick) this.chat.scrollTop = this.chat.scrollHeight;
  },
  renderChat(d, running) {
    const { h, icon } = E();
    const out = [];
    const chat = d.chat;
    const latest = d.versions.length ? d.versions[d.versions.length - 1].n : null;
    const done = new Set(chat.filter(x => x.kind === 'result').map(x => x.round));
    let i = 0;
    if (!chat.length) out.push(h('div', { class: 'vhello' }, h('div', { class: 'big' }, icon('sparkles')), h('div', {}, T('vibe.page.no_chat')), h('div', { class: 'muted' }, T('vibe.page.no_chat_hint'))));
    while (i < chat.length) {
      const e = chat[i];
      if (e.kind === 'step') {
        const run = [];
        const round = e.round;
        while (i < chat.length && chat[i].kind === 'step' && chat[i].round === round) { run.push(chat[i]); i++; }
        out.push(this.progress(run, round, running && !done.has(round)));
        continue;
      }
      i++;
      if (e.kind === 'user') out.push(this.userMsg(e, d, running, done));
      else if (e.kind === 'reply') out.push(h('div', { class: 'msg agent' }, h('div', { class: 'bubble' }, e.text)));
      else if (e.kind === 'designs') out.push(this.designs(e));
      else if (e.kind === 'choice') out.push(this.choice(e));
      else if (e.kind === 'needs') out.push(h('div', { class: 'vneedcard' }, icon('warn'), h('div', {}, h('div', {}, T('vibe.page.needs', { what: e.what })), e.why ? h('div', { class: 'muted' }, e.why) : null, h('div', { class: 'muted' }, T('vibe.page.needs_noted')))));
      else if (e.kind === 'version') out.push(this.version(e, latest));
      else if (e.kind === 'result') out.push(this.result(e));
      else if (e.kind === 'error_raw') out.push(h('details', { class: 'vraw' }, h('summary', {}, T('vibe.page.raw_error')), h('pre', { class: 'raw' }, e.text)));
    }
    return out;
  },
  userMsg(e, d, running, done) {
    const { h } = E();
    // 每一句話的處理狀態：做完的不標；正在跑的標處理中；還在排隊的標前面還有幾輪（舊紀錄沒有 round 就不標）
    let tag = null;
    if (e.round != null && !done.has(e.round)) {
      if (running && e.round === d.summary.round) tag = h('div', { class: 'faint vustate' }, T('vibe.page.working'));
      else if (running && e.round > d.summary.round) tag = h('div', { class: 'faint vustate' }, T('vibe.page.queued', { n: e.round - d.summary.round }));
    }
    return h('div', { class: 'msg user' }, h('div', { class: 'ucol' }, h('div', { class: 'bubble' }, e.text), tag));
  },
  progress(run, round, live) {
    const { h, icon, clock } = E();
    const main = run.filter(x => x.main);
    const key = 's' + run[0].id, dkey = key + 'd';
    const open = this.open.has(key), dopen = this.open.has(dkey);
    const flip = k => () => { this.open.has(k) ? this.open.delete(k) : this.open.add(k); this.draw(); };
    const lvlIcon = { ok: 'check', info: 'dot', warn: 'warn', error: 'alert' };
    const line = x => h('div', { class: 'vstep ' + x.lvl }, icon(lvlIcon[x.lvl] || 'dot'), h('span', {}, x.text));
    const detail = dopen ? h('div', { class: 'vdetail' }, run.map(x => h('div', { class: 'vd ' + (x.main ? '' : 'minor') },
      h('span', { class: 'tm' }, clock(x.t)), h('span', {}, x.text), x.detail && x.detail !== x.text ? h('pre', { class: 'raw' }, String(x.detail).slice(0, 1200)) : null))) : null;
    const dtoggle = h('button', { class: 'vtoggle faint', onclick: flip(dkey) }, icon('chevr', dopen ? 'rot' : ''), dopen ? T('vibe.page.hide_tech') : T('vibe.page.show_tech'));
    const bad = main.filter(x => x.lvl === 'error').length;
    if (live) {
      return h('div', { class: 'vprogress live' }, h('div', { class: 'vsteps' }, main.slice(-7).map(line), h('div', { class: 'vstep spin' }, h('span', { class: 'spinner' }), h('span', {}, T('vibe.page.in_progress')))), dtoggle, detail);
    }
    return h('div', { class: 'vprogress' }, h('button', { class: 'vtoggle', onclick: flip(key) }, icon('chevr', open ? 'rot' : ''),
      T('vibe.page.did_steps', { n: main.length }) + (bad ? ' ' + T('vibe.page.did_failed', { n: bad }) : '') + (open ? '' : ' ' + T('vibe.page.expand'))),
      open ? h('div', { class: 'vsteps' }, main.map(line)) : null, open ? dtoggle : null, open ? detail : null);
  },
  designs(e) {
    const { h, icon, act, lightbox } = E();
    const chosen = e.chosen;
    return h('div', { class: 'vdesigns' }, h('div', { class: 'vq' }, e.question || T('vibe.page.pick_design')),
      h('div', { class: 'vopts' }, e.options.map((o, idx) => h('div', { class: 'card vopt' + (chosen === idx ? ' chosen' : '') + (chosen != null && chosen !== idx ? ' dim' : '') },
        h('div', { class: 'vtitle' }, (idx + 1) + '. ' + o.title), o.desc ? h('div', { class: 'muted' }, o.desc) : null,
        h('div', { class: 'vthumbs' }, (o.imgs || []).map(m => h('img', { class: 'vthumb ' + (m.refresh === 'slow' ? 'epaper' : 'lcd'), src: m.url, alt: T('vibe.page.design_alt'), onclick: () => lightbox(m.url) }))),
        h('button', { class: 'btn small ' + (chosen == null ? 'primary' : ''), disabled: chosen != null || this.busy(),
          onclick: () => act(() => V.vapi('/p/' + encodeURIComponent(this.name) + '/say', { text: T('vibe.page.pick_say', { n: idx + 1, title: o.title }), choice: { kind: 'design', entry: e.id, index: idx } })) },
          chosen === idx ? [icon('check'), T('vibe.page.picked')] : T('vibe.page.pick'))))),
      chosen == null ? h('div', { class: 'muted vhint' }, T('vibe.page.pick_hint')) : null);
  },
  choice(e) {
    const { h, act } = E();
    return h('div', { class: 'vdesigns' }, h('div', { class: 'vq' }, e.question),
      h('div', { class: 'vchoices' }, e.options.map((o, idx) => h('button', { class: 'btn ' + (e.chosen === idx ? 'primary' : ''), disabled: e.chosen != null || this.busy(),
        onclick: () => act(() => V.vapi('/p/' + encodeURIComponent(this.name) + '/say', { text: o, choice: { kind: 'choice', entry: e.id, index: idx } })) }, o))));
  },
  busy() { return this.d && (this.d.summary.status === 'running' || this.d.summary.status === 'queued'); },
  version(e, latest) {
    const { h, icon, act } = E();
    const cur = e.n === latest;
    return h('div', { class: 'card vversion' + (e.ok ? '' : ' bad') },
      h('div', { class: 'vv-top' }, h('div', { class: 'vtitle' }, T('ver.n', { n: e.n })), e.ok ? null : h('span', { class: 'pill bad' }, T('vibe.page.failed')),
        cur ? h('span', { class: 'pill accent' }, T('install.current')) : null, h('div', { class: 'grow' }),
        window.Deploy ? window.Deploy.versionButton(this.name, ((this.d && this.d.versions.find(v => v.n === e.n)) || {}).commit, e.ok, this.d) : null,
        cur ? null : h('button', { class: 'btn small', disabled: this.busy(), onclick: () => act(() => V.vapi('/p/' + encodeURIComponent(this.name) + '/revert', { version: e.n }), T('vibe.page.reverted', { n: e.n })) }, icon('undo'), T('vibe.page.revert'))),
      e.thumbs && e.thumbs.length ? thumbsRow(e.thumbs) : h('div', { class: 'muted' }, T('vibe.page.no_readback')),
      h('div', { class: 'muted vsent' }, '“' + e.sentence + '”' + (e.reverted_from != null ? ' ' + T('vibe.page.same_as', { n: e.reverted_from }) : '')));
  },
  result(e) {
    const { h, icon } = E();
    const ic = { ok: 'check', failed: 'alert', stopped: 'square', waiting: 'dot', needs: 'warn', answered: 'check' }[e.status] || 'dot';
    const cls = { ok: 'ok', failed: 'error', needs: 'warn' }[e.status] || '';
    const meta = [];
    if (e.seconds != null) meta.push(T('dev.dur.sec', { n: Math.round(e.seconds) }));
    if (e.cost_usd != null && e.cost_usd > 0) meta.push('US$' + e.cost_usd.toFixed(2));
    if (e.turns) meta.push(T('vibe.page.turns', { n: e.turns }));
    if (e.tokens && e.tokens.out != null) meta.push(T('vibe.page.tokens', { n: (e.tokens.out || 0).toLocaleString() }));
    if (e.attempts) meta.push(T('vibe.page.fixes', { n: e.attempts }));
    const text = e.status === 'ok' ? T('common.done') : e.text;
    return h('div', { class: 'vresult ' + cls }, h('div', { class: 'vr-main' }, icon(ic), h('span', {}, text)), meta.length ? h('div', { class: 'faint vr-meta' }, meta.join(' · ')) : null);
  },
  // ---- 右邊：這個小專案自己的模擬場（和首頁同一套畫面元件）
  connectField(base) {
    const { h, icon, store } = E();
    if (this.es) this.es.close();
    this.base = base;
    this.fnodes = [];
    this.cards = new Map();
    this.fieldHead = h('div', { class: 'vfield-head' }, h('div', {}, h('h2', {}, T('vibe.field.title')), h('span', { class: 'muted' }, T('vibe.field.hint'))),
      h('button', { class: 'btn small', onclick: () => E().addBoardDialog({ base, screens: true, title: T('vibe.field.add'), intro: T('vibe.field.add_intro'), added: () => this.restartInField() }) }, icon('plus'), T('vibe.field.add')));
    this.fieldBody = h('div', { class: 'vnodes' });
    this.field.replaceChildren(this.fieldHead, this.fieldBody);
    const es = this.es = new EventSource(base + '/api/events');
    const upd = nodes => { this.fnodes = nodes; this.syncField(); };
    es.addEventListener('hello', e => upd(JSON.parse(e.data).nodes));
    es.addEventListener('nodes', e => upd(JSON.parse(e.data).nodes));
    const t = setInterval(() => { if (!this.field.isConnected) { es.close(); clearInterval(t); } }, 2000);
  },
  /* an App takes the screens it finds when it starts: after a device came or went it starts again */
  restartInField() {
    const { act, api } = E();
    return act(() => api(this.base + '/api/app', { id: this.name, action: 'restart' }));
  },
  async removeFromField(n) {
    const { act, api, toast } = E();
    if (await act(() => api(this.base + '/api/sim/remove', { name: n.name }))) { toast(T('vibe.field.removed', { name: n.board_name })); this.restartInField(); }
  },
  syncField() {
    const { h, icon, screenView, controlsView } = E();
    const nodes = this.fnodes.filter(n => n.screens.length);
    for (const [name, c] of this.cards) if (!nodes.some(n => n.name === name)) { c.el.remove(); this.cards.delete(name); }
    for (const n of nodes) {
      let c = this.cards.get(n.name);
      if (!c) {
        const screens = n.screens.map(s => { const sv = screenView(n, s, { base: this.base, fit: { maxH: 360, group: 'field' } }); return { s, sv, meta: h('div', { class: 'meta' }) }; });
        const ctrl = controlsView(n, this.base);
        const own = window.I18N.has('vibe.node.' + n.name);             // the devices every App starts with stay; a model somebody added can go
        const el = h('div', { class: 'card node vnode' }, h('div', { class: 'node-head' }, h('div', { class: 'grow' }, h('div', { class: 'title' }, own ? nodeName(n.name) : n.board_name), h('div', { class: 'sub' }, (own ? n.board_name : n.name) + ' · ' + T('pill.simulated'))),
          own ? null : h('button', { class: 'btn small ghost danger', 'aria-label': T('node.remove_aria', { name: n.board_name }), title: T('node.remove_sim'), onclick: () => this.removeFromField(n) }, icon('trash'))),
          screens.map(x => h('div', {}, x.sv.el, x.meta)), ctrl.el);
        c = { el, screens, ctrl };
        this.cards.set(n.name, c);
        this.fieldBody.append(el);
      }
      c.screens.forEach(x => {
        const s = n.screens.find(y => y.cap === x.s.cap) || x.s;
        x.sv.node = n;
        x.sv.update(n, s);
        x.meta.replaceChildren(h('span', {}, s.ver ? E().agoEl(s.updated, 'screen.updated') : T('screen.none')), s.refresh === 'slow' ? h('span', {}, T('screen.epaper')) : h('span', {}, T('screen.lcd')));
      });
      c.ctrl.update(n);
    }
    if (!nodes.length) this.fieldBody.replaceChildren(h('div', { class: 'muted' }, T('vibe.field.starting')));
  },
};

V.Page = Page;
window.Vibe = V;
connectEvents();
})();
