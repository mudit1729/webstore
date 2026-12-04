/* Rangoli Stock: reads the Code 128 barcode on a tag from a camera picture.
 *
 * Chrome on Android reads barcodes itself (BarcodeDetector). iPhones don't,
 * so the app reads tags with this instead. It knows only Code 128, which is
 * what every Rangoli tag carries.
 *
 * How: lines are drawn across the picture at a few angles. Along each line
 * the picture is split into dark and light runs, and the runs are matched to
 * Code 128's bar patterns by the bar-plus-space widths, which stay the same
 * when a thermal printer or a blurry camera makes the bars look fatter. A
 * code counts only if its check digit is right and it has clear space on both
 * sides; the app also waits until two lines agree.
 */
(function (root) {
  'use strict';

  const PATTERNS = ('212222 222122 222221 121223 121322 131222 122213 122312 132212 221213 221312 231212 112232 122132 122231 113222 ' +
    '123122 123221 223211 221132 221231 213212 223112 312131 311222 321122 321221 312212 322112 322211 212123 212321 232121 ' +
    '111323 131123 131321 112313 132113 132311 211313 231113 231311 112133 112331 132131 113123 113321 133121 313121 211331 ' +
    '231131 213113 213311 213131 311123 311321 331121 312113 312311 332111 314111 221411 431111 111224 111422 121124 121421 ' +
    '141122 141221 112214 112412 122114 122411 142112 142211 241211 221114 413111 241112 134111 111242 121142 121241 114212 ' +
    '124112 124211 411212 421112 421211 212141 214121 412121 111143 111341 131141 114113 114311 411113 411311 113141 114131 ' +
    '311141 411131 211412 211214 211232 233111').split(' ');
  const WIDTHS = PATTERNS.map((p) => [...p].map(Number));
  // Bar + space sums: a fatter bar takes the same width from the next space.
  const SUMS = WIDTHS.map((w) => [w[0] + w[1], w[1] + w[2], w[2] + w[3], w[3] + w[4]]);
  const START_A = 103, START_B = 104, START_C = 105, STOP = 106;
  const MAX_MISS = 1.5; // how far a symbol may be from its pattern, in modules
  const MIN_LEAD = 0.35; // and how much closer than the next-best pattern
  const QUIET = 5; // clear space beside the bars, in modules

  /** The symbol that the six runs from index i are, or null. */
  function symbol(runs, i) {
    if (i + 6 > runs.length) return null;
    let total = 0;
    for (let k = 0; k < 6; k += 1) total += runs[i + k];
    const unit = total / 11;
    const e0 = runs[i] / unit, e1 = runs[i + 1] / unit, e2 = runs[i + 2] / unit;
    const e3 = runs[i + 3] / unit, e4 = runs[i + 4] / unit;
    const t0 = e0 + e1, t1 = e1 + e2, t2 = e2 + e3, t3 = e3 + e4;
    let best = -1, bestMiss = Infinity, nextMiss = Infinity;
    for (let v = 0; v < 107; v += 1) {
      const s = SUMS[v], w = WIDTHS[v];
      const miss = Math.abs(t0 - s[0]) + Math.abs(t1 - s[1]) + Math.abs(t2 - s[2]) + Math.abs(t3 - s[3])
        + 0.25 * (Math.abs(e0 - w[0]) + Math.abs(e2 - w[2]) + Math.abs(e4 - w[4]));
      if (miss < bestMiss) { nextMiss = bestMiss; bestMiss = miss; best = v; } else if (miss < nextMiss) nextMiss = miss;
    }
    if (bestMiss > MAX_MISS || nextMiss - bestMiss < MIN_LEAD) return null;
    return { value: best, unit };
  }

  /** Symbol values to text (code sets A, B and C). */
  function text(values) {
    let set = values[0] === START_A ? 'A' : values[0] === START_C ? 'C' : 'B';
    let out = '';
    for (let i = 1; i < values.length; i += 1) {
      const v = values[i];
      let use = set;
      if (v === 98 && set !== 'C' && i + 1 < values.length) { // shift: the next one symbol only
        use = set === 'A' ? 'B' : 'A';
        i += 1;
        const w = values[i];
        if (w < 96) out += String.fromCharCode(use === 'A' && w >= 64 ? w - 64 : w + 32);
        continue;
      }
      if (use === 'C') {
        if (v < 100) out += String(v).padStart(2, '0');
        else if (v === 100) set = 'B';
        else if (v === 101) set = 'A';
      } else if (v < 96) {
        out += String.fromCharCode(use === 'A' && v >= 64 ? v - 64 : v + 32);
      } else if (v === 99) set = 'C';
      else if (v === 100 && use === 'A') set = 'B';
      else if (v === 101 && use === 'B') set = 'A';
      // FNC1-4 carry nothing a tag uses
    }
    return out;
  }

  /**
   * Whether the line stays light from `from` to `to` (in either order): the
   * clear space a barcode needs beside it. Light means brighter than halfway
   * between the darkest and lightest points of the symbol next to it, so a
   * speck of noise on the paper doesn't count, but text or a label edge does.
   */
  function clear(line, n, from, to, symFrom, symTo) {
    const a = Math.round(Math.min(from, to)), b = Math.round(Math.max(from, to));
    if (a < 0 || b >= n) return false;
    let dark = 255, light = 0;
    for (let k = Math.max(0, Math.floor(symFrom)); k <= Math.min(n - 1, Math.ceil(symTo)); k += 1) {
      if (line[k] < dark) dark = line[k];
      if (line[k] > light) light = line[k];
    }
    const mid = (dark + light) / 2;
    for (let k = a; k <= b; k += 1) if (line[k] < mid) return false;
    return true;
  }

  /** Looks for a whole barcode in the runs along the line. runs[0] is dark when firstDark. */
  function decodeRuns(runs, firstDark, line, n) {
    const edge = new Float64Array(runs.length + 1);
    for (let k = 0; k < runs.length; k += 1) edge[k + 1] = edge[k] + runs[k];
    for (let i = firstDark ? 2 : 1; i + 19 <= runs.length; i += 2) {
      const start = symbol(runs, i);
      if (!start || start.value < START_A || start.value > START_C) continue;
      if (!clear(line, n, edge[i] - 0.5 * start.unit, edge[i] - QUIET * start.unit, edge[i], edge[i + 6])) continue;
      const values = [start.value];
      let unit = start.unit;
      let j = i + 6;
      let ok = false;
      while (j + 7 <= runs.length && values.length < 60) {
        const s = symbol(runs, j);
        if (!s || s.unit < unit * 0.7 || s.unit > unit * 1.4) break;
        unit = s.unit;
        if (s.value === STOP) {
          const bar = runs[j + 6];
          ok = bar > 1.2 * unit && bar < 3.2 * unit
            && clear(line, n, edge[j + 7] + 0.5 * unit, edge[j + 7] + QUIET * unit, edge[j], edge[j + 7]);
          break;
        }
        if (s.value >= START_A) break;
        values.push(s.value);
        j += 6;
      }
      if (!ok || values.length < 3) continue;
      const check = values.pop();
      let sum = values[0];
      for (let k = 1; k < values.length; k += 1) sum += k * values[k];
      if (sum % 103 !== check) continue;
      const out = text(values);
      if (out) return out;
    }
    return '';
  }

  /** Tries the line both ways round: the tag may be upside down. */
  function decodeBoth(runs, firstDark, line, n, back) {
    const found = decodeRuns(runs, firstDark, line, n);
    if (found) return found;
    for (let k = 0; k < n; k += 1) back[k] = line[n - 1 - k];
    const rev = runs.slice().reverse();
    return decodeRuns(rev, rev.length % 2 === 1 ? firstDark : !firstDark, back, n);
  }

  /**
   * Runs from the dips (bars) and bumps (gaps) along the line, ignoring
   * wiggles smaller than delta. Each edge sits halfway between a dip and the
   * next bump, so blur that greys a thin gap still leaves its edges in place.
   */
  function swingRuns(line, n, delta) {
    const at = [];
    const dark = [];
    let looking = 0; // -1 for a dip, 1 for a bump, 0 before the first
    let best = line[0], bestAt = 0, lo = line[0], loAt = 0, hi = line[0], hiAt = 0;
    for (let i = 1; i < n; i += 1) {
      const v = line[i];
      if (looking === 0) {
        if (v < lo) { lo = v; loAt = i; }
        if (v > hi) { hi = v; hiAt = i; }
        if (hi - v > delta) { at.push(hiAt); dark.push(false); looking = -1; best = v; bestAt = i; }
        else if (v - lo > delta) { at.push(loAt); dark.push(true); looking = 1; best = v; bestAt = i; }
      } else if (looking === -1) {
        if (v < best) { best = v; bestAt = i; } else if (v - best > delta) { at.push(bestAt); dark.push(true); looking = 1; best = v; bestAt = i; }
      } else if (v > best) { best = v; bestAt = i; } else if (best - v > delta) { at.push(bestAt); dark.push(false); looking = -1; best = v; bestAt = i; }
    }
    if (looking !== 0) { at.push(bestAt); dark.push(looking === -1); }
    if (at.length < 20) return null;
    const runs = [];
    let last = 0;
    for (let k = 0; k + 1 < at.length; k += 1) {
      const a = at[k], b = at[k + 1];
      const mid = (line[a] + line[b]) / 2;
      let edge = (a + b) / 2;
      for (let j = a; j < b; j += 1) {
        const p = line[j] - mid, q = line[j + 1] - mid;
        if ((p <= 0) !== (q <= 0)) { edge = j + (p === q ? 0.5 : p / (p - q)); break; }
      }
      runs.push(edge - last);
      last = edge;
    }
    runs.push(n - last);
    return { runs, firstDark: dark[0] };
  }

  /** Runs where the line crosses a threshold. */
  function thresholdRuns(line, n, thresholds) {
    const runs = [];
    let dark = line[0] < thresholds[0];
    const firstDark = dark;
    let last = 0;
    for (let i = 1; i < n; i += 1) {
      const d = line[i] < thresholds[i];
      if (d === dark) continue;
      const a = line[i - 1] - thresholds[i - 1], b = line[i] - thresholds[i];
      const at = i - 1 + (a === b ? 0.5 : a / (a - b));
      runs.push(at - last);
      last = at;
      dark = d;
    }
    runs.push(n - last);
    return { runs, firstDark };
  }

  /** Splits a line of brightness values into dark and light runs and decodes them. */
  function decodeLine(line, n, thresholds, sums, back) {
    let lo = 255, hi = 0;
    // The 10th and 90th brightest values, from a coarse histogram.
    const hist = new Uint16Array(32);
    for (let i = 0; i < n; i += 1) hist[line[i] >> 3] += 1;
    let seen = 0;
    for (let b = 0; b < 32; b += 1) { seen += hist[b]; if (seen >= n * 0.1) { lo = b * 8 + 4; break; } }
    seen = 0;
    for (let b = 31; b >= 0; b -= 1) { seen += hist[b]; if (seen >= n * 0.1) { hi = b * 8 + 4; break; } }
    const range = hi - lo;
    if (range < 24) return '';
    for (const share of [0.12, 0.25]) {
      const split = swingRuns(line, n, Math.max(6, share * range));
      const found = split && decodeBoth(split.runs, split.firstDark, line, n, back);
      if (found) return found;
    }
    const floor = lo + 0.3 * range, ceil = lo + 0.7 * range;
    sums[0] = 0;
    for (let i = 0; i < n; i += 1) sums[i + 1] = sums[i] + line[i];
    for (const radius of [0, 6]) {
      // The line's middle grey, or the local average kept within the middle
      // band so plain paper stays light.
      if (radius === 0) thresholds.fill((lo + hi) / 2, 0, n);
      else {
        for (let i = 0; i < n; i += 1) {
          const a = Math.max(0, i - radius), b = Math.min(n, i + radius + 1);
          thresholds[i] = Math.min(ceil, Math.max(floor, (sums[b] - sums[a]) / (b - a)));
        }
      }
      const split = thresholdRuns(line, n, thresholds);
      const found = decodeBoth(split.runs, split.firstDark, line, n, back);
      if (found) return found;
    }
    return '';
  }

  // Tilts up to about 35 degrees either way, and tags held sideways.
  const ANGLES = [0, 7, -7, 14, -14, 22, -22, 30, -30, 90, 83, 97];

  /**
   * Reads the barcodes in a picture.
   * pixels: RGBA bytes (ImageData.data) or one brightness byte per pixel.
   * Returns [{ text, lines }] with how many scan lines read each code.
   */
  function read(pixels, width, height, opts) {
    const options = opts || {};
    const gap = options.gap || 5;
    const enough = options.enough || 3;
    let gray = pixels;
    if (pixels.length === width * height * 4) {
      gray = new Uint8Array(width * height);
      for (let p = 0, q = 0; p < gray.length; p += 1, q += 4) gray[p] = (pixels[q] * 77 + pixels[q + 1] * 150 + pixels[q + 2] * 29) >> 8;
    }
    const most = Math.ceil(Math.hypot(width, height)) + 2;
    const line = new Float32Array(most);
    const thresholds = new Float32Array(most);
    const sums = new Float64Array(most + 1);
    const back = new Float32Array(most);
    const counts = new Map();
    const cx = (width - 1) / 2, cy = (height - 1) / 2;
    const half = Math.hypot(width, height) / 2;
    for (const deg of ANGLES) {
      const rad = (deg * Math.PI) / 180;
      const dx = Math.cos(rad), dy = Math.sin(rad);
      const nx = -dy, ny = dx; // across the lines
      // Lines through the middle first: that's where the frame on screen is.
      const offsets = [0];
      for (let o = gap; o < half; o += gap) offsets.push(o, -o);
      for (const off of offsets) {
        const ox = cx + off * nx, oy = cy + off * ny;
        // The stretch of this line inside the picture.
        let t0 = -half, t1 = half;
        if (Math.abs(dx) > 1e-9) {
          const a = (0 - ox) / dx, b = (width - 1 - ox) / dx;
          t0 = Math.max(t0, Math.min(a, b)); t1 = Math.min(t1, Math.max(a, b));
        } else if (ox < 0 || ox > width - 1) continue;
        if (Math.abs(dy) > 1e-9) {
          const a = (0 - oy) / dy, b = (height - 1 - oy) / dy;
          t0 = Math.max(t0, Math.min(a, b)); t1 = Math.min(t1, Math.max(a, b));
        } else if (oy < 0 || oy > height - 1) continue;
        const n = Math.floor(t1 - t0);
        if (n < 60) continue;
        // Each point is the average of three side by side, along the bars:
        // it calms camera noise without blurring across the bars.
        for (let k = 0; k < n; k += 1) {
          let v = 0;
          for (let s = -1; s <= 1; s += 1) {
            const x = ox + s * nx + (t0 + k) * dx, y = oy + s * ny + (t0 + k) * dy;
            const x0 = Math.min(width - 2, Math.max(0, Math.floor(x))), y0 = Math.min(height - 2, Math.max(0, Math.floor(y)));
            const fx = Math.min(1, Math.max(0, x - x0)), fy = Math.min(1, Math.max(0, y - y0)), p = y0 * width + x0;
            v += (gray[p] * (1 - fx) + gray[p + 1] * fx) * (1 - fy) + (gray[p + width] * (1 - fx) + gray[p + width + 1] * fx) * fy;
          }
          line[k] = v / 3;
        }
        const found = decodeLine(line, n, thresholds, sums, back);
        if (!found) continue;
        const c = (counts.get(found) || 0) + 1;
        counts.set(found, c);
        if (c >= enough) return [...counts].map(([t, lines]) => ({ text: t, lines }));
      }
    }
    return [...counts].map(([t, lines]) => ({ text: t, lines }));
  }

  const api = { read };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.RangoliScan = api;
})(typeof self !== 'undefined' ? self : this);
