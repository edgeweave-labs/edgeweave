/* The icon of an app, wherever the workbench shows one: the picture the app declares (`icon_color` or `icon` of app.toml, hub/appicons.py) or, without one, a tile with its
   character. A row of an app list carries `icon` {id, color} or null; the picture is asked for once and the browser keeps it (the id is its content). */
(() => {
'use strict';
const letter = row => row.mark || (row.title || row.name || row.id || row.app || '?')[0].toUpperCase();

/* size: 'small' for one line of text. The name always stands next to it, so it says nothing to a screen reader. */
function view(row, size) {
  const { h } = window.EW;
  const pic = row.icon;
  const box = h('span', { class: 'app-icon' + (size ? ' ' + size : '') + (pic ? (pic.color ? ' color' : ' ink') : ''), 'aria-hidden': 'true' });
  if (!pic) { box.replaceChildren(letter(row)); return box; }
  const img = h('img', { src: '/api/icon/' + pic.id + '.png', alt: '', draggable: 'false' });
  img.addEventListener('error', () => { box.classList.remove('color', 'ink'); box.replaceChildren(letter(row)); });
  box.replaceChildren(img);
  return box;
}
/* An app that a page knows only by its id (what a device or a launcher tells): the row of the same id in the lists the workbench has. */
function rowOf(id) {
  const live = window.Deploy && window.Deploy.state(), s = window.EW.store;
  return (live ? live.deployments.find(d => d.app === id) || live.available.find(a => a.id === id) : null) || (s.apps || []).find(a => a.id === id) || null;
}
const byId = (id, name, size) => view(rowOf(id) || { id, name }, size);

window.AppIcon = { view, byId };
})();
