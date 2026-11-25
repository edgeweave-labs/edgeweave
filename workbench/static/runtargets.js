/* 在哪裡跑：一個 App 要在哪些裝置上跑，一份清單：實體裝置、Hub 的模擬裝置、還沒有裝置的型號（勾＝在 Hub 裡建一台再勾上）。
   實體裝置的勾＝線上 Hub 的安裝狀態（打勾走既有的安裝流程，取消勾讓它在那台停止）；模擬裝置的勾＝這個 App 的草稿在哪些模擬裝置上跑（Hub 的 drafts，存檔就重跑）。
   放得下／放不下由伺服器用同一套規則（hub/deployplan.py）判斷，放不下的不能勾；有人在用的螢幕要確認才能換（螢幕排程的不行）。所有字都經過 T()。 */
(() => {
'use strict';
const E = () => window.EW;
const put = (el, ...kids) => el.replaceChildren(...kids.flat(Infinity).filter(k => k != null && k !== false));

function panel(app, ctx) {
  const { h, icon, api, toast } = E();
  const D = window.Deploy;
  const root = h('div', { class: 'card panel rt-panel', hidden: true });
  const P = { el: root, rows: null, chk: null, seq: 0, listeners: new Set() };
  const mine = 'draft:' + app;

  const fetchRows = async () => {
    try { P.rows = (await api('/api/vibe/p/' + encodeURIComponent(app) + '/targets')).rows; } catch (e) { P.rows = null; }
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
  const ownerPill = o => !o ? null : o === mine ? null
    : h('span', { class: 'pill warn' }, o.startsWith('draft:') ? T('rt.draft_of', { app: o.slice(6) }) : o.startsWith('schedule ') ? T('rt.schedule') : T('rt.used_by', { app: o }));

  const physical = () => {
    if (!D || !D.enabled()) return [h('div', { class: 'dp-line muted' }, icon('info'), T('panel.no_live'))];
    const dep = D.deployment(app);
    const on = new Set(dep && dep.state !== 'stopped' ? dep.targets.map(t => t.node) : []);
    const nodes = P.chk ? P.chk.nodes.filter(n => n.kind !== 'sim') : null;
    if (!nodes) return [h('div', { class: 'muted' }, T('common.loading'))];
    if (!nodes.length) return [h('div', { class: 'muted' }, T('install.no_devices'))];
    return nodes.slice().sort((a, b) => (b.fits - a.fits) || a.name.localeCompare(b.name)).map(n => {
      const why = n.fits ? '' : T('install.no_fit', { why: (n.reasons || []).slice(0, 1).join('; ') });
      const toggle = want => want ? D.open(app, { nodes: [n.name], vibe: ctx && ctx.vibe && ctx.vibe() }) : D.stopOn(app, n.name);
      return row(on.has(n.name), n.fits, toggle,
        [h('b', {}, E().nameOf(n.name)), D.kindPill(Object.assign({ real_device: n.real_device }, n)), h('span', { class: 'muted' }, modelOf(n.board))], why);
    });
  };

  const modelOf = id => ((P.rows || []).find(r => r.board === id) || {}).model || id;
  const simRows = () => (P.rows || []).filter(r => r.kind === 'sim');
  const modelRows = () => (P.rows || []).filter(r => r.kind === 'model');
  const simRow = r => {
    const locked = !!r.owner && r.owner.startsWith('schedule ');
    const why = locked ? T('rt.locked') : r.fits ? '' : T('install.no_fit', { why: r.why });
    const toggle = want => {
      const nodes = simRows().filter(x => x.on && x.name !== r.name).map(x => x.name);
      const models = [];
      if (want) { if (r.kind === 'sim') nodes.push(r.name); else models.push(r.board); }
      const replace = !!(want && r.owner && r.owner !== mine);
      if (replace && !confirm(T('rt.replace_confirm', { name: r.model, owner: r.owner.startsWith('draft:') ? T('rt.draft_of', { app: r.owner.slice(6) }) : T('rt.used_by', { app: r.owner }) }))) return;
      P.queue = (P.queue || Promise.resolve()).then(async () => {
        try { await api('/api/vibe/p/' + encodeURIComponent(app) + '/targets', { nodes, models, replace }); } catch (e) { toast(e.message, true); }
        await fetchRows();
        P.listeners.forEach(fn => fn());
      });
    };
    const s = r.screen;
    const head = r.kind === 'sim' ? [h('b', {}, E().nameOf(r.name)), h('span', { class: 'pill' }, T('pill.simulated')), h('span', { class: 'muted' }, r.model), ownerPill(r.owner)]
      : [h('b', {}, r.model), h('span', { class: 'pill' }, T('rt.model_pill')), s ? h('span', { class: 'muted' }, s.width + '×' + s.height) : null];
    return row(r.on, r.fits && !locked, toggle, head, why);
  };

  const draw = () => {
    if (!P.rows) { root.hidden = true; return; }            // 不是工作區裡的 App（範例）：沒有草稿可跑，整塊不顯示
    root.hidden = false;
    const models = modelRows();
    put(root, h('div', { class: 'dp-phead' }, h('h2', {}, icon('rocket'), ' ' + T('rt.title'))),
      h('div', { class: 'dp-sub' }, T('rt.physical')), h('div', { class: 'dp-nodes' }, physical()),
      h('div', { class: 'dp-sub', style: { marginTop: '14px' } }, T('rt.simulated')), h('div', { class: 'dp-nodes' }, simRows().map(simRow)),
      models.length ? [h('div', { class: 'dp-sub', style: { marginTop: '14px' } }, T('rt.models')), h('div', { class: 'dp-nodes' }, models.map(simRow))] : null);
  };

  /* 勾著的裝置（卡片要顯示的）：安裝著的實體裝置、草稿在跑的模擬裝置 */
  P.ticked = () => {
    const dep = D && D.deployment(app);
    return [...new Set([...(dep && dep.state !== 'stopped' ? dep.targets.map(t => t.node) : []), ...simRows().filter(r => r.on).map(r => r.name)])];
  };
  P.reload = () => { fetchRows(); fetchChk(); };
  let key = '';
  const sig = () => { const dep = D && D.deployment(app); return (D && D.enabled() ? '1' : '0') + '|' + (dep ? dep.state + dep.targets.map(t => t.node).join(',') : '') + '|' + (ctx && ctx.latest ? ctx.latest() : ''); };
  const fn = () => {
    if (!root.isConnected) { D && D.listeners.delete(fn); return; }
    const k = sig();
    if (k !== key) { key = k; fetchChk(); fetchRows(); P.listeners.forEach(f => f()); } else draw();
  };
  if (D) D.listeners.add(fn);
  key = sig();
  P.reload();
  return P;
}

window.RunTargets = { panel };
})();
