/* 工作台的語言：英文是預設，依 navigator.languages 自動選繁中，畫面上可以手動切換，選擇記在 localStorage（讀寫都包 try/catch）。
   所有看得到的字都在 i18n/<語言>/*.json（伺服器合併後從 /i18n/<語言>.json 給），這裡只有查字的函式。
   純函式（沒有 DOM），瀏覽器和 tests/test_workbench_i18n.py 的 node 跑同一份。 */
(function (root) {
'use strict';

const LANGS = { 'en': 'English', 'zh-TW': '繁體中文' };
const KEY = 'ew-lang';
const state = { lang: 'en', cat: {}, fallback: {} };

function normalize(tag) {
  if (!tag) return null;
  const base = String(tag).trim().split(/[.@:]/)[0].replace(/_/g, '-').toLowerCase();
  if (base.startsWith('zh')) return 'zh-TW';
  if (base.startsWith('en')) return 'en';
  return null;
}
/* tags：navigator.languages（依偏好排序）；第一個認得的就用，都不認得就英文 */
function pick(tags) {
  for (const t of tags || []) { const l = normalize(t); if (l) return l; }
  return 'en';
}
function stored() { try { return normalize(localStorage.getItem(KEY)); } catch (e) { return null; } }
function remember(lang) { try { localStorage.setItem(KEY, lang); } catch (e) { /* 私密視窗：這次有效就好 */ } }
function choose(tags) { return stored() || pick(tags); }

function fill(text, params) {
  return params ? text.replace(/\{(\w+)\}/g, (m, k) => (k in params ? String(params[k]) : m)) : text;
}
function t(key, params) {
  const text = key in state.cat ? state.cat[key] : key in state.fallback ? state.fallback[key] : key;
  return fill(text, params);
}
function has(key) { return key in state.cat || key in state.fallback; }
/* 能力種類的名字；沒有登記的種類原樣顯示 id */
function kind(k) { return has('kind.' + k) ? t('kind.' + k) : k; }

function load(lang, cat, fallback) { state.lang = lang; state.cat = cat || {}; state.fallback = fallback || {}; }
async function fetchJson(lang) { const r = await fetch('/i18n/' + lang + '.json'); if (!r.ok) throw new Error('i18n ' + lang); return r.json(); }
/* 載入語言檔，再依序載入頁面的程式、外掛的程式（/parts.json），最後是 last（保證順序）；語言檔載不到就用空的（字會顯示成代碼，不會壞） */
async function boot(scripts, last) {
  const lang = choose(typeof navigator !== 'undefined' ? navigator.languages : []);
  let cat = {}, fb = {};
  try { [cat, fb] = await Promise.all([fetchJson(lang), lang === 'en' ? {} : fetchJson('en')]); } catch (e) { /* 見上 */ }
  load(lang, cat, fb);
  document.documentElement.lang = lang === 'zh-TW' ? 'zh-Hant' : 'en';
  document.title = t('app.title');
  let parts = { scripts: [], styles: [] };
  try { const r = await fetch('/parts.json'); if (r.ok) parts = await r.json(); } catch (e) { /* 沒有外掛的部分 */ }
  for (const href of parts.styles) document.head.append(Object.assign(document.createElement('link'), { rel: 'stylesheet', href }));
  for (const src of [...scripts, ...parts.scripts, last]) {
    await new Promise(ok => { const s = document.createElement('script'); s.src = src; s.onload = ok; s.onerror = () => { console.warn('missing script', src); ok(); }; document.body.append(s); });
  }
}
function setLanguage(lang) { remember(lang); location.reload(); }

const I18N = { LANGS, normalize, pick, choose, t, has, kind, load, boot, setLanguage, get lang() { return state.lang; } };
if (typeof module !== 'undefined' && module.exports) module.exports = I18N;
else { root.I18N = I18N; root.T = t; }
})(typeof window !== 'undefined' ? window : globalThis);
