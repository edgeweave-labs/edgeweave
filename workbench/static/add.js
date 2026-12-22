/* "Add a device": three steps in one page (#/devices/add, or #/devices/add/<device> for a device the Hub already sees).
   1 Choose a model   2 Connect (already connected / USB cable / network pairing / simulated)   3 Check (test screen read back, a button press).
   Data and actions: /api/add/... (workbench/addview.py); all words come from the catalog through T() (dev.add.*). */
(() => {
'use strict';
const E = () => window.EW;
Object.assign(window.ICONS = window.ICONS || {}, {
  search: '<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>',
  wifi: '<path d="M12 20h.01"/><path d="M2 8.82a15 15 0 0 1 20 0"/><path d="M5 12.859a10 10 0 0 1 14 0"/><path d="M8.5 16.429a5 5 0 0 1 7 0"/>',
  usb: '<circle cx="10" cy="7" r="1"/><circle cx="4" cy="20" r="1"/><path d="M4.7 19.3 19 5"/><path d="m21 3-3 1 2 2Z"/><path d="M9.26 7.68 5 12l2 5"/><path d="m10 14 5 2 3.5-3.5"/><path d="m18 12 1-1 1 1-1 1Z"/>',
  sparkles: (window.ICONS && window.ICONS.sparkles) || '<path d="M12 3v4"/><path d="M12 17v4"/><path d="M3 12h4"/><path d="M17 12h4"/>',
});

const STEP_KEYS = ['dev.add.step1', 'dev.add.step2', 'dev.add.step3'];
const NAME_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$/;
const screenText = s => {
  if (!s || !s.width) return T('board.detail.no_screen');
  const colors = s.colors === 2 ? T('board.screen.colors_mono') : T('board.screen.colors_n', { n: s.colors });
  return T('board.screen.summary', { w: s.width, h: s.height, colors, refresh: T(s.refresh === 'slow' ? 'board.screen.slow' : 'board.screen.fast') });
};

const Page = {
  render(main, preselect) {
    const { h } = E();
    this.main = main;
    this.preselect = preselect ? decodeURIComponent(preselect) : null;
    this.s = { step: 1, model: null, mode: null, node: null, label: '', name: '', ssid: '', password: '', pair: null, job: null, models: null, options: null, done: false, busy: false, error: null, sim: false };
    this.body = h('div', {});
    main.append(h('div', { class: 'page-head' }, h('a', { class: 'crumb', href: '#/devices' }, E().icon('left'), T('nav.devices')), h('h1', { style: { marginLeft: '8px' } }, T('dev.add.title'))),
      h('p', { class: 'muted', style: { margin: '-8px 0 14px' } }, T('dev.add.subtitle')), this.body);
    this.load();
  },
  /* The guide is being left (another page, Cancel, a reload, the tab closed). A pairing key that no device has used is withdrawn, so it does not stay
     valid; when the device has connected already the Hub keeps the key and says so. */
  async leave() {
    if (!this.s) return;
    this.s.left = true;
    await this.withdraw(this.s);
  },
  async withdraw(s) {
    const p = s.pair;
    if (!p) return;
    s.pair = null;
    const r = await E().act(() => E().api('/api/add/unpair', { name: p.node }, true));
    if (r && r.withdrawn) E().toast(T('dev.add.pair.withdrawn', { name: p.node }));
  },
  async makeKey() {
    const s = this.s;
    s.pair = await E().api('/api/add/pair', { name: s.name.trim() });
    if (s.left) await this.withdraw(s);             // the guide was left while the Hub was making the key
  },
  async load() {
    try { this.s.models = (await E().api('/api/models')).models.filter(m => !m.shadowed && m.valid); } catch (e) { this.s.models = []; }
    // a device the Hub already sees: its model is fixed by what it declared
    if (this.preselect) {
      const dev = window.Devs && window.Devs.find(this.preselect);
      this.s.node = this.preselect;
      this.s.mode = 'existing';
      if (dev && this.s.models.some(m => m.id === dev.board)) { this.s.model = dev.board; this.s.locked = true; }
    }
    await this.options();
    this.draw();
  },
  async options() {
    try { this.s.options = await E().api('/api/add/options' + (this.s.model ? '?model=' + encodeURIComponent(this.s.model) : '')); } catch (e) { this.s.options = { live: false, usb: { supported: false }, pending: [] }; }
  },
  steps() {
    const { h } = E();
    return h('div', { class: 'ad-steps' }, [1, 2, 3].map(n => h('div', { class: 'ad-step' + (this.s.step === n ? ' on' : '') + (this.s.step > n ? ' done' : '') },
      h('span', { class: 'n' }, this.s.step > n ? E().icon('check') : String(n)), T(STEP_KEYS[n - 1]))));
  },
  draw() {
    const { h } = E();
    const panel = this.s.step === 1 ? this.step1() : this.s.step === 2 ? this.step2() : this.step3();
    this.body.replaceChildren(this.steps(), panel);
  },
  fail(text) {
    const { h, icon } = E();
    return text ? h('div', { class: 'ad-fail', role: 'alert' }, h('h3', {}, icon('alert'), T('dev.add.failed')), h('p', {}, text)) : null;
  },

  // ---------------------------------------------------------------- 1 choose a model
  step1() {
    const { h, icon } = E();
    const s = this.s;
    const q = h('input', { class: 'ad-search', type: 'search', placeholder: T('dev.add.step1.search'), 'aria-label': T('dev.add.step1.search') });
    const list = h('div', { class: 'ad-models' });
    const next = h('button', { class: 'btn primary', disabled: !s.model, onclick: async () => { await this.options(); s.step = 2; s.error = null; this.draw(); } }, T('dev.add.next'), icon('right'));
    const pills = m => [m.todo_count ? h('span', { class: 'pill warn' }, T('board.to_confirm', { n: m.todo_count })) : null, h('span', { class: 'pill' + (m.status === 'verified' ? ' accent' : '') }, T('board.status.' + m.status))];
    const draw = () => {
      const needle = q.value.trim().toLowerCase();
      const rows = (s.models || []).filter(m => !s.locked || m.id === s.model).filter(m => !needle || (m.name + ' ' + m.id + ' ' + (m.chip || '')).toLowerCase().includes(needle));
      list.replaceChildren(...(rows.length ? rows.map(m => h('button', { class: 'ad-model' + (s.model === m.id ? ' on' : ''), onclick: () => { s.model = m.id; next.disabled = false; draw(); } },
        h('div', { style: { minWidth: 0 } }, h('div', { class: 'nm' }, m.name), h('div', { class: 'sm' }, m.chip && m.chip !== 'none' ? m.chip : '')), h('div', { class: 'sm' }, screenText(m.screen)), h('div', { class: 'chips' }, pills(m))))
        : [h('div', { class: 'empty', style: { border: 0 } }, T('dev.add.step1.none'))]));
    };
    q.addEventListener('input', draw);
    draw();
    return h('div', { class: 'card ad-panel' }, h('h2', {}, T('dev.add.step1')), h('p', { class: 'ad-help' }, T('dev.add.step1.help')),
      s.locked ? h('div', { class: 'hint' }, icon('info'), T('dev.add.step1.locked', { board: s.model })) : q, list,
      s.locked ? null : h('div', { class: 'ad-links' }, T('dev.add.step1.notfound'), h('a', { href: '#/models', onclick: e => { e.preventDefault(); if (window.Boards) { location.hash = '#/models'; setTimeout(() => window.Boards.generateDialog(), 150); } } }, T('dev.add.step1.generate')),
        h('a', { href: '#/models' }, T('dev.add.step1.import'))),
      h('div', { class: 'ad-actions' }, h('a', { class: 'btn', href: '#/devices' }, T('dev.add.cancel')), next));
  },

  // ---------------------------------------------------------------- 2 connect
  step2() {
    const { h, icon } = E();
    const s = this.s, o = s.options || { live: false, usb: { supported: false }, pending: [] };
    const mode = (k, ic, disabled, why) => h('button', { class: 'ad-mode' + (s.mode === k ? ' on' : ''), disabled: !!disabled, title: why || '', onclick: () => { s.mode = k; s.error = null; this.draw(); } },
      h('div', { class: 't' }, icon(ic), T('dev.add.mode.' + k)), h('div', { class: 'd' }, why || T('dev.add.mode.' + k + '.text')));
    const modes = h('div', { class: 'ad-modes' },
      mode('existing', 'cpu', !o.live, !o.live ? T('dev.add.err.not_live') : null),
      mode('usb', 'usb', !o.live || !o.usb.supported, !o.live ? T('dev.add.err.not_live') : !o.usb.supported ? T('dev.add.usb.unsupported') : null),
      mode('network', 'wifi', !o.live, !o.live ? T('dev.add.err.not_live') : null),
      mode('sim', 'monitor', false));
    const form = s.mode ? this['form_' + s.mode]() : null;
    return h('div', { class: 'card ad-panel' }, h('h2', {}, T('dev.add.step2')), h('p', { class: 'ad-help' }, T('dev.add.step2.help')), modes, form, this.fail(s.error),
      h('div', { class: 'ad-actions' }, h('a', { class: 'btn', href: '#/devices' }, T('dev.add.cancel')), s.locked ? null : h('button', { class: 'btn', onclick: () => { s.step = 1; s.error = null; this.draw(); } }, icon('left'), T('dev.add.back'))));
  },
  field(label, input, hint) {
    const { h } = E();
    return h('div', { class: 'ad-field' }, h('label', {}, label), input, hint ? h('div', { class: 'h' }, hint) : null);
  },
  input(key, attrs) {
    const { h } = E();
    const el = h('input', Object.assign({ type: 'text', value: this.s[key] || '', oninput: () => { this.s[key] = el.value; } }, attrs || {}));
    return el;
  },
  go(label, ic, fn, enabled) {
    const { h, icon } = E();
    const b = h('button', { class: 'btn primary', disabled: this.s.busy || enabled === false }, icon(ic), label);
    b.addEventListener('click', async () => {
      this.s.busy = true; this.s.error = null; b.disabled = true;
      try { await fn(); } catch (e) { this.s.error = e.message; }
      this.s.busy = false;
      this.draw();
    });
    return h('div', { class: 'ad-actions' }, b);
  },
  toCheck(node) { this.s.node = node; this.s.step = 3; this.s.error = null; this.s.job = null; this.s.checkStarted = false; this.s.checkJob = null; this.s.log = []; this.s.result = null; },

  form_existing() {
    const { h } = E();
    const s = this.s, pend = ((s.options && s.options.pending) || []).filter(d => !s.model || d.board === s.model);
    if (!pend.length) return h('div', { class: 'empty', style: { padding: '18px' } }, T('dev.add.existing.none'));
    if (!s.node || !pend.some(d => d.name === s.node)) s.node = pend[0].name;
    const sel = h('select', { onchange: () => { s.node = sel.value; } }, pend.map(d => h('option', { value: d.name, selected: d.name === s.node }, (d.label || d.name) + ' (' + d.board + ')')));
    return h('div', { class: 'ad-form' }, this.field(T('dev.add.existing.pick'), sel),
      this.field(T('dev.add.label'), this.input('label', { maxlength: 40 })),
      this.go(T('dev.add.next'), 'right', async () => { this.toCheck(s.node); }));
  },
  form_sim() {
    const s = this.s;
    return E().h('div', { class: 'ad-form' }, this.field(T('dev.add.id'), this.input('name', { maxlength: 32, placeholder: 'sim-1' }), T('dev.add.id_hint')),
      this.field(T('dev.add.label'), this.input('label', { maxlength: 40 })),
      this.go(T('dev.add.sim.go'), 'plus', async () => {
        const r = await E().api('/api/add/sim', { model: s.model, name: s.name.trim() || undefined });
        s.sim = true;
        this.toCheck(r.node);
      }));
  },
  form_network() {
    const { h, icon } = E();
    const s = this.s;
    if (s.pair) {
      const p = s.pair;
      return h('div', { class: 'ad-form' }, h('div', { class: 'ad-ok' }, icon('check'), T('dev.add.pair.done', { name: p.node })),
        h('div', { class: 'ad-help' }, T('dev.add.pair.settings')),
        h('div', { class: 'ad-kv' }, h('div', { class: 'k' }, T('dev.add.id')), h('div', { class: 'mono' }, p.node), h('div', { class: 'k' }, 'Key'), h('div', { class: 'ad-key' }, p.key),
          h('div', { class: 'k' }, T('dev.add.pair.hub')), h('div', { class: 'mono' }, p.listening ? p.hub_host + ':' + p.hub_port : '—')),
        p.listening ? null : h('div', { class: 'hint' }, icon('warn'), T('dev.add.err.no_lan')),
        h('div', { class: 'hint' }, icon('info'), T('dev.add.pair.key_once')),
        h('div', { class: 'hint' }, icon('warn'), T('dev.add.pair.leaving')),
        h('div', { class: 'hint' }, E().icon('info'), T('dev.add.pair.waiting', { name: p.node })),
        this.go(T('dev.add.next'), 'right', async () => { this.toCheck(p.node); }));
    }
    return h('div', { class: 'ad-form' }, this.field(T('dev.add.id'), this.input('name', { maxlength: 32, placeholder: 'frame-1' }), T('dev.add.id_hint')),
      this.field(T('dev.add.label'), this.input('label', { maxlength: 40 })),
      this.go(T('dev.add.pair.go'), 'zap', async () => {
        if (!NAME_RE.test(s.name.trim())) throw new Error(T('dev.add.err.bad_node_name'));
        await this.makeKey();
      }));
  },
  form_usb() {
    const { h, icon } = E();
    const s = this.s;
    if (s.job && s.usbRunning) return this.usbProgress();
    const pw = this.input('password', { type: 'password', autocomplete: 'off' });
    return h('div', { class: 'ad-form' }, this.field(T('dev.add.id'), this.input('name', { maxlength: 32, placeholder: 'frame-1' }), T('dev.add.id_hint')),
      this.field(T('dev.add.label'), this.input('label', { maxlength: 40 })),
      this.field(T('dev.add.wifi_ssid'), this.input('ssid')), this.field(T('dev.add.wifi_password'), pw, T('dev.add.wifi_hint')),
      h('div', {}, h('div', { class: 'ad-help', style: { marginBottom: '6px' } }, T('dev.add.usb.plan')),
        h('ol', { class: 'ad-plan' }, ['build', 'backup', 'flash'].map(k => h('li', {}, T('dev.add.usb.plan.' + k))))),
      h('div', { class: 'hint' }, icon('usb'), T('dev.add.usb.hint')),
      this.go(T('dev.add.usb.go'), 'zap', async () => {
        if (!NAME_RE.test(s.name.trim())) throw new Error(T('dev.add.err.bad_node_name'));
        s.job = (await E().api('/api/add/usb', { model: s.model, name: s.name.trim(), ssid: s.ssid.trim(), password: s.password })).job;
        s.password = '';
        s.usbRunning = true; s.log = []; s.since = 0;
        this.pollUsb();
      }));
  },
  usbProgress() {
    const { h, icon } = E();
    const s = this.s;
    return h('div', { class: 'ad-form' }, h('div', { class: 'ad-log', 'aria-live': 'polite' }, (s.log || []).map((e, i, a) => h('div', { class: 'it' + (i === a.length - 1 && !s.usbDone ? ' now' : ' ok') },
      i === a.length - 1 && !s.usbDone ? h('span', { class: 'ad-spin' }) : icon('check'), e.text))));
  },
  async pollUsb() {
    const s = this.s;
    if (!this.body.isConnected || !s.usbRunning) return;
    let v;
    try { v = await E().api('/api/add/job/' + s.job + '?since=' + s.since); } catch (e) { setTimeout(() => this.pollUsb(), 2000); return; }
    s.since = v.next; s.log.push(...v.events);
    if (v.status === 'running') { this.draw(); setTimeout(() => this.pollUsb(), 1000); return; }
    s.usbRunning = false; s.usbDone = true;
    if (v.result && v.result.ok) { this.toCheck(s.name.trim()); } else { s.error = v.result ? v.result.error : T('dev.add.err.other'); }
    this.draw();
  },

  // ---------------------------------------------------------------- 3 check
  step3() {
    const { h, icon } = E();
    const s = this.s;
    if (!s.checkStarted) this.startCheck();
    const log = h('div', { class: 'ad-log', 'aria-live': 'polite' }, (s.log || []).map((e, i, a) => {
      const last = i === a.length - 1 && s.checking;
      return h('div', { class: 'it' + (last ? ' now' : ' ok') }, last ? h('span', { class: 'ad-spin' }) : icon('check'), e.text);
    }));
    const shot = s.result && s.result.has_png ? h('div', { class: 'ad-shot' }, h('div', { class: 'muted', style: { fontSize: '13px' } }, T('dev.add.check.test_screen', { name: s.node })),
      E().screenPicture('/api/add/job/' + s.checkJob + '/screen.png', T('dev.add.check.test_screen', { name: s.node }), 0, 0, { maxH: 320, group: 'check' })) : null;
    const press = s.checking && s.log && s.log.some(e => e.step === 'press') ? this.pressSim() : null;
    let end = null;
    if (s.result && s.result.ok) {
      end = [h('div', { class: 'ad-ok' }, icon('check'), T('dev.add.check.done', { name: s.node })),
        h('div', { class: 'ad-actions' }, h('button', { class: 'btn primary', disabled: s.busy, onclick: () => this.finish() }, icon('plus'), T('dev.add.check.add')))];
    } else if (s.result && !s.result.ok) {
      end = [this.fail(s.result.error), h('div', { class: 'ad-actions' }, h('button', { class: 'btn', onclick: () => { s.step = 2; s.error = null; s.usbDone = false; s.checkStarted = false; this.draw(); } }, icon('left'), T('dev.add.back')),
        h('button', { class: 'btn primary', onclick: () => { s.checkJob = null; s.job = null; s.checkStarted = false; this.draw(); } }, T('dev.add.check.retry')))];
    }
    return h('div', { class: 'card ad-panel' }, h('h2', {}, T('dev.add.step3')), h('p', { class: 'ad-help' }, T('dev.add.step3.help')), log, shot, press, this.fail(s.error), end);
  },
  pressSim() {
    const { h, icon } = E();
    const s = this.s;
    if (!s.sim) return h('div', { class: 'hint' }, icon('hand'), T('dev.add.check.press'));
    const n = (E().store.nodes || []).find(x => x.name === s.node);
    const cap = n && (n.caps || []).find(c => c.kind === 'input.button');
    return h('div', { class: 'ad-form' }, h('div', { class: 'hint' }, icon('hand'), T('dev.add.check.press_sim')),
      h('div', {}, h('button', { class: 'btn', disabled: !cap, onclick: async () => { try { await E().api('/api/inject', { node: s.node, cap: cap.id, value: 'click' }); } catch (e) { E().toast(e.message, true); } } }, icon('hand'), T('dev.add.check.press_sim_go'))));
  },
  async startCheck() {
    const s = this.s;
    s.checkStarted = true;
    s.log = []; s.since = 0; s.result = null; s.checking = true; s.error = null;
    let job;
    try { job = (await E().api('/api/add/check', { node: s.node, model: s.model })).job; } catch (e) { s.checking = false; s.result = { ok: false, error: e.message }; this.draw(); return; }
    s.job = job; s.checkJob = job;
    this.pollCheck(job);
  },
  async pollCheck(job) {
    const s = this.s;
    if (!this.body.isConnected || s.checkJob !== job) return;
    let v;
    try { v = await E().api('/api/add/job/' + job + '?since=' + s.since); } catch (e) { setTimeout(() => this.pollCheck(job), 2000); return; }
    s.since = v.next; s.log.push(...v.events);
    if (v.status === 'running') { this.draw(); setTimeout(() => this.pollCheck(job), 700); return; }
    s.checking = false;
    s.result = v.result || { ok: false, error: T('dev.add.err.other') };
    this.draw();
  },
  async finish() {
    const s = this.s;
    s.busy = true; this.draw();
    try {
      const r = await E().api('/api/add/finish', { node: s.node, label: s.label.trim() || undefined });
      if (s.pair && s.pair.node === s.node) s.pair = null;          // the device uses its key now
      E().toast(r.message);
      location.hash = '#/devices';
    } catch (e) { s.error = e.message; s.busy = false; this.draw(); }
  },
  onData(kind) { if (kind === 'nodes' && this.s && this.s.step === 3 && this.s.sim) this.draw(); },
};
window.AddDevice = { Page };
const shown = () => !!(Page.body && Page.body.isConnected);
window.addEventListener('pagehide', () => { if (shown()) Page.leave(); });
window.addEventListener('pageshow', e => { if (e.persisted && shown()) { Page.main.replaceChildren(); Page.render(Page.main, Page.preselect); } });      // back from the browser's page cache: the key is gone, start again
})();
