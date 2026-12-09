// Pure logic shared by the app and tests: parsing, smoothing, change detection, CSV.
(function (root) {
  const MILE = 1609.344, KM = 1000;
  const UNITS = {
    min_mi: { kind: "pace", scale: MILE, label: "/mi" },
    min_km: { kind: "pace", scale: KM, label: "/km" },
    mph: { kind: "speed", scale: MILE / 3600, label: "mph" },
    kmh: { kind: "speed", scale: KM / 3600, label: "km/h" },
  };
  const MIN_SPEED = 0.8, MAX_SPEED = 8.0; // m/s

  // OCR text -> belt speed m/s; 0 for a stopped belt; null if unreadable.
  function parseSpeed(text, unit) {
    const u = UNITS[unit];
    const t = String(text).replace(/[Oo]/g, "0").replace(/[lI|]/g, "1");
    let v = null;
    if (u.kind === "pace") {
      if (/-\s*-/.test(t)) return 0;
      const m = t.match(/(?<![\d:])(\d{1,2})\s*[:.;]\s*(\d{2})(?![\d:])/);
      if (!m) return null;
      const secs = +m[1] * 60 + +m[2];
      if (+m[2] >= 60) return null;
      if (secs === 0) return 0;
      v = u.scale / secs;
    } else {
      const m = t.match(/(?<![\d.])(\d{1,2}(?:[.,]\d)?)(?!\d)/);
      if (!m) return null;
      v = parseFloat(m[1].replace(",", ".")) * u.scale;
    }
    return v >= MIN_SPEED && v <= MAX_SPEED ? v : null;
  }

  // Rolling median over valid readings: drops one-off misreads, keeps step changes.
  function clean(values, win = 5) {
    const h = Math.floor(win / 2);
    return values.map((v, i) => {
      if (v == null) return null;
      const w = values.slice(Math.max(0, i - h), i + h + 1).filter((x) => x != null).sort((a, b) => a - b);
      const n = w.length;
      return n % 2 ? w[(n - 1) / 2] : (w[n / 2 - 1] + w[n / 2]) / 2;
    });
  }

  // Fraction of pixels whose grey level moved by > 50 between two equal-size grey arrays.
  function changedFraction(a, b) {
    if (!a || !b || a.length !== b.length) return 1;
    let n = 0;
    for (let i = 0; i < a.length; i++) if (Math.abs(a[i] - b[i]) > 50) n++;
    return n / a.length;
  }

  // RGBA -> grey, 3x3 box blur (kills sensor noise before change detection).
  function grey(rgba, w, h) {
    const g = new Uint8ClampedArray(w * h);
    for (let i = 0; i < w * h; i++) g[i] = (rgba[i * 4] * 0.299 + rgba[i * 4 + 1] * 0.587 + rgba[i * 4 + 2] * 0.114);
    const o = new Uint8ClampedArray(w * h);
    for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
      let s = 0, c = 0;
      for (let dy = -1; dy <= 1; dy++) for (let dx = -1; dx <= 1; dx++) {
        const yy = y + dy, xx = x + dx;
        if (yy >= 0 && yy < h && xx >= 0 && xx < w) { s += g[yy * w + xx]; c++; }
      }
      o[y * w + x] = s / c;
    }
    return o;
  }

  // Otsu threshold -> black digits on white (what Tesseract likes), whatever the screen colours.
  function binarize(rgba, w, h) {
    const g = grey(rgba, w, h), hist = new Array(256).fill(0);
    for (const v of g) hist[v]++;
    let sum = 0; for (let i = 0; i < 256; i++) sum += i * hist[i];
    let sumB = 0, wB = 0, best = 0, thr = 127;
    for (let i = 0; i < 256; i++) {
      wB += hist[i]; if (!wB) continue;
      const wF = g.length - wB; if (!wF) break;
      sumB += i * hist[i];
      const mB = sumB / wB, mF = (sum - sumB) / wF, between = wB * wF * (mB - mF) ** 2;
      if (between > best) { best = between; thr = i; }
    }
    let bright = 0; for (const v of g) if (v > thr) bright++;
    const textIsBright = bright < g.length / 2; // text is the minority of pixels
    const out = new Uint8ClampedArray(rgba.length);
    for (let i = 0; i < g.length; i++) {
      const isText = textIsBright ? g[i] > thr : g[i] <= thr;
      const v = isText ? 0 : 255;
      out[i * 4] = out[i * 4 + 1] = out[i * 4 + 2] = v; out[i * 4 + 3] = 255;
    }
    return out;
  }

  // samples: [{t: epoch ms, raw, v}] -> CSV the desktop `treadcam fix --csv` reads.
  function toCSV(samples) {
    const cl = clean(samples.map((s) => s.v));
    const t0 = samples.length ? samples[0].t : 0;
    const esc = (s) => `"${String(s).replace(/"/g, '""').replace(/[\r\n]+/g, " ")}"`;
    const rows = ["utc,video_s,raw_text,speed_mps,speed_mps_clean"];
    samples.forEach((s, i) => rows.push([
      new Date(s.t).toISOString(), ((s.t - t0) / 1000).toFixed(1), esc(s.raw),
      s.v == null ? "" : s.v.toFixed(4), cl[i] == null ? "" : cl[i].toFixed(4),
    ].join(",")));
    return rows.join("\n") + "\n";
  }

  // Distance (m) from samples, holding each reading until the next (max 15 s).
  function distance(samples) {
    let d = 0, last = null;
    for (const s of samples) {
      if (last && last.v != null) d += last.v * Math.min(15, (s.t - last.t) / 1000);
      if (s.v != null) last = s; else if (last && s.t - last.t > 15000) last = null;
    }
    return d;
  }

  function fmtPace(v, unit) {
    const u = UNITS[unit];
    if (!v) return u.kind === "pace" ? "--:--" : "0.0";
    if (u.kind === "speed") return (v / u.scale).toFixed(1);
    const s = Math.round(u.scale / v);
    return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
  }

  // YouTube link -> {videoId?, list?}
  function parseYouTube(url) {
    const s = String(url).trim();
    if (/^[\w-]{11}$/.test(s)) return { videoId: s };
    let u; try { u = new URL(s); } catch { return null; }
    const list = u.searchParams.get("list") || undefined;
    let id = u.searchParams.get("v");
    const m = u.pathname.match(/\/(?:shorts|embed|live)\/([\w-]{11})/);
    if (!id && m) id = m[1];
    if (!id && /youtu\.be$/.test(u.hostname)) id = u.pathname.slice(1, 12);
    if (!id && !list) return null;
    return { videoId: id || undefined, list };
  }

  const api = { UNITS, parseSpeed, clean, changedFraction, grey, binarize, toCSV, distance, fmtPace, parseYouTube };
  if (typeof module !== "undefined") module.exports = api; else root.TC = api;
})(this);
