/* USB serial log (read only): the pure functions live here so node and the browser run the same file. devices.js draws the panel. */
(function (root) {
'use strict';
const BAUD = 115200;
const MAX_LINES = 5000;
const RESET_PAUSE_MS = 100;

// Reset is one RTS pulse; DTR stays false so the board never enters download mode.
function resetSteps() {
  return [
    { dataTerminalReady: false, requestToSend: true },
    { dataTerminalReady: false, requestToSend: false },
  ];
}
function panelMode(env) {
  if (!env || !env.serial) return 'need_chrome';
  if (!env.secure) return 'need_https';
  return 'ready';
}
const showConnect = mode => mode === 'ready';
const shouldFollow = paused => !paused;
function pushLines(lines, more) {
  const all = (lines || []).concat(more || []);
  return all.length > MAX_LINES ? all.slice(all.length - MAX_LINES) : all;
}
// Index of the port the browser already knows that is the same board as `saved`, or -1.
function pickPort(saved, infos) {
  if (!saved) return -1;
  for (let i = 0; i < infos.length; i++) {
    const p = infos[i] || {};
    if (p.usbVendorId !== saved.usbVendorId || p.usbProductId !== saved.usbProductId) continue;
    if (saved.serialNumber && p.serialNumber !== saved.serialNumber) continue;
    return i;
  }
  return -1;
}
function lastMatch(text, re) {
  let m, last = null;
  while ((m = re.exec(text)) !== null) last = m;
  return last;
}
function lastSha(text) {
  const m = lastMatch(String(text || ''), /ELF file SHA256:\s*([0-9a-f]{16,64})/gi);
  return m ? m[1].toLowerCase() : null;
}
function lastMac(text) {
  const m = lastMatch(String(text || ''), /mac[^\n]*?([0-9a-f]{2}(?::[0-9a-f]{2}){5})/gi);
  return m ? m[1].toLowerCase() : null;
}
// The last panic block, plus the last ELF sha and the last ROM boot line when there are any.
function crashPayload(text) {
  const lines = String(text || '').split(/\r?\n/);
  let start = -1;
  lines.forEach((l, i) => { if (/Guru Meditation Error|abort\(\)/.test(l)) start = i; });
  if (start < 0) return null;
  let end = lines.length;
  for (let i = start + 1; i < lines.length; i++) {
    if (/Rebooting\.\.\./.test(lines[i])) { end = i + 1; break; }
    if (/^\s*ESP-ROM:/.test(lines[i])) { end = i; break; }
  }
  const out = lines.slice(start, end);
  while (out.length && !out[out.length - 1].trim()) out.pop();
  const sha = lastSha(text);
  if (sha) out.push('ELF file SHA256: ' + sha);
  const rom = lines.filter(l => /^\s*ESP-ROM:/.test(l));
  if (rom.length) out.push(rom[rom.length - 1].trim());
  return out.join('\n');
}
function formatDecode(d) {
  d = d || {};
  const out = [];
  if (d.state === 'ok' && d.frames && d.frames.length) {
    d.frames.forEach(f => out.push(f.addr + '  ' + (f.func || '?') + '  ' + (f.file || '?') + ':' + (f.line == null ? '?' : f.line)));
  } else {
    const msg = d.error || d.reason;
    if (msg) out.push(String(msg));
    (d.addrs || []).forEach(a => out.push(a));
  }
  return out.join('\n');
}
function logDownload(lines) {
  const t = new Date().toISOString().replace(/[-:]/g, '').replace(/\..*$/, '');
  return { name: 'usb-' + t + '.log', body: (lines || []).join('\n') + '\n' };
}

const sleep = ms => new Promise(r => setTimeout(r, ms));

// Browser side: a read-only session on one port.
function session(port, onText, onClose) {
  let reader = null, closed = false;
  async function run() {
    await port.open({ baudRate: BAUD });
    const dec = new TextDecoder();
    // A recoverable error (framing noise, overrun) errors the stream and the port offers a new one; losing the device leaves `readable` null.
    while (!closed && port.readable) {
      reader = port.readable.getReader();
      try {
        for (;;) {
          const { value, done } = await reader.read();
          if (done) break;
          if (value) onText(dec.decode(value, { stream: true }));
        }
      } catch (e) { /* see above */ } finally { reader.releaseLock(); }
    }
    // Close an ended port, or the same one cannot be opened again when the board comes back.
    if (!closed) {
      try { await port.close(); } catch (e) { /* already gone */ }
      onClose();
    }
  }
  return {
    start: run,
    async reboot(given) {
      const steps = given || resetSteps();
      for (let i = 0; i < steps.length; i++) {
        await port.setSignals(steps[i]);
        if (i < steps.length - 1) await sleep(RESET_PAUSE_MS);
      }
    },
    async close() {
      closed = true;
      try { if (reader) await reader.cancel(); } catch (e) { /* ignore */ }
      try { await port.close(); } catch (e) { /* ignore */ }
    },
  };
}
// Re-attach to the same board after it was unplugged: the browser fires `connect` when it comes back.
function watch(getSaved, onPort) {
  if (typeof navigator === 'undefined' || !navigator.serial) return;
  const regain = async () => {
    const saved = getSaved();
    if (!saved) return;
    try {
      const ports = await navigator.serial.getPorts();
      const k = pickPort(saved, ports.map(p => p.getInfo()));
      if (k >= 0) await onPort(ports[k]);
    } catch (e) { /* try again on the next connect event */ }
  };
  navigator.serial.addEventListener('connect', regain);
}
function env() {
  const nav = typeof navigator !== 'undefined' ? navigator : {};
  return { serial: !!nav.serial, secure: typeof isSecureContext !== 'undefined' ? !!isSecureContext : false };
}

const Serial = { BAUD, MAX_LINES, resetSteps, panelMode, showConnect, shouldFollow, pushLines, pickPort, lastSha, lastMac, crashPayload, formatDecode, logDownload, session, watch, env };
if (typeof module !== 'undefined' && module.exports) module.exports = Serial;
else root.Serial = Serial;
})(typeof window !== 'undefined' ? window : globalThis);
