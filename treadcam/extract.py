"""Video of treadmill screen -> time series of belt speed (CSV)."""
from __future__ import annotations

import csv
import datetime as dt
import json
import re
import subprocess
from dataclasses import dataclass

import cv2
import numpy as np

MILE_M = 1609.344
KM_M = 1000.0

# unit -> (kind, metres-per-unit or m/s-per-unit, label keywords)
UNITS = {
    "min_mi": ("pace", MILE_M, ("pace", "/mi", "min/mi")),
    "min_km": ("pace", KM_M, ("pace", "/km", "min/km")),
    "mph": ("speed", MILE_M / 3600, ("mph", "speed")),
    "kmh": ("speed", KM_M / 3600, ("km/h", "kph", "speed")),
}

PACE_RE = re.compile(r"(?<![\d:])(\d{1,2})\s*[:.;]\s*(\d{2})(?![\d:])")
SPEED_RE = re.compile(r"(?<![\d.])(\d{1,2}(?:[.,]\d)?)(?![\d])")

MIN_SPEED = 0.8   # m/s  (~33 min/mi) below = walking slowly / stopped
MAX_SPEED = 8.0   # m/s  (~3:21 min/mi)
SAME_THRESH = 0.005  # fraction of pixels that must change (>50 grey levels) to re-run OCR

_ocr = None


def ocr():
    global _ocr
    if _ocr is None:
        from rapidocr_onnxruntime import RapidOCR
        _ocr = RapidOCR()
    return _ocr


def run_ocr(img):
    res, _ = ocr()(img)
    return res or []  # [[box, text, score], ...]


# ---------------------------------------------------------------- video helpers

def probe(path: str) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", path],
        capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def video_start_utc(info: dict) -> dt.datetime | None:
    """iPhone puts local time + tz offset in com.apple.quicktime.creationdate; generic files use creation_time."""
    tags = info.get("format", {}).get("tags", {})
    for key in ("com.apple.quicktime.creationdate", "creation_time"):
        v = tags.get(key)
        if not v:
            continue
        v = v.replace("Z", "+00:00")
        if re.search(r"[+-]\d{4}$", v):
            v = v[:-2] + ":" + v[-2:]
        try:
            t = dt.datetime.fromisoformat(v)
        except ValueError:
            continue
        if t.tzinfo is None:
            t = t.replace(tzinfo=dt.timezone.utc)
        return t.astimezone(dt.timezone.utc)
    return None


def frame_at(path: str, t: float):
    png = subprocess.run(
        ["ffmpeg", "-v", "error", "-ss", f"{t:.2f}", "-i", path, "-frames:v", "1",
         "-f", "image2pipe", "-vcodec", "png", "-"],
        capture_output=True, check=True).stdout
    return cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)


def iter_crops(path: str, roi: tuple[int, int, int, int], step: float):
    """Yield (video_seconds, crop) every `step` seconds, decoded by ffmpeg (handles iPhone rotation)."""
    x, y, w, h = roi
    proc = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-i", path, "-an",
         "-vf", f"fps=1/{step},crop={w}:{h}:{x}:{y}",
         "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
        stdout=subprocess.PIPE)
    n = w * h * 3
    i = 0
    try:
        while True:
            buf = proc.stdout.read(n)
            if len(buf) < n:
                break
            yield i * step, np.frombuffer(buf, np.uint8).reshape(h, w, 3)
            i += 1
    finally:
        proc.stdout.close()
        proc.wait()


# ---------------------------------------------------------------- parsing

def parse_speed(text: str, unit: str) -> float | None:
    """Text from the display -> belt speed in m/s (None if unreadable)."""
    kind, scale, _ = UNITS[unit]
    t = text.replace("O", "0").replace("o", "0").replace("l", "1").replace("I", "1")
    if kind == "pace":
        if re.search(r"-\s*-", t):  # "--:--" shown when belt stopped
            return 0.0
        m = PACE_RE.search(t)
        if not m:
            return None
        mins, secs = int(m.group(1)), int(m.group(2))
        if secs >= 60:
            return None
        total = mins * 60 + secs
        if total == 0:
            return 0.0
        return scale / total
    m = SPEED_RE.search(t)
    if not m:
        return None
    return float(m.group(1).replace(",", ".")) * scale


# ---------------------------------------------------------------- ROI detection

@dataclass
class Box:
    x: int
    y: int
    w: int
    h: int
    text: str

    @property
    def cx(self):
        return self.x + self.w / 2

    @property
    def cy(self):
        return self.y + self.h / 2


def _boxes(img) -> list[Box]:
    out = []
    for pts, text, _score in run_ocr(img):
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        out.append(Box(int(min(xs)), int(min(ys)), int(max(xs) - min(xs)), int(max(ys) - min(ys)), text))
    return out


def find_roi(img, unit: str, debug_path: str | None = None):
    """Locate the pace/speed value on the screen by finding its label and the nearest number."""
    _, _, labels = UNITS[unit]
    boxes = _boxes(img)
    if debug_path:
        dbg = img.copy()
        for i, b in enumerate(boxes):
            cv2.rectangle(dbg, (b.x, b.y), (b.x + b.w, b.y + b.h), (0, 0, 255), 2)
            cv2.putText(dbg, f"{i}:{b.text}", (b.x, max(12, b.y - 4)), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 255), 1)
        cv2.imwrite(debug_path, dbg)

    def is_value(b):
        if b.text.count(":") > 1:  # h:mm:ss elapsed time
            return False
        v = parse_speed(b.text, unit)
        return v is not None and MIN_SPEED <= v <= MAX_SPEED

    label_boxes = [b for b in boxes if any(k in b.text.lower() for k in labels)]
    # label and value fused in one box, e.g. "PACE 8:30"
    for b in label_boxes:
        if is_value(b):
            return _pad(b, img.shape)
    values = [b for b in boxes if is_value(b)]
    if not values:
        return None
    if label_boxes:
        best = min(((lb, vb) for lb in label_boxes for vb in values),
                   key=lambda p: (p[0].cx - p[1].cx) ** 2 + (p[0].cy - p[1].cy) ** 2)
        return _pad(best[1], img.shape)
    if len(values) == 1:
        return _pad(values[0], img.shape)
    return None


