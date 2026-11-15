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

const STATUS_ZH = { idle: '', queued: '排隊中', running: '正在做', waiting: '等你選', failed: '沒成功', needs_platform: '需要平台先支援', stopped: '已停止' };
const TARGETS = [['all', '所有螢幕'], ['epaper', '只有電子紙'], ['c6', '只有 C6 彩色螢幕']];
const NODE_ZH = { epaper: '電子紙', c6: 'C6 彩色螢幕', host: 'host 服務' };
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
  const label = (STATUS_ZH[s] || s) + ((s === 'queued' || s === 'running') && n > 0 ? '（前面還有 ' + n + ' 輪）' : '');
  return h('span', { class: 'pill ' + (cls === 'accent' ? 'accent' : cls === 'bad' ? 'bad' : cls === 'warn' ? 'warn' : '') },
    s === 'running' ? h('span', { class: 'dot on pulse' }) : null, label);
}
function thumbsRow(thumbs, cls) {
  const { h, lightbox } = E();
  return h('div', { class: 'vthumbs ' + (cls || '') }, (thumbs || []).map(t =>
    h('img', { class: 'vthumb ' + (t.refresh === 'slow' ? 'epaper' : 'lcd'), src: t.url, alt: (NODE_ZH[t.node] || t.node) + ' 的畫面', title: NODE_ZH[t.node] || t.node,
      width: t.width, height: t.height, onclick: () => lightbox(t.url) })));
}

