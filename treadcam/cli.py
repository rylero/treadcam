"""treadcam: fix Garmin treadmill runs using a video of the treadmill screen.

  treadcam run    VIDEO FIT_OR_ZIP          extract + fix in one go
  treadcam extract VIDEO                    video -> pace CSV
  treadcam fix    FIT_OR_ZIP --csv CSV      CSV + FIT -> corrected FIT
  treadcam strava-auth --client-id ID --client-secret SECRET
  treadcam upload CORRECTED.fit             replace the auto-synced Strava activity
"""
from __future__ import annotations

import argparse
import datetime as dt
import pathlib
import sys
import tempfile
import zipfile


def _fit_path(p: str) -> str:
    """Garmin Connect 'Export Original' gives a .zip holding the .fit."""
    if p.lower().endswith(".zip"):
        with zipfile.ZipFile(p) as z:
            name = next(n for n in z.namelist() if n.lower().endswith(".fit"))
            out = pathlib.Path(tempfile.mkdtemp()) / pathlib.Path(name).name
            out.write_bytes(z.read(name))
            return str(out)
    return p


def _roi(s: str | None):
    return tuple(int(v) for v in s.split(",")) if s else None


def _start(s: str | None):
    if not s:
        return None
    t = dt.datetime.fromisoformat(s)
    return t if t.tzinfo else t.astimezone()  # naive = local time


def main(argv=None):
    ap = argparse.ArgumentParser(prog="treadcam", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def video_opts(p):
        p.add_argument("video")
        p.add_argument("--unit", default="min_mi", choices=["min_mi", "min_km", "mph", "kmh"],
                       help="what the screen shows (default min_mi)")
        p.add_argument("--roi", help="x,y,w,h of the pace number (skip auto-detect)")
        p.add_argument("--step", type=float, default=1.0, help="seconds between samples")
        p.add_argument("--offset", type=float, default=0.0, help="shift video clock by N seconds")
        p.add_argument("--start", help="video start time if metadata missing, e.g. 2026-12-08T07:01:00")
        p.add_argument("--debug-dir", default=".", help="where roi_debug.jpg / roi_chosen.jpg go")

    p = sub.add_parser("extract")
    video_opts(p)
    p.add_argument("-o", "--out")

    p = sub.add_parser("fix")
    p.add_argument("fit")
    p.add_argument("--csv", required=True)
    p.add_argument("-o", "--out")
    p.add_argument("--no-align", action="store_true")

    p = sub.add_parser("run")
    video_opts(p)
    p.add_argument("fit")
    p.add_argument("-o", "--out")
    p.add_argument("--no-align", action="store_true")

    p = sub.add_parser("strava-auth")
    p.add_argument("--client-id", required=True)
    p.add_argument("--client-secret", required=True)

    p = sub.add_parser("upload")
    p.add_argument("fit")
    p.add_argument("--name")
    p.add_argument("-y", "--yes", action="store_true", help="don't wait for confirmation")

    a = ap.parse_args(argv)

    if a.cmd in ("extract", "run"):
        from .extract import extract
        csv_out = (a.out if a.cmd == "extract" and a.out else str(pathlib.Path(a.video).with_suffix(".pace.csv")))
        extract(a.video, csv_out, unit=a.unit, step=a.step, roi=_roi(a.roi), offset=a.offset,
                start=_start(a.start), debug_dir=a.debug_dir)
    if a.cmd in ("fix", "run"):
        from .extract import load_csv
        from .fuse import fuse
        fit_in = _fit_path(a.fit)
        csv_in = a.csv if a.cmd == "fix" else csv_out
        out = a.out or str(pathlib.Path(a.fit).with_suffix("")) + "_treadcam.fit"
        fuse(fit_in, load_csv(csv_in), out, align=not a.no_align)
    if a.cmd == "strava-auth":
        from .strava import auth
        auth(a.client_id, a.client_secret)
    if a.cmd == "upload":
        from fit_tool.fit_file import FitFile
        from fit_tool.profile.messages.session_message import SessionMessage
        from . import strava
        fit = FitFile.from_file(a.fit)
        sess = next(r.message for r in fit.records if isinstance(r.message, SessionMessage))
        start = dt.datetime.fromtimestamp(sess.start_time / 1000, dt.timezone.utc)
        old = strava.find_activity(start)
        if old:
            print(f"Auto-synced original: https://www.strava.com/activities/{old['id']}  \"{old['name']}\"")
            print("Strava's API can't delete or overwrite it, and Strava rejects duplicates.")
            print("Delete it on Strava (… menu > Delete), then press Enter here.")
            if not a.yes:
                input()
        name = a.name or (old["name"] if old else None)
        aid = strava.upload(a.fit, name=name, description="pace/distance corrected from treadmill screen")
        print(f"uploaded: https://www.strava.com/activities/{aid}")


if __name__ == "__main__":
    sys.exit(main())
