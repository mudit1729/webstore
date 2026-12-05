/* Rangoli Stock: print tags from the phone on a label printer, by Bluetooth
 * or by a USB cable plugged into the phone.
 *
 * Each tag is drawn on a canvas at the printer's own resolution (so the
 * preview is exactly what prints, ₹ sign included) and sent in the printer's
 * own language: a TSPL BITMAP for most Bluetooth label printers, or a raster
 * image for Phomemo printers (M110, M220…), which don't understand TSPL.
 * Tags are 40 × 30 mm or 50 × 25 mm, to match the roll in the printer.
 * Web Bluetooth works in Chrome on Android and on laptops; iPhones need a
 * browser such as Bluefy. The printer has to speak Bluetooth Low Energy.
 * A printer on a cable goes through WebUSB, which Chrome on Android and on
 * laptops has; no iPhone browser has it.
 */
(() => {
  'use strict';

  const SHOP_PHONE = '75691 78501';
  const INSTAGRAM = 'rangoli.poonam';
  const FACE = '"Anek Latin", "Segoe UI", Roboto, Arial, sans-serif';

  // The tag for each roll size. The 40 x 30 mm tag is drawn by drawBand();
  // for the 50 x 25 mm tag, text entries are [x, baseline, font size] in mm
  // from the top left, and the size and the price are right-aligned at their x.
  const LABELS = {
    '40x30': { w: 40, h: 30, style: 'band' },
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

  const bluetooth = !!(navigator.bluetooth && window.isSecureContext);
  const usb = !!(navigator.usb && window.isSecureContext);
  const supported = bluetooth || usb;
  // The remembered printer is on a cable when its id starts with 'usb:'.
  const usbSaved = () => String(settings.deviceId || '').startsWith('usb:') && !!settings.usb;
  const state = {
    status: 'idle', name: settings.name || '', done: 0, total: 0, error: '', stopping: false,
    via: usbSaved() ? 'usb' : settings.deviceId ? 'bluetooth' : '', // how the printer is reached
  };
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

  // The 40 x 30 mm tag is set in the app's own typeface. Canvas draws a web
  // font only once it has loaded, so load it (with the subset that has the ₹
  // sign) before printing, and redraw the preview when it arrives.
  const fontsReady = new Promise((resolve) => {
    if (!document.fonts || !document.fonts.load) { resolve(); return; }
    const go = () => {
      document.fonts.load(`700 24px ${FACE}`, '₹0123456789 RANGOLI SIZE rangoli.poonam…')
        .then(() => { changed(); resolve(); }, resolve);
      setTimeout(resolve, 4000); // offline with no saved copy: print in the fallback face
    };
    if (document.readyState === 'complete') go(); else window.addEventListener('load', go, { once: true });
  });

  /** Code 128 bars across the middle of the tag, as wide as fits in steps of whole dots. */
  function barcode(ctx, code, w, top, height, mm) {
    const widths = code128(code);
    const modules = widths.reduce((a, b) => a + b, 0);
    let module = Math.max(1, Math.round(mm(0.25)));
    while (module > 1 && modules * module > w - mm(4)) module -= 1;
    let x = Math.round((w - modules * module) / 2);
    widths.forEach((n, i) => {
      if (i % 2 === 0) ctx.fillRect(x, Math.round(top), n * module, Math.round(height));
      x += n * module;
    });
  }

  /** The 40 x 30 mm tag: name, contacts, barcode, then price and size in a black band. */
  function drawBand(ctx, label, w, mm) {
    const setFont = (weight, sizeMm, stretch) => {
      ctx.font = `${weight} ${Math.round(mm(sizeMm))}px ${FACE}`;
      if ('fontStretch' in ctx) ctx.fontStretch = stretch || 'normal';
    };
    // Text with extra room between the letters, drawn letter by letter so it
    // looks the same in every browser.
    const spaced = (text, x, y, trackMm, align) => {
      const chars = [...text];
      const widths = chars.map((c) => ctx.measureText(c).width);
      const gap = mm(trackMm);
      const total = widths.reduce((a, b) => a + b, 0) + gap * (chars.length - 1);
      let at = align === 'center' ? x - total / 2 : align === 'right' ? x - total : x;
      ctx.textAlign = 'left';
      chars.forEach((c, i) => { ctx.fillText(c, at, y); at += widths[i] + gap; });
    };
    const fit = (text, room) => {
      while (text && ctx.measureText(text).width > room) text = text.slice(0, -2).trimEnd() + '…';
      return text;
    };
    const box = (x, y, bw, bh, r) => {
      ctx.beginPath();
      ctx.moveTo(x + r, y);
      ctx.arcTo(x + bw, y, x + bw, y + bh, r);
      ctx.arcTo(x + bw, y + bh, x, y + bh, r);
      ctx.arcTo(x, y + bh, x, y, r);
      ctx.arcTo(x, y, x + bw, y, r);
      ctx.closePath();
    };
    ctx.textBaseline = 'alphabetic';
    ctx.lineWidth = Math.max(2, Math.round(mm(0.25)));
    ctx.strokeStyle = '#000';

    setFont(700, 3.0, 'expanded');
    spaced('RANGOLI', w / 2, mm(4.4), 0.45, 'center');

    // The supplier's code (M, MF…) small in the top left corner, for the shop.
    const supplier = String(label.supplier || '').trim().toUpperCase().slice(0, 4);
    if (supplier) {
      setFont(700, 2.4);
      ctx.textAlign = 'left';
      ctx.fillText(supplier, mm(2.5), mm(4.2));
    }

    // Phone on the left, Instagram on the right, each after a small icon.
    setFont(500, 2.25);
    const icon = mm(2.15);
    const line = mm(7.6);
    const top = line - icon - mm(0.05);
    const phoneW = icon * 0.62;
    box(mm(2.5), top, phoneW, icon, phoneW * 0.28);
    ctx.stroke();
    ctx.fillRect(mm(2.5) + phoneW * 0.42, top + icon * 0.74, phoneW * 0.16, icon * 0.1);
    ctx.textAlign = 'left';
    ctx.fillText(SHOP_PHONE, mm(2.5) + phoneW + mm(0.7), line);
    ctx.textAlign = 'right';
    ctx.fillText(INSTAGRAM, mm(37.5), line);
    const ix = mm(37.5) - ctx.measureText(INSTAGRAM).width - mm(0.7) - icon;
    box(ix, top, icon, icon, icon * 0.3);
    ctx.stroke();
    ctx.beginPath();
    ctx.arc(ix + icon / 2, top + icon / 2, icon * 0.24, 0, Math.PI * 2);
    ctx.stroke();
    ctx.beginPath();
    ctx.arc(ix + icon * 0.78, top + icon * 0.24, Math.max(1, icon * 0.07), 0, Math.PI * 2);
    ctx.fill();

    barcode(ctx, label.code, w, mm(8.9), mm(7.4), mm);

    // One line under the bars: the name. The bars carry the code.
    setFont(500, 3.1, 'condensed');
    ctx.textAlign = 'center';
    ctx.fillText(fit(label.title || '', mm(35)), w / 2, mm(19.7));

    // The price, and the size, reversed out of a black band.
    box(mm(1.5), mm(21), mm(37), mm(7.8), mm(1.3));
    ctx.fill();
    ctx.fillStyle = '#fff';
    setFont(700, 5.4);
    ctx.textAlign = 'left';
    const priceText = inr(label.price_paise);
    ctx.fillText(priceText, mm(3.4), mm(26.9));
    const priceW = ctx.measureText(priceText).width;
    const size = String(label.size || '').trim();
    if (size) {
      // Shrink the size text until it clears the price.
      const text = /^free/i.test(size) ? 'FREE SIZE' : `SIZE ${size.toUpperCase()}`;
      const room = mm(36.6) - mm(3.4) - priceW - mm(2);
      const across = () => ctx.measureText(text).width + mm(0.15) * (text.length - 1);
      let sizeMm = 3.0;
      setFont(600, sizeMm, 'semi-expanded');
      while (sizeMm > 1.8 && across() > room) { sizeMm -= 0.2; setFont(600, sizeMm, 'semi-expanded'); }
      spaced(text, mm(36.6), mm(26.3), 0.15, 'right');
    } else {
      // A piece saved before sizes were asked for: a white box to write it in.
      box(mm(27.6), mm(22), mm(9.9), mm(5.8), mm(0.9));
      ctx.fill();
      ctx.fillStyle = '#000';
      setFont(600, 1.5, 'semi-expanded');
      spaced('SIZE', mm(28.4), mm(23.7), 0.1, 'left');
    }
    ctx.fillStyle = '#000';
    if ('fontStretch' in ctx) ctx.fontStretch = 'normal';
  }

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
    if (L.style === 'band') {
      drawBand(ctx, label, w, mm);
      return canvas;
    }
    const font = (weight, sizeMm, family) => `${weight} ${Math.round(mm(sizeMm))}px ${family || 'Arial, Helvetica, sans-serif'}`;

    ctx.font = font(700, L.brand[2]);
    if ('letterSpacing' in ctx) ctx.letterSpacing = `${Math.round(mm(0.45))}px`;
    ctx.textAlign = 'left';
    ctx.fillText('RANGOLI', mm(L.brand[0]), mm(L.brand[1]));
    if ('letterSpacing' in ctx) ctx.letterSpacing = '0px';

    if (label.size) {
      ctx.font = font(700, L.size[2]);
      ctx.textAlign = 'right';
      ctx.fillText(`Size ${label.size}`, mm(L.size[0]), mm(L.size[1]));
    }

    barcode(ctx, label.code, w, mm(L.bars[0]), mm(L.bars[1]), mm);

    ctx.font = font(700, L.code[1], 'Menlo, Consolas, "Courier New", monospace');
    ctx.textAlign = 'center';
    ctx.fillText(label.code, w / 2, mm(L.code[0]));

    // The supplier's code at the left of the line under the bars.
    const supplier = String(label.supplier || '').trim().toUpperCase().slice(0, 4);
    if (supplier) {
      ctx.font = font(700, L.code[1]);
      ctx.textAlign = 'left';
      ctx.fillText(supplier, mm(L.side), mm(L.code[0]));
    }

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
  const PHOMEMO_USB_NAME = /\bphomemo\b|\b(M\d{2,3}|T0\d)\b/i;
  const PHOMEMO_VENDOR = 0x0493; // the USB chip maker in Phomemo printers (M110: 0493:8760)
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
    if (usbLink) {
      // A cable needs no pacing, but the settings still go first, in order.
      await write(job.slice(0, 4));
      await write(job.slice(4, 8));
      await write(job.slice(8, 11));
      await write(job.slice(11, end));
      done = false;
      await write(job.slice(end));
      return;
    }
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
    const name = state.name || settings.name || '';
    if (usbSaved()) {
      // On a cable the name is the USB product name, e.g. "M110" or "Phomemo M110".
      if (settings.usb.vendorId === PHOMEMO_VENDOR || PHOMEMO_USB_NAME.test(name)) return 'phomemo';
    }
    return PHOMEMO_NAME.test(name) ? 'phomemo' : 'tspl';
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

  /** Is a printer open, by either way? */
  const linked = () => !!(channel || usbLink);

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

  /** Let go of the Bluetooth printer, e.g. when a cable printer is chosen instead. */
  function dropBluetooth() {
    if (device) {
      device.removeEventListener('gattserverdisconnected', onDisconnected);
      try { device.gatt.disconnect(); } catch (e) { /* gone */ }
    }
    device = null;
    channel = null;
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
    dropUsb();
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
    delete settings.usb;
    saveSettings();
    set({ status: 'connected', name: settings.name, via: 'bluetooth' });
  }

  // ── USB cable (WebUSB) ─────────────────────────────────────────────────
  // Whatever is on the cable shows in the list. The printer's own interface
  // (class 7) is used if there is one, else a vendor one, else a serial
  // (CDC data) one: Phomemo printers offer both a printer and a serial port.
  const USB_CHUNK = 4096;
  const USB_RANK = { 7: 0, 0xff: 1, 0x0a: 2 };
  let usbDev = null;  // the USBDevice
  let usbLink = null; // { iface, alt, out, inn } once the interface is claimed
  let usbHeard = false; // the printer has said "printed" over the cable at least once
  let usbOpening = null;

  const usbInfo = (d) => ({ vendorId: d.vendorId, productId: d.productId, serialNumber: d.serialNumber || '', productName: d.productName || '' });
  const hex = (n) => (n || 0).toString(16).padStart(4, '0');
  const usbKey = (d) => `usb:${hex(d.vendorId)}:${hex(d.productId)}:${d.serialNumber || ''}`;
  const sameUsb = (d, saved) => !!(d && saved && d.vendorId === saved.vendorId && d.productId === saved.productId
    && (!saved.serialNumber || (d.serialNumber || '') === saved.serialNumber));

  /** Interfaces with a bulk OUT endpoint, best first. */
  function usbChoices(dev) {
    const out = [];
    for (const iface of dev.configuration.interfaces) {
      for (const alt of iface.alternates) {
        const bulk = (dir) => alt.endpoints.find((e) => e.type === 'bulk' && e.direction === dir);
        const o = bulk('out');
        if (!o) continue;
        const i = bulk('in');
        out.push({
          rank: alt.interfaceClass in USB_RANK ? USB_RANK[alt.interfaceClass] : 3,
          iface: iface.interfaceNumber, alt: alt.alternateSetting, out: o.endpointNumber, inn: i ? i.endpointNumber : null,
        });
      }
    }
    return out.sort((a, b) => a.rank - b.rank);
  }

  /** Read the printer's replies; a Phomemo printer says 1A 0F 0C when a tag is out. */
  async function usbListen(dev, link) {
    while (usbDev === dev && usbLink === link && dev.opened) {
      let r;
      try { r = await dev.transferIn(link.inn, 64); } catch (e) { return; } // closed, unplugged or not readable
      if (r.status === 'stall') {
        try { await dev.clearHalt('in', link.inn); } catch (e) { return; }
        await sleep(500);
        continue;
      }
      const v = r.data ? new Uint8Array(r.data.buffer, r.data.byteOffset, r.data.byteLength) : new Uint8Array(0);
      if (!v.length) { await sleep(250); continue; } // nothing said: don't spin
      for (let k = 0; k + 1 < v.length; k += 1) {
        if (v[k] === 0x1a && v[k + 1] === 0x0f) { done = true; usbHeard = true; }
      }
    }
  }

  function dropUsb() {
    const dev = usbDev;
    usbDev = null;
    usbLink = null;
    if (dev && dev.opened) dev.close().catch(() => { /* gone */ });
  }

  async function openUsbDevice(dev) {
    set({ status: 'connecting', error: '' });
    dropBluetooth();
    if (usbDev && usbDev !== dev) dropUsb();
    usbDev = dev;
    usbLink = null;
    const name = dev.productName || 'Label printer';
    try {
      if (!dev.opened) await dev.open();
      if (!dev.configuration) await dev.selectConfiguration(1);
    } catch (e) {
      usbDev = null;
      if (e && e.name === 'SecurityError') throw new Error('Allow this site to use the printer, then tap Cable again.');
      throw new Error(`${name} could not be opened. Unplug the cable, plug it in again, then tap Cable.`);
    }
    // Take the best interface the phone lets us have.
    let link = null;
    for (const c of usbChoices(dev)) {
      try {
        const iface = dev.configuration.interfaces.find((f) => f.interfaceNumber === c.iface);
        if (!(iface && iface.claimed)) await dev.claimInterface(c.iface);
        if (c.alt) await dev.selectAlternateInterface(c.iface, c.alt);
        link = c;
        break;
      } catch (e) { /* in use by the system: try the next one */ }
    }
    if (!link) {
      dropUsb();
      throw new Error(`${name} has no printer channel this app can use. Check it is a label printer, and that no other app is using it.`);
    }
    usbLink = link;
    usbHeard = false;
    settings.deviceId = usbKey(dev);
    settings.usb = usbInfo(dev);
    settings.name = name;
    saveSettings();
    if (link.inn != null) usbListen(dev, link);
    set({ status: 'connected', name, via: 'usb' });
  }

  /** Open a USB printer once, even if two callers ask at the same time. */
  async function openUsb(dev) {
    if (usbOpening) return usbOpening;
    usbOpening = openUsbDevice(dev).finally(() => { usbOpening = null; });
    return usbOpening;
  }

  /** Pick the printer on the cable. Needs a tap. */
  async function chooseUsb() {
    if (!usb) throw new Error("This browser can't use a printer on a cable.");
    let dev;
    try {
      dev = await navigator.usb.requestDevice({ filters: [] });
    } catch (e) {
      set({ status: linked() ? 'connected' : 'idle' });
      if (e && e.name === 'NotFoundError') return false; // closed the list without choosing
      if (e && e.name === 'SecurityError') throw new Error('Allow this site to use the printer, then tap Cable again.');
      throw new Error('Plug the printer in with the cable and tap Cable.');
    }
    try {
      await openUsb(dev);
    } catch (e) {
      set({ status: 'error', error: e.message });
      throw e;
    }
    return true;
  }

  /** The remembered cable printer, if it is plugged in and this site may use it. */
  async function knownUsb() {
    if (!usb || !usbSaved()) return null;
    if (usbDev && sameUsb(usbDev, settings.usb)) return usbDev;
    return (await navigator.usb.getDevices()).find((d) => sameUsb(d, settings.usb)) || null;
  }

  async function usbWrite(bytes) {
    for (let i = 0; i < bytes.length; i += USB_CHUNK) {
      const part = bytes.slice(i, i + USB_CHUNK);
      if (!usbDev || !usbLink) throw new Error('The printer cable came out.');
      let r = await usbDev.transferOut(usbLink.out, part);
      if (r.status === 'stall') { // the printer refused the packet: clear it and try once more
        await usbDev.clearHalt('out', usbLink.out);
        r = await usbDev.transferOut(usbLink.out, part);
        if (r.status === 'stall') throw new Error('The printer did not take the tag.');
      }
    }
  }

  if (usb) {
    // The cable goes in: open the remembered printer, so the card updates by itself.
    navigator.usb.addEventListener('connect', (e) => {
      if (usbLink || channel || !usbSaved() || !sameUsb(e.device, settings.usb)) return;
      if (state.status === 'printing' || state.status === 'connecting') return;
      openUsb(e.device).catch(() => set({ status: 'idle' }));
    });
    navigator.usb.addEventListener('disconnect', (e) => {
      if (!usbDev || e.device !== usbDev) return;
      const printing = state.status === 'printing';
      usbDev = null;
      usbLink = null;
      if (printing) {
        set({ status: 'error', error: `The printer cable came out after ${state.done} of ${state.total} tags. Plug it in again, then print again.` });
      } else {
        set({ status: 'idle' });
      }
    });
  }

  /** Pick a printer: kind 'usb' for one on the cable, else from the phone's Bluetooth list. Needs a tap. */
  async function choose(kind) {
    if (kind === 'usb' || (kind !== 'bluetooth' && !bluetooth && usb)) return chooseUsb();
    if (!bluetooth) throw new Error("This browser can't reach Bluetooth printers.");
    let dev;
    try {
      dev = await navigator.bluetooth.requestDevice({ acceptAllDevices: true, optionalServices: SERVICES });
    } catch (e) {
      set({ status: linked() ? 'connected' : 'idle' });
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
    if (!supported || linked()) return linked();
    try {
      if (usbSaved()) {
        const known = await knownUsb();
        if (!known) return false;
        await openUsb(known);
        return true;
      }
      if (!bluetooth) return false;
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
    if (usbLink) { await usbWrite(bytes); return; }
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

  // Stop asked for: the tag going out now is finished (half a tag leaves a
  // Phomemo printer waiting until it is switched off and on), then no more.
  let stopAsked = false;
  function stop() {
    if (state.status !== 'printing' || stopAsked) return;
    stopAsked = true;
    set({ stopping: true });
  }

  /** Print the tags one after another. Resolves with how many were sent: fewer if stopped. */
  async function print(labels) {
    const onCable = usbSaved();
    const remembered = onCable ? usb : !!(device || (settings.deviceId && navigator.bluetooth && navigator.bluetooth.getDevices));
    if (!linked() && !(await reconnect())) {
      // A remembered printer that did not answer is off or away; the pick-a-printer list needs a fresh tap by now.
      if (remembered && onCable) throw new Error('The printer was not found. Plug the printer in with the cable and tap Cable.');
      if (remembered) throw new Error('The printer was not found. Switch it on and keep it close, then tap Connect.');
      if (!(await choose())) throw new Error('Choose the label printer first.');
    }
    const cable = !!usbLink;
    stopAsked = false;
    set({ status: 'printing', done: 0, total: labels.length, error: '', stopping: false });
    await fontsReady;
    try {
      const phomemo = language() === 'phomemo';
      for (let i = 0; i < labels.length && !stopAsked; i += 1) {
        if (phomemo) await sendPhomemo(phomemoLabel(labels[i]));
        else await write(tsplLabel(labels[i]));
        set({ done: state.done + 1 });
        // let the printer finish this tag before the next arrives. On a cable,
        // wait for its "printed" reply only once it has been heard to send one.
        if (phomemo) await untilPrinted(cable && !usbHeard ? 2500 : 8000);
        else if (i < labels.length - 1) await sleep(cable || withResponse ? 200 : 700);
      }
      await sleep(300);
      set({ status: 'connected', stopping: false });
      return state.done;
    } catch (e) {
      const lost = cable ? !(usbDev && usbDev.opened) : !(device && device.gatt.connected);
      if (lost) { channel = null; if (cable) { usbDev = null; usbLink = null; } }
      const message = lost && cable
        ? `The printer cable came out after ${state.done} of ${state.total} tags. Plug it in again, then print again.`
        : lost
          ? `The printer disconnected after ${state.done} of ${state.total} tags. Check it is on and close by, then print again.`
          : `The printer stopped after ${state.done} of ${state.total} tags. Print again.`;
      set({ status: lost ? 'error' : 'connected', error: message, stopping: false });
      throw new Error(message);
    }
  }

  function forget() {
    dropBluetooth();
    dropUsb();
    delete settings.deviceId;
    delete settings.name;
    delete settings.usb;
    saveSettings();
    set({ status: 'idle', name: '', error: '', via: '' });
  }

  window.RangoliPrinter = {
    supported,
    bluetooth,
    usb,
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
    stop,
    forget,
    connected: linked,
    tspl: tsplLabel,
    phomemo: phomemoLabel,
    code128,
  };
})();
