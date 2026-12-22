/* Model library: the list of models (built-in and mine), one model's detail, importing a .toml file.
   Data comes from /api/models (workbench/boardapi.py); text from the catalog through window.T(key, params) (boards.json in i18n/en and i18n/zh-TW). */
(() => {
'use strict';
const E = () => window.EW;
const T = (key, params) => (window.T ? window.T(key, params) : key);
Object.assign(window.ICONS = window.ICONS || {}, {
  link: window.ICONS && window.ICONS.link || '<path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/>',
  sparkles: '<path d="M9.937 15.5A2 2 0 0 0 8.5 14.063l-6.135-1.582a.5.5 0 0 1 0-.962L8.5 9.936A2 2 0 0 0 9.937 8.5l1.582-6.135a.5.5 0 0 1 .963 0L14.063 8.5A2 2 0 0 0 15.5 9.937l6.135 1.581a.5.5 0 0 1 0 .964L15.5 14.063a2 2 0 0 0-1.437 1.437l-1.582 6.135a.5.5 0 0 1-.963 0z"/><path d="M20 3v4"/><path d="M22 5h-4"/><path d="M4 17v2"/><path d="M5 18H3"/>',
  cpu: window.ICONS && window.ICONS.cpu || '<rect width="16" height="16" x="4" y="4" rx="2"/><rect width="6" height="6" x="9" y="9"/>',
});

const MAX_BYTES = 256 * 1024;
const originLabel = o => (o && o.startsWith('plugin:') ? T('board.origin.plugin', { id: o.slice(7) })
  : o && o.startsWith('pack:') ? T('board.origin.pack', { name: o.slice(5) }) : T('board.origin.' + o));
const confLabel = c => T('board.conf.' + (c || 'unknown'));
const lang = () => (window.I18N && window.I18N.lang) || '';

function screenText(s) {
  if (!s || !s.width) return T('board.detail.no_screen');
  const colors = s.colors === 2 ? T('board.screen.colors_mono') : T('board.screen.colors_n', { n: s.colors });
  return T('board.screen.summary', { w: s.width, h: s.height, colors, refresh: T(s.refresh === 'slow' ? 'board.screen.slow' : 'board.screen.fast') });
}
function pills(m) {
  const { h } = E();
  return [
    m.valid ? null : h('span', { class: 'pill bad' }, T('board.invalid')),
    m.todo_count ? h('span', { class: 'pill warn' }, T('board.to_confirm', { n: m.todo_count })) : null,
    m.status === 'draft' && m.revision_uncertain ? h('span', { class: 'pill warn' }, T('board.revision_unsure')) : null,
    h('span', { class: 'pill' + (m.status === 'verified' ? ' accent' : '') }, T('board.status.' + m.status)),
  ];
}
// A raw POST that keeps the refusal's problem list (EW.api only keeps the one-line error).
async function postJson(path, body) {
  const headers = { 'Content-Type': 'application/json', 'X-Weave-Wb': '1' };
  if (lang()) headers['X-Weave-Lang'] = lang();
  let r;
  try { r = await fetch(path, { method: 'POST', headers, body: JSON.stringify(body) }); } catch (e) { return { status: 0, json: { ok: false, error: e.message, problems: [] } }; }
  let json = {};
  try { json = await r.json(); } catch (e) { /* not JSON */ }
  return { status: r.status, json };
}
function readText(file) {
  return new Promise((resolve, reject) => {
    const fr = new FileReader();
    fr.onload = () => resolve(String(fr.result));
    fr.onerror = () => reject(fr.error);
    fr.readAsText(file);
  });
}

// ------------------------------------------------------------------ the list
const Library = {
  render(main) {
    const { h, icon } = E();
    this.main = main;
    this.msg = h('div', {});
    this.body = h('div', {});
    const file = h('input', { type: 'file', accept: '.toml,text/plain', style: { display: 'none' } });
    file.addEventListener('change', () => { if (file.files[0]) this.upload(file.files[0]); file.value = ''; });
    main.append(h('div', { class: 'page-head' }, h('h1', {}, T('board.title')), h('div', { class: 'grow' }),
      h('button', { class: 'btn primary', onclick: () => file.click(), title: T('board.import.pick') }, icon('upload'), T('board.import')), file),
      h('p', { class: 'muted bd-sub' }, T('board.subtitle')), this.msg, this.body);
    this.load();
  },
  async load() {
    try { this.data = await E().api('/api/models'); } catch (e) { this.body.replaceChildren(E().h('div', { class: 'empty' }, e.message)); return; }
    this.draw();
  },
  entry(iconName, title, desc, onclick, off) {
    const { h, icon } = E();
    return h('button', { class: 'card bd-entry' + (off ? ' off' : ''), style: { textAlign: 'left', cursor: off ? 'not-allowed' : 'pointer' }, disabled: !!off, onclick },
      h('div', { class: 't' }, icon(iconName), title), h('div', { class: 'd' }, off || desc));
  },
  row(m) {
    const { h } = E();
    return h('a', { class: 'bd-row' + (m.shadowed ? ' shadowed' : ''), href: '#/models/' + encodeURIComponent(m.id), title: m.shadowed ? T('board.shadowed', { origin: originLabel(m.shadowed_by) }) : null },
      h('div', { style: { minWidth: 0 } }, h('div', { class: 'nm' }, m.name), h('div', { class: 'sm' }, m.chip && m.chip !== 'none' ? m.chip : '')),
      h('div', { class: 'sm' }, screenText(m.screen)),
      h('div', { class: 'tags' }, m.shadowed ? h('span', { class: 'pill' }, T('board.shadowed', { origin: originLabel(m.shadowed_by) })) : pills(m),
        m.origin && m.origin.startsWith('pack:') ? h('span', { class: 'pill' }, originLabel(m.origin)) : null));
  },
  section(title, rows, emptyText) {
    const { h } = E();
    return h('div', {}, h('div', { class: 'bd-sec' }, h('h2', {}, title), h('span', { class: 'muted' }, T('board.count', { n: rows.length }))),
      rows.length ? h('div', { class: 'card bd-list' }, rows.map(m => this.row(m))) : h('div', { class: 'empty' }, emptyText));
  },
  draw() {
    const { h } = E();
    const models = this.data.models;
    const mine = models.filter(m => m.origin === 'mine');
    const packs = models.filter(m => m.origin.startsWith('pack:'));
    const others = models.filter(m => m.origin !== 'mine' && !m.origin.startsWith('pack:'));
    this.body.replaceChildren(
      h('div', { class: 'bd-entries' },
        this.entry('sparkles', T('board.ai.generate'), T('board.ai.generate_text'), () => generateDialog(), this.data.ai_generate && this.data.ai_generate.available ? null : T('board.gen.unavailable')),
        this.entry('link', T('board.import.link'), T('board.import.link_text'), () => linkDialog())),
      this.section(T('board.section.mine'), mine, T('board.section.mine_empty')),
      packs.length ? this.section(T('board.section.pack'), packs, T('board.empty')) : null,
      this.section(T('board.section.builtin'), others, T('board.empty')));
  },
  showFail(title, problems, extra) {
    const { h, icon } = E();
    this.msg.replaceChildren(h('div', { class: 'bd-fail', role: 'alert' }, h('h3', {}, icon('alert'), title),
      problems && problems.length ? [h('div', { class: 'muted' }, T('board.import.problems')),
        h('ul', {}, problems.map(p => h('li', {}, h('span', { class: 'p' }, p.path || T('board.problem.whole_file')), ' ', h('span', { class: 'r' }, p.reason))))] : null,
      extra || null));
  },
  async upload(file, force) {
    const { h, icon, toast } = E();
    this.msg.replaceChildren();
    if (file.size > MAX_BYTES) { this.showFail(T('board.import.failed'), [{ path: '', reason: T('board.err.too_big', { kb: MAX_BYTES / 1024 }) }]); return; }
    let text;
    try { text = await readText(file); } catch (e) { this.showFail(T('board.import.failed'), [{ path: '', reason: T('board.err.not_text') }]); return; }
    const r = await postJson('/api/models/import', { name: file.name, text, force: !!force });
    if (r.json && r.json.ok) {
      this.msg.replaceChildren(h('div', { class: 'bd-ok', role: 'status' }, icon('check'), h('span', {}, T('board.import.ok', { id: r.json.id })), h('div', { class: 'grow' }),
        h('a', { class: 'btn small', href: '#/models/' + encodeURIComponent(r.json.id) }, r.json.id)));
      toast(T('board.import.ok', { id: r.json.id }));
      this.load();
      return;
    }
    const j = r.json || {};
    const replace = j.code === 'exists' ? h('div', { style: { marginTop: '10px' } }, h('button', { class: 'btn small', onclick: () => this.upload(file, true) }, T('board.import.replace'))) : null;
    this.showFail(T('board.import.failed'), j.problems && j.problems.length ? j.problems : [{ path: '', reason: j.error || ('HTTP ' + r.status) }], replace);
  },
  onData() {},
};

// ------------------------------------------------------------------ Generate with AI, import from a link
const MAX_FILE_MB = 10;
const MAX_TOTAL_MB = 16;
const b64 = file => new Promise((resolve, reject) => {
  const fr = new FileReader();
  fr.onload = () => resolve(String(fr.result).split(',')[1] || '');
  fr.onerror = () => reject(fr.error);
  fr.readAsDataURL(file);
});

function generateDialog(preset) {
  const { h, icon, modal, toast } = E();
  const name = h('input', { type: 'text', placeholder: T('board.gen.name_ph'), 'aria-label': T('board.gen.name'), value: (preset && preset.name) || '' });
  const urls = h('textarea', { placeholder: T('board.gen.urls_ph'), 'aria-label': T('board.gen.urls'), rows: 4 });
  urls.value = (preset && preset.urls) || '';
  const files = [];
  const fileList = h('div', { class: 'gn-files' });
  const picker = h('input', { type: 'file', multiple: true, accept: '.pdf,.txt,.md,.html,.htm,.json,.csv,.png,.jpg,.jpeg,.webp', style: { display: 'none' } });
  const drawFiles = () => fileList.replaceChildren(...files.map((f, i) => h('span', { class: 'chip' }, f.name, ' ', h('button', { class: 'btn small ghost', style: { minHeight: '20px', padding: '0 4px' }, 'aria-label': T('common.close'), onclick: () => { files.splice(i, 1); drawFiles(); } }, icon('x')))));
  picker.addEventListener('change', () => { for (const f of picker.files) files.push(f); picker.value = ''; drawFiles(); });
  const msg = h('div', {});
  const go = h('button', { class: 'btn primary' }, icon('sparkles'), T('board.gen.start'));
  const body = h('div', { class: 'gn-form' },
    h('p', { class: 'muted', style: { margin: 0, fontSize: '13.5px' } }, T('board.gen.dialog.help')),
    h('div', { class: 'ad-field' }, h('label', {}, T('board.gen.name')), name),
    h('div', { class: 'ad-field' }, h('label', {}, T('board.gen.urls')), urls),
    h('div', { class: 'ad-field' }, h('label', {}, T('board.gen.files')), h('div', {}, h('button', { class: 'btn small', onclick: () => picker.click() }, icon('upload'), T('board.import.pick_files')), picker),
      fileList, h('div', { class: 'h' }, T('board.gen.files_help', { mb: MAX_FILE_MB }))),
    msg);
  const actions = h('div', { class: 'ad-actions' }, h('button', { class: 'btn', onclick: () => box.remove() }, T('common.cancel')), go);
  const box = modal(T('board.gen.title'), body, actions);
  const fail = text => msg.replaceChildren(h('div', { class: 'bd-fail', role: 'alert' }, h('h3', {}, icon('alert'), T('board.gen.failed_title')), h('div', {}, text)));
  go.addEventListener('click', async () => {
    msg.replaceChildren();
    const total = files.reduce((a, f) => a + f.size, 0);
    if (files.some(f => f.size > MAX_FILE_MB * 1048576) || total > MAX_TOTAL_MB * 1048576) { fail(T('board.gen.err.file_too_big', { name: (files.find(f => f.size > MAX_FILE_MB * 1048576) || files[0]).name, mb: MAX_FILE_MB })); return; }
    go.disabled = true;
    let payload;
    try { payload = await Promise.all(files.map(async f => ({ name: f.name, data: await b64(f) }))); } catch (e) { go.disabled = false; fail(T('board.err.not_text')); return; }
    let job;
    try { job = (await E().api('/api/models/generate', { name: name.value, urls: urls.value.split(/\s+/).filter(Boolean), files: payload })).job; } catch (e) { go.disabled = false; fail(e.message); return; }
    progress(box, body, actions, job);
  });
  setTimeout(() => name.focus(), 0);
  return box;
}

/* The running job: the documents being read, a stop button; on the end, either go to the model page or say why not. */
function progress(box, body, actions, job) {
  const { h, icon, api } = E();
  const list = h('div', { class: 'gn-prog', 'aria-live': 'polite' });
  const count = h('div', { class: 'muted', style: { fontSize: '13px' } }, T('board.gen.working'));
  const stop = h('button', { class: 'btn' }, T('board.gen.stop'));
  body.replaceChildren(count, list);
  actions.replaceChildren(stop);
  let since = 0, ended = false;
  const add = e => {
    list.querySelectorAll('.it.now').forEach(x => x.classList.remove('now'));
    list.append(h('div', { class: 'it now' }, h('span', { class: 't' }, Math.round(e.t) + 's'), h('span', {}, e.text)));
    list.scrollTop = list.scrollHeight;
  };
  stop.addEventListener('click', async () => { stop.disabled = true; try { await api('/api/models/generate/' + job + '/stop', {}); } catch (e) { /* the next poll says */ } });
  const tick = async () => {
    if (ended || !box.isConnected) return;
    let v;
    try { v = await api('/api/models/generate/' + job + '?since=' + since); } catch (e) { setTimeout(tick, 2000); return; }
    since = v.next;
    v.events.forEach(add);
    count.textContent = v.docs ? T('board.gen.reading_n', { n: v.docs }) : T('board.gen.working');
    if (v.status === 'running') { setTimeout(tick, 1000); return; }
    ended = true;
    const r = v.result;
    if (r && r.ok) {
      try { sessionStorage.setItem('ew-gen-' + r.id, JSON.stringify(r)); } catch (e) { /* the page just shows less */ }
      box.remove();
      location.hash = '#/models/' + encodeURIComponent(r.id);
      return;
    }
    list.after(h('div', { class: 'bd-fail', role: 'alert', style: { marginTop: '12px' } }, h('h3', {}, icon('alert'), T('board.gen.failed_title')), h('div', {}, r ? r.error : T('board.gen.err.other')),
      r && r.problems && r.problems.length ? h('ul', {}, r.problems.map(p => h('li', {}, h('span', { class: 'p' }, p.path || T('board.problem.whole_file')), ' ', h('span', { class: 'r' }, p.reason)))) : null,
      r && r.kept_at ? h('div', { class: 'muted', style: { marginTop: '6px', fontSize: '13px' } }, T('board.gen.kept', { path: r.kept_at })) : null));
    actions.replaceChildren(h('button', { class: 'btn', onclick: () => box.remove() }, T('common.close')), h('button', { class: 'btn primary', onclick: () => { box.remove(); generateDialog(); } }, T('board.gen.try_again')));
  };
  tick();
}

function linkDialog() {
  const { h, icon, modal, toast, api } = E();
  const url = h('input', { type: 'text', placeholder: 'https://', 'aria-label': T('board.link.field'), style: { width: '100%' } });
  const msg = h('div', {});
  const go = h('button', { class: 'btn primary' }, icon('upload'), T('board.link.go'));
  const box = modal(T('board.link.title'), h('div', { class: 'gn-form' }, h('p', { class: 'muted', style: { margin: 0, fontSize: '13.5px' } }, T('board.link.help')),
    h('div', { class: 'ad-field' }, h('label', {}, T('board.link.field')), url), msg),
    h('div', { class: 'ad-actions' }, h('button', { class: 'btn', onclick: () => box.remove() }, T('common.cancel')), go));
  const run = async () => {
    msg.replaceChildren();
    go.disabled = true;
    const r = await postJson('/api/models/import-link', { url: url.value });
    go.disabled = false;
    if (r.json && r.json.ok) { toast(T('board.import.ok', { id: r.json.id })); box.remove(); location.hash = '#/models/' + encodeURIComponent(r.json.id); return; }
    const j = r.json || {};
    msg.replaceChildren(h('div', { class: 'bd-fail', role: 'alert' }, h('h3', {}, icon('alert'), T('board.import.failed')),
      h('div', {}, j.error || ('HTTP ' + r.status)),
      j.problems && j.problems.length ? h('ul', {}, j.problems.map(p => h('li', {}, h('span', { class: 'p' }, p.path || T('board.problem.whole_file')), ' ', h('span', { class: 'r' }, p.reason)))) : null,
      h('div', { class: 'muted', style: { marginTop: '8px', fontSize: '13px' } }, T('board.link.not_toml_hint'),
        ' ', h('a', { href: '#', style: { textDecoration: 'underline' }, onclick: e => { e.preventDefault(); box.remove(); generateDialog({ urls: url.value }); } }, T('board.ai.generate')))));
  };
  go.addEventListener('click', run);
  url.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.isComposing) run(); });
  setTimeout(() => url.focus(), 0);
}

