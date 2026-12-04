/* Rangoli Stock: print tags from the phone on a Bluetooth label printer.
 *
 * Each tag is drawn on a canvas at the printer's own resolution (so the
 * preview is exactly what prints, ₹ sign included) and sent in the printer's
 * own language: a TSPL BITMAP for most Bluetooth label printers, or a raster
 * image for Phomemo printers (M110, M220…), which don't understand TSPL.
 * Tags are 40 × 30 mm or 50 × 25 mm, to match the roll in the printer.
 * Web Bluetooth works in Chrome on Android and on laptops; iPhones need a
 * browser such as Bluefy. The printer has to speak Bluetooth Low Energy.
 */
(() => {
  'use strict';

  const INSTAGRAM = '@rangoli.poonam';

  // Where each part of the tag goes, in mm from the top left, for each roll
  // size. Text entries are [x, baseline, font size]; the size and the price
  // are right-aligned at their x. Only the taller tag has room for Instagram.
  const LABELS = {
    '40x30': {
      w: 40, h: 30, side: 2.5,
      brand: [2.5, 4.6, 2.7], insta: [2.5, 7.6, 2.3], size: [37.5, 6.2, 3.3],
      bars: [9, 8.5], code: [21.2, 3.2], title: [2.5, 27, 2.7], price: [37.5, 27.2, 4.2],
    },
    '50x25': {
      w: 50, h: 25, side: 2,
      brand: [2, 4.3, 2.7], size: [48, 4.5, 3.3],
      bars: [5.6, 9], code: [18.4, 3.1], title: [2, 23.2, 2.6], price: [48, 23.4, 3.9],
    },
  };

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
  // The shop's rolls are 40 × 30 mm. lang 'auto' picks the printer's language from its name.
  const DEFAULTS = { dpi: 203, invert: false, turn: false, gap: 2, darkness: 8, label: '40x30', lang: 'auto' };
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
  const layout = () => LABELS[settings.label] || LABELS['40x30'];

  function dims(dpi) {
    const L = layout();
    const dpm = (dpi || 203) / 25.4;
    return { L, dpm, w: Math.round(L.w * dpm), h: Math.round(L.h * dpm) };
  }

  /** Draw one tag on the canvas at the printer's resolution. */
  function draw(label, canvas, dpi) {
    const { L, dpm, w, h } = dims(dpi || settings.dpi);
    const mm = (v) => v * dpm;
    canvas.width = w;
    canvas.height = h;
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = '#fff';
    ctx.fillRect(0, 0, w, h);
    ctx.fillStyle = '#000';
    ctx.textBaseline = 'alphabetic';
    const font = (weight, sizeMm, family) => `${weight} ${Math.round(mm(sizeMm))}px ${family || 'Arial, Helvetica, sans-serif'}`;

    ctx.font = font(700, L.brand[2]);
    if ('letterSpacing' in ctx) ctx.letterSpacing = `${Math.round(mm(0.45))}px`;
    ctx.textAlign = 'left';
    ctx.fillText('RANGOLI', mm(L.brand[0]), mm(L.brand[1]));
    if ('letterSpacing' in ctx) ctx.letterSpacing = '0px';

    if (L.insta) {
      ctx.font = font(400, L.insta[2]);
      ctx.fillText(INSTAGRAM, mm(L.insta[0]), mm(L.insta[1]));
    }

    if (label.size) {
      ctx.font = font(700, L.size[2]);
      ctx.textAlign = 'right';
      ctx.fillText(`Size ${label.size}`, mm(L.size[0]), mm(L.size[1]));
    }

    const widths = code128(label.code);
    const modules = widths.reduce((a, b) => a + b, 0);
    let module = Math.max(1, Math.round(mm(0.25)));
    while (module > 1 && modules * module > w - mm(4)) module -= 1;
    let x = Math.round((w - modules * module) / 2);
    const top = Math.round(mm(L.bars[0]));
    const barH = Math.round(mm(L.bars[1]));
    widths.forEach((n, i) => {
      if (i % 2 === 0) ctx.fillRect(x, top, n * module, barH);
      x += n * module;
    });

    ctx.font = font(700, L.code[1], 'Menlo, Consolas, "Courier New", monospace');
    ctx.textAlign = 'center';
    ctx.fillText(label.code, w / 2, mm(L.code[0]));

    const priceText = inr(label.price_paise);
    ctx.font = font(700, L.price[2]);
    const priceW = ctx.measureText(priceText).width;
    let title = label.title || '';
    ctx.font = font(400, L.title[2]);
    ctx.textAlign = 'left';
    const room = mm(L.price[0] - L.title[0]) - priceW - mm(2);
    while (title && ctx.measureText(title).width > room) title = title.slice(0, -2).trimEnd() + '…';
    ctx.fillText(title, mm(L.title[0]), mm(L.title[1]));

    ctx.font = font(700, L.price[2]);
    ctx.textAlign = 'right';
    ctx.fillText(priceText, mm(L.price[0]), mm(L.price[1]));
    return canvas;
  }

  /** The tag as pixels, and a test for whether the pixel at x, y prints. */
  function rendered(label) {
    const canvas = draw(label, document.createElement('canvas'), settings.dpi);
    const { width: w, height: h } = canvas;
    const pixels = canvas.getContext('2d').getImageData(0, 0, w, h).data;
    const dark = (x, y) => {
      const i = (y * w + x) * 4;
      return pixels[i] * 0.299 + pixels[i + 1] * 0.587 + pixels[i + 2] * 0.114 < 140;
    };
    return { w, h, dark };
  }

  // ── TSPL ───────────────────────────────────────────────────────────────
  const ascii = (s) => new TextEncoder().encode(s);

  function tsplLabel(label) {
    const { w, h, dark: isDark } = rendered(label);
    const L = layout();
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
          const bit = x < w && isDark(x, y) ? blackBit : 1 - blackBit;
          byte |= bit << (7 - b);
        }
        bits[y * rowBytes + xb] = byte;
      }
    }
    const head = ascii([
      `SIZE ${L.w} mm,${L.h} mm`,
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

  // ── Phomemo (M110, M220, M02…) ──────────────────────────────────────────
  // These take ESC/POS-style commands: print speed, darkness, the kind of
  // paper (labels with gaps), one GS v 0 raster image with 1 as a black dot,
  // then "print and feed to the next gap". The print head is 48 mm wide and
  // the roll sits in the middle of it, so the tag is centred on the head.
  const PHOMEMO_NAME = /^(M\d{2,3}|T0\d)\b/i;
  const PHOMEMO_HEAD_MM = 48;

  function phomemoLabel(label) {
    const { w, h, dark } = rendered(label);
    const head = Math.round((PHOMEMO_HEAD_MM * (settings.dpi || 203)) / 25.4 / 8) * 8; // 384 dots at 203 dpi
    const rowBytes = head / 8;
    const offset = Math.round((head - w) / 2);
    const black = settings.invert ? 0 : 1;
    const bits = new Uint8Array(rowBytes * h);
    for (let y = 0; y < h; y += 1) {
      for (let xb = 0; xb < rowBytes; xb += 1) {
        let byte = 0;
        for (let b = 0; b < 8; b += 1) {
          const x = xb * 8 + b - offset;
          let on = false;
          if (x >= 0 && x < w) on = settings.turn ? dark(w - 1 - x, h - 1 - y) : dark(x, y);
          if ((on ? black : 1 - black) === 1) byte |= 0x80 >> b;
        }
        bits[y * rowBytes + xb] = byte;
      }
    }
    const darkness = Math.max(1, Math.min(15, Number(settings.darkness) || 8));
    const head1 = Uint8Array.of(
      0x1b, 0x4e, 0x0d, 5, // print speed
      0x1b, 0x4e, 0x04, darkness,
      0x1f, 0x11, 0x0a, // labels with gaps
      0x1d, 0x76, 0x30, 0x00, rowBytes & 0xff, rowBytes >> 8, h & 0xff, h >> 8,
    );
    const tail = Uint8Array.of(0x1f, 0xf0, 0x05, 0x00, 0x1f, 0xf0, 0x03, 0x00);
    const out = new Uint8Array(head1.length + bits.length + tail.length);
    out.set(head1, 0);
    out.set(bits, head1.length);
    out.set(tail, head1.length + bits.length);
    return out;
  }

  // How a Phomemo printer wants a tag sent: each setting in its own small
  // packet, the image header alone, the image in 128-byte packets 20 ms apart
  // without waiting for acknowledgements, a short pause, then "print". Bigger
  // packets sent with acknowledgements lose part of the image, and the printer
  // then sits waiting for the rest and prints nothing until it is restarted.
  async function sendPhomemo(job) {
    const end = job.length - 8;
    await write(job.slice(0, 4), { raw: true }); await sleep(30); // print speed
    await write(job.slice(4, 8), { raw: true }); await sleep(30); // darkness
    await write(job.slice(8, 11), { raw: true }); await sleep(30); // labels with gaps
    await write(job.slice(11, 19), { raw: true }); // image header
    await write(job.slice(19, end), { raw: true, size: 128, gap: 20 });
    await sleep(300);
    done = false;
    await write(job.slice(end), { raw: true }); // print and feed to the next gap
  }

  /** 'phomemo' or 'tspl': chosen in the settings, or worked out from the printer's name. */
  function language() {
    if (settings.lang === 'phomemo' || settings.lang === 'tspl') return settings.lang;
    return PHOMEMO_NAME.test(state.name || settings.name || '') ? 'phomemo' : 'tspl';
  }

  // ── Bluetooth ──────────────────────────────────────────────────────────
  let device = null;
  let channel = null;
  let withResponse = true;
  let chunk = 180;
  let done = false; // a Phomemo printer said the last tag is printed (1A 0F 0C)

  function onNotice(e) {
    const v = new Uint8Array(e.target.value.buffer);
    if (v[0] === 0x1a && v[1] === 0x0f) done = true;
  }

  /** Wait for the printer to say the tag is out, or for a fixed time if it never says. */
  async function untilPrinted(ms) {
    const until = Date.now() + ms;
    while (!done && Date.now() < until) await sleep(100);
  }

  async function listen(ch) {
    try {
      const notes = (await ch.service.getCharacteristics()).find((c) => c.properties.notify);
      if (!notes) return;
      notes.removeEventListener('characteristicvaluechanged', onNotice);
      notes.addEventListener('characteristicvaluechanged', onNotice);
      await notes.startNotifications();
    } catch (e) { /* no replies: tags are then spaced by time alone */ }
  }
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
    await listen(found);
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

  async function write(bytes, opts = {}) {
    if (opts.raw && channel.properties.writeWithoutResponse) {
      const size = opts.size || bytes.length;
      for (let i = 0; i < bytes.length; i += size) {
        await channel.writeValueWithoutResponse(bytes.slice(i, i + size));
        if (opts.gap) await sleep(opts.gap);
      }
      return;
    }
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
      const phomemo = language() === 'phomemo';
      for (let i = 0; i < labels.length; i += 1) {
        if (phomemo) await sendPhomemo(phomemoLabel(labels[i]));
        else await write(tsplLabel(labels[i]));
        set({ done: state.done + 1 });
        // let the printer finish this tag before the next arrives
        if (phomemo) await untilPrinted(8000);
        else if (i < labels.length - 1) await sleep(withResponse ? 200 : 700);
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
    labels: LABELS,
    language,
    choose,
    reconnect,
    print,
    forget,
    connected: () => !!channel,
    tspl: tsplLabel,
    phomemo: phomemoLabel,
    code128,
  };
})();
