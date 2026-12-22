/* 在哪裡跑：「安裝到」＝裝置群，勾＝裝正式版（走既有的安裝流程），取消勾＝讓它在那台停止（Hub 的 stop nodes）。
   放得下／放不下由伺服器用同一套規則（hub/deployplan.py）判斷，放不下的不能勾。外掛可以在下面多加一段（parts.js 的 app.run）。所有字都經過 T()。 */
(() => {
'use strict';
const E = () => window.EW;
const put = (el, ...kids) => el.replaceChildren(...kids.flat(Infinity).filter(k => k != null && k !== false));

function panel(app, ctx) {
  const { h, icon, api, toast } = E();
  const D = window.Deploy;
  const root = h('div', { class: 'card panel rt-panel', hidden: true });
  const P = { el: root, known: false, models: new Map(), chk: null, seq: 0, listeners: new Set() };
  const parts = Parts.all('app.run').map(f => f(app, P));

  const fetchApp = async () => {             // 工作區裡的 App 才有這一塊（範例沒有）
    try { await api('/api/vibe/p/' + encodeURIComponent(app)); P.known = true; } catch (e) { P.known = false; }
    if (!P.models.size) { try { P.models = new Map((await api('/api/boards')).boards.map(b => [b.id, b.name])); } catch (e) { /* 顯示代號 */ } }
    draw();
  };
  const fetchChk = async () => {
    const my = ++P.seq;
    if (!D || !D.enabled()) { P.chk = null; draw(); return; }
    try { const c = await api('/api/deploy/check', { app, nodes: [], sim: false }); if (my === P.seq) P.chk = c; } catch (e) { if (my === P.seq) P.chk = null; }
    draw();
  };
  const modelOf = id => P.models.get(id) || id;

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

  const draw = () => {
    root.hidden = !P.known;
    if (!P.known) return;
    put(root, h('div', { class: 'dp-phead' }, h('h2', {}, icon('rocket'), ' ' + T('rt.title'))),
      h('div', { class: 'dp-sub' }, T('rt.install_to')), h('div', { class: 'dp-nodes' }, installRows()), parts.map(p => p.el));
  };

  /* 卡片要顯示的裝置：安裝著的裝置，和外掛那幾段的 */
  P.ticked = () => {
    const dep = D && D.deployment(app);
    return [...new Set([...(dep && dep.state !== 'stopped' ? dep.targets.map(t => t.node) : []), ...parts.flatMap(p => p.names())])];
  };
  P.reload = () => { fetchApp(); fetchChk(); parts.forEach(p => p.reload()); };
  let key = '';
  const sig = () => { const dep = D && D.deployment(app); return (D && D.enabled() ? '1' : '0') + '|' + (dep ? dep.state + dep.targets.map(t => t.node).join(',') : '') + '|' + (ctx && ctx.latest ? ctx.latest() : ''); };
  const fn = () => {
    if (!root.isConnected) { D && D.listeners.delete(fn); return; }
    const k = sig();
    if (k !== key) { key = k; P.reload(); P.listeners.forEach(f => f()); } else draw();
  };
  if (D) D.listeners.add(fn);
  key = sig();
  P.reload();
  return P;
}

window.RunTargets = { panel };
})();
