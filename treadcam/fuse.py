"""Rewrite speed/distance in a Garmin FIT file using treadmill-screen readings."""
from __future__ import annotations

import bisect
import datetime as dt

import numpy as np
from fit_tool.fit_file import FitFile
from fit_tool.profile.messages.lap_message import LapMessage
from fit_tool.profile.messages.record_message import RecordMessage
from fit_tool.profile.messages.session_message import SessionMessage

MAX_HOLD_S = 15.0   # reuse a treadmill reading for at most this long
MAX_DT_S = 10.0     # bigger gaps between records = watch paused; don't add distance


def _ts(ms) -> float:
    return ms / 1000.0  # fit_tool exposes timestamps as unix ms


def _set(msg, **fields):
    """Set fields, skipping ones this watch didn't define in its FIT (can't grow them in place)."""
    for k, v in fields.items():
        try:
            setattr(msg, k, v)
        except Exception:
            pass


def _pace(mps: float) -> str:
    if not mps:
        return "--:--"
    s = 1609.344 / mps
    return f"{int(s // 60)}:{int(s % 60):02d}/mi"


class Treadmill:
    def __init__(self, rows: list[tuple[dt.datetime, float | None]]):
        pts = [(t.timestamp(), v) for t, v in rows if v is not None]
        self.t = [p[0] for p in pts]
        self.v = [p[1] for p in pts]

    def at(self, t: float) -> float | None:
        i = bisect.bisect_right(self.t, t) - 1
        if i < 0 or t - self.t[i] > MAX_HOLD_S:
            return None
        return self.v[i]


def _best_lag(rec_t, watch_v, tm: Treadmill, search_s: int = 90) -> tuple[int, float]:
    """Lag (s) to add to watch time to look up treadmill time, by correlating speed shapes."""
    grid = np.arange(rec_t[0], rec_t[-1], 1.0)
    w = np.interp(grid, rec_t, watch_v)
    best = (0, -1.0)
    for lag in range(-search_s, search_s + 1):
        tv = [tm.at(g + lag) for g in grid]
        mask = np.array([x is not None for x in tv])
        if mask.sum() < 120:
            continue
        a = w[mask]
        b = np.array([x for x in tv if x is not None])
        if a.std() < 1e-6 or b.std() < 1e-6:
            continue
        c = float(np.corrcoef(a, b)[0, 1])
        if c > best[1]:
            best = (lag, c)
    return best


def fuse(fit_in: str, treadmill_rows, fit_out: str, align: bool = True, log=print) -> dict:
    fit = FitFile.from_file(fit_in)
    recs = [r.message for r in fit.records if isinstance(r.message, RecordMessage) and r.message.timestamp]
    laps = [r.message for r in fit.records if isinstance(r.message, LapMessage)]
    sessions = [r.message for r in fit.records if isinstance(r.message, SessionMessage)]
    if not recs:
        raise SystemExit("FIT has no record messages")

    tm = Treadmill(treadmill_rows)
    if not tm.t:
        raise SystemExit("no readable treadmill samples")

    rec_t = np.array([_ts(m.timestamp) for m in recs])
    watch_v = np.array([(m.enhanced_speed or m.speed or 0.0) for m in recs], dtype=float)
    old_dist = next((m.distance for m in reversed(recs) if m.distance is not None), None)

    lag, corr = 0, float("nan")
    if align:
        lag, corr = _best_lag(rec_t, watch_v, tm)
        if corr < 0.4:  # no clear match: trust the clocks
            log(f"alignment weak (r={corr:.2f}); using video clock as-is")
            lag = 0
        else:
            log(f"aligned: treadmill clock {lag:+d}s vs watch (r={corr:.2f})")

    raw = [tm.at(t + lag) for t in rec_t]
    covered = [(r, w) for r, w in zip(raw, watch_v) if r is not None and w > 0.5 and r > 0.5]
    scale = float(np.median([r / w for r, w in covered])) if covered else 1.0
    coverage = sum(r is not None for r in raw) / len(raw)
    log(f"treadmill covers {coverage:.0%} of the run; watch/treadmill speed ratio {1/scale:.3f}")
    if coverage < 0.9:
        log("WARNING: <90% coverage. gaps are filled with watch speed scaled by the ratio above")

    new_v = np.array([r if r is not None else w * scale for r, w in zip(raw, watch_v)])
    dist = np.zeros(len(recs))
    for i in range(1, len(recs)):
        dt_s = rec_t[i] - rec_t[i - 1]
        dist[i] = dist[i - 1] + (new_v[i - 1] * dt_s if dt_s <= MAX_DT_S else 0.0)

    for m, v, d in zip(recs, new_v, dist):
        _set(m, speed=float(v), enhanced_speed=float(v), distance=float(d))

    def dist_at(t):
        return float(np.interp(t, rec_t, dist))

    def summarize(msg):
        start = _ts(msg.start_time)
        end = start + (msg.total_elapsed_time or 0)
        d = dist_at(end) - dist_at(start)
        moving = msg.total_timer_time or msg.total_elapsed_time or 0
        sel = (rec_t >= start) & (rec_t <= end)
        _set(msg, total_distance=d)
        if moving:
            _set(msg, avg_speed=d / moving, enhanced_avg_speed=d / moving)
        if sel.any():
            vmax = float(new_v[sel].max())
            _set(msg, max_speed=vmax, enhanced_max_speed=vmax)
        return d, moving

    for lap in laps:
        summarize(lap)
    summary = {}
    for s in sessions:
        d, moving = summarize(s)
        summary = {"distance_m": d, "moving_s": moving}

    fit.to_file(fit_out)
    nd = summary.get("distance_m", float(dist[-1]))
    mv = summary.get("moving_s", rec_t[-1] - rec_t[0])
    log(f"distance  {((old_dist or 0)/1609.344):.2f} mi (watch) -> {nd/1609.344:.2f} mi (treadmill)")
    log(f"avg pace  {_pace((old_dist or 0)/mv if mv else 0)} -> {_pace(nd/mv if mv else 0)}")
    log(f"wrote {fit_out}")
    return {"lag_s": lag, "corr": corr, "coverage": coverage, "old_m": old_dist, "new_m": nd}