// ------------------------------------------------------------------ 首頁
V.home = () => {
  const { h, icon, act } = E();
  const ta = h('textarea', { class: 'vinput', rows: 2, placeholder: '例如：做一個顯示今天行事曆的畫面，放在電子紙上', 'aria-label': '想做什麼' });
  const sel = h('select', { 'aria-label': '目標裝置' }, TARGETS.map(([k, t]) => h('option', { value: k }, t)));
  const go = h('button', { class: 'btn primary' }, icon('sparkles'), '開始做');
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
    h('div', { class: 'card vstart' }, h('h1', {}, '想做什麼？'),
      h('p', { class: 'muted', style: { margin: '4px 0 12px' } }, '說一句話就好。它會先畫幾張設計圖給你選，再寫、在模擬板子上跑、自己看圖修好。'),
      ta, h('div', { class: 'vrow' }, h('label', { class: 'muted vlab' }, '放在', sel), h('div', { class: 'grow' }), go)),
    list, needs);
  const draw = () => {
    const mine = V.projects.filter(p => p.touched).slice(0, 8);
    const others = V.projects.filter(p => !p.touched);
    list.replaceChildren(...[
      mine.length ? h('h2', { class: 'vh' }, '最近的小專案') : null,
      mine.length ? h('div', { class: 'vcards' }, mine.map(projectCard)) : null,
      others.length ? h('div', { class: 'muted vother' }, '還沒用一句話改過的：', others.map(p => h('a', { class: 'chip', href: '#/make/' + encodeURIComponent(p.name) }, p.name))) : null].filter(Boolean));
    needs.replaceChildren(...(V.needs.length ? [h('div', { class: 'card vneeds' }, h('h2', {}, icon('warn'), ' 平台還不支援（待辦）'),
      V.needs.slice(0, 6).map(n => h('div', { class: 'vneed' }, h('div', {}, n.what), h('div', { class: 'muted' }, (n.why || '') + '　來自 ' + n.app))))] : []));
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
    p.thumbs.length ? thumbsRow(p.thumbs, 'small') : h('div', { class: 'vnothumb' }, '還沒有畫面'),
    h('div', { class: 'muted vsent' }, p.sentence ? '「' + p.sentence + '」' : (p.summary || '')),
    h('div', { class: 'faint vmeta' }, p.versions ? ('共 ' + p.versions + ' 個版本・') : '', ago(p.updated)));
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
    this.chat = h('div', { class: 'vchat' });
    this.field = h('div', { class: 'vfield' }, h('div', { class: 'muted' }, '模擬場準備中…'));
    this.ta = h('textarea', { class: 'vinput', rows: 2, placeholder: '再說一句，例如：標題改成中文', 'aria-label': '對這個小專案說一句話' });
    this.send = h('button', { class: 'btn primary', 'aria-label': '送出' }, icon('up'), '送出');
    this.stopBtn = h('button', { class: 'btn danger', hidden: true }, icon('square'), '停止');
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
    this.stopBtn.addEventListener('click', () => act(() => V.vapi('/p/' + encodeURIComponent(name) + '/stop', {}), '已要求停止'));
    const composer = h('div', { class: 'vcomposer' }, this.ta, h('div', { class: 'vrow' }, h('span', { class: 'muted hint' }, 'Enter 送出，Shift+Enter 換行'), h('div', { class: 'grow' }), this.stopBtn, this.send));
    this.dnote = h('div', { class: 'vdnote' });            // 「裝到裝置」停用時的白話原因
    this.dpanel = window.Deploy ? window.Deploy.panel(name, this.deployCtx()) : null;        // 線上狀態
    main.append(this.header, this.dnote, h('div', { class: 'vpage' },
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
      this.header.replaceChildren(h('a', { class: 'crumb', href: '#/' }, icon('left'), '首頁'));
      this.chat.replaceChildren(h('div', { class: 'empty' }, h('h3', {}, '找不到這個小專案'), this.err || ''));
      return;
    }
    const s = d.summary;
    document.title = s.title + '｜EdgeWeave 工作台';
    const running = s.status === 'running' || s.status === 'queued';
    this.stopBtn.hidden = !running;
    const dp = window.Deploy ? window.Deploy.headerButton(this.name, { open: () => ({ vibe: this.d }) }) : null;
    this.dnote.replaceChildren(...(dp && dp.note ? [dp.note] : []));
    if (this.dpanel) this.dpanel.sync();
    this.header.replaceChildren(...[h('a', { class: 'crumb', href: '#/' }, icon('left'), '首頁'), h('h1', {}, s.title), statusPill(s.status, s.queued),
      h('span', { class: 'muted hide-m' }, s.summary || ''), h('div', { class: 'grow' }),
      dp ? dp.btn : null,
      h('a', { class: 'btn small ghost', href: '#/apps/' + encodeURIComponent(this.name) }, '看它的紀錄')].filter(Boolean));
    this.ta.placeholder = d.chat.length ? '再說一句，例如：標題改成中文' : '想怎麼做？例如：做一個倒數計時器，放在所有螢幕上';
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
    if (!chat.length) out.push(h('div', { class: 'vhello' }, h('div', { class: 'big' }, icon('sparkles')), h('div', {}, '還沒有對話。'), h('div', { class: 'muted' }, '說一句想要什麼；已經有的小專案也一樣，直接說要改哪裡。')));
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
      else if (e.kind === 'needs') out.push(h('div', { class: 'vneedcard' }, icon('warn'), h('div', {}, h('div', {}, '這需要平台先支援：' + e.what), e.why ? h('div', { class: 'muted' }, e.why) : null, h('div', { class: 'muted' }, '已記成平台待辦，沒有去動平台的任何檔案。'))));
      else if (e.kind === 'version') out.push(this.version(e, latest));
      else if (e.kind === 'result') out.push(this.result(e));
      else if (e.kind === 'error_raw') out.push(h('details', { class: 'vraw' }, h('summary', {}, 'agent 回報的原始錯誤訊息'), h('pre', { class: 'raw' }, e.text)));
    }
    return out;
  },
  userMsg(e, d, running, done) {
    const { h } = E();
    // 每一句話的處理狀態：做完的不標；正在跑的標處理中；還在排隊的標前面還有幾輪（舊紀錄沒有 round 就不標）
    let tag = null;
    if (e.round != null && !done.has(e.round)) {
      if (running && e.round === d.summary.round) tag = h('div', { class: 'faint vustate' }, '處理中…');
      else if (running && e.round > d.summary.round) tag = h('div', { class: 'faint vustate' }, '排隊中，前面還有 ' + (e.round - d.summary.round) + ' 輪');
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
    const dtoggle = h('button', { class: 'vtoggle faint', onclick: flip(dkey) }, icon('chevr', dopen ? 'rot' : ''), dopen ? '收起技術細節' : '看技術細節（指令與原始輸出）');
    const bad = main.filter(x => x.lvl === 'error').length;
    if (live) {
      return h('div', { class: 'vprogress live' }, h('div', { class: 'vsteps' }, main.slice(-7).map(line), h('div', { class: 'vstep spin' }, h('span', { class: 'spinner' }), h('span', {}, '進行中…'))), dtoggle, detail);
    }
    return h('div', { class: 'vprogress' }, h('button', { class: 'vtoggle', onclick: flip(key) }, icon('chevr', open ? 'rot' : ''),
      `做了 ${main.length} 個步驟${bad ? '，其中 ' + bad + ' 次沒通過' : ''}${open ? '' : '（展開看）'}`),
      open ? h('div', { class: 'vsteps' }, main.map(line)) : null, open ? dtoggle : null, open ? detail : null);
  },
  designs(e) {
    const { h, icon, act, lightbox } = E();
    const chosen = e.chosen;
    return h('div', { class: 'vdesigns' }, h('div', { class: 'vq' }, e.question || '選一個設計'),
      h('div', { class: 'vopts' }, e.options.map((o, idx) => h('div', { class: 'card vopt' + (chosen === idx ? ' chosen' : '') + (chosen != null && chosen !== idx ? ' dim' : '') },
        h('div', { class: 'vtitle' }, (idx + 1) + '. ' + o.title), o.desc ? h('div', { class: 'muted' }, o.desc) : null,
        h('div', { class: 'vthumbs' }, (o.imgs || []).map(m => h('img', { class: 'vthumb ' + (m.refresh === 'slow' ? 'epaper' : 'lcd'), src: m.url, alt: '設計圖', onclick: () => lightbox(m.url) }))),
        h('button', { class: 'btn small ' + (chosen == null ? 'primary' : ''), disabled: chosen != null || this.busy(),
          onclick: () => act(() => V.vapi('/p/' + encodeURIComponent(this.name) + '/say', { text: '選第 ' + (idx + 1) + ' 個設計：' + o.title, choice: { kind: 'design', entry: e.id, index: idx } })) },
          chosen === idx ? [icon('check'), '已選這個'] : '選這個')))),
      chosen == null ? h('div', { class: 'muted vhint' }, '也可以直接在下面打一句，例如「第二張，但數字再大一點」。') : null);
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
      h('div', { class: 'vv-top' }, h('div', { class: 'vtitle' }, '第 ' + e.n + ' 版'), e.ok ? null : h('span', { class: 'pill bad' }, '沒成功'),
        cur ? h('span', { class: 'pill accent' }, '現在這一版') : null, h('div', { class: 'grow' }),
        window.Deploy ? window.Deploy.versionButton(this.name, ((this.d && this.d.versions.find(v => v.n === e.n)) || {}).commit, e.ok, this.d) : null,
        cur ? null : h('button', { class: 'btn small', disabled: this.busy(), onclick: () => act(() => V.vapi('/p/' + encodeURIComponent(this.name) + '/revert', { version: e.n }), '已回到第 ' + e.n + ' 版') }, icon('undo'), '回到這一版')),
      e.thumbs && e.thumbs.length ? thumbsRow(e.thumbs) : h('div', { class: 'muted' }, '這一版沒有讀回畫面'),
      h('div', { class: 'muted vsent' }, '「' + e.sentence + '」' + (e.reverted_from != null ? '（內容和第 ' + e.reverted_from + ' 版一樣）' : '')));
  },
  result(e) {
    const { h, icon } = E();
    const ic = { ok: 'check', failed: 'alert', stopped: 'square', waiting: 'dot', needs: 'warn', answered: 'check' }[e.status] || 'dot';
    const cls = { ok: 'ok', failed: 'error', needs: 'warn' }[e.status] || '';
    const meta = [];
    if (e.seconds != null) meta.push(Math.round(e.seconds) + ' 秒');
    if (e.cost_usd != null && e.cost_usd > 0) meta.push('US$' + e.cost_usd.toFixed(2));
    if (e.turns) meta.push(e.turns + ' 個回合');
    if (e.tokens && e.tokens.out != null) meta.push('輸出 ' + (e.tokens.out || 0).toLocaleString() + ' token');
    if (e.attempts) meta.push('自動修正 ' + e.attempts + ' 次');
    const text = e.status === 'ok' ? '完成' : e.text;
    return h('div', { class: 'vresult ' + cls }, h('div', { class: 'vr-main' }, icon(ic), h('span', {}, text)), meta.length ? h('div', { class: 'faint vr-meta' }, meta.join('・')) : null);
  },
  // ---- 右邊：這個小專案自己的模擬場（和首頁同一套畫面元件）
  connectField(base) {
    const { h, icon, store } = E();
    if (this.es) this.es.close();
    this.base = base;
    this.fnodes = [];
    this.cards = new Map();
    this.fieldHead = h('div', { class: 'vfield-head' }, h('h2', {}, '模擬場'), h('span', { class: 'muted' }, '這個小專案自己的假板子；不影響首頁的裝置。可以直接按、拉數值。'));
    this.fieldBody = h('div', { class: 'vnodes' });
    this.field.replaceChildren(this.fieldHead, this.fieldBody);
    const es = this.es = new EventSource(base + '/api/events');
    const upd = nodes => { this.fnodes = nodes; this.syncField(); };
    es.addEventListener('hello', e => upd(JSON.parse(e.data).nodes));
    es.addEventListener('nodes', e => upd(JSON.parse(e.data).nodes));
    const t = setInterval(() => { if (!this.field.isConnected) { es.close(); clearInterval(t); } }, 2000);
  },
  syncField() {
    const { h, icon, screenView, controlsView } = E();
    const nodes = this.fnodes.filter(n => n.screens.length);
    for (const n of nodes) {
      let c = this.cards.get(n.name);
      if (!c) {
        const screens = n.screens.map(s => { const sv = screenView(n, s, { base: this.base, maxH: 300 }); return { s, sv, meta: h('div', { class: 'meta' }) }; });
        const ctrl = controlsView(n, this.base);
        const el = h('div', { class: 'card node vnode' }, h('div', { class: 'node-head' }, h('div', { class: 'grow' }, h('div', { class: 'title' }, NODE_ZH[n.name] || n.name), h('div', { class: 'sub' }, n.board_name + '・模擬'))),
          screens.map(x => h('div', {}, x.sv.el, x.meta)), ctrl.el);
        c = { el, screens, ctrl };
        this.cards.set(n.name, c);
        this.fieldBody.append(el);
      }
      c.screens.forEach(x => {
        const s = n.screens.find(y => y.cap === x.s.cap) || x.s;
        x.sv.node = n;
        x.sv.update(n, s);
        x.meta.replaceChildren(h('span', {}, s.ver ? ['畫面 ', E().agoEl(s.updated), ' 更新'] : '還沒有畫面'), s.refresh === 'slow' ? h('span', {}, '電子紙・慢速刷新') : h('span', {}, 'LCD・快速刷新'));
      });
      c.ctrl.update(n);
    }
    if (!nodes.length) this.fieldBody.replaceChildren(h('div', { class: 'muted' }, '模擬板子還在起來…'));
  },
};

V.Page = Page;
window.Vibe = V;
connectEvents();
})();
