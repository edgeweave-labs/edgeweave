/* Model library: the list of models (built-in and mine), one model's detail, importing a .toml file.
   Data comes from /api/models (workbench/boardapi.py); text from the catalog through window.T(key, params) (boards.json in i18n/en and i18n/zh-TW). */
(() => {
'use strict';
const E = () => window.EW;
const T = (key, params) => (window.T ? window.T(key, params) : key);
Object.assign(window.ICONS = window.ICONS || {}, {
  link: window.ICONS && window.ICONS.link || '<path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/>',
  cpu: window.ICONS && window.ICONS.cpu || '<rect width="16" height="16" x="4" y="4" rx="2"/><rect width="6" height="6" x="9" y="9"/>',
});

const MAX_BYTES = 256 * 1024;
const originLabel = o => (o && o.startsWith('plugin:') ? T('board.origin.plugin', { id: o.slice(7) }) : T('board.origin.' + o));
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
  entry(iconName, title, desc, note) {
    const { h, icon } = E();
    return h('div', { class: 'card bd-entry off' }, h('div', { class: 't' }, icon(iconName), title, h('span', { class: 'pill warn' }, T('board.coming_soon'))), h('div', { class: 'd' }, desc), note || null);
  },
  row(m) {
    const { h } = E();
    return h('a', { class: 'bd-row' + (m.shadowed ? ' shadowed' : ''), href: '#/models/' + encodeURIComponent(m.id), title: m.shadowed ? T('board.shadowed', { origin: originLabel(m.shadowed_by) }) : null },
      h('div', { style: { minWidth: 0 } }, h('div', { class: 'nm' }, m.name), h('div', { class: 'sm' }, m.chip && m.chip !== 'none' ? m.chip : '')),
      h('div', { class: 'sm' }, screenText(m.screen)),
      h('div', { class: 'tags' }, m.shadowed ? h('span', { class: 'pill' }, T('board.shadowed', { origin: originLabel(m.shadowed_by) })) : pills(m)));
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
    const others = models.filter(m => m.origin !== 'mine');
    this.body.replaceChildren(
      h('div', { class: 'bd-entries' },
        this.entry('sparkles', T('board.ai.generate'), T('board.ai.generate_soon')),
        this.entry('link', T('board.import.link'), T('board.import.link_soon'))),
      this.section(T('board.section.mine'), mine, T('board.section.mine_empty')),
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
  kv(rows) {
    const { h } = E();
    return h('div', { class: 'speclist' }, rows.filter(r => r[1] != null && r[1] !== '').map(([k, v]) => h('div', { class: 'it' }, h('div', { class: 'k' }, k), h('div', { style: { overflowWrap: 'anywhere' } }, v))));
  },
  draw() {
    const { h, icon } = E();
    const m = this.m;
    const mem = m.flash_mb != null || m.psram_mb != null ? T('board.detail.memory_value', { flash: m.flash_mb || 0, psram: m.psram_mb || 0 }) : '';
    const info = h('div', { class: 'card bd-panel' }, h('h2', {}, T('board.detail.info')), this.kv([
      [T('board.detail.origin'), originLabel(m.origin)], [T('board.detail.file'), h('span', { class: 'mono' }, m.path)],
      [T('board.detail.revision'), m.revision], [T('board.detail.chip'), m.chip && m.chip !== 'none' ? m.chip : ''], [T('board.detail.memory'), mem],
      [T('board.detail.homepage'), m.homepage ? h('a', { href: m.homepage, target: '_blank', rel: 'noopener noreferrer', style: { textDecoration: 'underline' } }, m.homepage) : ''],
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
        h('tbody', {}, m.sources.map(s => h('tr', {}, h('td', { class: 'f' }, s.field), h('td', {}, s.doc), h('td', {}, s.where), h('td', { class: 'bd-conf ' + s.confidence }, confLabel(s.confidence))))))
        : h('div', { class: 'muted' }, T('board.detail.sources_none')));
    const probs = m.problems.length ? h('div', { class: 'bd-fail span', role: 'alert' }, h('h3', {}, icon('alert'), T('board.detail.problems')),
      h('ul', {}, m.problems.map(p => h('li', {}, h('span', { class: 'p' }, p.path || T('board.problem.whole_file')), ' ', h('span', { class: 'r' }, p.reason))))) : null;
    this.root.replaceChildren(h('div', { class: 'page-head' }, h('a', { class: 'crumb', href: '#/models' }, icon('left'), T('board.detail.back'))),
      h('div', { class: 'page-head', style: { marginTop: '-8px' } }, h('h1', {}, m.name), pills(m), h('span', { class: 'pill' }, originLabel(m.origin))),
      h('div', { class: 'bd-grid' }, probs, m.todo.length ? todo : null, info, screen, caps, m.todo.length ? null : todo, pins, srcs));
    document.title = m.name + ' · ' + T('board.title');
  },
  onData() {},
};

window.Boards = { Library, Detail };
})();
