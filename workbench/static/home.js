/* The home page: what was done lately (go on with one tap), the box to start something new, one line when a device needs attention, and the widgets the user put here.
   What counts as recent and in which order is decided in ia.js (homeModel); this only draws. A widget comes from a plugin (parts.js, `home.widget`): the page offers it and shows
   none by itself. Which ones are on the page is remembered by this browser. */
(() => {
'use strict';
const E = () => window.EW;
const KEY = 'weave.home.widgets';
const offered = () => Parts.all('home.widget');
function chosen() { try { const v = JSON.parse(localStorage.getItem(KEY)); return Array.isArray(v) ? v : []; } catch (e) { return []; } }
function choose(ids) { try { localStorage.setItem(KEY, JSON.stringify(ids)); } catch (e) { /* a private window: for this visit only */ } }

/* the picture on a card: what the app last looked like, or what the device shows now */
function pictureOf(x) {
  const { store } = E();
  if (x.kind === 'app') return x.thumbs.length ? x.thumbs[0].url : null;
  const n = store.nodes.find(y => y.name === x.id), s = n && n.screens.find(y => y.ver);
  return s ? '/api/screen/' + encodeURIComponent(n.name) + '/' + encodeURIComponent(s.cap) + '.png?v=' + s.ver : null;
}
function recentCard(x) {
  const { h, icon, agoEl } = E();
  const src = pictureOf(x);
  return h('li', {}, h('a', { class: 'card rcard', href: x.href, data: { recent: x.kind + ':' + x.id } },
    x.kind === 'app' ? h('span', { class: 'ap-mark', 'aria-hidden': 'true' }, x.mark) : h('span', { class: 'ap-mark' }, icon('cpu')),
    h('div', { class: 'rc-text' }, h('div', { class: 'rc-title' }, x.title), h('div', { class: 'rc-what' }, x.what),
      h('div', { class: 'rc-when' }, agoEl(x.at), x.status && window.Vibe ? window.Vibe.statusPill(x.status, x.queued) : null)),
    src ? h('img', { class: 'rc-shot', src, alt: '', loading: 'lazy' }) : null));
}

const Page = {
  render(main) {
    const { h } = E();
    this.top = h('section', { class: 'recent' });
    this.warn = h('div', {});
    this.widgets = h('section', { class: 'hwidgets' });
    this.needs = h('div', {});
    this.sig = null;
    main.append(h('div', { class: 'home' }, ...(window.Vibe ? [window.Vibe.start()] : []), this.top, this.warn, this.widgets, this.needs));
    if (window.Vibe) {
      const fn = k => { if (!this.top.isConnected) { window.Vibe.listeners.delete(fn); return; } if (k === 'state') this.sync(); };
      window.Vibe.listeners.add(fn);
    }
    this.sync();
    this.drawWidgets();
  },
  sync() {
    const { h, icon, store, nowS } = E();
    const D = window.Deploy, live = (D && D.state()) || {}, V = window.Vibe;
    const m = IA.homeModel({ projects: V ? V.projects : [], deployments: live.deployments || [], available: live.available || [], devices: store.devices && store.devices.enabled ? store.devices.devices : [],
      now: nowS(), ready: !V || V.loaded });
    const needs = V ? V.needsCard() : null;
    const sig = JSON.stringify([m, m.recent.map(pictureOf), V ? V.needs : null]);
    if (sig === this.sig) return;
    this.sig = sig;
    this.top.replaceChildren(...[
      m.recent.length ? h('div', { class: 'page-head' }, h('h1', {}, T('recent.title')), h('div', { class: 'grow' }), h('a', { class: 'btn small ghost', href: '#/apps' }, T('recent.all_apps'), icon('right'))) : null,
      m.recent.length ? h('ul', { class: 'rgrid' }, m.recent.map(recentCard)) : null,
      m.start ? h('div', { class: 'hstart' }, h('h1', {}, T('home.start.title')), h('p', { class: 'muted' }, T('home.start.text')),
        h('ul', { class: 'rgrid' }, m.start.map(s => h('li', {}, h('a', { class: 'card rcard', href: s.href }, h('span', { class: 'ap-mark' }, icon(s.icon)), h('div', { class: 'rc-text' }, h('div', { class: 'rc-title' }, s.title), h('div', { class: 'rc-what' }, s.text))))))) : null].filter(Boolean));
    this.warn.replaceChildren(...(m.trouble ? [h('a', { class: 'trouble', href: m.trouble.href }, icon('warn'), h('span', {}, m.trouble.text), icon('right'))] : []));
    this.needs.replaceChildren(...(needs ? [needs] : []));
  },
  drawWidgets() {
    const { h, icon } = E();
    const all = offered();
    if (!all.length) return;
    const on = chosen().map(id => all.find(w => w.id === id)).filter(Boolean);
    this.widgets.replaceChildren(...on.map(w => h('div', { class: 'card hwidget', data: { widget: w.id } }, h('div', { class: 'hw-head' }, h('h2', {}, w.title),
      h('button', { class: 'btn small ghost', 'aria-label': T('home.widget.remove') + ': ' + w.title, title: T('home.widget.remove'), onclick: () => this.put(w.id, false) }, icon('x'))), w.render())),
      ...(on.length < all.length ? [h('button', { class: 'btn ghost', onclick: () => this.pick() }, icon('plus'), T('home.widget.add'))] : []));
  },
  put(id, on) {
    choose([...chosen().filter(x => x !== id), ...(on ? [id] : [])]);
    this.drawWidgets();
  },
  pick() {
    const { h, modal } = E();
    const on = chosen();
    const box = modal(T('home.widget.add'), h('ul', { class: 'hw-list' }, offered().filter(w => !on.includes(w.id)).map(w => h('li', {}, h('div', {}, h('div', { class: 'rc-title' }, w.title), h('div', { class: 'muted' }, w.about)),
      h('button', { class: 'btn small primary', 'aria-label': T('home.widget.put') + ': ' + w.title, onclick: () => { box.remove(); this.put(w.id, true); } }, T('home.widget.put'))))));
  },
  onData(kind) { if (kind === 'devices' || kind === 'deploy' || kind === 'nodes' || kind === 'hello') this.sync(); },
};
window.HomePage = Page;
})();
