/* 首頁的資訊架構：裝置分區、目前場地、服務卡的白話。全是純函式（沒有 DOM），瀏覽器和 tests/test_workbench_ia.py 跑同一份。
   分類只看節點資料（有沒有螢幕、mode），不認名字。 */
(function (root) {
'use strict';

const SECTIONS = [['real', '真機'], ['sim', '模擬板'], ['service', '服務能力']];

/* 有螢幕：screens 非空，或能力清單裡有 display.scene（睡著／離線的真機只剩能力清單）。 */
function hasScreen(n) {
  return (n.screens || []).length > 0 || (n.caps || []).some(c => c.kind === 'display.scene');
}
function classify(n) {
  if (!hasScreen(n)) return 'service';
  return n.mode === 'sim' ? 'sim' : 'real';
}
/* 只回有節點的區；區內順序照原本的節點順序。 */
function sections(nodes) {
  const by = { real: [], sim: [], service: [] };
  for (const n of nodes || []) by[classify(n)].push(n);
  return SECTIONS.filter(([k]) => by[k].length).map(([k, title]) => ({ key: k, title, label: title + '（' + by[k].length + '）', nodes: by[k] }));
}

/* 目前接的是哪個場：正式場 > 接現有 Hub > 模擬場。字眼和側欄的 hubtxt 一致。 */
function venue(hub) {
  hub = hub || {};
  const key = hub.deploy ? 'deploy' : hub.mode === 'attached' ? 'attached' : 'sim';
  const label = { deploy: '正式場', attached: '現有的 Hub', sim: '模擬場' }[key];
  return { key, label, text: '目前場地：' + label };
}

/* 服務節點（沒有螢幕）：它提供什麼、現在能不能用，不講「沒辦法操作」。 */
function serviceInfo(n) {
  const names = (n.caps || []).filter(c => c.kind !== 'sim.control').map(c => c.kind_zh || c.kind);
  return {
    provides: names.join('、') || '沒有能力',
    status: n.online ? '在線' : '離線中：用到它的 app 會暫時缺這個能力',
  };
}

/* 「哪個 app 正在用哪塊螢幕」只有這一句式：裝置卡寫 app 名、小專案頁寫節點名。 */
function drawing(names) {
  return '正在畫：' + names.join('、');
}

const IA = { SECTIONS, hasScreen, classify, sections, venue, serviceInfo, drawing };
if (typeof module !== 'undefined' && module.exports) module.exports = IA;
else root.IA = IA;
})(typeof window !== 'undefined' ? window : globalThis);
