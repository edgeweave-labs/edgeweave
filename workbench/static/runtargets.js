/* 在哪裡跑：兩組。
   「安裝到」：裝置群（實體裝置和首頁建的模擬裝置），勾＝裝正式版（走既有的安裝流程），取消勾＝讓它在那台停止（Hub 的 stop nodes）。
   「試跑」：這個 App 自己的試跑裝置（從任一台裝置或型號庫複製出來的模擬裝置，只跑這個 App 的草稿，存檔就重跑），可以刪；下面列出可以複製的來源。
   放得下／放不下由伺服器用同一套規則（hub/deployplan.py）判斷，放不下的不能勾也不能複製。所有字都經過 T()。 */
(() => {
'use strict';
const E = () => window.EW;
const put = (el, ...kids) => el.replaceChildren(...kids.flat(Infinity).filter(k => k != null && k !== false));

function panel(app, ctx) {
  const { h, icon, api, toast } = E();
  const D = window.Deploy;
  const root = h('div', { class: 'card panel rt-panel', hidden: true });
  const P = { el: root, rows: null, chk: null, seq: 0, listeners: new Set() };

  const fetchRows = async () => {
    try { P.rows = (await api('/api/vibe/p/' + encodeURIComponent(app) + '/trial')).rows; } catch (e) { P.rows = null; }
    draw();
  };
  const fetchChk = async () => {
    const my = ++P.seq;
    if (!D || !D.enabled()) { P.chk = null; draw(); return; }
    try { const c = await api('/api/deploy/check', { app, nodes: [], sim: false }); if (my === P.seq) P.chk = c; } catch (e) { if (my === P.seq) P.chk = null; }
    draw();
  };
  const modelOf = id => ((P.rows || []).find(r => r.board === id) || {}).model || id;

  const row = (checked, fits, onToggle, head, why, extra) => {
    const c = h('input', { type: 'checkbox', disabled: !checked && !fits });
    c.checked = checked;
    c.addEventListener('change', () => { c.checked = checked; onToggle(!checked); });       // 畫面只跟著狀態走：真的改成功後才重畫
    return h('label', { class: 'dp-node rt-row' + (fits || checked ? '' : ' no') }, c,
      h('div', { class: 'dp-ninfo' }, h('div', { class: 'dp-nhead' }, head, fits ? h('span', { class: 'pill' }, T('rt.fits')) : null), why ? h('div', { class: 'dp-line dp-bad' }, icon('x'), why) : null, extra || null));
  };

  // ---- 安裝到：裝置群
  const installRows = () => {
    if (!D || !D.enabled()) return [h('div', { class: 'dp-line muted' }, icon('info'), T('panel.no_live'))];
    const dep = D.deployment(app);
    const on = new Set(dep && dep.state !== 'stopped' ? dep.targets.map(t => t.node) : []);
    const nodes = P.chk ? P.chk.nodes.filter(n => !n.owner) : null;
    if (!nodes) return [h('div', { class: 'muted' }, T('common.loading'))];
    if (!nodes.length) return [h('div', { class: 'muted' }, T('install.no_devices'))];
    return nodes.slice().sort((a, b) => (b.fits - a.fits) || a.name.localeCompare(b.name)).map(n => {
      const why = n.fits ? '' : T('install.no_fit', { why: (n.reasons || []).slice(0, 1).join('; ') });
      const toggle = want => want ? D.open(app, { nodes: [n.name], vibe: ctx && ctx.vibe && ctx.vibe() }) : D.stopOn(app, n.name);
      return row(on.has(n.name), n.fits, toggle,
        [h('b', {}, E().nameOf(n.name)), D.kindPill(Object.assign({ real_device: n.real_device }, n)), h('span', { class: 'muted' }, modelOf(n.board))], why);
    });
  };

  // ---- 試跑：這個 App 的試跑裝置，和可以複製的來源
  const act = async (fn) => {
    P.queue = (P.queue || Promise.resolve()).then(async () => {
      try { await fn(); } catch (e) { toast(e.message, true); }
      await fetchRows();
      P.listeners.forEach(f => f());
    });
  };
  const copies = () => (P.rows || []).filter(r => r.kind === 'copy');
  const copyRow = r => h('div', { class: 'dp-node rt-row rt-copy' },
    h('div', { class: 'dp-ninfo' }, h('div', { class: 'dp-nhead' }, h('b', {}, E().nameOf(r.name)), h('span', { class: 'pill accent' }, T('rt.trial_pill')), h('span', { class: 'muted' }, r.model),
      r.source ? h('span', { class: 'muted' }, T('rt.copy_of', { source: r.source })) : null, r.fits ? null : h('span', { class: 'pill bad' }, T('rt.no_longer_fits')))),
    h('button', { class: 'btn small ghost danger', 'aria-label': T('rt.remove_copy'), title: T('rt.remove_copy'),
      onclick: () => act(() => api('/api/vibe/p/' + encodeURIComponent(app) + '/trial/remove', { node: r.name })) }, icon('trash')));
  const sourceRow = r => {
    const why = r.fits ? '' : T('install.no_fit', { why: r.why });
    const args = r.kind === 'device' ? { clone_of: r.name } : { board: r.board };
    const s = r.screen;
    const head = r.kind === 'device'
      ? [h('b', {}, E().nameOf(r.name)), D && r.dev_kind ? D.kindPill({ kind: r.dev_kind, real_device: r.dev_kind === 'device' }) : null, h('span', { class: 'muted' }, r.model)]
      : [h('b', {}, r.model), h('span', { class: 'pill' }, T('rt.model_pill')), s ? h('span', { class: 'muted' }, s.width + '×' + s.height) : null];
    return h('div', { class: 'dp-node rt-row' + (r.fits ? '' : ' no') },
      h('div', { class: 'dp-ninfo' }, h('div', { class: 'dp-nhead' }, head), why ? h('div', { class: 'dp-line dp-bad' }, icon('x'), why) : null),
      h('button', { class: 'btn small', disabled: !r.copyable, title: T('rt.copy'), onclick: () => act(() => api('/api/vibe/p/' + encodeURIComponent(app) + '/trial', args)) }, icon('plus'), T('rt.copy')));
  };

  const draw = () => {
    if (!P.rows) { root.hidden = true; return; }            // 不是工作區裡的 App（範例）：沒有草稿可跑，整塊不顯示
    root.hidden = false;
    const sources = (P.rows || []).filter(r => r.kind !== 'copy');
    put(root, h('div', { class: 'dp-phead' }, h('h2', {}, icon('rocket'), ' ' + T('rt.title'))),
      h('div', { class: 'dp-sub' }, T('rt.install_to')), h('div', { class: 'dp-nodes' }, installRows()),
      h('div', { class: 'dp-sub', style: { marginTop: '14px' } }, T('rt.try_on')), h('div', { class: 'dp-nodes' }, copies().map(copyRow)),
      h('div', { class: 'dp-sub', style: { marginTop: '10px' } }, T('rt.make_copy')), h('div', { class: 'dp-nodes rt-sources' }, sources.map(sourceRow)));
  };

  /* 卡片要顯示的裝置：安裝著的裝置、這個 App 的試跑裝置 */
  P.ticked = () => {
    const dep = D && D.deployment(app);
    return [...new Set([...(dep && dep.state !== 'stopped' ? dep.targets.map(t => t.node) : []), ...copies().map(r => r.name)])];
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
