/* The App page: every app is the same card, whether it is installed, being developed or not installed yet. What a card says comes from the app itself
   (title, tile character and sentence: app.toml, see hub/apptext.py); which card comes where, and how bad its state is, is decided in ia.js (appGroups). */
(() => {
'use strict';
const E = () => window.EW;
const HEAD = { installed: 'apps.installed', dev: 'apps.dev', available: 'apps.available' };
const makeUrl = id => '#/make/' + encodeURIComponent(id);

function stateText(x) {
  const key = x.group === 'dev' ? 'app.state.' + x.state : x.group === 'installed' ? 'dstate.' + x.state : 'apps.' + x.state;
  return I18N.has(key) ? T(key) : x.state;
}
/* where it is, or where it would come from: names of devices, and the source only when it is not the user's own workspace */
function placeOf(x) {
  const names = x.nodes.map(E().nameOf).join(T('sep'));
  const src = x.source && x.source.tag !== 'mine' ? (x.source.tag === 'example' ? T('apps.source_example') : x.source.label) : null;
  return [names, src].filter(Boolean).join(' · ');
}
function devButtons(a) {
  const { h, icon, api, act } = E();
  const running = a.state === 'running' || a.state === 'waiting';
  const b = (action, label, ic) => h('button', { class: 'btn small', onclick: () => act(() => api('/api/app', { id: a.id, action })) }, icon(ic), T(label));
  return running ? [b('restart', 'app.restart', 'restart'), b('stop', 'app.stop', 'square')] : [b('start', 'app.start', 'play')];
}
function notes(x) {
  const { h, icon } = E();
  const out = [];
  if (x.group === 'installed' && x.tone === 'bad') out.push(h('p', { class: 'ap-note bad' }, icon('alert'), h('span', {}, (x.row.fault && x.row.fault.reason) || window.Deploy.headline(x.row))));
  if (x.group === 'dev') {
    const a = x.row;
    if (a.problem) out.push(h('p', { class: 'ap-note ' + (a.state === 'waiting' ? '' : 'bad') }, icon(a.state === 'waiting' ? 'clock' : 'alert'), h('span', {}, a.problem)));
    else if (x.tone === 'bad' && a.last_error) out.push(h('p', { class: 'ap-note bad' }, icon('alert'), h('span', {}, a.last_error.msg)));
    if (a.unused && a.unused.length) out.push(h('p', { class: 'ap-note' }, icon('info'), h('span', {}, T('app.unused', { names: [...new Set(a.unused.map(u => E().nameOf(u.split('/')[0])))].join(T('sep')) }))));
  }
  return out;
}
function card(x) {
  const { h, icon } = E();
  const place = placeOf(x);
  const facts = [x.group === 'installed' ? window.Deploy.verLabel(x.row) : null, x.title !== x.id ? h('span', { class: 'mono' }, x.id) : null].filter(Boolean);
  const buttons = x.group === 'dev' ? devButtons(x.row)
    : x.group === 'available' && x.state === 'not_installed' ? [h('button', { class: 'btn small', 'aria-label': T('install.button') + ': ' + x.title, onclick: () => window.Deploy.open(x.id, {}) }, icon('rocket'), T('install.button'))] : [];
  return h('li', { class: 'card ap', data: { app: x.id, tone: x.tone } },
    h('div', { class: 'ap-head' }, h('span', { class: 'ap-mark', 'aria-hidden': 'true' }, x.mark),
      h('div', { class: 'ap-names' }, h('h3', {}, h('a', { class: 'ap-link', href: x.group === 'dev' ? '#/apps/' + encodeURIComponent(x.id) : makeUrl(x.id) }, x.title)),
        h('div', { class: 'ap-state ' + x.tone, title: place }, h('span', { class: 'dot ' + (x.tone === 'idle' || x.tone === 'off' ? '' : x.tone) }), h('span', { class: 'ap-word' }, stateText(x)), place ? h('span', { class: 'ap-place' }, place) : null))),
    h('p', { class: 'ap-sum' + (x.summary ? '' : ' none') }, x.summary || T('app.no_summary')),
    notes(x),
    facts.length || buttons.length ? h('div', { class: 'ap-foot' }, h('div', { class: 'ap-facts' }, facts.map(f => h('span', {}, f))), h('div', { class: 'ap-acts' }, buttons)) : null);
}

const Page = {
  render(main) {
    const { h, api, act } = E();
    this.box = h('div', {});
    this.sw = h('input', { type: 'checkbox', 'aria-describedby': 'ap-watch-hint' });
    this.sw.addEventListener('change', () => act(() => api('/api/watch', { on: this.sw.checked }), this.sw.checked ? T('apps.watch_on') : T('apps.watch_off')));
    this.watch = h('label', { class: 'switch', title: T('apps.watch_hint') }, this.sw, h('span', { class: 'track' }), h('span', {}, T('apps.watch')), h('span', { id: 'ap-watch-hint', class: 'ap-hidden' }, T('apps.watch_hint')));
    main.append(h('div', { class: 'page-head' }, h('h1', {}, T('nav.apps')), h('div', { class: 'grow' }), this.watch), this.box);
    this.sync();
  },
  sync() {
    const { h, icon, store } = E();
    const D = window.Deploy, live = D && D.state();
    this.sw.checked = !!store.hub.watch;
    this.watch.hidden = !(store.hub.control && store.apps.length);                 // it only does something for apps in development
    const groups = IA.appGroups({ deployments: live ? live.deployments : [], available: live ? live.available : [], apps: store.hub.control ? store.apps : [] });
    const kids = groups.map(g => h('section', { class: 'ap-group' },
      h('h2', {}, T(HEAD[g.key]), h('span', { class: 'ap-count' }, g.items.length), g.bad ? h('span', { class: 'ap-bad' }, icon('alert'), T('apps.need_care', { n: g.bad })) : null),
      h('ul', { class: 'ap-grid' }, g.items.map(card))));
    if (!groups.length) {
      const k = !store.hub.control && !live ? 'apps.no_control' : 'apps.none';
      kids.push(h('div', { class: 'empty' }, h('h3', {}, T(k + '_title')), T(k + '_text')));
    }
    if (live) kids.push(h('p', { class: 'ap-live' }, T('apps.live_text')));
    this.box.replaceChildren(...kids);
  },
  onData(kind) { if (kind === 'apps' || kind === 'hub' || kind === 'hello' || kind === 'deploy' || kind === 'devices') this.sync(); },
};
window.AppsPage = Page;
})();