def _pad(b: Box, shape, frac=0.35):
    H, W = shape[:2]
    px, py = int(b.w * frac) + 4, int(b.h * frac) + 4
    x0, y0 = max(0, b.x - px), max(0, b.y - py)
    x1, y1 = min(W, b.x + b.w + px), min(H, b.y + b.h + py)
    # even sizes keep ffmpeg's crop filter happy with yuv420 sources
    return (x0 & ~1, y0 & ~1, (x1 - x0) & ~1, (y1 - y0) & ~1)


# ---------------------------------------------------------------- main extraction

def read_crop(crop) -> str:
    """Recognition-only OCR on the small crop (~10x faster than detect+recognise); full OCR as fallback."""
    res, _ = ocr()(crop, use_det=False, use_cls=False)
    text = " ".join(r[1] if len(r) == 3 else r[0] for r in (res or []))
    if PACE_RE.search(text) or SPEED_RE.search(text):
        return text
    big = cv2.resize(crop, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    return " ".join(t for _, t, _ in run_ocr(big))


def clean(series: list[float | None], window: int = 5) -> list[float | None]:
    """Rolling median over valid readings; kills single-frame OCR glitches, keeps step changes."""
    out: list[float | None] = []
    for i in range(len(series)):
        lo, hi = max(0, i - window // 2), min(len(series), i + window // 2 + 1)
        vals = [v for v in series[lo:hi] if v is not None]
        out.append(float(np.median(vals)) if vals and series[i] is not None else None)
    return out


def extract(video: str, out_csv: str, unit: str = "min_mi", step: float = 1.0,
            roi: tuple[int, int, int, int] | None = None, offset: float = 0.0,
            start: dt.datetime | None = None, debug_dir: str | None = None, log=print) -> dict:
    info = probe(video)
    duration = float(info["format"]["duration"])
    start = start.astimezone(dt.timezone.utc) if start else video_start_utc(info)
    if start is None:
        raise SystemExit("video has no creation timestamp; pass --start (local time the recording began)")
    start += dt.timedelta(seconds=offset)
    log(f"video start {start.isoformat()}  duration {duration/60:.1f} min")

    if roi is None:
        for frac in (0.25, 0.5, 0.75, 0.1, 0.9):
            img = frame_at(video, duration * frac)
            dbg = f"{debug_dir}/roi_debug.jpg" if debug_dir else None
            roi = find_roi(img, unit, dbg)
            if roi:
                break
        if roi is None:
            raise SystemExit("could not auto-locate the pace on screen. Look at roi_debug.jpg and pass --roi x,y,w,h")
        if debug_dir:
            x, y, w, h = roi
            cv2.rectangle(img, (x, y), (x + w, y + h), (0, 255, 0), 3)
            cv2.imwrite(f"{debug_dir}/roi_chosen.jpg", img)
    log(f"ROI x,y,w,h = {','.join(map(str, roi))}")

    times, raw, speeds = [], [], []
    last_sig, last_text, last_t, ocr_calls = None, "", 0.0, 0
    for t, crop in iter_crops(video, roi, step):
        # the number only changes when you touch the speed buttons: skip OCR if crop looks the same
        # (re-check every 15 s anyway in case of drift / glare)
        sig = cv2.GaussianBlur(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY), (5, 5), 0).astype(np.int16)
        if (last_sig is not None and t - last_t < 15
                and (np.abs(sig - last_sig) > 50).mean() < SAME_THRESH):
            text = last_text
        else:
            text = read_crop(crop)
            last_sig, last_text, last_t = sig, text, t
            ocr_calls += 1
        v = parse_speed(text, unit)
        if v is not None and v != 0.0 and not (MIN_SPEED <= v <= MAX_SPEED):
            v = None
        times.append(t)
        raw.append(text)
        speeds.append(v)
        if len(times) % 300 == 0:
            log(f"  {t/60:.0f} min read")
    smooth = clean(speeds)

    with open(out_csv, "w", newline="") as f:
        wr = csv.writer(f)
        wr.writerow(["utc", "video_s", "raw_text", "speed_mps", "speed_mps_clean"])
        for t, r, v, s in zip(times, raw, speeds, smooth):
            wr.writerow([(start + dt.timedelta(seconds=t)).isoformat(), f"{t:.1f}", r,
                         "" if v is None else f"{v:.4f}", "" if s is None else f"{s:.4f}"])
    ok = sum(v is not None for v in speeds)
    stats = {"frames": len(speeds), "readable": ok, "roi": roi, "start": start.isoformat()}
    log(f"OCR ran on {ocr_calls} frames (others unchanged)")
    log(f"read {ok}/{len(speeds)} frames ({100*ok/max(1,len(speeds)):.0f}%) -> {out_csv}")
    return stats


def load_csv(path: str) -> list[tuple[dt.datetime, float | None]]:
    rows = []
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            v = r["speed_mps_clean"]
            rows.append((dt.datetime.fromisoformat(r["utc"]), float(v) if v else None))
    return rows
