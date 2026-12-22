/* Launcher devices (#/devices/launcher, or #/devices/launcher/<device> from a device's own page): the apps on a device that keeps several and starts one.
   Data and actions: /api/launcher/... (workbench/launcherview.py -> hub.launcher). The Hub keeps no launcher address; the one typed here is
   remembered in this browser only. All words come from the catalog through T(). */
(() => {
'use strict';
const E = () => window.EW;
const KEY = 'ew-launchers';                    // {last: address, devices: {device id: address}}
const INSTALL_WAIT_S = 300, POLL_MS = 3000;    // the launcher only says "accepted"; the app shows up in its list when the download is done

function remembered() { try { const v = JSON.parse(localStorage.getItem(KEY)); return v && typeof v === 'object' ? v : {}; } catch (e) { return {}; } }
function remember(address, device) {
  const v = remembered();
  v.last = address;
  if (device) v.devices = Object.assign({}, v.devices, { [device]: address });
  try { localStorage.setItem(KEY, JSON.stringify(v)); } catch (e) { /* a private window: it works for this visit */ }
}
/* "192.0.2.10" is what people type; the Hub wants a web address */
const withScheme = a => /^https?:\/\//i.test(a) ? a : 'http://' + a;
function bytes(n) {
  if (typeof n !== 'number') return '—';
  return n < 1024 ? n + ' B' : n < 1048576 ? (n / 1024).toFixed(n < 10240 ? 1 : 0) + ' KB' : (n / 1048576).toFixed(1) + ' MB';
}

const Page = {
  render(main, device) {
    const { h, icon } = E();
    const known = remembered();
    this.device = device || null;
    this.s = { address: (device ? (known.devices || {})[device] : known.last) || '', data: null, busy: null, error: null, note: null };
    this.form = {};
    this.input = h('input', { type: 'text', inputmode: 'url', autocapitalize: 'off', spellcheck: 'false', value: this.s.address, placeholder: 'http://192.0.2.10', 'aria-label': T('launch.address') });
    this.input.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.isComposing) this.open(); });
    this.body = h('div', { class: 'la-body' });
    const back = device ? ['#/node/' + encodeURIComponent(device), E().nameOf(device)] : ['#/devices', T('nav.devices')];
    main.append(h('div', { class: 'page-head' }, h('a', { class: 'crumb', href: back[0] }, icon('left'), back[1]), h('h1', { style: { marginLeft: '8px' } }, T('launch.title'))),
      h('p', { class: 'muted', style: { margin: '-8px 0 14px' } }, T('launch.subtitle')),
      h('div', { class: 'card la-panel' }, h('div', { class: 'ad-field' }, h('label', {}, T('launch.address')),
        h('div', { class: 'la-addr' }, this.input, h('button', { class: 'btn primary', onclick: () => this.open() }, T('launch.open'))),
        h('div', { class: 'h' }, T('launch.address_hint')))),
      this.body);
    if (this.s.address) this.open(); else this.draw();
  },
  async open() {
    const typed = this.input.value.trim();
    if (!typed) { this.input.focus(); return; }
    const address = withScheme(typed);
    this.input.value = address;
    this.s = { address, data: null, busy: T('launch.asking'), error: null, note: null };
    this.draw();
    if (await this.load(this.s)) remember(address, this.device);
  },
  /* s: the state this call belongs to; an answer for an address that was changed meanwhile is dropped */
  async load(s, quiet) {
    try { s.data = await E().api('/api/launcher/apps?launcher=' + encodeURIComponent(s.address)); s.error = null; } catch (e) { s.error = e.message; }
    s.busy = null;
    if (s === this.s && !(quiet && !s.error)) this.draw();
    return !s.error;
  },
  async refresh() { const s = this.s; s.busy = T('launch.asking'); s.note = null; this.draw(); await this.load(s); },
  async call(path, body, busy) {
    const s = this.s;
    s.busy = busy; s.error = null; s.note = null;
    this.draw();
    let r = null;
    try { r = await E().api(path, Object.assign({ launcher: s.address }, body)); } catch (e) { s.error = e.message; }
    s.busy = null;
    if (s === this.s) this.draw();
    return r;
  },
  /* A question in the page: switching restarts the device, removing deletes. */
  ask(title, text, label, fn) {
    const { h, icon, modal } = E();
    const go = h('button', { class: 'btn danger' }, icon('check'), label);
    const box = modal(title, h('p', { style: { margin: 0 } }, text),
      h('div', { class: 'la-foot' }, h('button', { class: 'btn', onclick: () => box.remove() }, T('common.cancel')), go));
    window.addEventListener('hashchange', () => box.remove(), { once: true });
    go.addEventListener('click', () => { box.remove(); fn(); });
  },
  switchTo(a) {
    this.ask(T('launch.switch_title', { name: a.name || a.id }), T('launch.switch_text'), T('launch.switch'), async () => {
      const s = this.s;
      if (!await this.call('/api/launcher/switch', { id: a.id }, T('launch.switching', { name: a.name || a.id }))) return;
      s.data = Object.assign({}, s.data, { active: a.id });
      s.note = T('launch.switched', { name: a.name || a.id });
      if (s === this.s) this.draw();
    });
  },
  remove(a) {
    this.ask(T('launch.remove_title', { name: a.name || a.id }), T('launch.remove_text') + (a.id === this.s.data.active ? ' ' + T('launch.remove_active') : ''), T('launch.remove'), async () => {
      const s = this.s;
      if (!await this.call('/api/launcher/remove', { id: a.id }, T('launch.removing', { name: a.name || a.id }))) return;
      if (await this.load(s)) { s.note = T('launch.removed', { name: a.name || a.id }); if (s === this.s) this.draw(); }
    });
  },
  async install() {
    const f = this.form, s = this.s;
    const body = { file: f.file.trim(), size: Number(f.size), sha256: f.sha256.trim() };
    for (const k of ['name', 'version', 'source']) if ((f[k] || '').trim()) body[k] = f[k].trim();
    const r = await this.call('/api/launcher/install', body, T('launch.sending'));
    if (!r) return;
    this.form = {};
    s.note = T('launch.accepted', { name: body.name || r.id });
    const end = Date.now() + INSTALL_WAIT_S * 1000;
    const here = () => s === this.s && this.body.isConnected;
    this.draw();
    while (here()) {
      if (!await this.load(s, true)) { s.note = null; if (here()) this.draw(); return; }          // quiet: the form may be in use for the next app
      if (s.data.apps.some(a => a.id === r.id)) { s.note = T('launch.installed', { name: body.name || r.id }); if (here()) this.draw(); return; }
      if (Date.now() > end) { s.note = null; s.error = T('launch.not_arrived'); if (here()) this.draw(); return; }
      await new Promise(ok => setTimeout(ok, POLL_MS));
    }
  },

  row(a) {
    const { h, icon } = E();
    const on = a.id === this.s.data.active, off = !!this.s.busy;
    const cell = (label, v, cls) => h('div', { class: 'la-cell ' + (cls || ''), 'data-label': label }, v || '—');
    return h('div', { class: 'la-row' },
      h('div', { class: 'la-name', title: a.id }, window.AppIcon.byId(a.id, a.name), h('span', { class: 'title' }, a.name || a.id), on ? h('span', { class: 'pill accent' }, T('launch.active')) : null),
      cell(T('launch.col.version'), a.version), cell(T('launch.col.size'), bytes(a.size)),
      h('div', { class: 'la-act' }, on ? null : h('button', { class: 'btn small', disabled: off, onclick: () => this.switchTo(a) }, icon('restart'), T('launch.switch')),
        h('button', { class: 'btn small ghost danger', disabled: off, 'aria-label': T('launch.remove_aria', { name: a.name || a.id }), title: T('launch.remove'), onclick: () => this.remove(a) }, icon('trash'))));
  },
  installForm() {
    const { h, icon } = E();
    const f = this.form;
    const go = h('button', { class: 'btn primary', onclick: () => this.install() }, icon('upload'), T('launch.install'));
    const check = () => { go.disabled = !!this.s.busy || !(f.file || '').trim() || !(f.sha256 || '').trim() || !(Number.isInteger(Number(f.size)) && Number(f.size) > 0); };
    const field = (k, label, attrs, hint) => {
      const el = h('input', Object.assign({ type: 'text', autocapitalize: 'off', spellcheck: 'false', value: f[k] || '', 'aria-label': label }, attrs || {}));
      el.addEventListener('input', () => { f[k] = el.value; check(); });
      return h('div', { class: 'ad-field' }, h('label', {}, label), el, hint ? h('div', { class: 'h' }, hint) : null);
    };
    check();
    return h('section', { class: 'card la-panel' }, h('h2', { style: { margin: 0 } }, T('launch.install_title')), h('p', { class: 'muted', style: { margin: 0, fontSize: '13.5px' } }, T('launch.install_hint')),
      field('file', T('launch.field.file'), { inputmode: 'url', placeholder: 'http://192.0.2.20/app.bin' }), field('size', T('launch.field.size'), { type: 'number', min: 1, step: 1 }, T('launch.size_hint')), field('sha256', T('launch.field.sha256'), { class: 'mono' }, T('launch.sha_hint')),
      h('div', { class: 'la-three' }, field('name', T('launch.field.name')), field('version', T('launch.field.version')), field('source', T('launch.field.source'))), h('div', {}, go));
  },
  draw() {
    const { h, icon } = E();
    const s = this.s, d = s.data;
    const lines = [s.busy ? h('div', { class: 'la-line' }, h('span', { class: 'spinner' }), s.busy) : null,
      s.note ? h('div', { class: 'la-line ok' }, icon('check'), s.note) : null,
      s.error ? h('div', { class: 'la-line bad', role: 'alert' }, icon('alert'), s.error) : null].filter(Boolean);
    const parts = [h('div', { 'aria-live': 'polite' }, lines)];
    if (d) {
      parts.push(h('section', {}, h('div', { class: 'la-head' }, h('h2', { class: 'sec-title', style: { margin: 0 } }, T('launch.apps', { n: d.apps.length })), h('span', { class: 'muted' }, T('launch.free', { free: bytes(d.free) })), h('div', { class: 'grow' }),
        h('button', { class: 'btn small', disabled: !!s.busy, onclick: () => this.refresh() }, icon('restart'), T('launch.refresh'))),
        d.apps.length ? h('div', { class: 'card la-table' }, d.apps.map(a => this.row(a))) : h('div', { class: 'empty' }, h('h3', {}, T('launch.none_title')), T('launch.none_text'))));
      parts.push(this.installForm());
    }
    this.body.replaceChildren(...parts);
  },
  onData() {},
};
window.Launcher = { Page };
})();