// ------------------------------------------------------------------ one model
const Detail = {
  render(main, id) {
    this.id = id;
    this.root = E().h('div', {});
    main.append(this.root);
    this.load();
  },
  async load() {
    const { h, icon } = E();
    try { this.m = (await E().api('/api/models/' + encodeURIComponent(this.id))).model; } catch (e) {
      this.root.replaceChildren(h('a', { class: 'crumb', href: '#/models' }, icon('left'), T('board.detail.back')),
        h('div', { class: 'empty', style: { marginTop: '16px' } }, h('h3', {}, T('board.detail.not_found', { id: this.id }))));
      return;
    }
    this.draw();
  },
  /* The yellow note of a draft: fields to confirm, an uncertain revision. A draft that was just generated also shows what the AI did. It never blocks use. */
  notes(m) {
    const { h, icon } = E();
    let gen = null;
    try { gen = JSON.parse(sessionStorage.getItem('ew-gen-' + m.id) || 'null'); } catch (e) { gen = null; }
    const yellow = m.status === 'draft' && (m.todo.length || m.revision_uncertain);
    if (!yellow && !gen) return null;
    const lines = [];
    if (gen) lines.push(h('div', {}, h('b', {}, T('board.gen.done_title')), ' ', gen.summary));
    if (m.status === 'draft' && m.todo.length) lines.push(h('div', {}, T('board.gen.draft_note', { n: m.todo.length })));
    if (m.status === 'draft' && m.revision_uncertain) lines.push(h('div', {}, T('board.gen.revision_note')));
    if (gen && gen.render) lines.push(h('div', { class: 'muted' }, gen.render.text));
    if (gen && gen.docs && gen.docs.length) lines.push(h('details', { class: 'techdetails' }, h('summary', {}, T('board.gen.reading_n', { n: gen.docs.length })), h('ul', {}, gen.docs.map(d => h('li', { style: { overflowWrap: 'anywhere' } }, d)))));
    if (gen && gen.cost_usd != null) lines.push(h('div', { class: 'muted', style: { fontSize: '12.5px' } }, T('board.gen.cost', { usd: Number(gen.cost_usd).toFixed(2) })));
    return h('div', { class: 'bd-note' + (yellow ? '' : ' ok'), role: 'status' }, icon(yellow ? 'warn' : 'check'), h('div', { style: { display: 'flex', flexDirection: 'column', gap: '6px' } }, lines));
  },
  conflicts(m) {
    const { h, icon } = E();
    if (!m.conflicts || !m.conflicts.length) return null;
    return h('div', { class: 'card bd-panel bd-todo span' }, h('h2', {}, icon('warn'), T('board.gen.conflicts')), h('div', { class: 'muted', style: { fontSize: '13.5px' } }, T('board.gen.conflicts_help')),
      m.conflicts.map(c => h('div', { style: { marginTop: '10px' } }, h('div', { class: 'mono', style: { fontFamily: 'var(--mono)', fontSize: '12.5px' } }, c.field),
        h('ul', { class: 'bd-claims' }, c.claims.map(x => h('li', {}, h('b', {}, x.says), ' ', h('span', { class: 'd' }, (x.doc || '') + (x.where ? ' · ' + x.where : ''))))))));
  },
  kv(rows) {
    const { h } = E();
    return h('div', { class: 'speclist' }, rows.filter(r => r[1] != null && r[1] !== '').map(([k, v]) => h('div', { class: 'it' }, h('div', { class: 'k' }, k), h('div', { style: { overflowWrap: 'anywhere' } }, v))));
  },
  draw() {
    const { h, icon } = E();
    const m = this.m;
    const mem = m.flash_mb != null || m.psram_mb != null ? T('board.detail.memory_value', { flash: m.flash_mb || 0, psram: m.psram_mb || 0 }) : '';
    const info = h('div', { class: 'card bd-panel' }, h('h2', {}, T('board.detail.info')), this.kv([
      [T('board.detail.origin'), originLabel(m.origin)], [T('board.detail.file'), m.path ? h('span', { class: 'mono' }, m.path) : ''],
      [T('board.detail.revision'), m.revision], [T('board.detail.chip'), m.chip && m.chip !== 'none' ? m.chip : ''], [T('board.detail.memory'), mem],
      [T('board.detail.homepage'), /^https?:\/\//.test(m.homepage) ? h('a', { href: m.homepage, target: '_blank', rel: 'noopener noreferrer', style: { textDecoration: 'underline' } }, m.homepage) : m.homepage],
      [T('board.detail.source'), m.source]]));
    const screen = h('div', { class: 'card bd-panel' }, h('h2', {}, T('board.detail.screen')), h('div', {}, screenText(m.screen)),
      m.screen && m.screen.palette && m.screen.palette.length ? h('div', { class: 'chips', style: { marginTop: '10px' } }, m.screen.palette.map(c => h('span', { class: 'chip' }, c))) : null,
      m.screen && m.screen.sleepy ? h('div', { class: 'hint', style: { marginTop: '8px' } }, icon('info'), T('board.screen.sleepy')) : null);
    const caps = h('div', { class: 'card bd-panel' }, h('h2', {}, T('board.detail.capabilities')),
      h('div', { class: 'chips' }, m.capabilities.map(c => h('span', { class: 'chip', title: c.kind + ' · ' + c.id }, c.label + (c.kind === 'input.button' && c.spec && c.spec.label ? ' ' + c.spec.label : '')))));
    const todo = h('div', { class: 'card bd-panel' + (m.todo.length ? ' bd-todo' : '') }, h('h2', {}, m.todo.length ? icon('warn') : null, T('board.detail.todo')),
      m.todo.length ? [h('div', { class: 'muted', style: { fontSize: '13.5px' } }, T('board.detail.todo_help')), h('ul', {}, m.todo.map(t => h('li', {}, t)))] : h('div', { class: 'muted' }, T('board.detail.todo_none')));
    const pins = m.pins.length ? h('div', { class: 'card bd-panel span' }, h('h2', {}, T('board.detail.pins')),
      h('div', { class: 'bd-pins' }, m.pins.map(g => h('div', { class: 'g' }, h('b', {}, g.group), g.items.map(i => h('div', { class: 'kv' }, h('span', {}, i.name), h('span', {}, String(i.value))))))) ) : null;
    const srcs = h('div', { class: 'card bd-panel span' }, h('h2', {}, T('board.detail.sources')),
      m.sources.length ? h('table', { class: 'bd-table' }, h('thead', {}, h('tr', {}, [T('board.col.field'), T('board.col.document'), T('board.col.where'), T('board.col.confidence')].map(x => h('th', {}, x)))),
        h('tbody', {}, m.sources.map(s => h('tr', {}, h('td', { class: 'f' }, s.field), h('td', {}, s.doc), h('td', {}, s.where, s.note ? h('div', { class: 'muted', style: { fontSize: '12.5px' } }, s.note) : null), h('td', { class: 'bd-conf ' + s.confidence }, confLabel(s.confidence))))))
        : h('div', { class: 'muted' }, T('board.detail.sources_none')));
    const probs = m.problems.length ? h('div', { class: 'bd-fail span', role: 'alert' }, h('h3', {}, icon('alert'), T('board.detail.problems')),
      h('ul', {}, m.problems.map(p => h('li', {}, h('span', { class: 'p' }, p.path || T('board.problem.whole_file')), ' ', h('span', { class: 'r' }, p.reason))))) : null;
    this.root.replaceChildren(h('div', { class: 'page-head' }, h('a', { class: 'crumb', href: '#/models' }, icon('left'), T('board.detail.back'))),
      h('div', { class: 'page-head', style: { marginTop: '-8px' } }, h('h1', {}, m.name), pills(m), h('span', { class: 'pill' }, originLabel(m.origin))),
      this.notes(m),
      h('div', { class: 'bd-grid' }, probs, m.todo.length ? todo : null, this.conflicts(m), info, screen, caps, m.todo.length ? null : todo, pins, srcs));
    document.title = m.name + ' · ' + T('board.title');
  },
  onData() {},
};

window.Boards = { Library, Detail, generateDialog };
})();
