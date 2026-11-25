/* 在哪裡跑：一個 App 要在哪些實體裝置、哪些模擬器上跑，各自打勾。
   實體裝置的勾＝線上 Hub 的安裝狀態（打勾走既有的安裝流程，取消勾讓它在那台停止），這裡不另外存；
   模擬器的勾＝這個 App 自己的工作台設定（/api/vibe/p/<app>/sims）。放得下／放不下由伺服器用同一套規則（hub/deployplan.py）判斷，放不下的不能勾。
   所有字都經過 T()。 */
(() => {
'use strict';
const E = () => window.EW;
const put = (el, ...kids) => el.replaceChildren(...kids.flat(Infinity).filter(k => k != null && k !== false));

function panel(app, ctx) {
  const { h, icon, api, toast } = E();
  const D = window.Deploy;
  const root = h('div', { class: 'card panel rt-panel', hidden: true });
  const P = { el: root, sims: null, chk: null, seq: 0 };
  const modelName = id => ((P.sims || []).find(m => m.id === id) || {}).name || id;

  const fetchSims = async () => {
    try { P.sims = (await api('/api/vibe/p/' + encodeURIComponent(app) + '/sims')).sims; } catch (e) { P.sims = null; }
    draw();
  };
  const fetchChk = async () => {
    const my = ++P.seq;
    if (!D || !D.enabled()) { P.chk = null; draw(); return; }
    try { const c = await api('/api/deploy/check', { app, nodes: [], sim: false }); if (my === P.seq) P.chk = c; } catch (e) { if (my === P.seq) P.chk = null; }
    draw();
  };

  const row = (checked, fits, onToggle, head, why, extra) => {
    const c = h('input', { type: 'checkbox', disabled: !checked && !fits });
    c.checked = checked;
    c.addEventListener('change', () => { c.checked = checked; onToggle(!checked); });       // 畫面只跟著狀態走：真的改成功後才重畫
    return h('label', { class: 'dp-node rt-row' + (fits || checked ? '' : ' no') }, c,
      h('div', { class: 'dp-ninfo' }, h('div', { class: 'dp-nhead' }, head, fits ? h('span', { class: 'pill' }, T('rt.fits')) : null), why ? h('div', { class: 'dp-line dp-bad' }, icon('x'), why) : null, extra || null));
  };

  const physical = () => {
    if (!D || !D.enabled()) return [h('div', { class: 'dp-line muted' }, icon('info'), T('panel.no_live'))];
    const dep = D.deployment(app);
    const on = new Set(dep && dep.state !== 'stopped' ? dep.targets.map(t => t.node) : []);
    const nodes = P.chk ? P.chk.nodes : null;
    if (!nodes) return [h('div', { class: 'muted' }, T('common.loading'))];
    if (!nodes.length) return [h('div', { class: 'muted' }, T('install.no_devices'))];
    return nodes.slice().sort((a, b) => (b.fits - a.fits) || a.name.localeCompare(b.name)).map(n => {
      const why = n.fits ? '' : T('install.no_fit', { why: (n.reasons || []).slice(0, 1).join('; ') });
      const toggle = want => want ? D.open(app, { nodes: [n.name], vibe: ctx && ctx.vibe && ctx.vibe() }) : D.stopOn(app, n.name);
      return row(on.has(n.name), n.fits, toggle,
        [h('b', {}, E().nameOf(n.name)), D.kindPill(Object.assign({ real_device: n.real_device }, n)), h('span', { class: 'muted' }, modelName(n.board))], why);
    });
  };

  const simulated = () => {
    if (!P.sims) return [h('div', { class: 'muted' }, T('common.loading'))];
    return P.sims.map(m => {
      const why = m.fits ? '' : T('install.no_fit', { why: m.why });
      const toggle = want => {                       // one change at a time: the next one starts from what the server kept
        P.queue = (P.queue || Promise.resolve()).then(async () => {
          const ids = P.sims.filter(x => x.on && x.id !== m.id).map(x => x.id).concat(want ? [m.id] : []);
          try { await api('/api/vibe/p/' + encodeURIComponent(app) + '/sims', { sims: ids }); } catch (e) { toast(e.message, true); }
          await fetchSims();
        });
      };
      const s = m.screen;
      return row(m.on, m.fits, toggle,
        [h('b', {}, m.name), h('span', { class: 'pill' }, T('pill.simulated')), s ? h('span', { class: 'muted' }, s.width + '×' + s.height) : null], why);
    });
  };

  const draw = () => {
    if (!P.sims) { root.hidden = true; return; }            // 不是工作區裡的 App（範例）：沒有可存的設定，整塊不顯示
    root.hidden = false;
    put(root, h('div', { class: 'dp-phead' }, h('h2', {}, icon('rocket'), ' ' + T('rt.title'))),
      h('div', { class: 'dp-sub' }, T('rt.physical')), h('div', { class: 'dp-nodes' }, physical()),
      h('div', { class: 'dp-sub', style: { marginTop: '14px' } }, T('rt.simulated')), h('div', { class: 'dp-nodes' }, simulated()));
  };

  P.reload = () => { fetchSims(); fetchChk(); };
  let key = '';
  const sig = () => { const dep = D && D.deployment(app); return (D && D.enabled() ? '1' : '0') + '|' + (dep ? dep.state + dep.targets.map(t => t.node).join(',') : '') + '|' + (ctx && ctx.latest ? ctx.latest() : ''); };
  const fn = () => {
    if (!root.isConnected) { D && D.listeners.delete(fn); return; }
    const k = sig();
    if (k !== key) { key = k; fetchChk(); } else draw();
  };
  if (D) D.listeners.add(fn);
  key = sig();
  P.reload();
  return P;
}

window.RunTargets = { panel };
})();
