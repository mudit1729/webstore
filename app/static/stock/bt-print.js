/* Rangoli Stock: print 50 × 25 mm tags from the phone on a Bluetooth label
 * printer.
 *
 * Each tag is drawn on a canvas at the printer's own resolution (so the
 * preview is exactly what prints, ₹ sign included) and sent as a TSPL BITMAP:
 * the command language of most Bluetooth label printers. Web Bluetooth works
 * in Chrome on Android and on laptops; iPhones need a browser such as Bluefy.
 * The printer has to speak Bluetooth Low Energy.
 */
(() => {
  'use strict';

  const LABEL_W_MM = 50;
  const LABEL_H_MM = 25;

  // Services that cheap label and receipt printers use for their data
  // channel. Web Bluetooth only lets the page see services listed here.
  const SERVICES = [
    0x18f0, 0xff00, 0xffe0, 0xfff0, 0xfee7, 0xae30, 0xff12,
    'e7810a71-73ae-499d-8c15-faa9aef0c3f2',
    '49535343-fe7d-4ae5-8fa9-9fafd205e455',
    '6e400001-b5a3-f393-e0a9-e50e24dcca9e',
  ];
  const KNOWN_WRITE = [
    '00002af1-0000-1000-8000-00805f9b34fb', '0000ff02-0000-1000-8000-00805f9b34fb',
    '0000ffe1-0000-1000-8000-00805f9b34fb', '0000fff2-0000-1000-8000-00805f9b34fb',
    'bef8d6c9-9c21-4c9e-b632-bd58c1009f9f', '49535343-8841-43f4-a8d4-ecbe34729bb3',
    '6e400002-b5a3-f393-e0a9-e50e24dcca9e',
  ];

  const KEY = 'rs1:printer';
  const DEFAULTS = { dpi: 203, invert: false, turn: false, gap: 2, darkness: 8 };
  const load = () => {
    try { return { ...DEFAULTS, ...(JSON.parse(localStorage.getItem(KEY)) || {}) }; } catch (e) { return { ...DEFAULTS }; }
  };
  const settings = load();
  const saveSettings = () => { try { localStorage.setItem(KEY, JSON.stringify(settings)); } catch (e) { /* no storage */ } };

  const supported = !!(navigator.bluetooth && window.isSecureContext);
  const state = { status: 'idle', name: settings.name || '', done: 0, total: 0, error: '' };
  const listeners = new Set();
  const changed = () => listeners.forEach((fn) => { try { fn(state); } catch (e) { /* ignore */ } });
  const set = (patch) => { Object.assign(state, patch); changed(); };

  // ── Code 128 (set B covers tag codes like D-1020-3) ────────────────────
  const PATTERNS = ('212222 222122 222221 121223 121322 131222 122213 122312 132212 221213 221312 231212 112232 122132 122231 113222 ' +
    '123122 123221 223211 221132 221231 213212 223112 312131 311222 321122 321221 312212 322112 322211 212123 212321 232121 ' +
    '111323 131123 131321 112313 132113 132311 211313 231113 231311 112133 112331 132131 113123 113321 133121 313121 211331 ' +
    '231131 213113 213311 213131 311123 311321 331121 312113 312311 332111 314111 221411 431111 111224 111422 121124 121421 ' +
    '141122 141221 112214 112412 122114 122411 142112 142211 241211 221114 413111 241112 134111 111242 121142 121241 114212 ' +
    '124112 124211 411212 421112 421211 212141 214121 412121 111143 111341 131141 114113 114311 411113 411311 113141 114131 ' +
    '311141 411131 211412 211214 211232 2331112').split(' ');

  /** Bar and space widths in modules, starting with a bar. */
  function code128(text) {
    const values = [104];
    let sum = 104;
    for (let i = 0; i < text.length; i += 1) {
      const v = text.charCodeAt(i) - 32;
      if (v < 0 || v > 95) throw new Error(`${text} has a character a tag can't show.`);
      values.push(v);
      sum += (i + 1) * v;
    }
    values.push(sum % 103, 106);
    const widths = [];
    values.forEach((v) => { for (const d of PATTERNS[v]) widths.push(Number(d)); });
    return widths;
  }

  const inr = (paise) => '₹' + Math.round((paise || 0) / 100).toLocaleString('en-IN');

  // ── drawing a tag ──────────────────────────────────────────────────────
  function dims(dpi) {
    const dpm = (dpi || 203) / 25.4;
    return { dpm, w: Math.round(LABEL_W_MM * dpm), h: Math.round(LABEL_H_MM * dpm) };
  }

  /** Draw one tag on the canvas at the printer's resolution. */
  function draw(label, canvas, dpi) {
    const { dpm, w, h } = dims(dpi || settings.dpi);
    const mm = (v) => v * dpm;
    canvas.width = w;
    canvas.height = h;
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = '#fff';
    ctx.fillRect(0, 0, w, h);
    ctx.fillStyle = '#000';
    ctx.textBaseline = 'alphabetic';
    const font = (weight, sizeMm, family) => `${weight} ${Math.round(mm(sizeMm))}px ${family || 'Arial, Helvetica, sans-serif'}`;

    ctx.font = font(700, 2.7);
    if ('letterSpacing' in ctx) ctx.letterSpacing = `${Math.round(mm(0.45))}px`;
    ctx.textAlign = 'left';
    ctx.fillText('RANGOLI', mm(2), mm(4.3));
    if ('letterSpacing' in ctx) ctx.letterSpacing = '0px';

    if (label.size) {
      ctx.font = font(700, 3.3);
      ctx.textAlign = 'right';
      ctx.fillText(`Size ${label.size}`, mm(48), mm(4.5));
    }

    const widths = code128(label.code);
    const modules = widths.reduce((a, b) => a + b, 0);
    let module = Math.max(1, Math.round(mm(0.25)));
    while (module > 1 && modules * module > w - mm(4)) module -= 1;
    let x = Math.round((w - modules * module) / 2);
    const top = Math.round(mm(5.6));
    const barH = Math.round(mm(9));
    widths.forEach((n, i) => {
      if (i % 2 === 0) ctx.fillRect(x, top, n * module, barH);
      x += n * module;
    });

    ctx.font = font(700, 3.1, 'Menlo, Consolas, "Courier New", monospace');
    ctx.textAlign = 'center';
    ctx.fillText(label.code, w / 2, mm(18.4));

    let title = label.title || '';
    ctx.font = font(400, 2.6);
    ctx.textAlign = 'left';
    const priceText = inr(label.price_paise);
    const room = mm(46) - ctx.measureText(priceText).width * 1.5 - mm(2);
    while (title && ctx.measureText(title).width > room) title = title.slice(0, -2).trimEnd() + '…';
    ctx.fillText(title, mm(2), mm(23.2));

    ctx.font = font(700, 3.9);
    ctx.textAlign = 'right';
    ctx.fillText(priceText, mm(48), mm(23.4));
    return canvas;
  }

  // ── TSPL ───────────────────────────────────────────────────────────────
  const ascii = (s) => new TextEncoder().encode(s);

  function tsplLabel(label) {
    const canvas = draw(label, document.createElement('canvas'), settings.dpi);
    const { width: w, height: h } = canvas;
    const pixels = canvas.getContext('2d').getImageData(0, 0, w, h).data;
    const rowBytes = Math.ceil(w / 8);
    const bits = new Uint8Array(rowBytes * h);
    // Most Bluetooth TSPL printers print a 0 bit as a black dot. A few do the
    // opposite; "Flip the colours" in the printer settings is for those.
    const blackBit = settings.invert ? 1 : 0;
    for (let y = 0; y < h; y += 1) {
      for (let xb = 0; xb < rowBytes; xb += 1) {
        let byte = 0;
        for (let b = 0; b < 8; b += 1) {
          const x = xb * 8 + b;
          let dark = false;
          if (x < w) {
            const i = (y * w + x) * 4;
            dark = pixels[i] * 0.299 + pixels[i + 1] * 0.587 + pixels[i + 2] * 0.114 < 140;
          }
          const bit = dark ? blackBit : 1 - blackBit;
          byte |= bit << (7 - b);
        }
        bits[y * rowBytes + xb] = byte;
      }
    }
    const head = ascii([
      `SIZE ${LABEL_W_MM} mm,${LABEL_H_MM} mm`,
      `GAP ${Number(settings.gap) || 0} mm,0 mm`,
      `DIRECTION ${settings.turn ? 1 : 0},0`,
      'REFERENCE 0,0',
      `DENSITY ${Math.max(0, Math.min(15, Number(settings.darkness) || 8))}`,
      'CLS',
      `BITMAP 0,0,${rowBytes},${h},0,`,
    ].join('\r\n'));
    const tail = ascii('\r\nPRINT 1,1\r\n');
    const out = new Uint8Array(head.length + bits.length + tail.length);
    out.set(head, 0);
    out.set(bits, head.length);
    out.set(tail, head.length + bits.length);
    return out;
  }

  // ── Bluetooth ──────────────────────────────────────────────────────────
  let device = null;
  let channel = null;
  let withResponse = true;
  let chunk = 180;
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  function onDisconnected() {
    channel = null;
    if (state.status !== 'printing') set({ status: 'idle' });
  }

  async function findChannel(server) {
    let services;
    try {
      services = await server.getPrimaryServices();
    } catch (e) {
      if (e && e.name === 'NotFoundError') return null; // none of the services we know: same message as no channel
      throw e;
    }
    let fallback = null;
    for (const service of services) {
      let chars = [];
      try { chars = await service.getCharacteristics(); } catch (e) { continue; }
      for (const c of chars) {
        const p = c.properties;
        if (!(p.write || p.writeWithoutResponse)) continue;
        if (KNOWN_WRITE.includes(c.uuid)) return c;
        fallback = fallback || c;
      }
    }
    return fallback;
  }

  async function open(dev) {
    set({ status: 'connecting', error: '' });
    if (dev !== device) {
      if (device) device.removeEventListener('gattserverdisconnected', onDisconnected);
      device = dev;
      device.addEventListener('gattserverdisconnected', onDisconnected);
    }
    const server = device.gatt.connected ? device.gatt : await device.gatt.connect();
    const found = await findChannel(server);
    if (!found) {
      try { device.gatt.disconnect(); } catch (e) { /* already gone */ }
      throw new Error(`${device.name || 'That device'} has no printer channel this app knows. Check it is a Bluetooth Low Energy label printer.`);
    }
    channel = found;
    withResponse = !!found.properties.write;
    // Write-without-response is silently cut at 20 bytes unless a bigger packet size was agreed, so start small.
    chunk = withResponse ? 180 : 20;
    settings.deviceId = device.id;
    settings.name = device.name || 'Label printer';
    saveSettings();
    set({ status: 'connected', name: settings.name });
  }

  /** Pick a printer from the phone's Bluetooth list. Needs a tap. */
  async function choose() {
    if (!supported) throw new Error("This browser can't reach Bluetooth printers.");
    let dev;
    try {
      dev = await navigator.bluetooth.requestDevice({ acceptAllDevices: true, optionalServices: SERVICES });
    } catch (e) {
      set({ status: channel ? 'connected' : 'idle' });
      if (e && e.name === 'NotFoundError') return false; // closed the list without choosing
      if (e && e.name === 'SecurityError') throw new Error('Tap Connect and pick the printer.'); // the tap was too long ago
      throw new Error('Bluetooth is off or not allowed. Turn it on and allow Bluetooth for this site.');
    }
    try {
      await open(dev);
    } catch (e) {
      set({ status: 'error', error: e.message });
      throw e;
    }
    return true;
  }

  /** Reconnect to the printer chosen before, without asking. */
  async function reconnect() {
    if (!supported || channel) return !!channel;
    try {
      if (device) { await open(device); return true; }
      if (!navigator.bluetooth.getDevices || !settings.deviceId) return false;
      const known = (await navigator.bluetooth.getDevices()).find((d) => d.id === settings.deviceId);
      if (!known) return false;
      await open(known);
      return true;
    } catch (e) {
      set({ status: 'idle' });
      return false;
    }
  }

  async function write(bytes) {
    for (let i = 0; i < bytes.length;) {
      const part = bytes.slice(i, i + chunk);
      try {
        if (withResponse) {
          await (channel.writeValueWithResponse ? channel.writeValueWithResponse(part) : channel.writeValue(part));
        } else {
          await channel.writeValueWithoutResponse(part);
          await sleep(6); // give a small printer buffer time to drain
        }
        i += part.length;
      } catch (e) {
        if (chunk > 20 && device && device.gatt.connected) { chunk = 20; continue; } // older printers take 20 bytes at a time
        throw e;
      }
    }
  }

  /** Print the tags one after another. Resolves with how many were sent. */
  async function print(labels) {
    const remembered = !!(device || (settings.deviceId && navigator.bluetooth && navigator.bluetooth.getDevices));
    if (!channel && !(await reconnect())) {
      // A remembered printer that did not answer is off or away; the pick-a-printer list needs a fresh tap by now.
      if (remembered) throw new Error('The printer was not found. Switch it on and keep it close, then tap Connect.');
      if (!(await choose())) throw new Error('Choose the label printer first.');
    }
    set({ status: 'printing', done: 0, total: labels.length, error: '' });
    try {
      for (let i = 0; i < labels.length; i += 1) {
        await write(tsplLabel(labels[i]));
        set({ done: state.done + 1 });
        if (i < labels.length - 1) await sleep(withResponse ? 200 : 700); // let the printer finish this tag before the next arrives
      }
      await sleep(300);
      set({ status: 'connected' });
      return labels.length;
    } catch (e) {
      const lost = !(device && device.gatt.connected);
      if (lost) channel = null;
      const message = lost
        ? `The printer disconnected after ${state.done} of ${state.total} tags. Check it is on and close by, then print again.`
        : `The printer stopped after ${state.done} of ${state.total} tags. Print again.`;
      set({ status: lost ? 'error' : 'connected', error: message });
      throw new Error(message);
    }
  }

  function forget() {
    if (device) {
      device.removeEventListener('gattserverdisconnected', onDisconnected);
      try { device.gatt.disconnect(); } catch (e) { /* gone */ }
    }
    device = null;
    channel = null;
    delete settings.deviceId;
    delete settings.name;
    saveSettings();
    set({ status: 'idle', name: '', error: '' });
  }

  window.RangoliPrinter = {
    supported,
    state,
    settings,
    saveSettings,
    onChange: (fn) => { listeners.add(fn); return () => listeners.delete(fn); },
    draw,
    choose,
    reconnect,
    print,
    forget,
    connected: () => !!channel,
    tspl: tsplLabel,
    code128,
  };
})();
